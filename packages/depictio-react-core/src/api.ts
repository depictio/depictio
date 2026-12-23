/**
 * Thin fetch wrapper for Depictio's FastAPI backend. Preserves the same auth
 * contract as the Dash app: JWT bearer token from localStorage, with a public
 * fallback that relies on get_user_or_anonymous middleware for anonymous mode.
 *
 * All requests go through `authFetch`, which owns token refresh and 401
 * recovery. Do not attach the bearer by hand — see its docstring for why.
 */

import { forgetLabToken } from './labToken';
import {
  type AnnotationColumn,
  type DashboardAnnotations,
  parseAnnotations,
  parseSharedColumns,
} from './sessionAnnotations';
import type { AnalysisState } from './analysisState';
import type { BrandTheme } from './brandTheme';
import { enqueueFetch } from './fetchQueue';
import type { GroupStatusEntry } from './groupStatus';
import type { GroupingDisplay, GroupRenderDef } from './selectionGroups';
import { canonicalizeVizKinds } from './vizKindAliases';
import type {
  Annotation,
  AnnotationColor,
  AnnotationKind,
  AnnotationStyle,
  Geometry,
} from './annotations/types';
import type {
  ReferenceStat,
  ReferenceStatRequests,
} from './components/advanced_viz/referenceStats';
import type { VariantLegendPayload } from './components/jbrowse/trackLegend';
import type {
  BuilderDcDraft,
  BuilderDcType,
  BuilderProjectDraft,
  BuilderReaderOptions,
  BuilderRootSpec,
  BuilderScanMode,
  BuilderWildcard,
  BuilderWorkflowStructure,
} from './projectBuilder';
import { appUrl, appPathname } from './basePath';

const API_BASE = appUrl('/depictio/api/v1');

/** localStorage key shared with the Dash app — same payload shape. */
const SESSION_KEY = 'local-store';

/** Refresh proactively when the access token has less than this many ms left.
 *  Chosen to comfortably cover the 60–120 ms latency of the round-trip plus
 *  the 1 h access-token lifetime upstream — i.e. a single page session never
 *  surfaces an unexpected 401 from clock drift. */
const REFRESH_WINDOW_MS = 60_000;

function readStoredSession(): Record<string, unknown> | null {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : null;
  } catch {
    return null;
  }
}

/** Send the user back to the login page when their session can no longer be
 *  refreshed. Skipped if we're already on /auth so we don't loop the redirect
 *  while the login page itself is loading. */
function redirectToAuth(): void {
  if (typeof window === 'undefined') return;
  if (appPathname().startsWith('/auth')) return;
  window.location.replace(appUrl('/auth'));
}

/** Trade a refresh token for a new token pair via the public `/auth/refresh`
 *  endpoint (no api-key required — the refresh token is itself the credential).
 *
 *  The server rotates the refresh token on every refresh, so the response
 *  carries a new refresh_token + refresh_expire_datetime alongside the new
 *  access_token + expire_datetime. Those two refresh fields are optional
 *  here so an older or mocked backend that only mints the access token
 *  keeps working (the stored refresh token is then simply left as is).
 *
 *  Returns the updated pair, or null on failure (expired / invalidated /
 *  reused refresh token, server error, etc.). */
async function refreshAccessToken(refreshToken: string): Promise<{
  access_token: string;
  expire_datetime: string;
  refresh_token?: string;
  refresh_expire_datetime?: string;
} | null> {
  try {
    const res = await fetch(`${API_BASE}/auth/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (!res.ok) return null;
    const body = (await res.json()) as {
      access_token: string;
      expire_datetime: string;
      refresh_token?: string;
      refresh_expire_datetime?: string;
    };
    return body;
  } catch {
    return null;
  }
}

/** In-flight refresh promise — multiple parallel ``authFetch`` callers share
 *  one refresh round-trip so we don't fire N refreshes at once on a stale
 *  cache. Reset to null when the refresh resolves. */
let pendingRefresh: Promise<string | null> | null = null;

/** Incremented by ``clearSession``. A refresh started before a logout must not
 *  write its result back afterwards.
 *
 *  Logout also revokes server-side now (POST /auth/logout), but the revoke is
 *  best-effort: a late write does not just restore stale bytes, it can restore
 *  a *working* session and silently sign the user back in. The window is
 *  real because every authenticated request refreshes through here, and a
 *  page like /profile has several in flight at the moment the button is
 *  clicked. Writers capture the epoch before awaiting and drop their result if
 *  it moved. */
let sessionEpoch = 0;

/** Persist a refreshed token pair, unless the session was cleared while we
 *  awaited. Returns false when the write was dropped. */
function persistRefreshedSession(
  epoch: number,
  base: Record<string, unknown> | null,
  refreshed: {
    access_token: string;
    expire_datetime: string;
    refresh_token?: string;
    refresh_expire_datetime?: string;
  },
): boolean {
  if (epoch !== sessionEpoch) return false;
  try {
    localStorage.setItem(SESSION_KEY, JSON.stringify({ ...base, ...refreshed }));
  } catch {
    // ignore quota / private mode
  }
  return true;
}

/** Parse a timestamp the API produced, as UTC.
 *
 * The backend stamps expiries with a naive `datetime.now()` in a UTC container
 * and serialises them without an offset. `Date.parse` reads an offset-less ISO
 * string as *local* time, which skews the comparison by the viewer's UTC
 * offset: east of UTC every token looks already dead, so the client refreshes
 * ahead of every request; west of UTC a dead token still looks live, so the
 * proactive refresh never fires and the 401 retry has to catch it. The admin
 * and dashboard panels already pin these timestamps to UTC the same way. */
function parseBackendTimestamp(iso: string): number {
  const hasOffset = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso);
  return Date.parse(hasOffset ? iso : `${iso}Z`);
}

/** Current access token, refreshed first if it is at or near expiry.
 *
 * Exported for the callers that cannot go through `authFetch`: a WebSocket
 * carries its credential in the URL, so it has to resolve the token itself.
 *
 * `windowMs` widens "near expiry" for the keep-alive, which polls on its own
 * interval and has to refresh anything that would lapse before its next tick —
 * see `KEEPALIVE_REFRESH_WINDOW_MS`. Per-request callers want the default. */
async function ensureFreshAccessToken(windowMs = REFRESH_WINDOW_MS): Promise<string | null> {
  const session = readStoredSession();
  const access = typeof session?.access_token === 'string' ? session.access_token : null;
  const refresh = typeof session?.refresh_token === 'string' ? session.refresh_token : null;
  const expireIso = typeof session?.expire_datetime === 'string' ? session.expire_datetime : null;

  if (!access || !refresh) return access;

  const expireMs = expireIso ? parseBackendTimestamp(expireIso) : NaN;
  if (Number.isFinite(expireMs) && expireMs - Date.now() > windowMs) {
    return access;
  }

  if (!pendingRefresh) {
    const epoch = sessionEpoch;
    pendingRefresh = (async () => {
      try {
        const refreshed = await refreshAccessToken(refresh);
        if (!refreshed) return null;
        if (!persistRefreshedSession(epoch, session, refreshed)) return null;
        return refreshed.access_token;
      } finally {
        pendingRefresh = null;
      }
    })();
  }
  const epochBefore = sessionEpoch;
  const next = await pendingRefresh;
  // Logged out mid-refresh: there is no current token to report.
  if (epochBefore !== sessionEpoch) return null;
  return next ?? access;
}

// ── Internal read-only access (#1526) ───────────────────────────────────────
// On an instance behind single sign-on, a visitor from an allowed internal
// network may browse the projects their owners opened to it without signing
// in. The server decides who qualifies (by address) and what it may read; the
// browser only remembers that the visitor chose this, and sends a random
// session id so two people behind one address do not share export jobs.

const INTERNAL_READONLY_KEY = 'depictio:internal-readonly';
const READONLY_SCOPE_KEY = 'depictio:readonly-scope';

/** Which door the visitor came through: an internal network, or the
 *  instance's "Public" projects. Only words on the page depend on it. */
export type ReadonlyScope = 'internal' | 'public';

/** Header carrying the internal read-only session id. */
export const INTERNAL_SESSION_HEADER = 'X-Depictio-Internal-Session';

const INTERNAL_SESSION_RE = /^[A-Za-z0-9_-]{16,128}$/;

/** The visitor's internal read-only session id, or null when they are not
 *  browsing that way. */
export function internalReadonlySession(): string | null {
  try {
    const raw = localStorage.getItem(INTERNAL_READONLY_KEY);
    return raw && INTERNAL_SESSION_RE.test(raw) ? raw : null;
  } catch {
    return null;
  }
}

/** The visitor browses read-only without an account (see above). */
export function isInternalReadonly(): boolean {
  return internalReadonlySession() !== null;
}

/** The scope the visitor chose to browse in (see `ReadonlyScope`). */
export function readonlyScope(): ReadonlyScope {
  try {
    return localStorage.getItem(READONLY_SCOPE_KEY) === 'public' ? 'public' : 'internal';
  } catch {
    return 'internal';
  }
}

/** Start browsing read-only: a fresh random session id, kept until sign-in. */
export function enterInternalReadonly(scope: ReadonlyScope = 'internal'): void {
  try {
    localStorage.setItem(READONLY_SCOPE_KEY, scope);
  } catch {
    // Storage blocked: only the marker's wording depends on it.
  }
  if (internalReadonlySession()) return;
  const bytes = new Uint8Array(24);
  crypto.getRandomValues(bytes);
  const id = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  try {
    localStorage.setItem(INTERNAL_READONLY_KEY, id);
  } catch {
    // Storage blocked: the visitor lands on the sign-in page next time.
  }
}

/** Stop browsing read-only (signing in, or the server no longer offers it). */
export function leaveInternalReadonly(): void {
  try {
    localStorage.removeItem(INTERNAL_READONLY_KEY);
    localStorage.removeItem(READONLY_SCOPE_KEY);
  } catch {
    // ignore
  }
}

/**
 * Fetch wrapper that injects the Bearer token, proactively refreshes the
 * access token when it's near expiry, and on a 401 retries once with a freshly
 * minted access token. After persistent 401s the session is cleared so the
 * SPA falls back to the unauthenticated path on the next route resolution.
 *
 * Every authenticated request in the app goes through here, and must: a login
 * mints a 1 h access token against a 7 day refresh token, so anything that
 * attaches the stored bearer itself starts failing an hour into the session.
 * Endpoints behind strict `get_current_user` surface that as a bare 401
 * "Invalid token"; the larger number behind `get_user_or_anonymous` are worse,
 * silently answering as the anonymous user, so a signed-in user's own projects
 * just stop appearing in the list.
 *
 * Content-Type is set to application/json only for string bodies, leaving the
 * browser to stamp the multipart boundary on FormData uploads.
 */
async function authFetch(url: string, init: RequestInit = {}): Promise<Response> {
  await ensureFreshAccessToken();

  const headers = new Headers(init.headers || {});
  if (!headers.has('Content-Type') && init.body && typeof init.body === 'string') {
    headers.set('Content-Type', 'application/json');
  }
  const existing = readStoredSession();
  const token = typeof existing?.access_token === 'string' ? existing.access_token : null;
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  const internalSession = token ? null : internalReadonlySession();
  if (internalSession && !headers.has(INTERNAL_SESSION_HEADER)) {
    headers.set(INTERNAL_SESSION_HEADER, internalSession);
  }

  const first = await fetch(appUrl(url), { ...init, headers });
  if (first.status !== 401) return first;

  // Single retry: force a refresh, then re-issue.
  const refresh = typeof existing?.refresh_token === 'string' ? existing.refresh_token : null;
  if (!refresh) {
    // An internal reader meets a 401 on every route outside its read-only
    // set (writes, comments, its own profile): an answer, not a lapsed
    // session, so the page stays where it is.
    if (!internalSession) redirectToAuth();
    return first;
  }
  const epoch = sessionEpoch;
  const refreshed = await refreshAccessToken(refresh);
  if (!refreshed) {
    clearSession();
    redirectToAuth();
    return first;
  }
  // Logged out while the retry was in flight — do not resurrect the session,
  // and do not re-issue the request as the user who just signed out.
  if (!persistRefreshedSession(epoch, existing, refreshed)) return first;
  const retryHeaders = new Headers(init.headers || {});
  retryHeaders.set('Authorization', `Bearer ${refreshed.access_token}`);
  if (!retryHeaders.has('Content-Type') && init.body && typeof init.body === 'string') {
    retryHeaders.set('Content-Type', 'application/json');
  }
  return fetch(appUrl(url), { ...init, headers: retryHeaders });
}

/** An HTTP failure that keeps its status code, so a caller can tell "the
 *  server refused this" (asking again will not help) from a failure worth
 *  retrying. The message is the one a plain `Error` carried before. */
export class HttpStatusError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = 'HttpStatusError';
    this.status = status;
  }
}

/** Throw `Error("<prefix>: <status> <body-text>")` after reading the body as
 *  text. Used for the bulk of endpoints whose error envelope is irrelevant. */
async function throwHttpError(res: Response, prefix: string): Promise<never> {
  const text = await res.text().catch(() => '');
  throw new HttpStatusError(`${prefix}: ${res.status} ${text}`.trimEnd(), res.status);
}

/**
 * An `HttpStatusError` that also keeps the server's `detail`.
 *
 * The message is what it always was, so callers that only show
 * `err.message` see no difference. Callers that have to tell a missing
 * resource from a broken one (a restore that removed the tab being edited, a
 * data version deleted while in use) read `status` instead of parsing text.
 * A subclass, so code that checks `instanceof HttpStatusError` (following a
 * job, which stops on a refusal) still recognises these failures.
 */
export class HttpError extends HttpStatusError {
  /** The server's `detail`, as text, when the body carried one. */
  readonly detail: string | null;

  constructor(message: string, status: number, detail: string | null = null) {
    super(message, status);
    this.name = 'HttpError';
    this.detail = detail;
  }
}

/** True for an `HttpError` with this status. */
export function isHttpStatus(err: unknown, status: number): boolean {
  return err instanceof HttpError && err.status === status;
}

/** The `detail` of an error body as text (see `detailMessage`), and the
 *  machine-readable `code` it names; a top-level `code` wins over one inside
 *  `detail`. */
async function readErrorBody(
  res: Response,
): Promise<{ detail: string | null; code: string | null }> {
  try {
    const body = await res.json();
    const detail = body?.detail;
    let code: string | null = typeof detail?.code === 'string' ? detail.code : null;
    if (typeof body?.code === 'string') code = body.code;
    return { detail: detail == null ? null : detailMessage(detail), code };
  } catch {
    // ignore non-JSON error bodies
    return { detail: null, code: null };
  }
}

/** The `detail` of an error body as text, or null (see `readErrorBody`). */
async function readErrorDetail(res: Response): Promise<string | null> {
  return (await readErrorBody(res)).detail;
}

/** The error thrown for a FastAPI `{detail}` envelope. `message` is the
 *  human-readable detail; `code` is the machine-readable reason when the
 *  server sends one (`{detail, code}`, e.g. `template_not_detected` or
 *  `s3_access_denied`), so a caller can tell one refusal from another without
 *  matching on wording. */
export class ApiDetailError extends HttpError {
  readonly code: string | null;

  constructor(message: string, status: number, code: string | null, detail: string | null = null) {
    super(message, status, detail);
    this.name = 'ApiDetailError';
    this.code = code;
  }
}

/** The server's machine-readable error code, or null when `err` carries none. */
export function apiErrorCode(err: unknown): string | null {
  return err instanceof ApiDetailError ? err.code : null;
}

/** The human text of a FastAPI `detail`: the string itself, else the
 *  `message` or `detail` a structured one carries (e.g. a rejected-entries
 *  report, or an `HTTPException(detail={detail, code})`), else the raw JSON. */
function detailMessage(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  // FastAPI validation errors: a list of {loc, msg, ...}.
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((d) => (typeof (d as { msg?: unknown })?.msg === 'string' ? (d as { msg: string }).msg : null))
      .filter((m): m is string => !!m);
    if (msgs.length > 0) return msgs.join('; ');
  }
  const structured = detail as { message?: unknown; detail?: unknown } | null;
  if (typeof structured?.message === 'string') return structured.message;
  if (typeof structured?.detail === 'string') return structured.detail;
  return JSON.stringify(detail);
}

/** Throw using FastAPI's `{detail}` envelope when present, otherwise fall back
 *  to `<prefix>: <status>`. Both single-string and JSON `detail` bodies are
 *  surfaced (the latter reduced to its message, else stringified). The thrown
 *  error is an `ApiDetailError`, carrying the status and any `code` the body
 *  names. */
async function throwHttpDetailError(
  res: Response,
  prefix: string,
): Promise<never> {
  const { detail, code } = await readErrorBody(res);
  throw new ApiDetailError(detail ?? `${prefix}: ${res.status}`, res.status, code, detail);
}

// ── Render errors that belong to data time travel ──────────────────────────

/** Window event fired when a render names a data version (`as_of_version`)
 *  that no longer exists. `detail.asOfVersionId` is the id the request sent,
 *  so a listener can tell its own stale pin from someone else's. */
export const DATA_VERSION_GONE_EVENT = 'depictio:data-version-gone';

export interface DataVersionGoneDetail {
  asOfVersionId: string | null;
  message: string;
}

/** Shown on a tile whose stored version read a different data collection
 *  than the live component does (HTTP 409 on a `definition_version` render). */
export const DEFINITION_COLLECTION_CHANGED_MESSAGE =
  'This component read a different data collection in that version, so it cannot be drawn from it.';

/** `code` of the 410 a render answers when the data collection the component
 *  reads no longer exists (deleted, e.g. with the join that produced it). */
export const DATA_COLLECTION_DELETED_CODE = 'data_collection_deleted';

/** Shown on the tile when the server sends no wording of its own. */
export const DATA_COLLECTION_DELETED_MESSAGE =
  'The data collection this component reads was deleted.';

/**
 * Does this failure mean "the data version you asked for is gone"?
 *
 * The server answers a stale `as_of_version` with a 400 whose detail starts
 * with "Version" and says it "no longer exists". Matched loosely, on purpose:
 * the wording may gain an id or a code, and a miss here only means the
 * editor keeps the stale pin until the user clears it.
 */
export function isStaleDataVersionDetail(status: number, detail: string | null): boolean {
  if (status !== 400 || !detail) return false;
  const text = detail.trim();
  return /^version\b/i.test(text) && /no longer exists/i.test(text);
}

/** `isStaleDataVersionDetail` for an error thrown by a render call. */
export function isStaleDataVersionError(err: unknown): boolean {
  return err instanceof HttpError && isStaleDataVersionDetail(err.status, err.detail);
}

/**
 * Throw for a failed render, keeping the two failures time travel can cause
 * readable on the tile:
 *
 *   409  the version's definition read another collection: a sentence the
 *        tile can show as is, rather than "Failed to render figure: 409";
 *   400  the `as_of_version` was deleted: the server's own detail, and a
 *        window event so the editor can drop the stale pin once for every
 *        tile, rather than each tile failing on its own.
 *
 * Every other failure keeps its old message.
 */
async function throwRenderError(
  res: Response,
  prefix: string,
  dataVersions?: Record<string, unknown>,
): Promise<never> {
  const { detail, code } = await readErrorBody(res);
  if (res.status === 409) {
    throw new HttpError(DEFINITION_COLLECTION_CHANGED_MESSAGE, 409, detail);
  }
  if (code === DATA_COLLECTION_DELETED_CODE || res.status === 410) {
    throw new ApiDetailError(
      detail ?? DATA_COLLECTION_DELETED_MESSAGE,
      res.status,
      code ?? DATA_COLLECTION_DELETED_CODE,
      detail,
    );
  }
  if (isStaleDataVersionDetail(res.status, detail)) {
    const asOf = dataVersions?.as_of_version;
    if (typeof window !== 'undefined') {
      window.dispatchEvent(
        new CustomEvent<DataVersionGoneDetail>(DATA_VERSION_GONE_EVENT, {
          detail: {
            asOfVersionId: typeof asOf === 'string' ? asOf : null,
            message: detail as string,
          },
        }),
      );
    }
    throw new HttpError(detail as string, res.status, detail);
  }
  throw new HttpError(`${prefix}: ${res.status}`, res.status, detail);
}

/** 24-char hex id matching MongoDB ObjectId shape. Mirrors the format used by
 *  `bson.ObjectId()` server-side so client-generated ids round-trip cleanly. */
function generateObjectId(): string {
  return typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID().replace(/-/g, '').slice(0, 24)
    : Math.random().toString(16).slice(2).padEnd(24, '0').slice(0, 24);
}

/** Provenance stamped on a component that was added from the tools catalog. */
export interface CatalogSource {
  /** Catalog tool id, e.g. `ivar`. */
  toolId?: string;
  /** Human tool name, e.g. `iVar`. */
  toolName?: string;
  /** Catalog output id, e.g. `ivar_variants_long`. */
  outputId?: string;
  /** Output description shown in the picker. */
  description?: string;
  /** The `use: <tool>/<ref>` reference this component maps to (advanced_viz). */
  use?: string;
}

/**
 * One live value of a text tile (`values.<name>`): a column of a data
 * collection aggregated like a card's, under the dashboard's filters.
 */
export interface TextValueSpec {
  /** The data collection's tag. */
  dc: string;
  column: string;
  /** A card aggregation, or `top` (the largest category) / `top_share` (its
   *  share of the total, 0-1). */
  aggregation: string;
  /** `top` / `top_share` only: the column summed per category (rows when unset). */
  weight?: string | null;
  filter_expr?: string | null;
  /** `percent` | `integer` | `si` | `decimals:N`; unset prints like a card. */
  format?: string | null;
  /** Resolved at import, never written to YAML. */
  dc_id?: string | null;
  wf_id?: string | null;
}

/** One fact of a scope banner (see `StoredMetadata.banner_facts`). */
export interface BannerFact {
  column: string;
  label: string;
  format?: string | null;
  /** Iconify name; unset picks one for the kind of value (`bannerFactIcon`). */
  icon?: string | null;
}

export interface StoredMetadata {
  index: string;
  component_type: string;
  wf_id?: string;
  dc_id?: string;
  project_id?: string;
  /** Set when the component was added from the tools catalog — drives the
   *  "from catalog" flag on the tile and the catalog section in the metadata
   *  inspector. Preserved through edits via buildMetadata's `...existing` spread. */
  catalog_source?: CatalogSource;
  // Card
  title?: string;
  value?: unknown;
  column_name?: string;
  column_type?: string;
  aggregation?: string;
  aggregations?: string[];
  filter_expr?: string;
  /** Card: let a locus navigator's genome region narrow this card (off by
   *  default, see `cardScopedFilters`). */
  follow_region_filter?: boolean;
  title_color?: string;
  background_color?: string;
  title_font_size?: 'xs' | 'sm' | 'md' | 'lg' | 'xl';
  value_font_size?: 'xs' | 'sm' | 'md' | 'lg' | 'xl';
  icon_name?: string;
  icon_color?: string;
  /** `badge`: icon on a tint, beside the title. Default: hover watermark. */
  icon_style?: 'watermark' | 'badge';
  /** Cards: one line under the value, replacing the aggregation label.
   *  Figures: a line or two under the plot saying how to read it. */
  caption?: string;
  /** Click target: `tab:<name>` for a sibling tab, or a URL. */
  link?: string;
  /** Decimal places for a fractional card value. */
  decimals?: number;
  /** How the card is drawn (see `CardVariant` in components/cardVariant.ts).
   *  Unset takes its grid section's `card_variant`. `headline`: large value,
   *  resting icon mark, bar-only strip. `compact`: a low card, title and value
   *  on one line. `minimal`: headline type with no frame or background.
   *  `accent`: headline type on a coloured left rail, full strip. `split`: a
   *  stat tile, icon block left and the figure beside it. Typed
   *  as a string too: stored metadata is not validated on read, so a value the
   *  viewer does not know has to be expected (and drawn as `default`). */
  variant?: 'default' | 'headline' | 'compact' | 'minimal' | 'accent' | 'split' | (string & {});
  metric_theme?: string;
  // Text
  /** Frame of a text tile: bare prose, a card, or a tinted panel. */
  surface?: 'none' | 'card' | 'tinted';
  /** Palette name, CSS colour, or `tab:<name>` for that tab's colour. */
  accent?: string;
  /** Image drawn in place of the title (a pipeline's wordmark), and its
   *  dark-page variant; see components/textLogo.ts. */
  logo?: string | null;
  logo_dark?: string | null;
  /** Live values the title and body cite as `{{name}}`, computed with the
   *  cards (see components/textValues.ts). */
  values?: Record<string, TextValueSpec> | null;
  parent_index?: string;
  // Interactive
  interactive_component_type?: string;
  default_state?: { default_value?: unknown; default_range?: unknown; options?: unknown[] };
  /** Slider only: comparison with the value (gte when absent). */
  slider_mode?: string;
  /** Select / MultiSelect / SegmentedControl: the filter starts in Exclude mode (YAML `exclude: true`). */
  exclude?: boolean;
  /** TextInput only: hint shown in the empty box. */
  placeholder?: string;
  /** TextInput only: match letter case exactly (off when absent). */
  case_sensitive?: boolean;
  /** TextInput only: `regex` (default) reads the text as a regular expression,
   *  `contains` as literal text. */
  match_mode?: 'regex' | 'contains';
  /** Select only: the filter always holds one value, the first option of its
   *  list when empty, and cannot be cleared (see
   *  `components/interactive/alwaysSelected.ts`). */
  always_selected?: boolean;
  /** `always_selected` only: the filter may hold several values, never none (it still
   *  starts on the first option and takes it back when emptied). */
  multiple?: boolean;
  /** `always_selected` only: a numeric column of the same collection that ranks
   *  the options, so the filter starts on the one with the largest value of it
   *  (`default_order` "asc": the smallest) rather than the first of the list. */
  default_by?: string;
  default_order?: 'asc' | 'desc';
  /** Select / MultiSelect / SegmentedControl: a column of the same collection
   *  that orders the options (a `time_order` beside a `time_point`); the server
   *  returns them in that order and the panel keeps it. Unset: natural order,
   *  or by duration when every option is one (`30min`, `2h`). */
  order_by?: string;
  /** `always_selected` only: facts the tab's scope banner shows about the
   *  picked value, each read from the first row of the filter's own collection
   *  that holds it. `format` is the cards' number vocabulary. */
  banner_facts?: BannerFact[];
  /** Visual grouping — interactive components sharing the same `group` are
   *  rendered together inside one collapsible Mantine Paper. See
   *  MAX_INTERACTIVE_GROUP_SIZE in depictio/models/components/constants.py. */
  group?: string;
  /** Outer level of the filter panel: components sharing a `section` render
   *  inside one accordion item. Presentation comes from
   *  `DashboardData.filter_sections`. */
  section?: string;
  /** Layout placement. The allowed values depend on the component type:
   *  interactive components use 'left' (default — Filters sidebar) or 'top'
   *  (top panel above the grid, currently 'Timeline' only); maps and
   *  `molecule_3d` advanced viz tiles use 'grid' (default: a normal tile) or
   *  'floating' (a floating panel, reachable from every tab: the map panel and
   *  the 3D structure panel). Anything lifted out of the grid gets no layout
   *  entry. */
  placement?: 'left' | 'top' | 'grid' | 'floating';
  /** How the panel presents itself on a viewer's first visit — a card in one of
   *  its two sizes, docked below the filter panel, or hidden behind the header
   *  control. Their own saved preference wins thereafter. Floating maps and
   *  floating `molecule_3d` tiles only. */
  floating_initial_state?: 'compact' | 'expanded' | 'docked' | 'hidden';
  /** Default timescale for the Timeline interactive component. */
  timescale?: 'year' | 'month' | 'day' | 'hour' | 'minute';
  /** When set, controls tick-mark visibility on Slider / RangeSlider / Timeline.
   *  When omitted, the renderer defaults to visible for ungrouped components and
   *  hidden for components inside a group (compact mode). */
  show_marks?: boolean;
  /** Slider / RangeSlider: whether the ticks carry their value labels. Unset
   *  labels every tick; `false` keeps the ticks and drops the labels. Moot when
   *  `show_marks` hides the ticks. */
  show_mark_labels?: boolean;
  /** Filter bar only (a grid section with `display: 'strip'`): the short label
   *  shown instead of the title. */
  strip_label?: string | null;
  /** SegmentedControl only: draw one card per option (label, icon, description),
   *  keyed by the option's value. See `OptionCard` in lite.py. */
  /** SegmentedControl: drawn as cards. An `always_selected` Select: only the label
   *  and description are used, by the scope banner and the active-filter list. */
  option_cards?: Record<string, { label?: string; icon?: string; description?: string }> | null;
  /** Filter bar only: whether the icon badge precedes the label. Unset = shown. */
  strip_icon?: boolean | null;
  /** RangeSlider only: draw the column's histogram above the slider. */
  show_histogram?: boolean;
  /** Per-component font-size multiplier (figures: scales the whole Plotly
   *  layout font — axis labels, ticks, legend). Multiplies the dashboard-wide
   *  content scale; 1/undefined = no override. */
  font_scale?: number;
  /** Figures: how the tile is drawn (see `FigureStyle` in
   *  components/figureStyle.ts). Unset takes its grid section's
   *  `figure_style`. `minimal`: the title in a card header with an icon badge
   *  and an inline subtitle, the plot restyled server-side. */
  figure_style?: 'default' | 'minimal' | 'classic' | (string & {});
  /** Figures: a few dimmed words after the title in the `minimal` header. */
  subtitle?: string;
  /** Figures: draw without the legend. */
  hide_legend?: boolean;
  /** Advanced viz: where the viz controls sit (see
   *  components/advanced_viz/controlsDock.ts). Unset: `auto`. */
  controls_placement?: 'auto' | 'right' | 'top' | 'popover' | null;
  /** Highlights (`component_type: 'highlight'`): the tab the figure shown
   *  lives on, by name and by id, and the figure on it, by index or title.
   *  See components/highlight.ts. */
  source_tab?: string;
  source_dashboard_id?: string;
  source_component?: string;
  // Table
  /** Column allowlist for table components — when non-empty, only these
   *  columns are rendered (empty / undefined = show all columns). */
  columns?: string[];
  /** Compact table row + header heights. */
  compact?: boolean;
  /** Grid placement. `y` doubles as the render-queue priority so components
   *  nearer the top of the dashboard are fetched first (see `fetchQueue`). */
  layout?: { x?: number; y?: number; w?: number; h?: number };
  // Genome browser (`component_type: jbrowse`). `placement` and
  // `floating_initial_state` above also apply to it (a floating genome panel).
  /** Where the browser opens: a data collection's genomic regions, optionally
   *  ordered (the "first call") and with a second region (the mate). */
  locus_from?: JBrowseLocusFrom | JBrowseLocusFrom[] | null;
  /** Region density strip under the header: unset = offered in the view menu,
   *  hidden; true = shown on opening; false = not offered. */
  show_density?: boolean;
  /** Manifest column the tracks are coloured by (a condition). */
  color_by?: string;
  /** Colour the tracks along a sequential ramp over a manifest column
   *  (`{column, order_by?, scheme?}`); replaces `color_by`. */
  color_scale?: { column: string; order_by?: string | null; scheme?: string } | null;
  /** Draw splice junction arcs (sashimi) on the RNA alignment tracks. */
  show_junctions?: boolean;
  /** Previous / next through the calls of `locus_from` (default on). */
  call_stepper?: boolean;
  /** Follow the genomic window of the other genome tiles (default on). */
  follow_window?: boolean;
  /** The tile's height follows its open tracks instead of the stored grid
   *  height (off by default; see `autofit.ts`). */
  auto_height?: boolean;
  /** Extra views the tile can open in a large dialog. */
  views?: Array<'breakpoint' | 'circular'>;
  /** Initial display of the DNA alignment tracks. */
  read_pairs_display?: 'pileup' | 'arcs' | 'cloud';
  /** Track categories the circular view draws (default `["sv"]`). */
  circular_categories?: string[];
  [key: string]: unknown;
}

/** `locus_from` of a genome browser tile: mirrors `JBrowseLocusSource`. */
export interface JBrowseLocusFrom {
  data_collection_tag?: string;
  chrom_column?: string;
  start_column?: string;
  end_column?: string | null;
  /** Bases added on each side of the rows a filter narrows it to. */
  padding?: number;
  /** A filter frames the rows only when at most this many match. */
  max_rows?: number;
  /** Column the calls are ordered by (the first one is where the browser opens). */
  sort_by?: string | null;
  /** Sort direction of `sort_by`; default true. */
  descending?: boolean;
  /** Open on the span of the first N calls when they sit within `max_span`. */
  span_top?: number | null;
  /** With `span_top`: the widest span (bases) the opening view covers; default 1 Mb. */
  max_span?: number;
  /** Column naming a call in the stepper. */
  label_column?: string | null;
  /** Columns of the second region of a fusion or SV. */
  mate?: { chrom_column: string; start_column: string; end_column?: string | null } | null;
  /** Name of the source in a list of `locus_from` (defaults to the
   *  collection tag); unique within the tile. */
  name?: string | null;
  /** Mantine palette name the source is drawn with. */
  color?: string | null;
  /** Workflow holding the collection, when several workflows have the tag. */
  workflow_tag?: string | null;
  /** Column naming the sample (library) a region belongs to. */
  sample_column?: string | null;
  /** Column naming the run a region belongs to. */
  run_column?: string | null;
  /** Extra columns shown in the region picker. */
  columns?: string[] | null;
  /** Columns the picker's search box matches, besides `label_column`. */
  search_columns?: string[] | null;
  [key: string]: unknown;
}

/** Presentation of one left-panel filter section. Mirrors FilterSectionSpec in
 *  depictio/models/models/dashboards.py. */
export interface FilterSectionSpec {
  name: string;
  icon?: string | null;
  /** Mantine palette name. Unset renders neutral; an unrecognised name falls
   *  back to the theme default rather than throwing. */
  color?: string | null;
  description?: string | null;
  collapsed?: boolean;
  /** Render this section on every tab of the dashboard family: grid sections
   *  appear read-only alongside each sibling tab's own content, filter sections'
   *  controls join every tab's filter panel and their values survive tab
   *  switches. No effect on single-tab dashboards. */
  persistent?: boolean;
  /** Which edge a persistent section sits at, on every tab of the family
   *  including the one that owns it. Unset means 'top'. Ignored unless
   *  `persistent` is set. */
  pin?: 'top' | 'bottom' | null;
  /** Tabs (displayed names) a persistent section is not shown on. */
  exclude_tabs?: string[] | null;
  /** `plain`: a light heading, always open, no frame (grid sections). */
  appearance?: 'box' | 'plain' | null;
  /** Grid sections: the style every card in the section is drawn in unless
   *  the card sets its own `variant`. Unset leaves each card to its own. */
  card_variant?: 'default' | 'headline' | 'compact' | 'minimal' | 'accent' | 'split' | null;
  /** Grid sections: `strip` draws the section as a filter bar — the
   *  interactive components naming it leave the filter panel and render as one
   *  compact row. Unset (or `grid`) is one tile each on the grid.
   *  `linked` holds the section's tiles in one screen height, so linked
   *  views stay side by side; it falls back to a normal section below `md`. */
  display?: 'grid' | 'strip' | 'linked' | null;
  /** Grid sections of tiles: a filter bar of the section's own, under its
   *  heading. The interactive components naming the section render there, and
   *  their values narrow only this section's tiles (see `filterScope.ts`).
   *  Ignored on a `display: 'strip'` section. */
  filter_bar?: boolean | null;
  /** How many filters a bar shows before its "More filters" toggle. Unset: 2
   *  on a section's own bar, every filter on a `display: 'strip'` bar. */
  visible_filters?: number | null;
  /** Grid sections: the style every figure in the section is drawn in unless
   *  the figure sets its own `figure_style`. */
  figure_style?: 'default' | 'minimal' | 'classic' | null;
}

/** Column name → categorical value → CSS colour. See `categoryColors.ts`. */
export type CategoryColors = Record<string, Record<string, string>>;

export interface DashboardData {
  /** Set while the owning project is published read-only (no edits allowed). */
  published_lock?: { locked_at: string; reason: string | null; source: 'migration' | 'admin' } | null;
  /** The server lets the caller run figure code on this dashboard's project (an
   *  editor, or the owner where the instance allows it). Read-time only. */
  can_run_code?: boolean;
  _id?: string;
  dashboard_id?: string;
  title?: string;
  project_id?: string;
  stored_metadata?: StoredMetadata[];
  stored_layout_data?: unknown;
  left_panel_layout_data?: unknown;
  right_panel_layout_data?: unknown;
  /** Ordering + icons for the left panel's filter sections. */
  filter_sections?: FilterSectionSpec[];
  grid_sections?: FilterSectionSpec[];
  /** Fixed colours per categorical value (column → value → colour), so one
   *  category reads the same in a filter bar, a figure and a card. Unset on
   *  dashboards that pin none. Resolve through `categoryColor`. */
  category_colors?: CategoryColors | null;
  /** A child tab's main-tab `category_colors`, resolved by the server on read
   *  and never saved back. The tab's own map is laid over it. */
  inherited_category_colors?: CategoryColors | null;
  /** Funnel filtering (issue #939): on by default, authors opt out per
   *  dashboard. Absent on payloads cached before the field existed, which is
   *  why every reader tests `!== false` rather than `Boolean(...)`. */
  funnel_filtering?: boolean;
  /** Initial left filter panel state before the viewer has toggled it. */
  filter_panel_default?: 'open' | 'collapsed';
  /** Page width the tab opens at before the viewer picks one. */
  content_width_default?: 'full' | 'wide' | 'comfortable' | 'compact';
  /** False: no tab name above the canvas (a tab that opens on its own title). */
  show_tab_header?: boolean;
  /** The tab starts from its declared filter defaults on every visit. */
  open_with_defaults?: boolean;
  /** The Guide page: offered unless the main tab sets this to false. Only the
   *  main tab's value counts (see `resolveGuideSettings`). */
  show_guide?: boolean;
  /** Author note (markdown) atop the Guide; the main tab's. */
  guide_intro?: string;
  /** Sidebar category of a child tab; null when ungrouped. */
  tab_group?: string | null;
  /** Per-dashboard brand override (#397): logo, palette, surfaces and figure
   *  defaults. Unset fields inherit the instance branding. */
  brand_theme?: BrandTheme | null;
  /** A child tab without its own `brand_theme`: its main tab's, resolved by
   *  the server on read and never saved back. */
  inherited_brand_theme?: BrandTheme | null;
  /** Project-level realtime config — only when ``enabled === true`` should
   *  the viewer mount the WebSocket subscription / live-updates indicator. */
  project_realtime?: { enabled: boolean; debounce_ms: number };
  /** Free-form rich-text notes / documentation attached to the dashboard.
   *  Persisted as HTML via the NotesFooter TipTap editor (see
   *  depictio/viewer/src/components/NotesFooter.tsx). */
  notes_content?: string;
  /** Dashboard-wide default for where advanced viz tiles draw their controls
   *  (`controls_placement` on a tile wins). Absent means `popover`. */
  advanced_viz_controls?: 'popover' | 'rail' | 'header';
  /** Content-aware tile heights (autofit v2). Absent means on. */
  autofit?: boolean;
  /** The template revision this dashboard was last imported from (provenance,
   *  not content: never saved from the viewer, never in a version). Absent on a
   *  dashboard built in the viewer or imported from a plain file. */
  template_origin?: DashboardTemplateOrigin | null;
  /** Present only when a past version was requested. Carries everything the
   *  read-only banner needs, so previewing costs one request, not two. */
  preview?: DashboardPreviewInfo;
  [key: string]: unknown;
}

/** `template_origin` of a dashboard the template import wrote. `template_version`
 *  is the template's own revision (`template.version`), not the pipeline's. */
export interface DashboardTemplateOrigin {
  template_id: string;
  template_version: string;
  /** Naive UTC `YYYY-MM-DD HH:MM:SS`. */
  imported_at?: string;
}

export interface DashboardPreviewInfo {
  version_id: string;
  seq: number;
  label?: string | null;
  kind?: string | null;
  pinned?: boolean;
  created_at?: string | null;
  author_email?: string | null;
  /** How many of the version's data collections were stamped with each kind
   *  of data version (same shape as `DashboardVersionSummary`). Lets the
   *  banner say how much of the preview's data is pinned; absent from servers
   *  that do not send it. */
  data_version_kinds?: Record<string, number>;
}

/** Fetch dashboard including stored_metadata.
 *
 *  With `versionId`, the server overlays that version's *content* over the
 *  live document. Permissions, visibility and the realtime config still come
 *  from the live document, so a preview can never widen access. */
export async function fetchDashboard(
  dashboardId: string,
  versionId?: string | null,
): Promise<DashboardData> {
  const qs = versionId ? `?version_id=${encodeURIComponent(versionId)}` : '';
  const res = await authFetch(`${API_BASE}/dashboards/get/${dashboardId}${qs}`);
  if (!res.ok) {
    throw new HttpError(`Failed to fetch dashboard: ${res.status}`, res.status);
  }
  return canonicalizeVizKinds(await res.json());
}

/** A component lifted out of the grid into the floating panel, paired with the
 *  tab that owns it. `dashboard_id` is the *owning* tab, which is what the
 *  renderer must fetch against — it is not necessarily the tab being viewed. */
export interface FloatingComponent {
  dashboard_id: string;
  tab_title?: string;
  metadata: StoredMetadata;
}

export interface FloatingComponentsResponse {
  /** Id of the tab family (the main tab). Panel state and cross-tab filter
   *  persistence are keyed on this, not on the tab currently being viewed. */
  parent_dashboard_id: string | null;
  components: FloatingComponent[];
}

/**
 * Fetch the floating components of the whole tab family (parent + siblings).
 * `/dashboards/list` omits `stored_metadata` for non-admins, so a child tab
 * cannot otherwise see a map authored on one of its siblings.
 *
 * Resolves to an empty result rather than throwing: a missing floating panel
 * must never take the dashboard down with it.
 */
export async function fetchFloatingComponents(
  dashboardId: string,
): Promise<FloatingComponentsResponse> {
  const empty: FloatingComponentsResponse = { parent_dashboard_id: null, components: [] };
  try {
    const res = await authFetch(
      `${API_BASE}/dashboards/floating_components/${dashboardId}`,
    );
    if (!res.ok) return empty;
    const data = canonicalizeVizKinds(await res.json());
    if (!Array.isArray(data?.components)) return empty;
    return {
      parent_dashboard_id: data.parent_dashboard_id ?? null,
      components: data.components,
    };
  } catch (err) {
    // Network failure or malformed body. Resolving empty rather than rejecting
    // matters beyond the panel itself: the caller uses this result to validate
    // filters hydrated from storage, and a rejection would leave a stale
    // cross-tab selection applied with nothing left to prune it.
    console.warn('[api] fetchFloatingComponents failed:', err);
    return empty;
  }
}

/** One section marked `persistent: true`, fanned out to the whole tab family.
 *  Members carry their owning tab's `dashboard_id` (the floating-component
 *  convention) so render calls target the owner while viewing a sibling.
 *  Sections are keyed `(owner_dashboard_id, kind, name)` — two tabs declaring
 *  a persistent section with the same name stay two sections. */
export interface PersistentSection {
  kind: 'grid' | 'filter';
  owner_dashboard_id: string;
  owner_tab_title?: string;
  spec: FilterSectionSpec;
  components: FloatingComponent[];
  /** Owner tab's raw `right_panel_layout_data` entries for the grid members,
   *  in the stored shape (`box-` prefixes and all). Empty for filter sections. */
  layouts: unknown[];
}

export interface CrossTabComponentsResponse {
  parent_dashboard_id: string | null;
  floating: FloatingComponent[];
  persistent_sections: PersistentSection[];
}

/**
 * Fetch everything the current tab renders on behalf of its siblings — the
 * family's floating maps plus its persistent sections — in one request.
 * Supersedes `fetchFloatingComponents` for the viewer. Resolves empty rather
 * than throwing, for the same reason as `fetchFloatingComponents`: the caller
 * uses this result to validate filters hydrated from storage.
 *
 * With `versionId`, the sections and maps come back as they were in that
 * stored version, so a `?version=` preview of a child tab does not draw the
 * parent's sections as they are today.
 */
export async function fetchCrossTabComponents(
  dashboardId: string,
  versionId?: string | null,
): Promise<CrossTabComponentsResponse> {
  const empty: CrossTabComponentsResponse = {
    parent_dashboard_id: null,
    floating: [],
    persistent_sections: [],
  };
  try {
    const qs = versionId ? `?version_id=${encodeURIComponent(versionId)}` : '';
    const res = await authFetch(
      `${API_BASE}/dashboards/cross_tab_components/${dashboardId}${qs}`,
    );
    if (!res.ok) return empty;
    const data = canonicalizeVizKinds(await res.json());
    if (!Array.isArray(data?.floating)) return empty;
    return {
      parent_dashboard_id: data.parent_dashboard_id ?? null,
      floating: data.floating,
      persistent_sections: Array.isArray(data.persistent_sections)
        ? data.persistent_sections
        : [],
    };
  } catch (err) {
    console.warn('[api] fetchCrossTabComponents failed:', err);
    return empty;
  }
}

/**
 * Fetch all dashboards including child tabs. Used to build the tab nav in
 * the sidebar — parent dashboard + its child tabs grouped together.
 */
export interface DashboardSummary {
  dashboard_id: string;
  title?: string;
  /** One line on what the tab shows; tab tiles fall back to it. */
  subtitle?: string;
  parent_dashboard_id?: string | null;
  project_id?: string;
  /** Order within parent (0 = main tab). Mirrors the Dash sort key. */
  tab_order?: number;
  /** Custom name shown for the parent (main) tab. Defaults to dashboard title. */
  main_tab_name?: string;
  /** Tab-specific fields. Dash precedence: `tab_icon || icon`, `tab_icon_color || icon_color`. */
  tab_icon?: string;
  tab_icon_color?: string;
  /** Sidebar category of a child tab; absent or null when ungrouped. */
  tab_group?: string | null;
  icon?: string;
  icon_color?: string;
  /** The Guide's settings, meaningful on the main tab's entry only. Absent
   *  from servers that predate them, which reads as "Guide on, no intro". */
  show_guide?: boolean;
  guide_intro?: string;
}

/**
 * Dashboards (and child tabs) the caller can open. `familyOf` (any tab id)
 * narrows the answer to that tab's family, which is all a tab list needs: the
 * full listing grows with the instance. The offline shims ignore it; they only
 * ever hold one family.
 */
export async function fetchAllDashboards(
  options: { familyOf?: string } = {},
): Promise<DashboardSummary[]> {
  const family = options.familyOf ? `&family_of=${encodeURIComponent(options.familyOf)}` : '';
  const res = await authFetch(`${API_BASE}/dashboards/list?include_child_tabs=true${family}`);
  if (!res.ok) return [];
  const data = await res.json();
  return Array.isArray(data) ? data : data.dashboards || [];
}

const SPECS_SHARE_MS = 30_000;
const specsRequests = new Map<string, { startedAt: number; body: Promise<Record<string, unknown>> }>();

/** Fetch precomputed column specs for a data collection (includes aggregations).
 *
 *  Every slider, date picker and filter of a tab asked for the same collection's
 *  specs on mount, five requests for one answer on a small dashboard. Calls
 *  within `SPECS_SHARE_MS` share one request; each caller gets its own copy, so
 *  none can change what another reads. A failure is not shared with later calls,
 *  and a page left open past the window asks again (specs change on ingestion). */
export async function fetchSpecs(dcId: string): Promise<Record<string, unknown>> {
  const now = Date.now();
  let entry = specsRequests.get(dcId);
  if (!entry || now - entry.startedAt >= SPECS_SHARE_MS) {
    const body = authFetch(`${API_BASE}/deltatables/specs/${dcId}`).then((res) => {
      if (!res.ok) throw new Error(`Failed to fetch specs: ${res.status}`);
      return res.json() as Promise<Record<string, unknown>>;
    });
    const created = { startedAt: now, body };
    body.catch(() => {
      if (specsRequests.get(dcId) === created) specsRequests.delete(dcId);
    });
    specsRequests.set(dcId, created);
    entry = created;
  }
  return structuredClone(await entry.body);
}

/** Fetch unique values for a column (backing MultiSelect options).
 *
 *  This hits /deltatables/unique_values/{dc_id}?column=... which the viewer
 *  branch adds as a thin wrapper around
 *  `load_deltatable_lite(..., load_for_options=True)`.
 *
 *  When `filterExpr` is provided, the server pre-filters the underlying data
 *  with the supplied Polars expression so the returned options reflect only
 *  the rows matching that scope.
 */
export function fetchUniqueValues(
  dcId: string,
  columnName: string,
  filterExpr?: string | null,
  orderBy?: string | null,
  /** Values to ask for (the server's default is 1,000, its ceiling 100,000).
   *  Past it the server returns an arbitrary subset. */
  limit?: number,
): Promise<string[]> {
  return fetchUniqueValuePage(dcId, columnName, { filterExpr, orderBy, limit }).then((page) => page.values);
}

/** A column's distinct values, and whether the server cut the list at its limit. */
export interface UniqueValuePage {
  values: string[];
  /** More values exist than were returned: search for the others (`search`). */
  truncated: boolean;
}

export interface UniqueValueQuery {
  filterExpr?: string | null;
  orderBy?: string | null;
  limit?: number;
  /** Case-insensitive literal substring the values must contain. */
  search?: string | null;
}

/** `fetchUniqueValues` with the `truncated` flag, and a server-side search. */
export function fetchUniqueValuePage(
  dcId: string,
  columnName: string,
  query: UniqueValueQuery = {},
): Promise<UniqueValuePage> {
  const { filterExpr, orderBy, limit } = query;
  const search = query.search?.trim() || '';
  // One request per (collection, column, scope) while one is in flight: a
  // dashboard mounts several filters on the same column (the filter panel, the
  // viz controls, a card), and a page load sent ~45 requests for ~20 lists.
  // Nothing is kept once it settles, so a later call still sees fresh data.
  const key = `${dcId}|${columnName}|${filterExpr ?? ''}|${orderBy ?? ''}|${limit ?? ''}|${search}`;
  const pending = UNIQUE_VALUES_IN_FLIGHT.get(key);
  // A copy per caller, so one caller sorting its list cannot reorder another's.
  if (pending) return pending.then((page) => ({ ...page, values: page.values.slice() }));
  const request = (async () => {
    const params = new URLSearchParams({ column: columnName });
    if (filterExpr) params.set('filter_expr', filterExpr);
    // The server orders the values by this companion column.
    if (orderBy) params.set('order_by', orderBy);
    if (limit) params.set('limit', String(limit));
    if (search) params.set('search', search);
    const res = await authFetch(
      `${API_BASE}/deltatables/unique_values/${dcId}?${params.toString()}`,
    );
    if (!res.ok) throw new Error(`Failed to fetch unique values: ${res.status}`);
    const body = (await res.json()) as { values?: string[]; truncated?: boolean };
    return { values: body.values || [], truncated: Boolean(body.truncated) };
  })().finally(() => UNIQUE_VALUES_IN_FLIGHT.delete(key));
  UNIQUE_VALUES_IN_FLIGHT.set(key, request);
  return request;
}

const UNIQUE_VALUES_IN_FLIGHT = new Map<string, Promise<UniqueValuePage>>();

/** The distinct values of a column, ranked by the largest value of another
 *  column each one carries (``default_by`` of an ``always_selected`` Select). */
export async function fetchRankedValues(
  dcId: string,
  columnName: string,
  by: string,
  order: 'asc' | 'desc' = 'desc',
): Promise<string[]> {
  const params = new URLSearchParams({ column: columnName, by, order });
  const res = await authFetch(`${API_BASE}/deltatables/ranked_values/${dcId}?${params.toString()}`);
  if (!res.ok) throw new Error(`Failed to rank values: ${res.status}`);
  const body = (await res.json()) as { values?: string[] };
  return body.values || [];
}

/** A few columns of the first row whose ``column`` equals ``value`` (the facts
 *  of an ``always_selected`` Select's scope banner). ``null`` when no row
 *  holds the value. */
export async function fetchRowValues(
  dcId: string,
  column: string,
  value: string,
  columns: readonly string[],
  filterExpr?: string | null,
): Promise<Record<string, unknown> | null> {
  const params = new URLSearchParams({ column, value });
  for (const c of columns) params.append('columns', c);
  if (filterExpr) params.set('filter_expr', filterExpr);
  const res = await authFetch(`${API_BASE}/deltatables/row_values/${dcId}?${params.toString()}`);
  if (!res.ok) throw new Error(`Failed to fetch row values: ${res.status}`);
  const body = (await res.json()) as { row?: Record<string, unknown> | null };
  return body.row ?? null;
}

/** The ``__breakdown__`` payload for a card's categorical strip, computed
 *  server-side against the real data.
 *
 *  Same shape and same helper ``bulk_compute_cards`` uses for a saved card, so
 *  the builder preview shows the card's actual categories and distribution.
 *  The preview used to invent ``Bucket 1/2/3`` at a uniform 33/33/34 split.
 */
export interface BreakdownPayloadDTO {
  column: string;
  total: number;
  top: { name: string; count: number; percent: number }[];
  top_share: number;
  unique_values: number;
  breakdown_kind?: string;
  evenness?: number | null;
}

export async function fetchBreakdown(
  dcId: string,
  column: string,
  breakdownCol: string,
  aggregation = 'count',
  topNCount = 3,
  signal?: AbortSignal,
  filters: InteractiveFilter[] = [],
): Promise<BreakdownPayloadDTO> {
  // The POST variant computes the same payload under the dashboard's active
  // filters (and bypasses the server-side breakdown cache); unfiltered
  // callers keep the cached GET.
  if (filters.length > 0) {
    const res = await authFetch(`${API_BASE}/deltatables/breakdown/${dcId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        column,
        breakdown_col: breakdownCol,
        aggregation,
        top_n_count: topNCount,
        filters,
      }),
      signal,
    });
    if (!res.ok) throw new Error(`Failed to fetch breakdown: ${res.status}`);
    return res.json();
  }
  const params = new URLSearchParams({
    column,
    breakdown_col: breakdownCol,
    aggregation,
    top_n_count: String(topNCount),
  });
  const res = await authFetch(
    `${API_BASE}/deltatables/breakdown/${dcId}?${params.toString()}`,
    { signal },
  );
  if (!res.ok) throw new Error(`Failed to fetch breakdown: ${res.status}`);
  return res.json();
}

// =============================================================================
// Funnel filtering (issue #939)
// =============================================================================

/** One interactive component's funnel result: which of its values still lead
 *  to a non-empty result set under every OTHER active filter. */
export interface FunnelTargetResult {
  status: 'ok' | 'unrestricted' | 'unsupported' | 'error';
  column?: string;
  dc_id?: string;
  values?: string[];
  truncated?: boolean;
}

/** Distinct values of the funnel overview's stage column at one stage. */
export interface FunnelColumnValues {
  /** Every distinct non-null value, even past the server's list cap. */
  count: number;
  /** Sorted and stringified; shorter than `count` when `truncated`. */
  values: string[];
  truncated: boolean;
}

/** The column the funnel overview charts in "values of a column" mode. */
export interface FunnelStageColumn {
  dc_id: string;
  column_name: string;
}

/** One stage of the funnel overview: the filter applied at this step and the
 *  per-DC row counts after applying every filter up to and including it. */
export interface FunnelStage {
  index?: string;
  label?: string | null;
  column_name?: string | null;
  dc_id?: string;
  value?: unknown;
  rows_by_dc: Record<string, number | null>;
  /** Column mode only: the stage column's values after this stage (null when
   *  the load failed). */
  values?: FunnelColumnValues | null;
}

export interface FunnelValuesResponse {
  targets: Record<string, FunnelTargetResult>;
  stages: FunnelStage[] | null;
  initial_rows_by_dc: Record<string, number | null> | null;
  dc_labels: Record<string, string>;
  filter_count: number;
  /** The keys below are present only when the request sent a stage column.
   *  "unsupported" means the stages are the plain per-DC row counts. */
  stage_column_status?: 'ok' | 'unsupported';
  /** The column actually charted, or null when it was refused. */
  stage_column?: FunnelStageColumn | null;
  initial_values?: FunnelColumnValues | null;
  /** Every DC the overview can chart. Column mode narrows
   *  `initial_rows_by_dc` to one DC, so this is where the full list lives. */
  stage_dcs?: string[];
}

/** Compute funnel-filtering data: per-component available values under the
 *  current filters minus each component's own selection, and (optionally) the
 *  cumulative per-DC row counts backing the funnel overview. `stageColumn`
 *  switches the overview to one column's distinct values per stage. */
export async function fetchFunnelValues(
  dashboardId: string,
  filters: unknown[],
  targetIndexes: string[],
  includeStages = false,
  signal?: AbortSignal,
  stageColumn?: FunnelStageColumn | null,
): Promise<FunnelValuesResponse> {
  const res = await authFetch(`${API_BASE}/dashboards/funnel_values/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify({
      filters,
      target_indexes: targetIndexes,
      include_stages: includeStages,
      ...(stageColumn ? { stage_column: stageColumn } : {}),
    }),
    signal,
  });
  if (!res.ok) throw new Error(`Failed to fetch funnel values: ${res.status}`);
  return res.json();
}

// =============================================================================
// Notebook export (dashboard → a Quarto document, and its rendered report)
// =============================================================================

/** How a component reaches the notebook: as explicit code, re-rendered
 *  through the API with the exported state, or not at all (with a reason). */
export type NotebookInclusion = 'code' | 'api' | 'omitted';

export interface NotebookPreflightComponent {
  index: string;
  title?: string | null;
  component_type: string;
  kind?: string | null;
  status: NotebookInclusion;
  /** What an `api` tile looks like in the report: a Plotly figure, static HTML,
   *  or a PNG snapshot of a renderer that is not Plotly. */
  output?: 'interactive' | 'static' | 'snapshot' | null;
  reason?: string | null;
  name?: string | null;
  tab?: string | null;
  section?: string | null;
}

export interface NotebookPreflight {
  components: NotebookPreflightComponent[];
  dcs: { dc_id: string; tag?: string | null; rows?: number | null }[];
  stages: { index?: string | null; label?: string | null; rows_by_dc: Record<string, number | null> }[];
  warnings: string[];
  /** Whether this deployment offers the rendered HTML report as well. */
  render_available?: boolean;
  counts: Record<string, number>;
  /** Whether this caller can have the combined report + dashboard file. */
  combined_available?: boolean;
  /** Why not, when it cannot (the export then defaults to the dashboard alone). */
  combined_reason?: string | null;
  /** Why this reader cannot have the report rendered (HTML / PDF), when the
   *  server renders reports; the .qmd stays theirs. */
  render_reason?: string | null;
}

/** What a render produces: the report alone, or the report and the dashboard
 *  in one file behind a "Report | Dashboard" switch. */
export type NotebookRenderOutput = 'report' | 'combined';
/** The view a combined file opens on. */
export type CombinedDefaultView = 'report' | 'dashboard';

/** A render job: the notebook being executed on a worker, which takes minutes. */
export interface NotebookRenderStatus {
  job_id: string;
  status: 'queued' | 'running' | 'ready' | 'error';
  phase?: string | null;
  filename?: string | null;
  size?: number | null;
  reason?: string | null;
  /** The PDF beside the report, when one was asked for and rendered. */
  pdf_filename?: string | null;
  /** Why the PDF is missing, when it was asked for and failed. */
  pdf_error?: string | null;
  /** A ready report preview: the address of its `report.html`, to put in a frame. */
  preview_url?: string | null;
}

/** What an export will contain, before anything is generated. `state` is an
 *  `AnalysisState` (see `analysisState.ts`). */
export async function fetchNotebookPreflight(
  dashboardId: string,
  state: unknown,
  signal?: AbortSignal,
): Promise<NotebookPreflight> {
  const res = await authFetch(`${API_BASE}/dashboards/notebook_export/${dashboardId}/preflight`, {
    method: 'POST',
    body: JSON.stringify({ state }),
    signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to prepare the notebook export');
  return res.json();
}

/** The report's look: Depictio's Paper chrome (the app's default, from the
 *  instance brand), or the classic one (Quarto's stock page, Plotly's figures). */
export type NotebookTheme = 'paper' | 'classic';

/** The PDF's colours: tab colours on headings and in the contents, or the
 *  print-friendly neutral text colour throughout. */
export type NotebookPdfStyle = 'colour' | 'mono';

/** Download the dashboard as a Quarto document (`.qmd`). The server never
 *  executes it: the document is generated text, run by whoever renders it. */
export async function exportNotebook(
  dashboardId: string,
  state: unknown,
  theme: NotebookTheme = 'paper',
  pdf = false,
  pdfStyle: NotebookPdfStyle = 'colour',
): Promise<string> {
  const res = await authFetch(`${API_BASE}/dashboards/notebook_export/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify({ state, theme, pdf, pdf_style: pdfStyle }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to export the notebook');
  const blob = await res.blob();
  const filename = filenameFromDisposition(
    res.headers.get('Content-Disposition'),
    `dashboard_${dashboardId}.qmd`,
  );
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
  return filename;
}

/** Start rendering the dashboard's notebook into an HTML report.
 *
 *  This is the one export path that executes: the notebook runs end to end on
 *  a worker, with the caller's own rights, and every tile the export renders
 *  rather than computes costs a browser pass. Minutes, not seconds — hence a
 *  job id to poll rather than a file. */
export async function startNotebookRender(
  dashboardId: string,
  state: unknown,
  theme: NotebookTheme = 'paper',
  options: {
    output?: NotebookRenderOutput;
    defaultView?: CombinedDefaultView;
    pdf?: boolean;
    pdfStyle?: NotebookPdfStyle;
  } = {},
): Promise<NotebookRenderStatus> {
  const body: Record<string, unknown> = { state, theme };
  if (options.output) body.output = options.output;
  if (options.defaultView) body.default_view = options.defaultView;
  if (options.pdf) body.pdf = true;
  if (options.pdfStyle) body.pdf_style = options.pdfStyle;
  const res = await authFetch(`${API_BASE}/dashboards/notebook_export/${dashboardId}/render`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to start the report render');
  return res.json();
}

/** Where a render job is: queued, running, ready to download, or failed. */
export async function fetchNotebookRenderStatus(
  jobId: string,
  signal?: AbortSignal,
): Promise<NotebookRenderStatus> {
  const res = await authFetch(`${API_BASE}/dashboards/notebook_export/render/${jobId}`, { signal });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to read the render status');
  return res.json();
}

/** Download a finished report: the HTML, or the PDF rendered beside it. */
export async function downloadNotebookRender(
  jobId: string,
  format: 'html' | 'pdf' = 'html',
): Promise<string> {
  const res = await authFetch(
    `${API_BASE}/dashboards/notebook_export/render/${jobId}/download?format=${format}`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to download the report');
  const blob = await res.blob();
  const filename = filenameFromDisposition(
    res.headers.get('Content-Disposition'),
    `report_${jobId}.${format}`,
  );
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
  return filename;
}

/** A finished render's file as a Blob, without saving it: the report editor
 *  opens the exact PDF in a tab instead of downloading it. */
export async function fetchNotebookRenderBlob(
  jobId: string,
  format: 'html' | 'pdf' = 'html',
  signal?: AbortSignal,
): Promise<Blob> {
  const res = await authFetch(
    `${API_BASE}/dashboards/notebook_export/render/${jobId}/download?format=${format}`,
    { signal },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to download the report');
  return res.blob();
}

// ── Report layer: what the report says around the tiles ────────────────────

/** TipTap's JSON document (`editor.getJSON()`). */
export interface ReportDoc {
  type: string;
  content?: unknown[];
  [key: string]: unknown;
}

export interface ReportCover {
  title: string | null;
  subtitle: string | null;
  authors: string[];
  date: string | null;
}

export type ReportOrientation = 'auto' | 'portrait' | 'landscape';
export type ReportTabPlacement = 'body' | 'appendix';

/** One tile's place in the report. A tile with no entry takes the defaults. */
export interface ReportTile {
  tab_id: string;
  component_id: string;
  caption: string | null;
  in_report: boolean;
  in_pdf: boolean;
  order: number | null;
  orientation: ReportOrientation;
  section: string | null;
  page_break_before: boolean;
  /** Across the whole page, out of the dashboard row it shares. */
  /** True: the page's width; false: its dashboard row; null: the report's settings. */
  full_width?: boolean | null;
}

export interface ReportTab {
  tab_id: string;
  placement: ReportTabPlacement;
  order: number | null;
}

/** The layer stored on a dashboard: the prose, cover and per-tile choices the
 *  report adds around what the dashboard already is. */
/** The report's own options, for the whole document (Report settings). */
export interface ReportSettings {
  paper: 'a4' | 'letter';
  landscape: boolean;
  table_page_break: boolean;
  tile_width: 'row' | 'full';
  viz_controls: 'popover' | 'rail' | 'header';
  toc: boolean;
  export_details: boolean;
  how_to_run: boolean;
  methods: boolean;
  code: boolean;
  numbering: boolean;
  provenance: boolean;
}

export interface ReportLayer {
  intro: ReportDoc | null;
  conclusion: ReportDoc | null;
  cover: ReportCover | null;
  state: AnalysisState | null;
  revision: number;
  style: 'colour' | 'mono' | null;
  /** Absent from a layer written before the settings existed. */
  settings?: ReportSettings;
  tiles: ReportTile[];
  tabs: ReportTab[];
  /** The intro was drafted from the dashboard notes, not written here. */
  seeded_from_notes: boolean;
  updated_by: string | null;
  updated_at: string | null;
}

export interface ReportOutlineEntry {
  kind: 'tab' | 'section' | 'component';
  tab_id: string;
  title: string;
  level: number | null;
  component_id: string | null;
  component_type: string | null;
  caption: string | null;
  in_report: boolean;
  in_pdf: boolean;
  orientation: ReportOrientation;
  section: string | null;
  page_break_before: boolean;
  /** True: the page's width; false: its dashboard row; null: the report's settings. */
  full_width?: boolean | null;
  order: number | null;
  /** A section's own look, as the dashboard draws its header: an Iconify id,
   *  a Mantine palette name and the line under its title. Sections only. */
  icon?: string | null;
  color?: string | null;
  description?: string | null;
}

export interface ReportOutlineTab {
  tab_id: string;
  title: string;
  placement: ReportTabPlacement;
  order: number | null;
  /** The tab's Iconify id, as the dashboard shows it. */
  icon?: string | null;
  /** The tab's accent colour (hex), the one the report uses. */
  color?: string | null;
  entries: ReportOutlineEntry[];
}

/** The report's structure as the generator would lay it out, in its own order. */
export interface ReportOutline {
  dashboard_id: string;
  title: string;
  revision: number;
  tabs: ReportOutlineTab[];
  cover_defaults: ReportCover;
  preview_available: boolean;
  preview_unavailable_reason: string | null;
}

/** Someone else wrote the layer since this editor last read it (HTTP 409). */
export interface ReportLayerConflictDetail {
  message: string;
  layer: ReportLayer | null;
  revision: number | null;
  updated_by: string | null;
  updated_at: string | null;
}

export class ReportLayerConflict extends Error {
  readonly detail: ReportLayerConflictDetail;

  constructor(detail: ReportLayerConflictDetail) {
    super(detail.message);
    this.name = 'ReportLayerConflict';
    this.detail = detail;
  }
}

export async function fetchReportLayer(
  dashboardId: string,
  signal?: AbortSignal,
): Promise<ReportLayer> {
  const res = await authFetch(`${API_BASE}/dashboards/report_layer/${dashboardId}`, { signal });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load the report layer');
  return res.json();
}

/** Store the layer. `baseRevision` is the revision this editor last saw; a
 *  newer one on the server throws `ReportLayerConflict` instead of overwriting. */
export async function saveReportLayer(
  dashboardId: string,
  baseRevision: number,
  layer: ReportLayer,
  /** `keepalive`: the request outlives the page (a save on leaving it). */
  opts: { keepalive?: boolean } = {},
): Promise<ReportLayer> {
  const res = await authFetch(`${API_BASE}/dashboards/report_layer/${dashboardId}`, {
    method: 'PUT',
    body: JSON.stringify({ base_revision: baseRevision, layer }),
    keepalive: opts.keepalive,
  });
  if (res.status === 409) {
    let detail: Partial<ReportLayerConflictDetail> = {};
    try {
      const body = await res.json();
      if (body?.detail && typeof body.detail === 'object') detail = body.detail;
    } catch {
      // A 409 without a readable body is still a conflict.
    }
    throw new ReportLayerConflict({
      message: detail.message ?? 'The report was changed by someone else.',
      layer: detail.layer ?? null,
      revision: detail.revision ?? null,
      updated_by: detail.updated_by ?? null,
      updated_at: detail.updated_at ?? null,
    });
  }
  if (!res.ok) await throwHttpDetailError(res, 'Failed to save the report layer');
  return res.json();
}

export async function fetchReportOutline(
  dashboardId: string,
  signal?: AbortSignal,
): Promise<ReportOutline> {
  const res = await authFetch(`${API_BASE}/dashboards/notebook_export/${dashboardId}/outline`, {
    signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load the report outline');
  return res.json();
}

/** Render the real report for the editor's live preview. The job is rendered
 *  on a neutral layer; once ready its status carries `preview_url`, the address
 *  of the report to show in a frame. Poll it with `fetchNotebookRenderStatus`. */
export async function startReportPreview(
  dashboardId: string,
  options: { force?: boolean } = {},
): Promise<NotebookRenderStatus> {
  const res = await authFetch(`${API_BASE}/dashboards/notebook_export/${dashboardId}/preview`, {
    method: 'POST',
    body: JSON.stringify(options.force ? { force: true } : {}),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to start the report preview');
  return res.json();
}

/** Payload for a card's numeric / QC secondary layout (histogram, threshold,
 *  completeness, attrition), computed server-side by the same dispatcher the
 *  saved card uses.
 *
 *  ``config`` carries the card's own field names (``threshold_value``,
 *  ``threshold_direction``, ``threshold_warn``, ``attrition_cols``,
 *  ``aggregation``). Resolves to ``null`` when the config is incomplete or the
 *  data cannot support the layout — a constant column has no histogram — and
 *  the caller then renders no strip.
 */
export async function fetchCardMetric(
  dcId: string,
  layout: string,
  column: string,
  config: Record<string, unknown> = {},
  signal?: AbortSignal,
  filters: InteractiveFilter[] = [],
): Promise<Record<string, unknown> | null> {
  const res = await authFetch(`${API_BASE}/deltatables/card_metric/${dcId}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...config, layout, column, filters }),
    signal,
  });
  if (!res.ok) throw new Error(`Failed to fetch card metric: ${res.status}`);
  return res.json();
}

/** A card's hero scalar computed live under the dashboard's active filters.
 *  Backs the builder preview when filters are carried in: the static
 *  precomputed spec describes the unfiltered collection, so a filtered
 *  preview needs the reduction evaluated on the filtered frame. Resolves to
 *  ``null`` when the column/aggregation can't be computed. */
export async function fetchCardHeroValue(
  dcId: string,
  column: string,
  aggregation: string,
  filters: InteractiveFilter[],
  signal?: AbortSignal,
): Promise<unknown> {
  const res = await authFetch(`${API_BASE}/deltatables/card_metric/${dcId}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ layout: 'hero', column, aggregation, filters }),
    signal,
  });
  if (!res.ok) throw new Error(`Failed to fetch card hero value: ${res.status}`);
  const payload = (await res.json()) as { value?: unknown } | null;
  return payload?.value ?? null;
}

/** What a numeric slider needs to know about its column: the bounds, plus the
 *  granularity the bounds are drawn from. `dtype` and `unique` are what tell a
 *  three-year survey column apart from a continuous measurement, so the slider
 *  can stop on 2008 instead of on 2007.34 — see `buildNumericScale`. */
export interface ColumnRange {
  min: number | null;
  max: number | null;
  /** Polars dtype as recorded in the DC specs ("int64", "float64", …). */
  dtype?: string | null;
  /** Distinct value count from the DC specs. */
  unique?: number | null;
}

/** The data pins a filter-option or status request carries: the subset of
 *  `dataVersionBody` that says which data, without the definition. */
export interface DataPinFields {
  as_of_version?: string;
  data_versions?: Record<string, number | null>;
  /** MultiQC: report ids to read per collection (`null` keeps it live). */
  report_sets?: Record<string, string[] | null>;
}

export interface FilterOptionsRequest extends DataPinFields {
  dc_id: string;
  column: string;
  kind: 'unique' | 'range';
  filter_expr?: string | null;
  /** `unique` only: the companion column ordering the values. */
  order_by?: string | null;
  /** `unique` only: case-insensitive literal substring the values contain. */
  search?: string | null;
}

/**
 * A filter control's options read at a data version.
 *
 * The per-collection endpoints (`unique_values`, `specs`) only know the
 * newest commit, so while a data version is active a select would offer
 * values the pinned data does not hold and a slider would span today's
 * bounds. This one resolves the pins against the dashboard's family, as the
 * render endpoints do. Callers use it only while a version is active; live
 * reads keep the cached per-collection endpoints.
 */
async function fetchFilterOptions(
  dashboardId: string,
  request: FilterOptionsRequest,
): Promise<Record<string, unknown>> {
  const res = await authFetch(`${API_BASE}/dashboards/filter_options/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify(request),
  });
  if (!res.ok) await throwRenderError(res, 'Failed to fetch filter options', { ...request });
  return res.json();
}

/** What a TextInput pattern catches: see `POST /dashboards/text_filter_matches`. */
export interface TextFilterMatchesResult {
  column: string;
  /** Distinct values of the column in the whole collection. */
  total: number;
  /** Of those, the ones the pattern keeps. */
  matching: number;
  /** The first of them, sorted; `truncated` says there are more. */
  values: string[];
  truncated: boolean;
  /** The pattern does not compile server side: nothing was filtered. */
  invalid: boolean;
}

export async function fetchTextFilterMatches(
  dashboardId: string,
  request: {
    dc_id: string;
    column: string;
    value: string;
    case_sensitive?: boolean;
    match_mode?: string;
    filter_expr?: string | null;
    limit?: number;
  } & DataPinFields,
  signal?: AbortSignal,
): Promise<TextFilterMatchesResult> {
  const res = await authFetch(`${API_BASE}/dashboards/text_filter_matches/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify(request),
    signal,
  });
  if (!res.ok) await throwRenderError(res, 'Failed to read the text filter matches', { ...request });
  return res.json();
}

/** Selection groups pointed at one data collection (`POST /resolve_groups`). */
export interface ResolvedGroupsResult {
  /** The groups that reach the collection, rewritten to its column and values. */
  groups: Array<{
    name: string;
    column_name: string;
    values: string[];
    color: string;
    dc_id?: string;
  }>;
  /** One verdict per group sent, reached or not. */
  status: Array<{ name: string; status: string; applied: boolean; matched_values: number }>;
}

export async function fetchResolvedGroups(
  dashboardId: string,
  dcId: string,
  groups: Array<{ name: string; column_name: string; values: string[]; color: string; dc_id?: string }>,
  signal?: AbortSignal,
  /** The component the groups are for: groups of runs are then rewritten to
   *  the ids it matches its marks by (its samples, its features). */
  componentId?: string,
): Promise<ResolvedGroupsResult> {
  const res = await authFetch(`${API_BASE}/dashboards/resolve_groups/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify({ dc_id: dcId, groups, ...(componentId ? { component_id: componentId } : {}) }),
    signal,
  });
  if (!res.ok) throw new Error(`Failed to resolve the groups: ${res.status}`);
  return res.json();
}

/** The types "Compare by this label" draws (`services/figure/compare.py`). */
export type CompareType = 'box' | 'violin' | 'bar' | 'count';

export interface CompareFigureResponse {
  figure: { data?: unknown[]; layout?: Record<string, unknown> };
  metadata: { type: CompareType; rows: number; group_status: unknown[] };
}

export async function fetchCompareFigure(
  dashboardId: string,
  request: {
    type: CompareType;
    dc_id: string;
    y_column: string | null;
    groups: Array<{ name: string; column_name: string; values: string[]; color: string; dc_id?: string }>;
    theme: 'light' | 'dark';
  },
  /** Data time travel pins (`as_of_version` / `data_versions`), when the view is pinned. */
  dataVersions?: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<CompareFigureResponse> {
  const res = await authFetch(`${API_BASE}/dashboards/compare_figure/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify({ ...request, ...(dataVersions ?? {}) }),
    signal,
  });
  if (!res.ok) await throwRenderError(res, 'Failed to draw the comparison', dataVersions);
  return res.json();
}

/** `fetchUniqueValues` at a data version (see `fetchFilterOptions`). */
export async function fetchUniqueValuesAt(
  dashboardId: string,
  dcId: string,
  columnName: string,
  pins: DataPinFields,
  filterExpr?: string | null,
  orderBy?: string | null,
): Promise<string[]> {
  const page = await fetchUniqueValuePageAt(dashboardId, dcId, columnName, pins, { filterExpr, orderBy });
  return page.values;
}

/** `fetchUniqueValuePage` at a data version (see `fetchFilterOptions`). */
export async function fetchUniqueValuePageAt(
  dashboardId: string,
  dcId: string,
  columnName: string,
  pins: DataPinFields,
  query: UniqueValueQuery = {},
): Promise<UniqueValuePage> {
  const { filterExpr, orderBy } = query;
  const search = query.search?.trim() || '';
  const body = await fetchFilterOptions(dashboardId, {
    dc_id: dcId,
    column: columnName,
    kind: 'unique',
    ...(filterExpr ? { filter_expr: filterExpr } : {}),
    ...(orderBy ? { order_by: orderBy } : {}),
    ...(search ? { search } : {}),
    ...pins,
  });
  const values = body.values;
  return {
    values: Array.isArray(values) ? values.map(String) : [],
    truncated: Boolean(body.truncated),
  };
}

/** `fetchColumnRange` at a data version (see `fetchFilterOptions`). */
export async function fetchColumnRangeAt(
  dashboardId: string,
  dcId: string,
  columnName: string,
  pins: DataPinFields,
): Promise<ColumnRange> {
  const body = await fetchFilterOptions(dashboardId, {
    dc_id: dcId,
    column: columnName,
    kind: 'range',
    ...pins,
  });
  return {
    min: typeof body.min === 'number' ? body.min : null,
    max: typeof body.max === 'number' ? body.max : null,
    dtype: typeof body.dtype === 'string' ? body.dtype : null,
    unique: typeof body.unique === 'number' ? body.unique : null,
  };
}

/** How one collection is drawn under a set of data pins. */
export type DataVersionCollectionState = 'pinned' | 'live' | 'not_versioned';

export interface DataVersionCollectionStatus {
  dc_id: string;
  workflow_tag?: string | null;
  data_collection_tag?: string | null;
  dc_type?: string | null;
  status: DataVersionCollectionState;
  /** The commit read, for a pinned collection. */
  delta_version?: number | null;
  /** Reports read, for a pinned MultiQC collection. */
  report_count?: number | null;
  /** Why a collection is live or not versioned, in the server's words. */
  reason?: string | null;
}

export interface DataVersionStatusResponse {
  collections: DataVersionCollectionStatus[];
}

/**
 * Which of the dashboard's collections the given pins actually reach.
 *
 * The banners state this rather than infer it: a version can pin one
 * collection, leave another live on purpose, and have recorded nothing for a
 * third, and only the server knows which is which.
 */
export async function fetchDataVersionStatus(
  dashboardId: string,
  pins: DataPinFields,
): Promise<DataVersionStatusResponse> {
  const res = await authFetch(`${API_BASE}/dashboards/data_version_status/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify(pins),
  });
  if (!res.ok) await throwRenderError(res, 'Failed to fetch data version status', { ...pins });
  const body = (await res.json()) as Partial<DataVersionStatusResponse>;
  return { collections: Array.isArray(body.collections) ? body.collections : [] };
}

/** Numeric range bounds for a column — backs RangeSlider min/max.
 *  Reads precomputed min/max from /deltatables/specs/{dcId}.
 */
export async function fetchColumnRange(
  dcId: string,
  columnName: string,
): Promise<ColumnRange> {
  const specs = await fetchSpecs(dcId);
  if (Array.isArray(specs)) {
    // List shape: [{name, type, specs}]
    const entry = (specs as Array<Record<string, unknown>>).find(
      (e) => (e?.name as string) === columnName,
    );
    const s = (entry?.specs || {}) as Record<string, unknown>;
    return {
      min: typeof s.min === 'number' ? s.min : null,
      max: typeof s.max === 'number' ? s.max : null,
      dtype: typeof entry?.type === 'string' ? (entry.type as string) : null,
      unique: typeof s.unique === 'number' ? s.unique : null,
    };
  }
  // Dict shape (legacy)
  const dict = specs as Record<string, Record<string, unknown>>;
  const s = (dict[columnName] || {}) as Record<string, unknown>;
  return {
    min: typeof s.min === 'number' ? s.min : null,
    max: typeof s.max === 'number' ? s.max : null,
    dtype: typeof s.type === 'string' ? (s.type as string) : null,
    unique: typeof s.unique === 'number' ? s.unique : null,
  };
}

/** Discriminator for filters produced by selection events on a chart/table/map.
 *  Regular interactive components (MultiSelect, Slider, …) leave `source`
 *  unset so the backend treats them like normal filters.
 */
export type InteractiveFilterSource =
  | 'scatter_selection'
  | 'table_selection'
  | 'map_selection'
  | 'image_selection'
  | 'tree_selection'
  /** A region brushed on a `genome_view` tile's genome axis. Unlike the other
   *  sources it emits a *pair* of entries (a chromosome multi-select and a
   *  position range) because the pipeline filters by column and a genomic
   *  region is two columns. See `genomeRegionFilters` in `selection.ts`. */
  | 'genome_selection'
  /** A residue range picked on a protein tile (molecule_3d, msa,
   *  sequence_track, lollipop). Same pair shape as `genome_selection`: an
   *  entity multi-select and a position range. See `residueRangeFilters` in
   *  `selection.ts`. */
  | 'residue_selection'
  /** A range brushed on one axis of a `parallel_coordinates` tile. Emits an
   *  ordinary RangeSlider entry on that axis's column. */
  | 'axis_selection'
  /** Tracks picked in the genome browser (feature click / visible tracks). */
  | 'jbrowse_selection'
  /** Derived projection of saved selection groups (see `selectionGroups.ts`).
   *  Never merged into the user's filter list — composed at the fetch
   *  boundary only. */
  | 'group_filter';

/** Per-component computed data (current value under the given filter state).
 *  `metadata.dc_id` is required for cross-DC link resolution server-side; any
 *  filter without it is treated as global. The optional `source` tags filters
 *  emitted by chart/table/map selection so passive components can merge them
 *  separately from regular interactive controls.
 */
export interface InteractiveFilter {
  index: string;
  value: unknown;
  column_name?: string;
  interactive_component_type?: string;
  source?: InteractiveFilterSource;
  /** Categorical filters (Select / MultiSelect / SegmentedControl): Exclude mode.
   *  The values are removed and every other row is kept, values ingested later
   *  included. Absent means Include. The server also reads `metadata.exclude`. */
  exclude?: boolean;
  /** Set on a selection a tile emitted in the same gesture as its residue
   *  pick (a domain's label beside its span): it is dropped with that pick
   *  when another gesture replaces it (`pairedWithResiduePick` in
   *  `selection.ts`). The server ignores it. */
  paired_with?: 'residue_selection';
  /** Optional Polars filter expression carried with the user-supplied value.
   *  When set, the server ANDs it onto the value-based filter so the source's
   *  row scoping (e.g. `col('depth') >= 30`) propagates to downstream cards/
   *  figures/tables. */
  filter_expr?: string;
  metadata?: {
    dc_id?: string;
    column_name?: string;
    interactive_component_type?: string;
    selection_column?: string;
    filter_expr?: string;
    /** Slider comparison (gte, gt, lte, lt, eq, ne); the server defaults to gte. */
    slider_mode?: string;
    /** TextInput options, present only when they differ from the default
     *  (case-insensitive regex); the server reads them with the value. */
    case_sensitive?: boolean;
    match_mode?: string;
    /** Categorical only: keep the rows the values do NOT name (a split's
     *  "Other" panel, `splitPanels.ts`); resolved through links like any set. */
    exclude?: boolean;
  };
}

export async function fetchComponentData(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
): Promise<{ value?: unknown; secondary_metrics?: unknown; comparison?: unknown }> {
  const res = await authFetch(
    `${API_BASE}/dashboards/get_component_data/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({ filters }),
    },
  );
  if (!res.ok) throw new Error(`Failed to fetch component data: ${res.status}`);
  return res.json();
}

/**
 * Bulk-compute card values with filters applied. One request covers all cards
 * in the dashboard — the backend dedupes Delta loads per unique (wf_id, dc_id)
 * so cost scales with distinct data collections, not with card count.
 *
 * Returns { values, secondary_values, aggregations, filter_applied, filter_count }.
 *  - `values` — hero scalar per component (existing behavior).
 *  - `secondary_values` — populated for cards that declare `aggregations`;
 *     map of componentId → { aggregationName: value }.
 *  - `aggregations` — ordered list of secondary aggregation names per component
 *     so the renderer can preserve the YAML order.
 */
export interface BulkComputeResponse {
  values: Record<string, unknown>;
  secondary_values?: Record<string, Record<string, unknown>>;
  aggregations?: Record<string, string[]>;
  filter_applied: boolean;
  filter_count: number;
}

export interface BulkComputeOptions {
  /** Selection groups to compare per card ("Compare groups in cards"). */
  groups?: GroupRenderDef[];
  compareGroups?: boolean;
  /** False omits the "Other" bucket from the per-group comparison. */
  showOther?: boolean;
  /** False omits the "All rows" reference entry from the comparison. */
  showOverall?: boolean;
}

export async function bulkComputeCards(
  dashboardId: string,
  filters: InteractiveFilter[],
  componentIds?: string[],
  options?: BulkComputeOptions,
  signal?: AbortSignal,
  /** Data time travel: `as_of_version` / `data_versions` /
   *  `definition_version`, from `dataVersionBody`. Last so existing callers
   *  keep their positions. */
  dataVersions?: Record<string, unknown>,
): Promise<BulkComputeResponse> {
  // Group state rides in the body only when the comparison is actually on, so
  // requests without the feature stay byte-identical.
  const groupBody: Record<string, unknown> = {};
  if (options?.compareGroups && options.groups && options.groups.length > 0) {
    groupBody.groups = options.groups;
    groupBody.compare_groups = true;
    if (options.showOther === false) groupBody.include_other = false;
    if (options.showOverall === false) groupBody.include_overall = false;
  }
  const res = await authFetch(
    `${API_BASE}/dashboards/bulk_compute_cards/${dashboardId}`,
    {
      method: 'POST',
      body: JSON.stringify({
        filters,
        component_ids: componentIds,
        ...groupBody,
        ...(dataVersions ?? {}),
      }),
      signal,
    },
  );
  if (!res.ok) await throwRenderError(res, 'Failed to bulk-compute cards', dataVersions);
  return res.json();
}

/** Server-rendered Plotly figure for one component. */
export interface FigureResponse {
  figure: { data?: unknown[]; layout?: Record<string, unknown> };
  metadata: {
    visu_type?: string;
    filter_applied?: boolean;
    /** True when the scatter-family figure was downsampled / the source was
     *  row-capped before plotting (see `full_data_loaded`). */
    was_sampled?: boolean;
    /** Points actually plotted (post-sampling). */
    displayed_data_count?: number;
    /** True source row count (post-filter), for the "N of M" indicator. */
    total_data_count?: number;
    /** True when every point was rendered (no cap applied / full_load). */
    full_data_loaded?: boolean;
    /** True when the figure was colored by the caller's selection groups. */
    group_colored?: boolean;
    /** Per-group account of whether each saved group could reach this frame —
     *  directly, through a declared link, or not at all. Answers a different
     *  question from `group_colored`: a visu type can decline the override with
     *  every group resolved. Present whenever group coloring was requested. */
    group_status?: GroupStatusEntry[];
    /** Column the figure was actually colored by (global "Color by" mode),
     *  null/absent when the override didn't apply to this frame. */
    column_colored?: string | null;
    /** Whether an asked Split really cut the figure; false when it was
     *  grouped but came out whole (a chart type Plotly cannot facet). Null
     *  when no split was asked or nothing was grouped. */
    group_split?: boolean | null;
    /** Grid rows this figure's content needs, one count the client cannot
     *  make, since a Plotly figure fills whatever box it is given. Sent for the
     *  categorical visu types (bar, box, violin) and absent everywhere else;
     *  acted on only when the component's `fit` is `auto`. */
    content_demand?: { rows: number };
    /** Country map only (`map_type: choropleth_country`): the distinct location
     *  values that matched no country (capped) and how many there are. */
    unmatched_locations?: string[];
    unmatched_total?: number;
    /** Country map only: the values that matched a country too small to have
     *  a shape on the world outline (Singapore, Malta...), so not drawn. */
    undrawn_locations?: string[];
    undrawn_total?: number;
  };
}

export interface RenderFigureOptions {
  /** Selection groups to color/split the figure by (see `selectionGroups.ts`). */
  groups?: GroupRenderDef[];
  colorByGroup?: boolean;
  /** Global "color by <real column>" override; the color map is the stable
   *  palette computed client-side from the column's unfiltered universe. */
  colorByColumn?: { columnName: string; colorMap?: Record<string, string> };
  /** Overlay ("color", default) vs small-multiples ("facet") display. */
  display?: GroupingDisplay;
  /** Groups mode only: false drops ungrouped ("Other") rows from figures. */
  showOther?: boolean;
  /** Groups in "facet": split into one panel per group but keep the figure's
   *  own colours (the "what's new" split, #1397). */
  keepColor?: boolean;
  /** With `keepColor`: an "All" panel of every row first. */
  showOverall?: boolean;
  /** Draw the figure in this style rather than its own (a highlight showing a
   *  figure from another tab). Sent only when set. */
  style?: FigureStyleRequest;
}

/** The `style` override of a render request; see `figure_style_payload` in
 *  depictio/api/v1/services/figure/style_presets.py. */
export interface FigureStyleRequest {
  figure_style?: 'default' | 'minimal' | 'classic';
  /** The card header shows the title, so the plot drops its own. */
  header_title?: boolean;
  hide_legend?: boolean;
}

export async function renderFigure(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
  theme: 'light' | 'dark' = 'light',
  fullLoad = false,
  signal?: AbortSignal,
  options?: RenderFigureOptions,
  /** Data time travel pins + definition version; see `bulkComputeCards`. */
  dataVersions?: Record<string, unknown>,
): Promise<FigureResponse> {
  // Grouping state rides in the body only when coloring is actually requested,
  // so every request without the feature stays byte-identical to what it was
  // before. Groups win over a column override (the endpoint enforces the same
  // precedence).
  let groupBody: Record<string, unknown> = {};
  if (options?.colorByGroup && options.groups && options.groups.length > 0) {
    groupBody = { groups: options.groups, color_by_group: true };
    if (options.showOther === false) groupBody.include_other = false;
  } else if (options?.colorByColumn) {
    const { columnName, colorMap } = options.colorByColumn;
    groupBody = {
      color_by_column: { column_name: columnName, ...(colorMap ? { color_map: colorMap } : {}) },
    };
  }
  if (Object.keys(groupBody).length > 0 && options?.display === 'facet') {
    groupBody.grouping_display = 'facet';
    if (options.keepColor && groupBody.color_by_group) {
      groupBody.group_keep_color = true;
      if (options.showOverall) groupBody.group_overall = true;
    }
  }
  if (options?.style) groupBody.style = options.style;
  const res = await authFetch(
    `${API_BASE}/dashboards/render_figure/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({
        filters,
        theme,
        full_load: fullLoad,
        ...groupBody,
        ...(dataVersions ?? {}),
      }),
      signal,
    },
  );
  if (!res.ok) await throwRenderError(res, 'Failed to render figure', dataVersions);
  return res.json();
}

/* -------------------------------------------------------------------------
 * Advanced visualisations (volcano / embedding / manhattan / stacked_taxonomy)
 * ------------------------------------------------------------------------- */

export type AdvancedVizKind =
  | 'volcano'
  | 'embedding'
  | 'manhattan'
  | 'stacked_bar'
  | 'stacked_taxonomy'
  | 'phylogenetic'
  | 'rarefaction'
  | 'da_barplot'
  | 'enrichment'
  | 'complex_heatmap'
  | 'upset_plot'
  | 'ma'
  | 'dot_plot'
  | 'lollipop'
  | 'qq'
  | 'sunburst'
  | 'oncoplot'
  | 'coverage_track'
  | 'sankey'
  | 'pr_benchmark'
  | 'roc_pr_curve'
  | 'confusion_matrix'
  | 'metric_ci_bars'
  | 'profile'
  | 'signal_matrix'
  | 'fusion_structure'
  | 'gene_arrow_track'
  | 'gsea_running_score'
  | 'sashimi'
  | 'scatter_xy'
  | 'contact_map'
  | 'knee_plot'
  | 'damage_profile'
  | 'genome_view'
  | 'group_compare'
  | 'transcript_structure'
  | 'cnv_profile'
  | 'genome_chord'
  | 'ideogram'
  | 'record_card'
  | 'parallel_coordinates'
  | 'molecule_3d'
  | 'msa'
  | 'sequence_track'
  | 'hmm_logo'
  | 'secondary_structure'
  | 'domain_architecture'
  | 'pae_matrix'
  | 'ramachandran'
  | 'ranked_distribution'
  | 'spatial_cells'
  | 'allele_grid'
  | 'pedigree'
  | 'ranked_table';

/** Accepted dtypes for one role, plus whether the role is required. Sourced
 *  from the backend canonical schema so the builder never duplicates the
 *  dtype tables in TS. */
export interface RoleDtypeSpec {
  required: boolean;
  dtypes: string[];
  /** Short human description of the role, shown in the builder's binding tooltip. */
  description: string;
}

export interface AdvancedVizKindDescriptor {
  viz_kind: AdvancedVizKind;
  label: string;
  description: string;
  icon: string;
  required_roles: string[];
  /** Per-role accepted dtypes (required + optional), keyed by role name.
   *  Drives the builder's binding dropdowns + dtype validation. */
  roles: Record<string, RoleDtypeSpec>;
  /** "plot" for pure visualisations, "tool" for statistical methods that
   *  compute then plot (GSEA, GWAS, ANCOM-BC, DA barplot per contrast). */
  category: 'plot' | 'tool';
  /** True for a kind kept alive only so stored dashboards keep loading: the
   *  backend rewrites it into a view of another kind at read time (`ma`, `qq`,
   *  `enrichment`, `roc_pr_curve`). Pickers must hide these. Optional because
   *  an older backend's descriptor does not carry the flag, and an absent flag
   *  means "not legacy". */
  legacy?: boolean;
  /** What a table must look like for this kind, with example rows the builder
   *  offers as a downloadable CSV. Present only for the kinds whose input is not
   *  obvious from a column role (sankey, complex_heatmap); null or absent
   *  otherwise, and absent on an older backend. */
  expected_shape?: KindExpectedShape | null;
}

/** One example table of a kind's expected input. The CSV is generated client
 *  side from `header` and `rows`, so the file always matches what is shown. */
export interface KindExampleTable {
  id: string;
  label: string;
  description: string;
  /** Suggested download name, e.g. `sankey_example.csv`. */
  filename: string;
  header: string[];
  rows: (string | number)[][];
}

export interface KindExpectedShape {
  summary: string;
  examples: KindExampleTable[];
}

/** Metadata used by the builder's viz-kind picker. Cached on first load. */
export async function fetchAdvancedVizKinds(): Promise<AdvancedVizKindDescriptor[]> {
  const res = await authFetch(`${API_BASE}/advanced_viz/kinds`);
  if (!res.ok) throw new Error(`Failed to fetch advanced viz kinds: ${res.status}`);
  return res.json();
}

/** Polars schema for a DC ({col -> dtype-name}). Used at editor time to
 *  validate that the user's role→column binding matches the canonical
 *  schema declared in depictio/models/components/advanced_viz/schemas.py. */
export async function fetchPolarsSchema(dcId: string): Promise<Record<string, string>> {
  const res = await authFetch(`${API_BASE}/datacollections/polars_schema/${dcId}`);
  if (!res.ok) throw new Error(`Failed to fetch polars schema: ${res.status}`);
  return res.json();
}

/** The evidence behind a suggestion: every distinctive role has a column named
 *  like it (`named`), the table has the shape the kind reads (`shape`), the
 *  dashboard tab makes it right (`context`), or none of these (`weak`). */
export type VizSuggestionMatch = 'named' | 'shape' | 'context' | 'weak';

/** One viz kind scored against a DC schema by the backend suggestion engine.
 *  `score` (0-1) is for ranking only; what the UI shows is `match` and the
 *  short `reasons` behind it. `role_candidates` lists dtype-compatible columns
 *  per required role, ranked best-first, for pre-filling bindings.
 *  `unmet_roles` / `weak_roles` drive the builder's inline guidance. */
export interface VizKindSuggestion {
  viz_kind: string;
  score: number;
  role_candidates: Record<string, string[]>;
  unmet_roles: string[];
  weak_roles: string[];
  /** Absent on older APIs. */
  match?: VizSuggestionMatch;
  reasons?: string[];
}

/** What the builder knows about the dashboard tab a new tile lands on. */
export interface VizSuggestionContext {
  /** Columns emitted by the tab's selection-capable tiles. */
  selectionColumns?: readonly string[];
  /** Advanced-viz kinds already on the tab. */
  existingKinds?: readonly string[];
}

export interface VizSuggestionsResponse {
  data_collection_id: string;
  schema: Record<string, string>;
  viz_kinds: VizKindSuggestion[];
}

/** Ranked viz-kind suggestions for an existing DC. Reads the DC's inferred
 *  polars schema server-side and runs the graded scoring engine, returning
 *  every kind scored (best-first) so the builder can present a "suggest but
 *  tolerate" picker. `context` lets kinds that depend on the dashboard (a
 *  record card following a selection) be recommended. */
export async function fetchVizSuggestions(
  dcId: string,
  context?: VizSuggestionContext,
): Promise<VizSuggestionsResponse> {
  const params = new URLSearchParams();
  for (const c of context?.selectionColumns ?? []) params.append('selection_columns', c);
  for (const k of context?.existingKinds ?? []) params.append('existing_kinds', k);
  const qs = params.toString();
  const res = await authFetch(
    `${API_BASE}/datacollections/viz-suggestions/${dcId}${qs ? `?${qs}` : ''}`,
  );
  if (!res.ok) throw new Error(`Failed to fetch viz suggestions: ${res.status}`);
  return res.json();
}

export interface AdvancedVizDataResponse {
  columns: string[];
  rows: Record<string, unknown[]>;
  /** Returned rows (== the sampled count when `sampled` is true). */
  row_count: number;
  /** Rows before sampling — feeds the "N / M" reduction badge. */
  total_rows?: number;
  /** True when the server randomly downsampled the frame. */
  sampled?: boolean;
  /** Which reduction the server applied and whether the frame is the whole
   *  filtered set. `degraded` is the one that matters to a renderer which
   *  aggregates its rows: it means the frame was sampled anyway (the DC
   *  exceeded the no-sample ceiling), so any sum or ranking taken off it is an
   *  estimate rather than a total. */
  sampling?: { policy: string; exact: boolean; degraded: boolean };
  filter_applied: boolean;
  /** The statistics the request's `referenceStats` asked for, keyed by the
   *  config field each stands in for (`reference_value`, `reference_y`,
   *  `score_threshold`). Computed server-side on the filtered rows *before*
   *  sampling, so a line at "the median of this table" is the table's median
   *  and not the sample's. Null when no finite value was left; absent when
   *  nothing was asked. */
  reference_stats?: Record<string, number | null>;
}

/** The rows a tail-preserving reduction must keep whole — the significant end
 *  of `column`. Sent by the renderers that draw a threshold line, so the server
 *  keeps exactly the rows the plot would mark as hits instead of guessing a
 *  cutoff. `direction` is `low` for a raw p-value, `high` for a -log10 score,
 *  `both` for a signed effect size. */
export type AdvancedVizTailSpec =
  | {
      column: string;
      direction: 'low' | 'high' | 'both';
      threshold: number;
    }
  | {
      column: string;
      direction: 'low' | 'high' | 'both';
      /** The cut as a statistic of `column` (a line at "the 95th percentile of
       *  this table"): the server settles it on the unreduced rows, so the
       *  tail kept whole is the side of the line the plot marks. */
      threshold_stat: ReferenceStat;
    };

export interface AdvancedVizDataRequest {
  wfId: string;
  dcId: string;
  columns: string[];
  filters: InteractiveFilter[];
  /** Explicit row cap. Suppresses sampling entirely — for callers that want a
   *  specific bound (heatmap/upset previews), not a representative frame. */
  limitRows?: number;
  /** Bypass sampling and raise the scan cap — the renderer's Load-All toggle,
   *  mirroring the scatter figure full-load contract. Ignored when `limitRows`
   *  is given. */
  fullLoad?: boolean;
  /** Selects the server-side reduction policy. Renderers should always send
   *  their own kind: without it the server samples uniformly, which is wrong
   *  for any renderer that aggregates the rows it receives. Typed against the
   *  union rather than `string` because an unrecognised kind is not an error
   *  on the wire — it silently falls back to that uniform sample. */
  vizKind?: AdvancedVizKind;
  /** Role -> bound column name, so the server can find the column a policy
   *  needs (e.g. which column carries significance). */
  roles?: Record<string, string>;
  tail?: AdvancedVizTailSpec;
  /** References computed from the data on show, `{config field: {column,
   *  stat}}`; answered in the response's `reference_stats`. */
  referenceStats?: ReferenceStatRequests;
  /** Sum `sum` per distinct `group_by` combination on the server, for a renderer
   *  that only adds the rows up (the sunburst). One row per lineage instead of
   *  one per lineage and sample. */
  aggregate?: { group_by: string[]; sum: string };
}

/** Project a column subset from a DC + apply global filters. Rendering is
 *  done entirely on the client so intra-viz controls (thresholds, top-N,
 *  rank dropdown) don't round-trip to the server. */
export async function fetchAdvancedVizData(
  req: AdvancedVizDataRequest,
  signal?: AbortSignal,
): Promise<AdvancedVizDataResponse> {
  // Queued here rather than at each call site: ~15 advanced-viz renderers each
  // own an unguarded fetch, and this is the single choke point they all pass
  // through. Bounding it keeps a dashboard's mount burst from saturating the
  // API pool ahead of the figures and tables the user is looking at.
  return enqueueFetch(async () => {
    const res = await authFetch(`${API_BASE}/advanced_viz/data`, {
      method: 'POST',
      body: JSON.stringify({
        wf_id: req.wfId,
        dc_id: req.dcId,
        columns: req.columns,
        filter_metadata: req.filters,
        limit_rows: req.limitRows,
        full_load: req.fullLoad,
        viz_kind: req.vizKind,
        roles: req.roles,
        tail: req.tail,
        aggregate: req.aggregate,
        reference_stats: req.referenceStats,
      }),
      signal,
    });
    if (!res.ok) throw new Error(`Failed to fetch advanced viz data: ${res.status}`);
    return res.json();
  });
}

export interface ComputeEmbeddingPayload {
  wf_id: string;
  dc_id: string;
  feature_id_col: string;
  method: 'pca' | 'umap' | 'tsne' | 'pcoa';
  params: Record<string, number | string | boolean>;
  filter_metadata: InteractiveFilter[];
  /** Optional pass-through columns from the feature DC (e.g. cluster, group).
   *  The Celery worker projects these onto the result so the renderer can
   *  colour points by metadata without an extra round-trip. */
  extra_cols?: string[];
}

export interface ComputeEmbeddingResult {
  sample_ids: string[];
  dim_1: number[];
  dim_2: number[];
  /** Populated when the payload requested n_components=3. */
  dim_3?: number[];
  /** Per-column arrays aligned with sample_ids, populated when extra_cols
   *  was supplied in the payload. */
  extras?: Record<string, unknown[]>;
  method: string;
  params: Record<string, unknown>;
  row_count: number;
  load_ms?: number;
  compute_ms?: number;
}

export interface ComputeEmbeddingJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: ComputeEmbeddingResult | null;
  error?: string | null;
  from_cache?: boolean;
}

/** Dispatch a live dim-reduction Celery task. Returns a job_id the caller
 *  polls via pollComputeEmbedding(). Cache hits return status='done'
 *  immediately with the result inline. */
export async function dispatchComputeEmbedding(
  payload: ComputeEmbeddingPayload,
): Promise<ComputeEmbeddingJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_embedding`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to dispatch compute_embedding: ${res.status}`);
  return res.json();
}

/** Poll a previously-dispatched embedding compute. */
export async function pollComputeEmbedding(jobId: string): Promise<ComputeEmbeddingJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_embedding/${jobId}`);
  if (!res.ok) throw new Error(`Failed to poll compute_embedding: ${res.status}`);
  return res.json();
}

export interface ComplexHeatmapPayload {
  wf_id: string;
  dc_id: string;
  index_column: string;
  value_columns?: string[] | null;
  value_columns_pattern?: string | null;
  row_annotation_cols?: string[];
  cluster_rows?: boolean;
  cluster_cols?: boolean;
  cluster_method?: string;
  cluster_metric?: string;
  /** Per-axis overrides of the shared pair. Sent only when set, so a heatmap
   *  that never chose them keeps the cache entry it had. */
  row_cluster_method?: string;
  row_cluster_metric?: string;
  col_cluster_method?: string;
  col_cluster_metric?: string;
  /** Long-format input: the table is one line per (row, column) pair and the
   *  worker pivots it to the matrix before drawing. */
  long_row_column?: string;
  long_col_column?: string;
  long_value_column?: string;
  long_aggregation?: string;
  normalize?: string;
  colorscale?: string | null;
  filter_metadata: InteractiveFilter[];
  /** Set by a panel of a split: the filters WITHOUT the panel's own
   *  constraints. The worker clusters the rows and fixes the colour range once
   *  on that matrix, so the panels share one row order and one colour scale. */
  shared_from_filters?: InteractiveFilter[];
}

export interface ComplexHeatmapResult {
  figure: { data: unknown[]; layout: Record<string, unknown> };
  row_count: number;
  col_count: number;
  /** Which axes the worker clustered in the end (an ordered axis of a long
   *  list is left in its order unless the author asked). */
  cluster_rows?: boolean;
  cluster_cols?: boolean;
  /** The value columns the tile drew (a split panel's own samples). */
  columns?: string[];
  load_ms?: number;
  compute_ms?: number;
  /** Metadata columns the viz-controls picker may offer for the column strips,
   *  resolved server-side through the matrix's metadata link. Only columns that
   *  take at least two distinct values across the current samples are listed,
   *  so the picker never offers one the heatmap would then refuse to paint.
   *  Empty when the matrix has no metadata link, which hides the control. */
  available_col_annotations?: string[];
  /** Metadata columns that exist but hold one value across the current samples.
   *  Shown greyed out rather than omitted, so the picker answers why a column
   *  cannot be chosen instead of appearing to have lost it. */
  constant_col_annotations?: string[];
}

export interface ComplexHeatmapJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: ComplexHeatmapResult | null;
  error?: string | null;
  from_cache?: boolean;
}

/** Dispatch a ComplexHeatmap Celery task (server-side clustering + figure
 *  build via packages/plotly-complexheatmap). Cache-hit returns inline. */
export async function dispatchComplexHeatmap(
  payload: ComplexHeatmapPayload,
): Promise<ComplexHeatmapJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_complex_heatmap`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to dispatch compute_complex_heatmap: ${res.status}`);
  return res.json();
}

/** Poll the ComplexHeatmap Celery task. */
export async function pollComplexHeatmap(jobId: string): Promise<ComplexHeatmapJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_complex_heatmap/${jobId}`);
  if (!res.ok) throw new Error(`Failed to poll compute_complex_heatmap: ${res.status}`);
  return res.json();
}

export interface UpsetPayload {
  wf_id: string;
  dc_id: string;
  set_columns?: string[] | null;
  /** Regex picking the set columns by name; exclusive with `set_columns`. */
  set_columns_pattern?: string | null;
  annotation_cols?: string[] | null;
  sort_by?: 'cardinality' | 'degree' | 'degree-cardinality' | 'input';
  sort_order?: 'descending' | 'ascending';
  min_size?: number;
  max_degree?: number | null;
  show_set_sizes?: boolean;
  show_values?: boolean;
  color_intersections_by?: 'none' | 'set' | 'degree';
  filter_metadata: InteractiveFilter[];
}

export interface UpsetResult {
  figure: { data: unknown[]; layout: Record<string, unknown> };
  row_count: number;
  set_count?: number | null;
  load_ms?: number;
  compute_ms?: number;
}

export interface UpsetJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: UpsetResult | null;
  error?: string | null;
  from_cache?: boolean;
}

/** Dispatch an UpSet-plot Celery task. */
export async function dispatchUpset(payload: UpsetPayload): Promise<UpsetJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_upset`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to dispatch compute_upset: ${res.status}`);
  return res.json();
}

/** Poll an UpSet-plot Celery task. */
export async function pollUpset(jobId: string): Promise<UpsetJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_upset/${jobId}`);
  if (!res.ok) throw new Error(`Failed to poll compute_upset: ${res.status}`);
  return res.json();
}


export interface CoverageTrackPayload {
  wf_id: string;
  dc_id: string;
  chromosome_col: string;
  position_col: string;
  value_col: string;
  end_col?: string | null;
  sample_col?: string | null;
  category_col?: string | null;
  chromosomes_filter?: string[] | null;
  samples_filter?: string[] | null;
  smoothing_window?: number;
  max_rows?: number | null;
  /** Server bins each sample track to at most this many rows when wider. */
  max_bins_per_track?: number | null;
  filter_metadata: InteractiveFilter[];
}

export interface CoverageTrackResult {
  rows: Record<string, unknown[]>;
  columns: {
    chromosome: string;
    position: string;
    value: string;
    end?: string | null;
    sample?: string | null;
    category?: string | null;
  };
  summary: {
    row_count: number;
    chromosomes: string[];
    samples: string[];
    n_samples: number;
    mean_value: number | null;
    max_value: number | null;
    /** Bin width (bp) when the server binned the tracks to its row budget. */
    bin_width?: number | null;
    /** Rows before binning. */
    input_rows?: number;
  };
  row_count: number;
  load_ms?: number;
  compute_ms?: number;
}

export interface CoverageTrackJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: CoverageTrackResult | null;
  error?: string | null;
  from_cache?: boolean;
}

/** Dispatch a coverage-track aggregation Celery task. */
export async function dispatchCoverageTrack(
  payload: CoverageTrackPayload,
): Promise<CoverageTrackJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_coverage_track`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to dispatch compute_coverage_track: ${res.status}`);
  return res.json();
}

/** Poll a previously-dispatched coverage-track compute. */
export async function pollCoverageTrack(jobId: string): Promise<CoverageTrackJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_coverage_track/${jobId}`);
  if (!res.ok) throw new Error(`Failed to poll compute_coverage_track: ${res.status}`);
  return res.json();
}

/**
 * One window of a Hi-C matrix, at one resolution.
 *
 * `resolution: null` asks the server to pick: it compares the span the tile is
 * showing (`start`..`end` over `pixels`) against the resolutions the data
 * collection actually holds as partitions, and reads the one whose bins land
 * closest to `target_bins_per_pixel`. A collection with no resolution column
 * is served as a single matrix, which is what every contact map authored
 * before multi-resolution gets.
 */
export interface ContactMapPayload {
  wf_id: string;
  dc_id: string;
  chrom1_col: string;
  start1_col: string;
  chrom2_col: string;
  start2_col: string;
  count_col: string;
  end1_col?: string | null;
  end2_col?: string | null;
  sample_col?: string | null;
  resolution_col?: string | null;
  chrom?: string | null;
  start?: number | null;
  end?: number | null;
  resolution?: number | null;
  pixels?: number | null;
  target_bins_per_pixel?: number | null;
  sample?: string | null;
  max_cells?: number | null;
  filter_metadata: InteractiveFilter[];
}

export interface ContactMapResult {
  rows: Record<string, unknown[]>;
  columns: {
    chrom1: string;
    start1: string;
    end1?: string | null;
    chrom2: string;
    start2: string;
    end2?: string | null;
    count: string;
    sample?: string | null;
    resolution?: string | null;
  };
  summary: {
    row_count: number;
    /** Every resolution the collection holds, ascending. Empty = flat DC. */
    resolutions: number[];
    /** The one this window was read at, or null on a flat DC. */
    resolution: number | null;
    resolution_col?: string | null;
    chromosomes: string[];
    samples: string[];
    n_samples: number;
    bin_count: number;
    region: { chrom: string | null; start: number | null; end: number | null } | null;
    bins_per_pixel: number | null;
    multi_resolution: boolean;
    /** The window did not fit the cell budget and no coarser level existed. */
    truncated: boolean;
  };
  row_count: number;
  load_ms?: number;
  compute_ms?: number;
}

export interface ContactMapJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: ContactMapResult | null;
  error?: string | null;
  from_cache?: boolean;
}

/** Dispatch a contact-map window Celery task. */
export async function dispatchContactMap(payload: ContactMapPayload): Promise<ContactMapJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_contact_map`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to dispatch compute_contact_map: ${res.status}`);
  return res.json();
}

/** Poll a previously-dispatched contact-map window. */
export async function pollContactMap(jobId: string): Promise<ContactMapJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_contact_map/${jobId}`);
  if (!res.ok) throw new Error(`Failed to poll compute_contact_map: ${res.status}`);
  return res.json();
}

/** Dispatch payload for the Sankey Celery task. NOTE: `color_mode`,
 *  `link_opacity`, and `show_node_labels` from SankeyConfig (Pydantic) are
 *  intentionally NOT in this payload — those are pure presentation tweaks
 *  applied client-side on the returned figure so toggling them doesn't burn a
 *  fresh compute. Adding them here would invalidate the server-side cache key
 *  on every slider tick. */
export interface SankeyPayload {
  wf_id: string;
  dc_id: string;
  step_cols: string[];
  value_col?: string | null;
  sort_mode?: 'alphabetical' | 'total_flow' | 'input';
  min_link_value?: number;
  step_filters?: Record<string, string[]> | null;
  /** Columns whose distinct values come back as `step_options`. */
  option_cols?: string[] | null;
  filter_metadata: InteractiveFilter[];
}

export interface SankeyResult {
  figure: { data: unknown[]; layout: Record<string, unknown> };
  nodes: Array<{ label: string; step: string; step_index: number }>;
  step_cols: string[];
  node_count: number;
  link_count: number;
  total_flow: number;
  row_count: number;
  /** Rows before the step filters (absent on older APIs). */
  input_rows?: number;
  /** Distinct values per `option_cols` column, before the step filters. */
  step_options?: Record<string, string[]>;
  load_ms?: number;
  compute_ms?: number;
}

export interface SankeyJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: SankeyResult | null;
  error?: string | null;
  from_cache?: boolean;
}

/** Dispatch a Sankey / categorical-flow Celery task. */
export async function dispatchSankey(payload: SankeyPayload): Promise<SankeyJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_sankey`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to dispatch compute_sankey: ${res.status}`);
  return res.json();
}

/** Poll a previously-dispatched Sankey compute. */
export async function pollSankey(jobId: string): Promise<SankeyJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_sankey/${jobId}`);
  if (!res.ok) throw new Error(`Failed to poll compute_sankey: ${res.status}`);
  return res.json();
}


/** One arm of a group comparison: the column a selection was captured on and
 *  the values it captured. A saved selection group (`GroupRenderDef`) and a
 *  single value of the config's `group_col` both collapse to this shape, which
 *  is what lets the worker treat "two lassos" and "two labels" identically. */
export interface GroupCompareSelector {
  label: string;
  column: string;
  values: string[];
}

export interface GroupComparePayload {
  wf_id: string;
  dc_id: string;
  index_col: string;
  group_a: GroupCompareSelector;
  group_b: GroupCompareSelector;
  test?: 'wilcoxon' | 't_test';
  log_transform?: boolean;
  max_features?: number;
  min_observations?: number;
  fdr_threshold?: number;
  log2fc_threshold?: number;
  top_n_labels?: number;
  filter_metadata: InteractiveFilter[];
}

/** One feature's result. `log2fc` is A relative to B, so positive means higher
 *  in group A. Any statistic that came out non-finite arrives as null. */
export interface GroupCompareRow {
  feature: string;
  mean_a: number | null;
  mean_b: number | null;
  log2fc: number | null;
  p_value: number | null;
  fdr: number | null;
  significant: boolean;
  direction: 'up' | 'down' | 'ns';
}

export interface GroupCompareResult {
  /** Sorted by raw p-value, most significant first. */
  rows: GroupCompareRow[];
  group_a: { label: string; n: number };
  group_b: { label: string; n: number };
  /** Observations claimed by both selectors, dropped from both arms. */
  overlap_dropped: number;
  /** Numeric feature columns in the matrix, before the `max_features` cap. */
  feature_count: number;
  tested_features: number;
  significant_count: number;
  test: string;
  log_transform: boolean;
  fdr_threshold: number;
  log2fc_threshold: number;
  top_n_labels: number;
  row_count: number;
  load_ms?: number;
  compute_ms?: number;
}

export interface GroupCompareJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: GroupCompareResult | null;
  error?: string | null;
  from_cache?: boolean;
}

/** Dispatch a two-group differential test. Same dispatch + poll + cache
 *  contract as the UpSet and Sankey computes. */
export async function dispatchGroupCompare(
  payload: GroupComparePayload,
): Promise<GroupCompareJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_group_compare`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to dispatch compute_group_compare: ${res.status}`);
  return res.json();
}

/** Poll a previously-dispatched group comparison. */
export async function pollGroupCompare(jobId: string): Promise<GroupCompareJob> {
  const res = await authFetch(`${API_BASE}/advanced_viz/compute_group_compare/${jobId}`);
  if (!res.ok) throw new Error(`Failed to poll compute_group_compare: ${res.status}`);
  return res.json();
}


export interface GeoJsonFeature {
  geometry?: { type?: string; coordinates?: unknown } | null;
  properties?: Record<string, unknown> | null;
}

export interface GeoJsonCollection {
  type: string;
  features: GeoJsonFeature[];
}

/** Fetch the file of a GeoJSON-type DC. */
export async function fetchGeojson(dcId: string): Promise<GeoJsonCollection> {
  const res = await authFetch(`${API_BASE}/advanced_viz/geojson/${dcId}`);
  if (!res.ok) throw new Error(`Failed to fetch GeoJSON: ${res.status}`);
  return (await res.json()) as GeoJsonCollection;
}

/** Fetch the raw Newick string for a phylogeny-type DC. */
export async function fetchPhylogenyNewick(dcId: string): Promise<string> {
  const res = await authFetch(`${API_BASE}/advanced_viz/phylogeny/${dcId}/newick`);
  if (!res.ok) throw new Error(`Failed to fetch phylogeny newick: ${res.status}`);
  return res.text();
}


/** Paginated table rows + AG Grid column definitions. */
export interface TableResponse {
  columns: Array<{ field: string; headerName: string; type: string }>;
  rows: Record<string, unknown>[];
  total: number;
  /** Column the server actually sorted by (or null if unsorted). */
  sort_by?: string | null;
  /** Effective sort direction. */
  sort_dir?: 'asc' | 'desc';
  /** True when the table is too large to sort (see `table_sort_max_rows`) and
   *  rows come back in natural scan order. The grid must drop its sort
   *  affordance rather than offer one the server will discard. */
  sort_disabled?: boolean;
  /** Data-collection aggregation version. Natural order is stable across
   *  appends but a Delta compaction reorders the scan, so a change here means
   *  cached row blocks may no longer line up and must be purged. */
  data_version?: string | number | null;
}

export async function renderTable(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
  start = 0,
  limit = 100,
  sortBy?: string | null,
  sortDir: 'asc' | 'desc' = 'desc',
  signal?: AbortSignal,
  /** Data time travel pins + definition version; see `bulkComputeCards`. */
  dataVersions?: Record<string, unknown>,
): Promise<TableResponse> {
  const res = await authFetch(
    `${API_BASE}/dashboards/render_table/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({
        filters,
        start,
        limit,
        sort_by: sortBy ?? null,
        sort_dir: sortDir,
        ...(dataVersions ?? {}),
      }),
      signal,
    },
  );
  if (!res.ok) await throwRenderError(res, 'Failed to render table', dataVersions);
  return res.json();
}

/** Fetch up to `max` non-null values of an image component's image_column.
 *  Filters narrow the grid the same way they narrow figures/tables —
 *  including selection-source filters and cross-DC link filters resolved
 *  server-side. ``sortBy``/``sortDir`` map onto the body of the same name —
 *  when ``sortBy`` is omitted the server picks an ``acquisition*`` column
 *  if one exists.
 */
export interface ImageGridResponse {
  /** One row per image; keys are the underlying DC's column names. */
  rows: Record<string, unknown>[];
  /** The component's image_column (so renderers can read the right field). */
  image_column: string;
  /** The column the server actually sorted by (or null). */
  sort_by: string | null;
  /** Effective sort direction. */
  sort_dir: 'asc' | 'desc';
  /** Every column on the underlying DC — for client-side sort dropdown options. */
  sortable_columns: string[];
  /** Bare path list — preserved for older callers. */
  paths: string[];
  filter_applied: boolean;
  filter_count: number;
}

export async function fetchImagePaths(
  dashboardId: string,
  componentId: string,
  max = 50,
  filters: InteractiveFilter[] = [],
  sortBy?: string | null,
  sortDir: 'asc' | 'desc' = 'desc',
  dataVersions?: Record<string, unknown>,
): Promise<ImageGridResponse> {
  const res = await authFetch(
    `${API_BASE}/dashboards/render_image_paths/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({
        filters,
        max,
        sort_by: sortBy ?? null,
        sort_dir: sortDir,
        ...(dataVersions ?? {}),
      }),
    },
  );
  if (!res.ok) await throwRenderError(res, 'Failed to fetch image paths', dataVersions);
  return (await res.json()) as ImageGridResponse;
}

/** Exchange S3 image paths for short-lived signed serve/image URLs.
 *
 *  `<img>` tags cannot send the Authorization header, so serve/image requires
 *  a signature for anything a public project does not cover; this is where the
 *  viewer gets one, one request per batch. Paths the caller cannot read are
 *  absent from the response — callers keep the unsigned URL, which still works
 *  for public projects and degrades to the broken-image placeholder otherwise.
 *  Fails soft: any error returns an empty map. */
export async function signServeImageUrls(
  s3Paths: string[],
): Promise<Record<string, string>> {
  const unique = [...new Set(s3Paths)].filter(Boolean);
  if (unique.length === 0) return {};
  try {
    const res = await authFetch(`${API_BASE}/files/serve/image/sign`, {
      method: 'POST',
      body: JSON.stringify({ s3_paths: unique }),
    });
    if (!res.ok) return {};
    const data = (await res.json()) as { urls?: Record<string, string> };
    return data.urls ?? {};
  } catch {
    return {};
  }
}

/** Exchange dashboard ids for short-lived signed logo URLs.
 *
 *  The stored logo URLs are unsigned (they live in the document and must
 *  survive round-trips); a bare `<img>` cannot authenticate, so brand logo
 *  slots resolve their dashboard-layer URL through this before rendering.
 *  Fails soft like `signServeImageUrls`. */
export async function signDashboardLogoUrls(
  dashboardIds: string[],
): Promise<Record<string, string>> {
  const unique = [...new Set(dashboardIds)].filter(Boolean);
  if (unique.length === 0) return {};
  try {
    const res = await authFetch(`${API_BASE}/dashboards/logo/sign`, {
      method: 'POST',
      body: JSON.stringify({ dashboard_ids: unique }),
    });
    if (!res.ok) return {};
    const data = (await res.json()) as { urls?: Record<string, string> };
    return data.urls ?? {};
  } catch {
    return {};
  }
}

/** The dashboard id a stored dashboard-logo URL points at, or null when the
 *  URL is not one (instance logos, data URIs, offline blobs). */
export function dashboardLogoIdFromUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  const match = /\/dashboards\/logo\/([^/?#]+)/.exec(url);
  return match ? decodeURIComponent(match[1]) : null;
}

/** Server-rendered Plotly map (px.scatter_map / density_map / choropleth_map). */
export async function renderMap(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
  theme: 'light' | 'dark' = 'light',
  dataVersions?: Record<string, unknown>,
): Promise<FigureResponse> {
  const res = await authFetch(
    `${API_BASE}/dashboards/render_map/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({ filters, theme, ...(dataVersions ?? {}) }),
    },
  );
  if (!res.ok) await throwRenderError(res, 'Failed to render map', dataVersions);
  return res.json();
}

/** Rows behind a map component, for the viewer's "show data" table. Every
 *  column of the data collection, in `{col: values}` form — deliberately the
 *  same shape `fetchAdvancedVizData` returns, so both feed the same grid. */
export interface MapDataResponse {
  columns: string[];
  rows: Record<string, unknown[]>;
  row_count: number;
  total_rows: number;
  truncated: boolean;
  filter_applied: boolean;
}

export async function fetchMapData(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
  signal?: AbortSignal,
  dataVersions?: Record<string, unknown>,
): Promise<MapDataResponse> {
  // Not queued through `enqueueFetch`, unlike `fetchAdvancedVizData` above:
  // this fires when the user opens the popover, and making it wait behind a
  // dashboard's mount-time request burst would read as a broken button.
  const res = await authFetch(
    `${API_BASE}/dashboards/map_data/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({ filters, ...(dataVersions ?? {}) }),
      signal,
    },
  );
  if (!res.ok) await throwRenderError(res, 'Failed to fetch map data', dataVersions);
  return (await res.json()) as MapDataResponse;
}

/** JBrowse 2 iframe session payload. The standalone JBrowse server runs at
 *  localhost:3000 with sessions hosted at localhost:9010. Filter state may
 *  narrow the visible tracks via existing /jbrowse/* internal endpoints. If
 *  any of those services are unreachable, the backend returns 503.
 */
/** One track of the render payload, as the viewer needs it to map a click
 *  back to a dashboard filter. */
export interface JBrowseTrackRow {
  track_id: string;
  name: string;
  format: string;
  sample: string | null;
  /** Value of the component's selection column for this track. */
  selection_value: string | null;
  /** Manifest grouping (e.g. assay / mark) the track menu groups rows by. */
  category?: string | null;
  /** Display colour (any CSS colour) from the manifest, when it declares one. */
  color?: string | null;
  /** The group that colour stands for: the tile's `color_by` value, else the
   *  manifest's `group` column. Labels the legend. */
  group?: string | null;
  /** Where the track comes from: a manifest row, the assembly's annotation,
   *  a UCSC track, a `config_overrides.extra_tracks` entry or the rank track
   *  of `locus_from.rank_track`. Absent on an older backend: read as `manifest`. */
  source?: 'manifest' | 'annotation' | 'ucsc' | 'extra' | 'ranking';
  /** Display-only, sanitized (no query, userinfo or bucket key) location of the
   *  track's file; manifest tracks only. Never what the browser fetches. */
  uri?: string | null;
  /** Display-only location of the track's index, when it has one. */
  index_uri?: string | null;
  /** How the file is read: in place from remote storage, straight by the
   *  browser (`direct_access`), or from files Depictio ingested. */
  storage?: 'remote' | 'direct' | 'depictio';
}

/** `POST /dashboards/render_jbrowse` — everything the embedded linear genome
 *  view is built from. File locations are signed, short-lived API URLs (or the
 *  raw https URL for `direct_access` collections). */
/** The `locus_from` rows a genome browser points at (see `picked_from_rows`). */
export interface JBrowsePicked {
  /** One unpadded `chrom:start-end` per row, 1-based inclusive. */
  loci: string[];
  /** Names a feature matches by (a transcript id, else the row's label). */
  names: string[];
  /** Per row, the `locus_from` columns that identify it, for a table of the
   *  same collection. */
  keys: Array<Record<string, unknown>>;
  /** The best calls of the opening, best first: the star and name of the
   *  first three wear a medal (gold, silver, bronze), their box keeps its colour. */
  medals?: boolean;
  /** With a transcript pick: the gene symbols it sits under, starred but not
   *  coloured, so the view finds the gene among its neighbours. */
  genes?: string[];
}

export interface JBrowseSessionResponse {
  assembly: Record<string, unknown>;
  tracks: Array<Record<string, unknown> & { trackId: string }>;
  shown_track_ids: string[];
  location: string | null;
  view: { hideHeader?: boolean; hideHeaderOverview?: boolean; trackLabels?: string } & Record<
    string,
    unknown
  >;
  configuration: Record<string, unknown>;
  track_rows: JBrowseTrackRow[];
  selection_column: string | null;
  tracks_dc_id: string;
  filter_applied: boolean;
  total_tracks: number;
  matched_tracks: number;
  truncated: boolean;
  /** Default of the viewer's "Force load" toggle (component `force_load`). */
  force_load?: boolean;
  /** The component's `max_tracks` cap on `shown_track_ids`. */
  max_tracks?: number;
  /** Requested UCSC track names the backend could not resolve. */
  ucsc_missing?: string[];
  /** Manifest commit a pinned view reads, null when it reads live data. */
  data_version?: number | null;
  /** Sanitized host + prefix of the DC's `remote_base_uri`; null when there is
   *  none or the viewer is anonymous. */
  remote_base?: string | null;
  /** Whether the assembly is a built-in preset or a custom one. */
  assembly_kind?: 'preset' | 'custom';
  /** Where `location` came from: the filters narrowed `locus_from` (`filter`),
   *  the component's YAML `location` (`yaml`), the first call by `sort_by`
   *  (`first_call`), the first region holding data in the first track (`data`)
   *  or the assembly's preset view (`preset`). Absent on an older backend. */
  opening?: 'filter' | 'yaml' | 'first_call' | 'data' | 'preset';
  /** Locus of the second side of the call `location` was taken from, when
   *  `locus_from.mate` is declared. */
  mate_location?: string | null;
  /** The rows the view points at (the pick, else the best call): the viewer
   *  paints them, and the table rows they name, in the selection colour. */
  picked?: JBrowsePicked | null;
  /** Ids of the tracks the circular view can draw (SV VCF, BEDPE). */
  sv_track_ids?: string[];
  /** Colour key of `variant_color_by`, for the status-bar legend. */
  variant_legend?: VariantLegendPayload | null;
  /** Initial display of the alignment tracks, echoed from the component. */
  read_pairs_display?: 'pileup' | 'arcs' | 'cloud';
  /** The collection and columns a region taken on the browser is expressed in
   *  (`locus_from`, resolved server-side). Null without `locus_from`: the tile
   *  has nothing to filter a region on, so it offers no "Use this region". */
  locus_source?: JBrowseLocusSource | null;
  /** The component's `display:` block, the YAML defaults of the display menu. */
  display?: JBrowseDisplaySettings | null;
}

/** Where a region of the genome browser lands in the dashboard's data. */
export interface JBrowseLocusSource {
  dc_id: string;
  chrom_column: string;
  start_column: string;
  end_column: string | null;
}

/** The `display:` block of a genome browser tile: every setting optional, the
 *  values the display menu opens on (a viewer's own choice wins, see
 *  components/jbrowse/displaySettings.ts). */
export interface JBrowseDisplaySettings {
  // view
  center_line?: boolean;
  gridlines?: boolean;
  cytobands?: boolean;
  track_outlines?: boolean;
  color_by_cds?: boolean;
  track_labels?: 'overlapping' | 'offset' | 'hidden';
  // alignments
  color_scheme?: string;
  color_tag?: string;
  soft_clipping?: boolean;
  mismatch_alpha?: boolean;
  read_height?: 'normal' | 'compact' | 'super_compact';
  hide_small_indels?: boolean;
  hide_mismatches?: boolean;
  lower_panel?: 'pileup' | 'arcs' | 'cloud';
  coverage_height?: number;
  sashimi_arcs?: boolean;
  min_arc_score?: number;
  // coverage (wiggle and SNP coverage)
  scale?: 'linear' | 'log';
  autoscale?: 'local' | 'global' | 'globalsd' | 'localsd';
  /** One y scale for every quantitative track, or each its own. */
  y_scale?: 'per_track' | 'shared';
  renderer?: 'xyplot' | 'density' | 'line';
  fill?: 'filled' | 'line' | 'emphasis';
  summary?: 'min' | 'max' | 'avg' | 'whiskers';
  // features
  feature_mode?: 'normal' | 'compact' | 'reducedRepresentation' | 'collapse';
  feature_labels?: boolean;
  feature_descriptions?: boolean;
  gene_glyph?: 'all' | 'longest' | 'longestCoding';
  // variants
  variant_row_height?: number;
  phased?: boolean;
}

/** One call (a row of `locus_from`) of the stepper. */
export interface JBrowseCall {
  /** Null when the row's coordinates are unreadable: it still counts in `total`
   *  but there is nowhere to navigate to. */
  locus: string | null;
  mate_locus: string | null;
  label: string | null;
  /** The row's own coordinates (1-based start), null when unreadable. */
  chrom?: string | null;
  start?: number | null;
  end?: number | null;
  /** The `sort_by` cell, null without `sort_by`. */
  score?: number | string | null;
  /** The `locus_from.columns` cells, by column name. */
  extra?: Record<string, unknown>;
  /** Name of the source (a `locus_from` entry) the row comes from. */
  source?: string;
  /** The `sample_column` / `run_column` cells. */
  sample?: string | null;
  run?: string | null;
  /** Merged rows only (`merge: true`): how many rows, samples and sources the
   *  overlapping regions joined, with up to 10 sample names. `score` is the
   *  best score among them. */
  n_rows?: number;
  n_samples?: number;
  samples?: string[];
  sources?: string[];
}

/** `POST /dashboards/jbrowse_calls`: one page of the calls, in `sort_by` order. */
export interface JBrowseCallsResponse {
  total: number;
  rows: JBrowseCall[];
}

/** The region next to a position: the first whose start is past `pos`
 *  (direction 1) or whose end is before it (-1) on `chrom`, else the first on
 *  the next / previous chromosome of `chrom_order`. */
export interface JBrowseNearQuery {
  chrom: string;
  pos: number;
  direction: 1 | -1;
  /** The assembly's refNames, in order. */
  chrom_order: string[];
}

/** One column filter of the region picker; `column` takes the names a sort takes. */
export interface JBrowseColumnFilter {
  column: string;
  kind: 'text' | 'number';
  op: string;
  value: string | number;
  value_to?: number | null;
}

export interface JBrowseCallsBody {
  filters: InteractiveFilter[];
  start?: number;
  /** At most 200. */
  limit?: number;
  /** Overrides `locus_from.sort_by`; the column must be one the calls read. */
  sort?: { column: string; descending: boolean } | null;
  /** Case-insensitive substring over `label_column` and `search_columns`. */
  search?: string | null;
  /** The region picker's per-column filters (AG Grid's ops), all applied. */
  column_filters?: JBrowseColumnFilter[];
  /** Spatial step: at most one row comes back (`total` is still the full count). */
  near?: JBrowseNearQuery | null;
  /** Names of the sources to read; null or absent = all. */
  sources?: string[] | null;
  /** Overlapping regions of one source (across samples and runs) merged into
   *  one row; sources stay apart. `total` then counts merged regions. */
  merge?: boolean;
  as_of_version?: string | null;
  data_versions?: Record<string, unknown> | null;
}

/** `POST /dashboards/jbrowse_call_density`: how many calls fall in each bin. */
export interface JBrowseCallDensityBody {
  filters: InteractiveFilter[];
  /** The assembly's regions, in order. */
  regions: { refName: string; length: number }[];
  /** Total bins over the genome, at most 2000. */
  bins: number;
  /** Names of the sources to read; null or absent = all. */
  sources?: string[] | null;
  /** One track per source, per sample or per run (default `source`). A source
   *  without the column falls back to one track. */
  group?: 'source' | 'sample' | 'run';
  as_of_version?: string | null;
  data_versions?: Record<string, unknown> | null;
}

export interface JBrowseCallDensity {
  /** One bin size (bp) shared by every chromosome. */
  bin_size: number;
  /** The largest count of any bin. */
  max: number;
  /** One row of the heatmap per source / sample / run, at most 64 (the
   *  busiest kept, in source then first-seen order). */
  tracks: JBrowseDensityTrack[];
  /** Tracks dropped past the cap. */
  truncated: number;
}

export interface JBrowseDensityTrack {
  source: string;
  /** The source name, the sample or the run. */
  label: string;
  /** The run of a sample track, when the source has `run_column`. */
  run?: string | null;
  /** One entry per requested region, in order; `counts[i]` covers
   *  [i * bin_size, (i + 1) * bin_size). */
  chroms: { refName: string; counts: number[] }[];
}

export async function fetchJBrowseCallDensity(
  dashboardId: string,
  componentIndex: string,
  body: JBrowseCallDensityBody,
  signal?: AbortSignal,
): Promise<JBrowseCallDensity> {
  const res = await authFetch(
    `${API_BASE}/dashboards/jbrowse_call_density/${dashboardId}/${componentIndex}`,
    { method: 'POST', body: JSON.stringify(body), signal },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to read the region density');
  const json = (await res.json()) as Partial<JBrowseCallDensity>;
  return {
    bin_size: typeof json?.bin_size === 'number' ? json.bin_size : 0,
    max: typeof json?.max === 'number' ? json.max : 0,
    tracks: Array.isArray(json?.tracks) ? json.tracks : [],
    truncated: typeof json?.truncated === 'number' ? json.truncated : 0,
  };
}

export async function fetchJBrowseCalls(
  dashboardId: string,
  componentIndex: string,
  body: JBrowseCallsBody,
  signal?: AbortSignal,
): Promise<JBrowseCallsResponse> {
  const res = await authFetch(
    `${API_BASE}/dashboards/jbrowse_calls/${dashboardId}/${componentIndex}`,
    { method: 'POST', body: JSON.stringify(body), signal },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list genome calls');
  const json = (await res.json()) as Partial<JBrowseCallsResponse>;
  const rows = Array.isArray(json?.rows) ? json.rows : [];
  return { total: typeof json?.total === 'number' ? json.total : rows.length, rows };
}

/** One gene-name match of the locus box. */
export interface JBrowseGeneHit {
  label: string;
  /** A locus string ("chr22:23180509-23318037"). */
  locus: string;
}

/** `GET /jbrowse/preset/{name}/search`: gene names matching `q` in a preset
 *  assembly (hgnc and MANE first). */
export async function searchJBrowseGenes(
  assembly: string,
  q: string,
  limit = 10,
  signal?: AbortSignal,
): Promise<JBrowseGeneHit[]> {
  const params = new URLSearchParams({ q, limit: String(limit) });
  const res = await authFetch(
    `${API_BASE}/jbrowse/preset/${encodeURIComponent(assembly)}/search?${params.toString()}`,
    { signal },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to search genes');
  const json = (await res.json()) as unknown;
  return Array.isArray(json)
    ? json.filter(
        (h): h is JBrowseGeneHit =>
          !!h && typeof (h as JBrowseGeneHit).label === 'string' && typeof (h as JBrowseGeneHit).locus === 'string',
      )
    : [];
}

export async function fetchJBrowseSession(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
  dataVersions?: Record<string, unknown>,
  region?: { chrom: string; start: number; end: number } | null,
): Promise<JBrowseSessionResponse> {
  // The genome selection in force never filters: when the filters leave
  // several `locus_from` rows, it says which frames the view. A whole contig
  // has an infinite end, sent as null.
  const regionBody = region
    ? { region: { ...region, end: Number.isFinite(region.end) ? region.end : null } }
    : {};
  const res = await authFetch(
    `${API_BASE}/dashboards/render_jbrowse/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({ filters, ...regionBody, ...(dataVersions ?? {}) }),
    },
  );
  if (!res.ok) await throwRenderError(res, 'Failed to render JBrowse', dataVersions);
  return res.json();
}

/** Genome view of a `genomic_tracks` collection alone, for its project page. */
export async function fetchTracksPreview(dcId: string): Promise<JBrowseSessionResponse> {
  const res = await authFetch(`${API_BASE}/jbrowse/preview/${dcId}`);
  if (!res.ok) await throwHttpError(res, 'Failed to preview the tracks');
  return res.json();
}

/** One UCSC Genome Browser track offered by the builder's track picker. */
export interface UcscTrackOption {
  name: string;
  label: string;
  type: string;
  /** UCSC group id (`genes`, `varRep`...), null when UCSC sets none. */
  group: string | null;
  /** Label of the composite or super track the track sits under. */
  collection?: string | null;
}

/** Matches per UCSC group; `id` is '' for the tracks without a group. */
export interface UcscTrackGroup {
  id: string;
  label: string;
  count: number;
}

/** `GET /jbrowse/ucsc/{assembly}/tracks`: one page of the matches. `genome`
 *  is the UCSC genome the assembly (preset name or alias) maps to, null when
 *  it has none; `total` counts every match; `fetched_at` (naive UTC) is when
 *  the catalogue was read from UCSC. */
export interface UcscTracksResponse {
  genome: string | null;
  tracks: UcscTrackOption[];
  total: number;
  groups: UcscTrackGroup[];
  fetched_at: string | null;
}

export interface UcscTracksQuery {
  q?: string;
  limit?: number;
  offset?: number;
  /** A group id, '' for the ungrouped tracks; omitted for every group. */
  group?: string | null;
}

export async function fetchUcscTracks(
  assembly: string,
  { q = '', limit = 50, offset = 0, group = null }: UcscTracksQuery = {},
  signal?: AbortSignal,
): Promise<UcscTracksResponse> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (q) params.set('q', q);
  if (group != null) params.set('group', group);
  const res = await authFetch(
    `${API_BASE}/jbrowse/ucsc/${encodeURIComponent(assembly)}/tracks?${params.toString()}`,
    { signal },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list UCSC tracks');
  const body = (await res.json()) as Partial<UcscTracksResponse>;
  const tracks = Array.isArray(body?.tracks) ? body.tracks : [];
  return {
    genome: body?.genome ?? null,
    tracks,
    total: typeof body?.total === 'number' ? body.total : tracks.length,
    groups: Array.isArray(body?.groups) ? body.groups : [],
    fetched_at: body?.fetched_at ?? null,
  };
}

/** Backend signals "figure cache is being warmed" via HTTP 202. The viewer
 *  should show a skeleton + progress and poll until the figure is ready. */
export interface MultiQCPreparingResponse {
  status: 'preparing';
  dc_id: string;
  component_id: string;
  message: string;
}

export type MultiQCRenderResult =
  | (FigureResponse & { status: 'ready' })
  | MultiQCPreparingResponse;

/** Server-rendered MultiQC Plotly figure (wraps create_multiqc_plot).
 *
 *  Returns a discriminated union: ``status: 'ready'`` when the figure is
 *  available, ``status: 'preparing'`` when the backend is rebuilding caches
 *  (HTTP 202). Callers should re-issue the request after a short delay on
 *  ``preparing``. */
export async function renderMultiQC(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[],
  theme: 'light' | 'dark' = 'light',
  /** Data time travel: `as_of_version` / `report_sets` / `definition_version`,
   *  from `dataVersionBody`. Empty for a live read. */
  dataVersions?: Record<string, unknown>,
  /** Another dataset of the plot, picked by the reader; the stored one else. */
  dataset?: string | null,
): Promise<MultiQCRenderResult> {
  const res = await authFetch(
    `${API_BASE}/dashboards/render_multiqc/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({ filters, theme, ...(dataVersions ?? {}), ...(dataset ? { dataset } : {}) }),
    },
  );
  if (res.status === 202) {
    const body = (await res.json()) as MultiQCPreparingResponse;
    return { ...body, status: 'preparing' };
  }
  if (!res.ok) {
    if (dataVersions && Object.keys(dataVersions).length > 0) {
      await throwRenderError(res, 'Failed to render MultiQC', dataVersions);
    }
    await throwHttpDetailError(res, 'Failed to render MultiQC');
  }
  const body = (await res.json()) as FigureResponse;
  return { ...body, status: 'ready' };
}

// ---- MultiQC General Statistics ------------------------------------------

export interface GeneralStatsColumnFormat {
  precision: number;
  suffix: string;
  group: boolean;
}

export interface GeneralStatsColumn {
  id: string;
  name: string;
  type: 'numeric' | 'text';
  format: GeneralStatsColumnFormat | null;
}

export interface GeneralStatsStyle {
  if: { filter_query?: string; column_id?: string; state?: string };
  backgroundImage?: string;
  backgroundColor?: string;
  paddingTop?: number;
  paddingBottom?: number;
  fontWeight?: string;
  border?: string;
  [key: string]: unknown;
}

export interface GeneralStatsModeData {
  table_data: Array<Record<string, unknown>>;
  table_columns: GeneralStatsColumn[];
  table_styles: GeneralStatsStyle[];
  violin_figure: { data?: unknown[]; layout?: Record<string, unknown> };
}

export interface GeneralStatsPayload {
  is_paired_end: boolean;
  all_samples: string[];
  modes: {
    mean: GeneralStatsModeData;
    r1?: GeneralStatsModeData;
    r2?: GeneralStatsModeData;
    all?: GeneralStatsModeData;
  };
}

/** JSON-safe MultiQC General Statistics payload (table + violin, all read modes). */
export async function renderMultiQCGeneralStats(
  dashboardId: string,
  componentId: string,
  filters: InteractiveFilter[] = [],
  /** Data time travel; see `renderMultiQC`. */
  dataVersions?: Record<string, unknown>,
): Promise<GeneralStatsPayload> {
  const res = await authFetch(
    `${API_BASE}/dashboards/render_multiqc_general_stats/${dashboardId}/${componentId}`,
    {
      method: 'POST',
      body: JSON.stringify({ filters, ...(dataVersions ?? {}) }),
    },
  );
  if (!res.ok) {
    if (dataVersions && Object.keys(dataVersions).length > 0) {
      await throwRenderError(res, 'Failed to render MultiQC General Stats', dataVersions);
    }
    await throwHttpDetailError(res, 'Failed to render MultiQC General Stats');
  }
  return res.json();
}

/** Server status — backs the sidebar status badge. Polled every 30s. */
export interface ServerStatusResponse {
  status: 'online' | 'offline' | string;
  version?: string;
}

export async function fetchServerStatus(): Promise<ServerStatusResponse> {
  const res = await fetch(`${API_BASE}/utils/status`, { cache: 'no-cache' });
  if (!res.ok) return { status: 'offline' };
  return res.json();
}

/** What the server says about itself: backs the server info popover.
 *
 *  `version_check` is non-null for admins only, so the same call serves the
 *  version line everyone sees and the update notice only an admin gets. */
export interface VersionCheckBlock {
  enabled: boolean;
  /** The deployment pins the setting through an env var: no UI toggle. */
  locked_by_env: boolean;
  update_available: boolean;
  latest_version: string | null;
  release_url: string | null;
  /** Naive UTC ISO (no offset), like every other API timestamp. */
  published_at: string | null;
  checked_at: string | null;
  last_error: string | null;
}

export interface ServerInfo {
  status: 'online' | string;
  version: string;
  api_version: string;
  repository_url: string;
  release_notes_url: string;
  docs_url: string;
  version_check: VersionCheckBlock | null;
  /** UI switches from the server's settings; absent on older servers. */
  features?: {
    migration?: boolean;
    /** Projects can be made from a lab data platform (`DEPICTIO_LAB_DATA_*`). */
    lab_data?: boolean;
    /** Users may keep their platform token in their profile, encrypted. */
    lab_connections?: boolean;
    changes_since?: boolean;
    static_export?: boolean;
    /** Visitors of a public project may download a pre-built offline copy
     *  (#1480): both `DEPICTIO_STATIC_EXPORT_*` switches. */
    static_export_public_download?: boolean;
    /** What a public project offers its visitors until its owner decides. */
    static_export_public_download_default?: boolean;
    notebook_export?: boolean;
    report_editor?: boolean;
    /** Owners may open a project to anonymous read-only visitors from the
     *  instance's internal networks (#1526). */
    internal_readonly?: boolean;
    /** Owners may choose the "Public" visibility (anyone, without an
     *  account) on this instance behind sign-in. */
    anonymous_public_projects?: boolean;
    /** The instance's storage backend (`s3`, `gcs`) and the scheme of the
     *  locations it stores (`s3`, `gs`). */
    storage?: { backend: string; scheme: string };
  };
}

// ── Import from a lab data platform (LabID) ─────────────────────────────────
// The user's token goes in the body of each request that needs one. An empty
// one stands for the token kept in the profile, which is never sent back here.

export type LabScopeKind = 'study' | 'project' | 'collection';

export interface LabPlatform {
  id: string;
  label: string;
  url: string;
  can_remember: boolean;
  /** The token kept in the profile: whose it is, never the token. */
  connection: { username: string; connected_at: string; expires_at: string | null } | null;
}

export type LabWhose = 'mine' | 'lab' | 'all';

export interface LabScope {
  kind: LabScopeKind;
  id: string;
  name: string;
  description: string;
  /** The project of a study. */
  parent: string | null;
  parent_id: string | null;
  owner: string | null;
  /** The group it belongs to. */
  lab: string | null;
  created: string;
  modified: string;
  dataset_count: number | null;
  /** Of a project. */
  study_count: number | null;
  /** Everything else the platform says of it. */
  details: { name: string; value: string }[];
  web_url: string | null;
  /** The Depictio projects already made from it that the user can open. */
  projects: { id: string; name: string }[];
}

export interface LabScopePage {
  items: LabScope[];
  total: number;
  page: number;
  pages: number;
}

export interface LabFile {
  id: string;
  /** Relative to the folder every listed file shares. */
  path: string;
  size: number | null;
  modified: string;
  format: string;
  datasets: string[];
  dataset_ids: string[];
}

export interface LabDataset {
  id: string;
  name: string;
  /** Sample, assay, QC, annotations: what the platform says of it. */
  details: { name: string; value: string }[];
}

export interface LabFileListing {
  files: LabFile[];
  max_file_bytes: number;
  max_import_bytes: number;
}

export interface LabImport {
  id: string;
  platform: string;
  scope_kind: LabScopeKind;
  scope_name: string;
  scope_description: string;
  scope_id: string;
  scope_lab: string | null;
  scope_parent: string | null;
  created_at: string;
  web_url: string | null;
  status: 'running' | 'ready' | 'incomplete';
  error: string | null;
  /** The copied files, as the Project Builder opens them. */
  location: string;
  file_count: number;
  copied_count: number;
  failed_count: number;
  unavailable_count: number;
  total_bytes: number;
  /** The scope's lab as a group here, when the user is in it. */
  lab_group: string | null;
  share_with_lab: boolean;
  problems: { path: string; reason: string }[];
}

export interface LabImportChanges {
  new: number;
  changed: number;
  missing: number;
  remaining: number;
  /** New files next to the import's folders: a collection may not match them. */
  outside: number;
}

async function labData<T>(path: string, fallback: string, init?: RequestInit): Promise<T> {
  const res = await authFetch(`${API_BASE}/lab_data/${path}`, init);
  if (!res.ok) await throwHttpDetailError(res, fallback);
  return (await res.json()) as T;
}

function postLabData<T>(
  path: string,
  body: unknown,
  fallback: string,
  signal?: AbortSignal,
): Promise<T> {
  return labData(path, fallback, { method: 'POST', body: JSON.stringify(body), signal });
}

export function listLabPlatforms(): Promise<LabPlatform[]> {
  return labData('platforms', 'Failed to load the platforms');
}

export function browseLabData(
  query: {
    platform: string;
    token: string;
    kind: LabScopeKind;
    /** A name, or the id or address of one record. */
    search: string;
    page: number;
    whose: LabWhose;
    /** Only the studies of this project. */
    project_id: string | null;
  },
  signal?: AbortSignal,
): Promise<LabScopePage> {
  return postLabData('browse', query, 'Failed to read the platform', signal);
}

export function listLabFiles(
  scope: { platform: string; token: string; kind: LabScopeKind; scope_id: string },
  signal?: AbortSignal,
): Promise<LabFileListing> {
  return postLabData('files', scope, 'Failed to list the files', signal);
}

export function listLabDatasets(
  scope: { platform: string; token: string; kind: LabScopeKind; scope_id: string },
  signal?: AbortSignal,
): Promise<LabDataset[]> {
  return postLabData('datasets', scope, 'Failed to read the datasets', signal);
}

export function startLabImport(request: {
  platform: string;
  token: string;
  kind: LabScopeKind;
  scope_id: string;
  file_ids: string[];
}): Promise<LabImport> {
  return postLabData('imports', request, 'Failed to start the import');
}

export function getLabImport(id: string): Promise<LabImport> {
  return labData(`imports/${id}`, 'Failed to follow the import');
}

/** The imports a project was made from; empty for a reader who cannot edit it. */
export function listProjectLabImports(projectId: string): Promise<LabImport[]> {
  return labData(`imports?project_id=${encodeURIComponent(projectId)}`, 'Failed to load the imports');
}

/** The caller's imports no project was made from yet. */
export function listOpenLabImports(): Promise<LabImport[]> {
  return labData('imports', 'Failed to load your imports');
}

export function checkLabImport(id: string, token: string): Promise<LabImportChanges> {
  return postLabData(`imports/${id}/changes`, { token }, 'Failed to look for changes');
}

/** Whether the project made from an import is opened, to read, to the scope's lab. */
export function shareLabImport(id: string, share: boolean): Promise<LabImport> {
  return labData(`imports/${id}/share`, 'Failed to save the choice', {
    method: 'PUT',
    body: JSON.stringify({ share }),
  });
}

async function changeLabConnection(path: string, fallback: string, init: RequestInit) {
  const res = await authFetch(`${API_BASE}/lab_data/connections${path}`, init);
  if (!res.ok) await throwHttpDetailError(res, fallback);
}

/** Keep a token in the profile, encrypted, once the platform accepted it. */
export function saveLabConnection(platform: string, token: string): Promise<void> {
  return changeLabConnection('', 'Failed to save the token', {
    method: 'POST',
    body: JSON.stringify({ platform, token }),
  });
}

export function deleteLabConnection(platform: string): Promise<void> {
  return changeLabConnection(`/${encodeURIComponent(platform)}`, 'Failed to disconnect', {
    method: 'DELETE',
  });
}

/** Copy what is new or changed, and what an earlier copy left. */
export function pullLabImport(id: string, token: string): Promise<LabImport> {
  return postLabData(`imports/${id}/pull`, { token }, 'Failed to pull the files');
}

/** Optional-auth: the bearer goes along when there is one (it is what makes
 *  `version_check` appear for an admin), and the route never answers 401. */
export async function fetchServerInfo(): Promise<ServerInfo> {
  const res = await authFetch(`${API_BASE}/utils/server-info`, { cache: 'no-cache' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load server info');
  return res.json();
}

/** The admin view of the update check: the setting, where it comes from, and
 *  the last result. */
export interface VersionCheckAdmin {
  enabled: boolean;
  /** The env var's value, or null when it is unset. */
  env_enabled: boolean | null;
  /** The admin's stored override, or null when none is set. */
  override: boolean | null;
  locked_by_env: boolean;
  interval_hours: number;
  repository: string;
  current_version: string;
  update_available: boolean;
  latest_version: string | null;
  release_url: string | null;
  published_at: string | null;
  checked_at: string | null;
  last_error: string | null;
}

export async function fetchVersionCheckAdmin(): Promise<VersionCheckAdmin> {
  const res = await authFetch(`${API_BASE}/utils/version-check`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load the version check setting');
  return res.json();
}

/** Turn the update check on or off. A 409 means the env var locks it; the
 *  thrown error carries the server's `detail`. */
export async function updateVersionCheckAdmin(enabled: boolean): Promise<VersionCheckAdmin> {
  const res = await authFetch(`${API_BASE}/utils/version-check`, {
    method: 'PUT',
    body: JSON.stringify({ enabled }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to save the version check setting');
  return res.json();
}

/** Drop the admin's override, so the env default applies again. */
export async function resetVersionCheckAdmin(): Promise<VersionCheckAdmin> {
  const res = await authFetch(`${API_BASE}/utils/version-check`, { method: 'DELETE' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to reset the version check setting');
  return res.json();
}

/** Check GitHub now. A 409 means the check is off; the thrown error carries
 *  the server's `detail`. */
export async function runVersionCheckAdmin(): Promise<VersionCheckAdmin> {
  const res = await authFetch(`${API_BASE}/utils/version-check/run`, { method: 'POST' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to run the version check');
  return res.json();
}

/**
 * Runtime configuration the frontend cannot know at build time.
 *
 * The viewer ships as a static nginx-served bundle, so per-deployment values like
 * the Google Analytics measurement ID cannot be baked into the image — every
 * operator would need their own build. This endpoint supplies them at boot
 * instead. Public and unauthenticated, since it is read before login.
 */
export interface PublicConfigResponse {
  google_analytics?: {
    enabled: boolean;
    tracking_id: string | null;
  };
  /** Instance brand theme (#397), already resolved: derived figure colors
   *  materialised and defaults made explicit, so the client never re-derives
   *  a palette. Empty-ish object on an unbranded deployment. */
  branding?: BrandTheme;
  /** The instance's default chrome style id (set by an admin); null means the
   *  built-in default. Absent on a backend that predates it. */
  default_chrome?: string | null;
  /** Opt-in feedback link for dashboard headers. `url` is a template the SPA
   *  fills with what the reader is looking at ({project}, {dashboard}, {tab},
   *  {url}); absent or disabled on a deployment that set none. */
  feedback?: {
    enabled: boolean;
    url: string | null;
    label: string;
  };
}

let publicConfigSeen: PublicConfigResponse | null = null;
const publicConfigListeners = new Set<(config: PublicConfigResponse) => void>();

/** Calls `callback` with the public config once it has loaded (at once, if it
 *  already has), so a module that loads after the boot fetch still sees it. */
export function onPublicConfig(callback: (config: PublicConfigResponse) => void): () => void {
  publicConfigListeners.add(callback);
  if (publicConfigSeen) callback(publicConfigSeen);
  return () => {
    publicConfigListeners.delete(callback);
  };
}

export async function fetchPublicConfig(): Promise<PublicConfigResponse> {
  try {
    const res = await fetch(`${API_BASE}/utils/public-config`, { cache: 'no-cache' });
    if (!res.ok) return {};
    const config: PublicConfigResponse = await res.json();
    publicConfigSeen = config;
    publicConfigListeners.forEach((listener) => listener(config));
    return config;
  } catch {
    // Optional configuration. An older backend without this route, or a network
    // blip, must not stop the app from starting.
    return {};
  }
}

/** Current user — anonymous-tolerant. Returns null for missing/invalid token. */
export interface CurrentUser {
  id?: string;
  email: string;
  is_admin: boolean;
}

/**
 * Tab CRUD wrappers — mirror the Dash editor's tab-management endpoints.
 * The React editor uses these from EditorApp to back the per-tab "..." menu
 * (Edit / Move up / Move down / Delete) and the trailing "+ Add tab" pill.
 */

export interface UpdateTabPayload {
  title?: string;
  tab_icon?: string;
  tab_icon_color?: string;
  /** Null ungroups the tab; leaving the key out keeps its group. */
  tab_group?: string | null;
  /** Only allowed on main tabs — backend rejects with 400 for child tabs. */
  main_tab_name?: string;
  /** The Guide's settings, for the whole dashboard. Main tabs only. */
  show_guide?: boolean;
  guide_intro?: string;
}

export async function updateTab(
  dashboardId: string,
  payload: UpdateTabPayload,
): Promise<void> {
  const res = await authFetch(`${API_BASE}/dashboards/tab/${dashboardId}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to update tab');
}

export async function deleteTab(dashboardId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/dashboards/tab/${dashboardId}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpError(res, 'Failed to delete tab');
}

export interface TabOrderEntry {
  dashboard_id: string;
  tab_order: number;
}

export async function reorderTabs(
  parentDashboardId: string,
  tabOrders: TabOrderEntry[],
): Promise<void> {
  const res = await authFetch(`${API_BASE}/dashboards/tabs/reorder`, {
    method: 'POST',
    body: JSON.stringify({
      parent_dashboard_id: parentDashboardId,
      tab_orders: tabOrders,
    }),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to reorder tabs');
}

/**
 * Create a new child tab under `parentDashboardId`.
 *
 * Mirrors Dash's `_create_new_tab` (`tab_callbacks.py:1150-1281`):
 *   1. Fetch parent to inherit `permissions` + `project_id`.
 *   2. Count siblings to compute the next `tab_order`.
 *   3. POST a fresh `DashboardData` to `/save/{newDashboardId}` with
 *      `is_main_tab=false` and the modal-supplied icon/color/title.
 *
 * Returns the new dashboard id so the caller can navigate to it.
 */
export async function createTab(
  parentDashboardId: string,
  fields: { title: string; tab_icon?: string; tab_icon_color?: string; tab_group?: string | null },
): Promise<string> {
  const parent = await fetchDashboard(parentDashboardId);
  const siblings = await fetchAllDashboards();
  const childCount = siblings.filter(
    (d) => String(d.parent_dashboard_id ?? '') === String(parentDashboardId),
  ).length;
  const nextOrder = childCount + 1;

  const newId = generateObjectId();

  const payload: Record<string, unknown> = {
    dashboard_id: newId,
    version: 1,
    title: fields.title,
    subtitle: '',
    icon: fields.tab_icon ?? 'mdi:tab',
    icon_color: fields.tab_icon_color ?? 'blue',
    icon_variant: 'filled',
    workflow_system: 'none',
    notes_content: '',
    permissions: (parent as Record<string, unknown>).permissions ?? {},
    // is_public is server-stamped from the parent project on insert.
    last_saved_ts: '',
    project_id: parent.project_id,
    is_main_tab: false,
    parent_dashboard_id: parentDashboardId,
    tab_order: nextOrder,
    tab_icon: fields.tab_icon ?? null,
    tab_icon_color: fields.tab_icon_color ?? null,
    tab_group: fields.tab_group ?? null,
  };

  const res = await authFetch(`${API_BASE}/dashboards/save/${newId}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to create tab');
  return newId;
}

// ---- Builder helpers (component create/edit) ----------------------------
//
// These back the React component-creation stepper and edit page. They wrap
// existing FastAPI endpoints used by the Dash editor; no schema changes.

/** Where a data collection's data came from, recorded by the creating route.
 *  Absent on CLI-made and older collections. `added_at` is naive UTC. */
export interface DataOrigin {
  kind: 'upload' | 'url' | 'folder' | 'run' | 'manifest';
  location?: string | null;
  added_at?: string | null;
}

export interface WorkflowEntry {
  _id: string;
  name?: string;
  workflow_tag?: string;
  engine?: { name?: string } | string;
  data_collections?: Array<{
    _id: string;
    data_collection_tag?: string;
    config?: { type?: string; origin?: DataOrigin | null; [k: string]: unknown };
    [k: string]: unknown;
  }>;
  project_id?: string;
  [k: string]: unknown;
}

/** All workflows accessible to the current user (each carries its DCs).
 *  Mirrors GET /workflows/get_all_workflows. Note: requires a logged-in user;
 *  anonymous sessions get an empty list. */
export async function fetchWorkflowsForUser(): Promise<WorkflowEntry[]> {
  const res = await authFetch(`${API_BASE}/workflows/get_all_workflows`);
  if (!res.ok) return [];
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

/**
 * Fetch the project tied to a dashboard (with embedded workflows + DCs).
 *
 * This is what the Dash stepper uses (`stepper.py:set_workflow_options` →
 * `GET /projects/get/from_dashboard_id/{id}`). Workflows aren't fetched
 * globally — they are project-scoped, so a dashboard's create/edit page must
 * use this endpoint instead of `/workflows/get_all_workflows`.
 *
 * Backend uses `get_user_or_anonymous`, so this works for anonymous sessions
 * on public dashboards too.
 *
 * Normalizes workflow + DC IDs: backends sometimes return `_id`, sometimes
 * `id` after a `from_mongo` round-trip. We coalesce both into `_id` so the
 * React side has one shape.
 */
export async function fetchProjectFromDashboard(
  dashboardId: string,
): Promise<{
  project: { _id: string; workflows: WorkflowEntry[]; [k: string]: unknown };
  delta_locations: Record<string, string>;
}> {
  const res = await authFetch(`${API_BASE}/projects/get/from_dashboard_id/${dashboardId}`);
  if (!res.ok) {
    throw new Error(
      `Failed to fetch project for dashboard ${dashboardId}: ${res.status}`,
    );
  }
  const data = await res.json();
  // Some response paths return `{project, delta_locations}`, some return the
  // project object directly — handle both.
  const projectRaw = (data?.project ?? data) as Record<string, unknown>;
  const deltaLocations = (data?.delta_locations ?? {}) as Record<string, string>;

  const wfsRaw = (projectRaw?.workflows as Array<Record<string, unknown>>) || [];
  const workflows: WorkflowEntry[] = wfsRaw.map((wf) => {
    const wfId = (wf._id ?? wf.id) as string;
    const dcsRaw = (wf.data_collections as Array<Record<string, unknown>>) || [];
    const dcs = dcsRaw.map((dc) => ({
      _id: (dc._id ?? dc.id) as string,
      data_collection_tag: dc.data_collection_tag as string | undefined,
      config: dc.config as Record<string, unknown> | undefined,
      ...dc,
    }));
    return {
      _id: wfId,
      name: wf.name as string | undefined,
      workflow_tag: wf.workflow_tag as string | undefined,
      engine: wf.engine as { name?: string } | string | undefined,
      data_collections: dcs,
      project_id: (projectRaw._id ?? projectRaw.id) as string | undefined,
      ...wf,
    };
  });

  return {
    project: {
      _id: (projectRaw._id ?? projectRaw.id) as string,
      workflows,
      ...projectRaw,
    },
    delta_locations: deltaLocations,
  };
}

export interface DcShapeResponse {
  num_rows?: number;
  num_columns?: number;
  [k: string]: unknown;
}

/** Row/column counts for a delta table — for the step-one preview pane. */
export async function fetchDeltaShape(dcId: string): Promise<DcShapeResponse> {
  const res = await authFetch(`${API_BASE}/deltatables/shape/${dcId}`);
  if (!res.ok) return {};
  return res.json();
}

/** First N rows of a delta table for the data-source preview pane.
 *  Backed by GET /deltatables/preview/{dc_id}?limit=N — capped server-side. */
export interface PreviewResult {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  /** Filtered row count when `filter_applied`, else the full table's. */
  total_rows: number;
  total_columns: number;
  /** True when the server narrowed the frame with dashboard filters. */
  filter_applied?: boolean;
  /** Delta version actually read; null when the current table was read. */
  version?: number | null;
}

export async function fetchDataCollectionPreview(
  dcId: string,
  limit = 100,
  filters: InteractiveFilter[] = [],
  /** Read a historical Delta commit instead of the current table. */
  version?: number | null,
): Promise<PreviewResult> {
  // The filtered POST variant has no version parameter. Refuse the combination
  // rather than return current rows labelled as a past version.
  if (version != null && filters.length > 0) {
    throw new Error('A filtered preview cannot read a historical Delta version');
  }
  // Unfiltered callers keep the existing GET; the POST variant applies the
  // dashboard's active filters server-side so builder previews match what the
  // dashboard's components show (rows AND total_rows are filtered).
  const params = new URLSearchParams({ limit: String(limit) });
  if (version != null) params.set('version', String(version));
  const res =
    filters.length === 0
      ? await authFetch(`${API_BASE}/deltatables/preview/${dcId}?${params.toString()}`)
      : await authFetch(`${API_BASE}/deltatables/preview/${dcId}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ limit, filters }),
        });
  if (!res.ok) {
    throw new Error(`Failed to fetch preview: ${res.status}`);
  }
  return res.json();
}

/** One commit in a data collection's Delta history.
 *
 *  Rows are a merge of two sources, hence the sparse fields: `origin: 'delta'`
 *  is a commit Delta knows about but depictio never recorded (or recorded
 *  before delta_version existed), `'mongo'` is an aggregation whose commit has
 *  aged out of the requested window, `'both'` has the full picture. Callers
 *  should render what is present rather than assuming any field is set.
 *
 *  `by_email` is populated only for project owners, editors and admins. */
export interface DeltaVersionEntry {
  version?: number | null;
  timestamp?: string | null;
  operation?: string | null;
  rows_added?: number | null;
  files_added?: number | null;
  files_removed?: number | null;
  metadata?: Record<string, string>;
  aggregation_version?: number | null;
  aggregation_time?: string | null;
  /** The Delta commit a depictio record was written at, when it recorded one. */
  delta_version?: number | null;
  by_email?: string | null;
  run_id?: string | null;
  trigger?: string | null;
  write_mode?: string | null;
  rows_total?: number | null;
  origin: 'delta' | 'mongo' | 'both';
}

export interface DeltaHistoryResponse {
  delta_table_location: string;
  current_version: number | null;
  /** True when the object store could not be reached and only Mongo's view is
   *  present — the UI says so rather than implying the table has no history. */
  degraded: boolean;
  versions: DeltaVersionEntry[];
  /** True when the history holds more entries than `limit` returned. */
  truncated?: boolean;
}

/** Commit history of a data collection's Delta table, newest first. */
export async function fetchDeltaHistory(
  dcId: string,
  limit = 20,
): Promise<DeltaHistoryResponse> {
  const res = await authFetch(`${API_BASE}/deltatables/history/${dcId}?limit=${limit}`);
  if (!res.ok) {
    throw new Error(`Failed to fetch Delta history: ${res.status}`);
  }
  return res.json();
}

/** Fetch DC config from the data collection registry (not delta specs).
 *  Returns at minimum `config.type` (used to detect MultiQC). */
export async function fetchDataCollectionConfig(
  dcId: string,
): Promise<Record<string, unknown>> {
  const res = await authFetch(`${API_BASE}/datacollections/specs/${dcId}`);
  if (!res.ok) return {};
  return res.json();
}

/** Server-rendered figure preview without persisting metadata.
 *  Used by the live preview pane during edit. */
export interface FigurePreviewRequest {
  metadata: Record<string, unknown>;
  filters?: InteractiveFilter[];
  theme?: 'light' | 'dark';
  /** Owning dashboard — lets the server fold the dashboard's `brand_theme`
   *  figure defaults, its `category_colors` and its sections' figure style into
   *  the preview so it matches the saved render. */
  dashboard_id?: string;
  /** Style override, as on `renderFigure`. */
  style?: FigureStyleRequest;
}

export async function previewFigure(
  body: FigurePreviewRequest,
): Promise<FigureResponse> {
  const res = await authFetch(`${API_BASE}/figure/preview`, {
    method: 'POST',
    body: JSON.stringify({
      filters: [],
      theme: 'light',
      ...body,
    }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Preview failed');
  return res.json();
}

/** Render a MultiQC plot from in-flight builder metadata (no save needed).
 *  Mirrors POST /api/v1/multiqc/preview — same Plotly figure shape that
 *  /dashboards/render_multiqc/{id}/{cid} returns. */
export interface MultiQCPreviewRequest {
  dc_id: string;
  module: string;
  plot: string;
  dataset?: string | null;
  theme?: 'light' | 'dark';
}

export async function previewMultiQC(
  body: MultiQCPreviewRequest,
): Promise<FigureResponse> {
  const res = await authFetch(`${API_BASE}/multiqc/preview`, {
    method: 'POST',
    body: JSON.stringify({ theme: 'light', ...body }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'MultiQC preview failed');
  return res.json();
}

/** Cascading module → plot → dataset options for a MultiQC DC.
 *  Mirrors GET /api/v1/multiqc/builder_options — the same shape consumed by
 *  the Component Designer's MultiQCBuilder, lifted here for reuse by the
 *  Project Data Manager's inline DC viewer preview. */
export interface MultiQCBuilderOptions {
  modules: string[];
  plots: Record<string, string[]>;
  datasets: Record<string, string[]>;
  s3_locations: string[];
  general_stats?: Array<{ module: string; plot: string }>;
}

/** One builder-options request per collection for a page: every MultiQC tile
 *  of a dashboard asks it for its plot's datasets. A failure is not kept. */
const builderOptionsByDc = new Map<string, Promise<MultiQCBuilderOptions>>();
export function fetchMultiQCBuilderOptionsShared(dcId: string): Promise<MultiQCBuilderOptions> {
  let pending = builderOptionsByDc.get(dcId);
  if (!pending) {
    pending = fetchMultiQCBuilderOptions(dcId);
    pending.catch(() => builderOptionsByDc.delete(dcId));
    builderOptionsByDc.set(dcId, pending);
  }
  return pending;
}

export async function fetchMultiQCBuilderOptions(
  dcId: string,
): Promise<MultiQCBuilderOptions> {
  const res = await authFetch(`${API_BASE}/multiqc/builder_options?data_collection_id=${dcId}`);
  if (!res.ok) {
    throw new Error(`Failed to fetch MultiQC options: ${res.status}`);
  }
  return res.json();
}

/** Wraps figure_component/code_mode.py:analyze_constrained_code so the React
 *  builder can validate code mode and round-trip params↔code on mode switch. */
export interface CodeAnalysis {
  is_valid: boolean;
  error?: string | null;
  visu_type?: string | null;
  dict_kwargs?: Record<string, unknown>;
  warnings?: string[];
}

export async function analyzeFigureCode(
  code: string,
  visuTypeHint?: string,
): Promise<CodeAnalysis> {
  const res = await authFetch(`${API_BASE}/figure/analyze_code`, {
    method: 'POST',
    body: JSON.stringify({ code, visu_type: visuTypeHint }),
  });
  if (!res.ok) {
    return { is_valid: false, error: `Analyze failed: ${res.status}` };
  }
  return res.json();
}

export type FigureParameterType =
  | 'string'
  | 'integer'
  | 'float'
  | 'boolean'
  | 'column'
  | 'select'
  | 'multi_select'
  | 'color'
  | 'range';

export type FigureParameterCategory = 'core' | 'common' | 'specific' | 'advanced';

export type FigureVisualizationGroup =
  | 'core'
  | 'advanced'
  | '3d'
  | 'geographic'
  | 'clustering'
  | 'specialized';

export interface FigureParameterSpec {
  name: string;
  type: FigureParameterType;
  category: FigureParameterCategory;
  label: string;
  description: string;
  default: unknown;
  required: boolean;
  options: Array<string | number> | null;
  min_value: number | null;
  max_value: number | null;
  depends_on: string[] | null;
}

export interface FigureVisualizationDefinition {
  name: string;
  function_name: string;
  label: string;
  description: string;
  parameters: FigureParameterSpec[];
  icon: string;
  group: FigureVisualizationGroup;
}

/** Lightweight summary returned by `GET /figure/visualizations`. The figure
 *  builder dropdown uses this to populate the list at runtime so the React
 *  side stays in sync with the Python registry without a hardcoded mirror. */
export interface FigureVisualizationSummary {
  name: string;
  label: string;
  description: string;
  icon: string;
  group: FigureVisualizationGroup;
}

/** Mirror of figure_component.definitions.get_visualization_definition.
 *  Lets the React builder render the parameter accordion (Core / Common /
 *  Specific / Advanced) without duplicating the spec on the client. */
export async function fetchFigureParameterDiscovery(
  vizType: string,
): Promise<FigureVisualizationDefinition> {
  const res = await authFetch(
    `${API_BASE}/figure/parameter-discovery/${encodeURIComponent(vizType)}`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Parameter discovery failed');
  return res.json();
}

/** Fetch the full curated list of visualization types with display metadata.
 *  Matches `GET /figure/visualizations`. */
export async function fetchFigureVisualizationList(): Promise<
  FigureVisualizationSummary[]
> {
  const res = await authFetch(`${API_BASE}/figure/visualizations`);
  if (!res.ok) await throwHttpDetailError(res, 'Visualization list failed');
  return res.json();
}

/**
 * Save (create or update) a single component's metadata into a dashboard.
 * Mirrors save_card_to_dashboard / save_figure_to_dashboard pattern from
 * depictio/dash/modules/*\/callbacks/save_utils.py: GET dashboard → replace
 * (or append) entry by `index` → POST full DashboardData back.
 *
 * Also auto-appends a layout entry for new components when `appendLayout` is
 * truthy: interactive → left panel, otherwise → right panel. The new entry
 * stacks under the existing layout (y = max bottom). The caller can override
 * by passing an explicit { x, y, w, h } object.
 */
export interface SaveComponentOptions {
  appendLayout?:
    | boolean
    | { panel: 'left' | 'right'; x?: number; y?: number; w?: number; h?: number };
}

/** Grid geometry a dashboard box is measured in — the values `DashboardGrid`
 *  passes react-grid-layout. Exported so a consumer that has to render one
 *  component OUTSIDE a grid (a builder preview, Tool Studio's render list) can
 *  give it the size it will actually have on a dashboard, instead of guessing a
 *  pixel height. */
export const GRID_COLS = 8;
export const GRID_ROW_HEIGHT = 100;
export const GRID_ROW_GAP = 12;

/** Pixel height of a box `h` rows tall, gaps included. */
export function gridBoxHeight(h: number): number {
  return h * GRID_ROW_HEIGHT + Math.max(0, h - 1) * GRID_ROW_GAP;
}

/** Default grid box for a freshly-created component, in `DashboardGrid` units
 *  (`cols=8`, `rowHeight=100`, `margin=[12, 12]` at the lg breakpoint). Sizes
 *  track the seeded dashboards under
 *  depictio/projects/<project>/.db_seeds/dashboard*.json — small KPI tiles for
 *  cards, full-width tables, medium plots elsewhere.
 *
 *  Exported because the catalog preview frames its iframe to the same box — a
 *  preview that fills whatever space it is given tells you nothing about how a
 *  card will actually look on the dashboard. */
export function defaultLayoutForType(
  componentType: string,
  panel: 'left' | 'right',
  y: number,
): { x: number; y: number; w: number; h: number } {
  if (panel === 'left') {
    // left panel cols=1; interactives are stacked vertically.
    return { x: 0, y, w: 1, h: 2 };
  }
  // right panel cols=8.
  switch (componentType) {
    case 'card':
      return { x: 0, y, w: 2, h: 2 };
    case 'figure':
      return { x: 0, y, w: 4, h: 5 };
    case 'advanced_viz':
      // Phylogenies, heatmaps, oncoplots and ordinations carry axis labels and
      // a legend that a half-width box crushes. The seeded dashboards give them
      // w8 h8 in 43 of 58 placements, against w4 h4 in 2; the type had no case
      // here and fell to the generic default, which is the small one.
      return { x: 0, y, w: 8, h: 8 };
    case 'multiqc':
      return { x: 0, y, w: 4, h: 5 };
    case 'table':
      return { x: 0, y, w: 8, h: 5 };
    case 'image':
      return { x: 0, y, w: 4, h: 4 };
    case 'map':
      return { x: 0, y, w: 4, h: 4 };
    case 'jbrowse':
      // A genome browser needs the width for the locus and the height for a
      // few stacked tracks.
      return { x: 0, y, w: 8, h: 8 };
    case 'text':
      // Section heading / banner — wide and short.
      return { x: 0, y, w: 8, h: 3 };
    default:
      return { x: 0, y, w: 4, h: 4 };
  }
}

export async function upsertComponent(
  dashboardId: string,
  metadata: StoredMetadata,
  opts: SaveComponentOptions = {},
): Promise<void> {
  const dashboard = await fetchDashboard(dashboardId);
  const existing = (dashboard.stored_metadata || []) as StoredMetadata[];
  const idx = existing.findIndex((m) => String(m.index) === String(metadata.index));
  const isNew = idx === -1;
  const next: StoredMetadata[] = isNew
    ? [...existing, metadata]
    : existing.map((m, i) => (i === idx ? metadata : m));

  const payload: DashboardData = { ...dashboard, stored_metadata: next };

  if (isNew && opts.appendLayout) {
    const panel: 'left' | 'right' =
      typeof opts.appendLayout === 'object'
        ? opts.appendLayout.panel
        : metadata.component_type === 'interactive'
        ? 'left'
        : 'right';
    const layoutKey =
      panel === 'left' ? 'left_panel_layout_data' : 'right_panel_layout_data';
    const current = (payload[layoutKey] as Array<Record<string, unknown>>) || [];
    const nextY = current.reduce((acc, it) => {
      const y = Number((it as { y?: number }).y ?? 0);
      const h = Number((it as { h?: number }).h ?? 0);
      return Math.max(acc, y + h);
    }, 0);
    // Per-type sizes match the seeded dashboards (right panel cols=8, left
    // panel cols=1). Cards are small KPIs; figures/tables/maps need room.
    const defaultBox = defaultLayoutForType(
      String(metadata.component_type || ''),
      panel,
      nextY,
    );
    const explicit: { x?: number; y?: number; w?: number; h?: number } =
      typeof opts.appendLayout === 'object' ? opts.appendLayout : {};
    payload[layoutKey] = [
      ...current,
      {
        i: `box-${metadata.index}`,
        x: explicit.x ?? defaultBox.x,
        y: explicit.y ?? defaultBox.y,
        w: explicit.w ?? defaultBox.w,
        h: explicit.h ?? defaultBox.h,
      },
    ];
  }

  const res = await authFetch(`${API_BASE}/dashboards/save/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to save component');
}

/**
 * Save the `notes_content` field on a dashboard. Mirrors the GET → mutate →
 * POST round-trip used by `upsertComponent`, so concurrent edits to layout or
 * components from elsewhere on the page have a small race window where the
 * last writer wins. Acceptable for this lightweight feature.
 */
export async function saveDashboardNotes(
  dashboardId: string,
  notesContent: string,
): Promise<void> {
  const dashboard = await fetchDashboard(dashboardId);
  const payload: DashboardData = { ...dashboard, notes_content: notesContent };
  const res = await authFetch(`${API_BASE}/dashboards/save/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to save dashboard notes');
}

// ---- Instance branding (admin panel) --------------------------------------

/** Admin view of the three branding layers.
 *
 *  `overrides` is what the admin explicitly set (the form's value),
 *  `env_defaults` what the deployment's DEPICTIO_BRANDING_* vars provide (the
 *  form's placeholders), and `effective` the resolved result the rest of the
 *  app sees — derived figure colors included. */
export interface AdminBrandingState {
  overrides: BrandTheme;
  /** The instance's default chrome style id, or null for the built-in one.
   *  Saved apart from the brand theme (see `updateInstanceLook`). */
  default_chrome?: string | null;
  env_defaults: BrandTheme;
  effective: BrandTheme;
}

/** A named starting palette offered by the Branding panel. */
export interface BrandPreset {
  id: string;
  label: string;
  /** What applying it writes into the form. */
  theme: BrandTheme;
  /** The same theme resolved, so the picker can show real swatches. */
  preview: BrandTheme;
}

export async function fetchBrandingAdmin(): Promise<AdminBrandingState> {
  const res = await authFetch(`${API_BASE}/utils/branding`);
  if (!res.ok) await throwHttpError(res, 'Failed to load branding settings');
  return res.json();
}

/** Replace the override set — omitted/null fields fall back to env defaults. */
export async function updateBrandingAdmin(theme: BrandTheme): Promise<AdminBrandingState> {
  const res = await authFetch(`${API_BASE}/utils/branding`, {
    method: 'PUT',
    body: JSON.stringify(theme),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to save branding settings');
  return res.json();
}

/** Set the instance's default chrome style (null = the built-in default). */
export async function updateInstanceLook(
  defaultChrome: string | null,
): Promise<AdminBrandingState> {
  const res = await authFetch(`${API_BASE}/utils/branding/look`, {
    method: 'PUT',
    body: JSON.stringify({ default_chrome: defaultChrome }),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to save the default look');
  return res.json();
}

export async function resetBrandingAdmin(): Promise<AdminBrandingState> {
  const res = await authFetch(`${API_BASE}/utils/branding`, { method: 'DELETE' });
  if (!res.ok) await throwHttpError(res, 'Failed to reset branding settings');
  return res.json();
}

/** Resolve a draft theme (derive its figure colors, make defaults explicit)
 *  without saving it.
 *
 *  The derivation lives server-side so the two ends can't drift, so a live
 *  preview of an unsaved draft has to ask for it. Cheap and pure — debounce
 *  it, don't cache it. */
export async function resolveBrandTheme(theme: BrandTheme): Promise<BrandTheme> {
  const res = await authFetch(`${API_BASE}/utils/branding/resolve`, {
    method: 'POST',
    body: JSON.stringify(theme),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to resolve brand theme');
  return res.json();
}

/** The shipped brand presets. Public, like the login page's branding. */
export async function fetchBrandPresets(): Promise<BrandPreset[]> {
  try {
    const res = await fetch(`${API_BASE}/utils/branding/presets`, { cache: 'no-cache' });
    if (!res.ok) return [];
    const data = (await res.json()) as { presets?: BrandPreset[] };
    return data.presets ?? [];
  } catch {
    // Presets are a convenience: an older backend without the route must not
    // break the panel, the pickers still work.
    return [];
  }
}

/** Upload an instance logo variant; the server stores it under
 *  /static/branding/ and points the matching override at it. */
export async function uploadBrandingLogo(
  variant: 'light' | 'dark',
  file: File,
): Promise<AdminBrandingState> {
  const form = new FormData();
  form.append('file', file);
  const res = await authFetch(`${API_BASE}/utils/branding/logo/${variant}`, {
    method: 'POST',
    body: form,
  });
  if (!res.ok) await throwHttpError(res, 'Failed to upload branding logo');
  return res.json();
}

// ---- Per-dashboard appearance ----------------------------------------------

/** Replace a dashboard's brand override.
 *
 *  A targeted PATCH rather than the full-document `/save`: appearance edits
 *  and an in-flight layout save would otherwise be last-writer-wins against
 *  each other. An empty theme clears the override. */
export async function updateDashboardAppearance(
  dashboardId: string,
  theme: BrandTheme | null,
): Promise<BrandTheme | null> {
  const res = await authFetch(`${API_BASE}/dashboards/appearance/${dashboardId}`, {
    method: 'PATCH',
    body: JSON.stringify(theme ?? {}),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to save dashboard appearance');
  const data = (await res.json()) as { brand_theme: BrandTheme | null };
  return data.brand_theme;
}

/** Upload a dashboard logo image. The server stores the file, stamps it on the
 *  dashboard's brand theme (ownership-checked) and returns the cache-busted
 *  URL. */
export async function uploadDashboardLogo(dashboardId: string, file: File): Promise<string> {
  const form = new FormData();
  form.append('file', file);
  const res = await authFetch(`${API_BASE}/dashboards/upload_logo/${dashboardId}`, {
    method: 'POST',
    body: form,
  });
  if (!res.ok) await throwHttpError(res, 'Failed to upload dashboard logo');
  const data = (await res.json()) as { logo_url: string };
  return data.logo_url;
}

// ---- Per-user dashboard filter state -------------------------------------
//
// Server-side twin of the localStorage filter persistence: one document per
// (user, dashboard) so a returning user gets their filters back on any
// browser. Best-effort by design — every failure path degrades to "no server
// state" and must never break the viewer. In public/anonymous mode the server
// answers `persisted: false` and stores nothing (the anonymous account is
// shared), so localStorage is the only layer for those visitors.

export interface DashboardFilterStateResponse {
  filters: InteractiveFilter[];
  enabled: boolean;
  updated_at: string | null;
  persisted: boolean;
}

export async function fetchDashboardFilterState(
  dashboardId: string,
): Promise<DashboardFilterStateResponse | null> {
  try {
    const res = await authFetch(`${API_BASE}/dashboards/filter_state/${dashboardId}`);
    if (!res.ok) return null;
    return (await res.json()) as DashboardFilterStateResponse;
  } catch {
    return null;
  }
}

export async function saveDashboardFilterState(
  dashboardId: string,
  filters: InteractiveFilter[],
  enabled: boolean,
  opts?: { keepalive?: boolean },
): Promise<{ persisted: boolean }> {
  try {
    const res = await authFetch(`${API_BASE}/dashboards/filter_state/${dashboardId}`, {
      method: 'PUT',
      body: JSON.stringify({ filters, enabled }),
      // `keepalive` lets the pagehide flush outlive the page — tab switches
      // are full navigations here.
      ...(opts?.keepalive ? { keepalive: true } : {}),
    });
    if (!res.ok) return { persisted: false };
    return (await res.json()) as { persisted: boolean };
  } catch {
    return { persisted: false };
  }
}

export async function deleteDashboardFilterState(dashboardId: string): Promise<void> {
  try {
    await authFetch(`${API_BASE}/dashboards/filter_state/${dashboardId}`, {
      method: 'DELETE',
    });
  } catch {
    // Best-effort cleanup only.
  }
}

// ---- Per-user session annotations -----------------------------------------
//
// One document per (user, dashboard family). Unlike filter state a failure is
// reported, not swallowed: the panel keeps its state and warns rather than let
// a reader believe their labels were kept. A temporary or anonymous account is
// refused (403) outside single-user mode and keeps its labels in the browser.

export type AnnotationsLoad =
  | { ok: true; annotations: DashboardAnnotations | null }
  | { ok: false; status: number; detail: string | null };

export async function fetchDashboardAnnotations(dashboardId: string): Promise<AnnotationsLoad> {
  try {
    const res = await authFetch(`${API_BASE}/dashboards/annotations/${dashboardId}`);
    if (!res.ok) return { ok: false, status: res.status, detail: await readErrorDetail(res) };
    const body = (await res.json()) as { annotations: unknown };
    return { ok: true, annotations: parseAnnotations(body.annotations) };
  } catch {
    return { ok: false, status: 0, detail: null };
  }
}

/** A project table, and whether a reader can put labels on it
 *  (`GET /dashboards/annotations/{id}/tables`). */
export interface AnnotationTable {
  dc_id: string;
  tag: string;
  workflow_name: string | null;
  /** The link source columns labels may be keyed on, first one by default. */
  key_columns: string[];
  /** How many collections this table's labels reach through links. */
  link_targets?: number;
  row_count: number | null;
  eligible: boolean;
  code: string | null;
  reason: string | null;
}

export type AnnotationTablesLoad =
  | {
      ok: true;
      tables: AnnotationTable[];
      /** Label columns shared on the dashboard (as `versionId` held them, when given). */
      shared: AnnotationColumn[];
      /** Whether the caller may change the shared labels (never on a past version). */
      canShare: boolean;
    }
  | { ok: false; status: number; detail: string | null };

export async function fetchAnnotationTables(
  dashboardId: string,
  versionId?: string | null,
): Promise<AnnotationTablesLoad> {
  try {
    const query = versionId ? `?version_id=${encodeURIComponent(versionId)}` : '';
    const res = await authFetch(`${API_BASE}/dashboards/annotations/${dashboardId}/tables${query}`);
    if (!res.ok) return { ok: false, status: res.status, detail: await readErrorDetail(res) };
    const body = (await res.json()) as {
      tables: AnnotationTable[];
      shared?: unknown;
      can_share?: boolean;
    };
    return {
      ok: true,
      tables: body.tables ?? [],
      shared: parseSharedColumns(body.shared ?? []),
      canShare: body.can_share === true,
    };
  } catch {
    return { ok: false, status: 0, detail: null };
  }
}

export type SharedLabelsSave =
  | { ok: true; shared: AnnotationColumn[] }
  | { ok: false; status: number; detail: string | null };

/** Replace the label columns shared on a dashboard. */
export async function saveSharedLabels(
  dashboardId: string,
  columns: AnnotationColumn[],
): Promise<SharedLabelsSave> {
  try {
    const body = {
      columns: columns.map((c) => ({
        id: c.id,
        name: c.name,
        dcId: c.dcId,
        keyColumn: c.keyColumn,
        values: c.values,
      })),
    };
    const res = await authFetch(`${API_BASE}/dashboards/annotations/${dashboardId}/shared`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) return { ok: false, status: res.status, detail: await readErrorDetail(res) };
    const out = (await res.json()) as { shared?: unknown };
    return { ok: true, shared: parseSharedColumns(out.shared ?? []) };
  } catch {
    return { ok: false, status: 0, detail: null };
  }
}

export type AnnotationsSave = { ok: true } | { ok: false; status: number; detail: string | null };

export async function saveDashboardAnnotations(
  dashboardId: string,
  annotations: DashboardAnnotations | null,
  opts?: { keepalive?: boolean },
): Promise<AnnotationsSave> {
  try {
    const url = `${API_BASE}/dashboards/annotations/${dashboardId}`;
    // `keepalive` lets a save started on pagehide outlive the page (tab
    // switches are full navigations). Browsers cap such a body at 64 KB, so a
    // large set can still be lost there; the debounced save is the real path.
    const keep = opts?.keepalive ? { keepalive: true } : {};
    const res =
      // A set with no column of the reader's own still holds their choice of
      // a shared column to compare by; only an empty one is deleted.
      annotations === null || (annotations.columns.length === 0 && !annotations.activeColumnId)
        ? await authFetch(url, { method: 'DELETE', ...keep })
        : await authFetch(url, { method: 'PUT', body: JSON.stringify(annotations), ...keep });
    if (!res.ok) return { ok: false, status: res.status, detail: await readErrorDetail(res) };
    return { ok: true };
  } catch {
    return { ok: false, status: 0, detail: null };
  }
}

export async function fetchCurrentUser(): Promise<CurrentUser | null> {
  const res = await authFetch(`${API_BASE}/auth/me/optional`);
  if (!res.ok) return null;
  // Endpoint returns `{auth_mode, user: {id, email, is_admin}, ...}`. Older
  // shape (flat user object) is tolerated for forward/backward compat.
  const data = (await res.json()) as
    | {
        auth_mode?: string;
        user?: { id?: string; email?: string; is_admin?: boolean } | null;
        id?: string;
        email?: string;
        is_admin?: boolean;
      }
    | null;
  if (!data) return null;
  const u = data.user ?? (data.email ? { id: data.id, email: data.email, is_admin: data.is_admin } : null);
  if (!u || !u.email) return null;
  return { id: u.id, email: u.email, is_admin: Boolean(u.is_admin) };
}

// ---- Auth helpers (React /auth page) ------------------------------------
//
// Thin wrappers around the FastAPI auth endpoints. These back the React
// /auth route — login form, register form, public-mode modal, and the
// OpenID Connect sign-in buttons. The returned session payloads are written
// into localStorage[`local-store`] by `persistSession`.

/** An enabled OpenID Connect provider, as listed in /auth/me/optional. */
export interface SsoProvider {
  /** URL-safe provider id (`[a-z0-9][a-z0-9_-]*`). */
  id: string;
  /** Button text, e.g. "Sign in with SSO". */
  label: string;
}

/** Auth mode + flags returned by /auth/me/optional. */
export type AuthMode = 'standard' | 'single_user' | 'unauthenticated';

export interface AuthStatusResponse {
  auth_mode: AuthMode;
  user: {
    id: string;
    email: string;
    is_admin: boolean;
    /** Naive-UTC ISO stamp of the user's profile picture, null when they have
     *  none. Changes on every replacement, so it doubles as the cache key.
     *  Older backends omit it, which reads as "no picture". */
    avatar_updated_at?: string | null;
    /** Where the picture came from. `provider` names the identity provider
     *  (`google`, ...) when `avatar_source` is `provider`. */
    avatar_source?: 'upload' | 'provider' | null;
    avatar_provider?: string | null;
    /** A public-mode guest: a temporary account that expires. Older backends
     *  omit it, which reads as "not a guest". */
    is_temporary?: boolean;
    /** An admin created the account with a password the person did not
     *  choose. The SPA sends them to their profile to replace it. Older
     *  backends omit it, which reads as "no". */
    must_change_password?: boolean;
    /** Someone chose this account's credentials. In single-user mode, false
     *  means the default admin still has its random password and the SPA
     *  offers to set one. Older backends omit it, which reads as "no". */
    credentials_claimed?: boolean;
  } | null;
  is_public_mode: boolean;
  is_single_user_mode: boolean;
  /** Demo mode (public mode + onboarding tooltips). Older backends omit this
   *  field — treat absent as `false`. */
  is_demo_mode?: boolean;
  /** Unauthenticated mode — anonymous users get a session, can upgrade to
   *  temporary. Older backends omit this — treat absent as `false`. */
  unauthenticated_mode?: boolean;
  /** Self-service registration is disabled — hide the Register UI and only
   *  allow pre-provisioned accounts to log in. Older backends omit this —
   *  treat absent as `false`. */
  registration_disabled?: boolean;
  /** Email + password sign-in is disabled — hide the credentials form and
   *  leave single sign-on as the only way in. Already accounts for whether
   *  an OpenID Connect provider is actually configured. Older backends omit this — treat
   *  absent as `false`. */
  password_login_disabled?: boolean;
  /** Public mode is gated by a shared access code — do not auto-mint a
   *  temporary session, ask for the code first. Older backends omit this —
   *  treat absent as `false`. */
  public_access_code_required?: boolean;
  /** Public mode: offer guests an "Admin sign-in" link to the password form,
   *  even without a single sign-on provider. Older backends omit this — treat
   *  absent as `false`. */
  public_admin_sign_in?: boolean;
  /** Enabled OpenID Connect providers, in display order. Older backends omit
   *  this — treat absent as `[]`. */
  sso_providers?: SsoProvider[];
  /** Development mode (DEPICTIO_DEV_MODE). Suppresses the walkthrough. */
  is_dev_mode?: boolean;
  /** Explicit walkthrough kill switch (DEPICTIO_WALKTHROUGH_DISABLED). */
  walkthrough_disabled?: boolean;
  /** Realtime events (DEPICTIO_EVENTS_ENABLED): false means the server has no
   *  WebSocket route. Older backends omit it — treat absent as "try". */
  events_enabled?: boolean;
  /** TTL of a temporary public-mode user. */
  temporary_user_expiry_hours?: number;
  /** Sub-hour component of the temporary-user TTL. */
  temporary_user_expiry_minutes?: number;
  /** Component inspector feature flag. Older backends omit this — treat absent
   *  as `false`, which keeps the inspect action off everywhere. */
  inspector_enabled?: boolean;
  /** Which view /dashboards opens in for someone who never picked one
   *  (`DEPICTIO_VIEWER_DASHBOARDS_DEFAULT_VIEW`). Older backends omit it, and
   *  the listing then keeps its own built-in default. */
  dashboards_default_view?: string;
  /** The server may read run folders from its own disk (single-user mode with
   *  allowed local folders), so the "From a run folder" tab accepts a local
   *  path and offers a folder browser. No path is ever sent here. Older
   *  backends omit it: treat absent as `false`. */
  local_data_roots_enabled?: boolean;
  /** The server may browse S3 locations an administrator listed for reading
   *  run folders, so the run tab's folder browser offers an S3 side. No
   *  bucket name is ever sent here. Older backends omit it: treat absent as
   *  `false`. */
  remote_browse_enabled?: boolean;
  /** The component export API answers (`DEPICTIO_FASTAPI_EMBED_ENABLED`), so
   *  every tile offers "Export / embed". Older backends omit it: treat absent
   *  as `false`. */
  embed_enabled?: boolean;
  code_figures_locked?: boolean;
  /** At least one site may frame an embed (a non-empty
   *  `DEPICTIO_FASTAPI_EMBED_ALLOWED_ORIGINS`). The origins themselves are not
   *  sent. False means an `<iframe>` of an embed is refused by its own CSP. */
  embed_framing_enabled?: boolean;
  /** Internal read-only access (#1526), for this client: `available` when the
   *  request came from an allowed internal network and some project is open to
   *  it; `exports` when such a visitor may also export. Older backends omit
   *  it: treat absent as unavailable. */
  internal_readonly?: {
    available: boolean;
    exports: boolean;
    /** `internal`: from an allowed internal network (#1526); `public`: the
     *  instance opens its "Public" projects to everyone. */
    scope?: 'internal' | 'public' | null;
  };
}

/** Session payload persisted to localStorage['local-store'] on successful auth.
 *  Mirrors the dict shape returned by the backend's session endpoints
 *  (_create_temporary_user_session, _get_anonymous_user_session) and the
 *  shape the Dash app writes itself.
 */
export interface SessionPayload {
  logged_in: true;
  email: string;
  user_id: string;
  access_token: string;
  refresh_token: string;
  expire_datetime: string;
  refresh_expire_datetime: string;
  name?: string | null;
  token_lifetime?: string;
  token_type?: string;
  is_temporary?: boolean;
  is_anonymous?: boolean;
  expiration_time?: string | null;
}

/** Fetch the auth state + mode flags. Drives which UI the /auth page renders.
 *
 * Deliberately NOT routed through `authFetch`. This endpoint answers a
 * question — "is the stored credential currently good?" — and `authFetch`
 * would answer it by *making* it good: it refreshes a near-expiry or absent
 * expiry token before sending, so the probe reports a healthy session it
 * created itself.
 *
 * That is wrong everywhere, but it actively breaks logout. Signing out only
 * clears the client's copy of the token; the refresh token stays valid
 * server-side for 7 days. `/auth` then mounts, calls this to decide what to
 * render, mints a fresh access token off that still-live refresh token, sees a
 * logged-in user, and redirects straight back to `/dashboards`.
 *
 * Sending the stored bearer as-is gives the honest answer: the backend
 * resolves the user when the token is genuinely live and returns
 * `user: null` when it is not. Expiry recovery belongs to the requests that
 * actually need a working credential, and they go through `authFetch`.
 */
export async function fetchAuthStatus(): Promise<AuthStatusResponse> {
  const session = readStoredSession();
  const token = typeof session?.access_token === 'string' ? session.access_token : null;
  const res = await fetch(`${API_BASE}/auth/me/optional`, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  if (!res.ok) {
    return {
      auth_mode: 'standard',
      user: null,
      is_public_mode: false,
      is_single_user_mode: false,
      sso_providers: [],
    };
  }
  return (await res.json()) as AuthStatusResponse;
}

/** Login a user. Returns a session payload ready to persist to local-store.
 *  Throws Error("invalid_credentials") on 401 so callers can show a generic
 *  message without leaking which field was wrong.
 */
export async function loginUser(email: string, password: string): Promise<SessionPayload> {
  const body = new URLSearchParams();
  body.set('username', email);
  body.set('password', password);

  const res = await fetch(`${API_BASE}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: body.toString(),
  });
  if (res.status === 401) throw new Error('invalid_credentials');
  if (!res.ok) await throwHttpError(res, 'Login failed');
  const token = (await res.json()) as {
    access_token: string;
    refresh_token: string;
    expire_datetime: string;
    refresh_expire_datetime: string;
    user_id: string;
    name?: string;
    token_lifetime?: string;
    token_type?: string;
  };
  return {
    logged_in: true,
    email,
    user_id: String(token.user_id),
    access_token: token.access_token,
    refresh_token: token.refresh_token,
    expire_datetime: token.expire_datetime,
    refresh_expire_datetime: token.refresh_expire_datetime,
    name: token.name ?? null,
    token_lifetime: token.token_lifetime,
    token_type: token.token_type ?? 'bearer',
  };
}

/** Register a new user. The backend returns success/message/user; this helper
 *  surfaces the message verbatim (e.g. "Email already registered") so the
 *  form can render it directly.
 */
export interface RegisterResult {
  success: boolean;
  message?: string;
}

export async function registerUser(email: string, password: string): Promise<RegisterResult> {
  const res = await fetch(`${API_BASE}/auth/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password, is_admin: false }),
  });
  if (!res.ok) {
    let detail = `Registration failed: ${res.status}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = String(body.detail);
    } catch {
      // ignore non-JSON
    }
    return { success: false, message: detail };
  }
  const body = (await res.json()) as { success?: boolean; message?: string };
  return { success: Boolean(body.success), message: body.message };
}

/** Public-mode "Continue as temporary user" — the React modal calls this.
 *
 *  `accessCode` is the shared secret a protected public deployment asks for
 *  (`DEPICTIO_AUTH_PUBLIC_ACCESS_CODE`). Omit it on an open one; the server
 *  rejects a missing or wrong code with 403 either way, so this is a
 *  convenience for the form rather than the check itself. */
export async function createTemporaryUser(accessCode?: string): Promise<SessionPayload> {
  const res = await fetch(`${API_BASE}/auth/public/create_temporary_user`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(accessCode ? { access_code: accessCode } : {}),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to create temporary user');
  return (await res.json()) as SessionPayload;
}

/** Single-user / public-mode anonymous session for auto-redirects. */
export async function getAnonymousSession(): Promise<SessionPayload> {
  const res = await fetch(`${API_BASE}/auth/public/get_anonymous_user_session`);
  if (!res.ok) await throwHttpError(res, 'Failed to fetch anonymous session');
  return (await res.json()) as SessionPayload;
}

/** URL starting the OpenID Connect login for one provider. Use as a full-page
 *  navigation (window.location.assign), NOT a fetch — the backend 302s to the
 *  identity provider. `next` must be a same-origin path; the backend
 *  re-validates it. */
export function oidcLoginUrl(providerId: string, next: string = '/dashboards'): string {
  return `${API_BASE}/auth/oidc/${encodeURIComponent(providerId)}/login?next=${encodeURIComponent(next)}`;
}

/** URL of a provider's API callback, with the identity provider's query string
 *  (`?code=..&state=..`) carried over verbatim. Full-page navigation only: the
 *  legacy `/auth/google/callback` viewer route forwards the browser here. */
export function oidcCallbackUrl(providerId: string, search: string = ''): string {
  const query = search && !search.startsWith('?') ? `?${search}` : search;
  return `${API_BASE}/auth/oidc/${encodeURIComponent(providerId)}/callback${query}`;
}

/** Redeem a single-use magic-link ticket for a browser session.
 *
 *  The opaque ticket arrives in the login URL (fragment); this exchanges it
 *  server-side — where it is burned so it can never be replayed — for a real
 *  session ready to persist. Throws on an invalid/expired/used ticket. */
export async function exchangeMagicToken(ticket: string): Promise<SessionPayload> {
  const res = await fetch(`${API_BASE}/auth/magic/exchange`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ticket }),
  });
  if (!res.ok) await throwHttpError(res, 'Magic link is invalid or has expired');
  return (await res.json()) as SessionPayload;
}

/** Persist a session payload to localStorage under the same key Dash uses. */
export function persistSession(session: SessionPayload): void {
  try {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
  } catch (err) {
    console.error('Failed to persist auth session:', err);
  }
  leaveInternalReadonly();
  announceSessionChange();
}

/** Revoke the stored session server-side, best-effort. Never awaited and
 *  never thrown from: sign-out must proceed even when the network (or the
 *  API) is down. `keepalive` lets the request survive the navigation to
 *  /auth that typically follows a sign-out. */
function revokeSessionServerSide(): void {
  if (typeof window === 'undefined') return;
  let access: string | null = null;
  try {
    const session = readStoredSession();
    access = typeof session?.access_token === 'string' ? session.access_token : null;
  } catch {
    // ignore — unreadable storage: nothing to revoke
  }
  if (!access) return;
  void fetch(`${API_BASE}/auth/logout`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${access}` },
    keepalive: true,
  }).catch(() => {
    // best-effort: the client-side copy is cleared regardless
  });
}

/** Clear the persisted session — used for logout.
 *
 *  Also invalidates any refresh already in flight. Logout revokes the
 *  session server-side (POST /auth/logout deletes the token document, killing
 *  the refresh token with it), but that call is best-effort and this side
 *  clears the client's copy unconditionally. A refresh that resolved after
 *  this point must still never write back — the epoch check below drops it. */
export function clearSession(): void {
  sessionEpoch += 1;
  revokeSessionServerSide();
  forgetLabToken();
  try {
    localStorage.removeItem(SESSION_KEY);
  } catch {
    // ignore — quota / private mode
  }
  announceSessionChange();
}

/** Window event fired when this tab signs in or out. Pieces that fetch
 *  something the signed-in user shapes (the server info's admin block) listen
 *  to it, since a `storage` event only reaches the *other* tabs. */
export const AUTH_SESSION_EVENT = 'depictio:auth-session';

function announceSessionChange(): void {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(new Event(AUTH_SESSION_EVENT));
}

/** Who is signed in, as an opaque id. Null when nobody is.
 *
 *  Prefers the user id: the refresh token used to be stable for the life of
 *  a session, but it now rotates on every refresh, so keying the identity on
 *  it would report a "new session" roughly hourly. A session record without
 *  a user_id falls back to the old refresh-token behaviour. */
export function currentSessionId(): string | null {
  const session = readStoredSession();
  if (typeof session?.user_id === 'string' && session.user_id) return `user:${session.user_id}`;
  if (typeof session?.refresh_token === 'string') return session.refresh_token;
  return typeof session?.access_token === 'string' ? session.access_token : null;
}

/** Proactively refresh the access token if it's within ``REFRESH_WINDOW_MS``
 *  of expiring. Safe to call at SPA boot or before mounting the auth UI.
 *  Returns true if the session is still valid (or successfully refreshed),
 *  false if there is no session at all. Does NOT raise on refresh failure —
 *  callers can fall back to the unauthenticated path. */
export async function validateSession(): Promise<boolean> {
  const session = readStoredSession();
  if (!session?.access_token) return false;
  await ensureFreshAccessToken();
  return readStoredSession()?.access_token != null;
}

/** How often the keep-alive re-checks the stored token. Must be comfortably
 *  shorter than the access-token lifetime (1 h as minted by `/auth/refresh`)
 *  so a token never lapses between ticks. */
const KEEPALIVE_INTERVAL_MS = 5 * 60_000;

/** Window the keep-alive refreshes within. It must exceed the tick interval,
 *  otherwise a tick can land just outside the window, decline to refresh, and
 *  let the token expire before the next tick fires — leaving a multi-minute
 *  hole of exactly the "Invalid token" failures this is meant to prevent. The
 *  margin absorbs timer jitter and throttling in background tabs. */
const KEEPALIVE_REFRESH_WINDOW_MS = KEEPALIVE_INTERVAL_MS * 2;

let keepAliveTimer: ReturnType<typeof setInterval> | null = null;

/**
 * Keep the stored access token continuously fresh for the life of the page.
 *
 * `authFetch` already refreshes near expiry, so a page that keeps making
 * requests looks after itself. This is for the gaps: a token that lapses while
 * a dashboard sits idle, and the credentials that never pass through a fetch
 * at all — a realtime WebSocket carries its token in the URL and can only read
 * whatever is in storage at the moment it connects or reconnects.
 *
 * Ticking on a timer also means the first click after an idle hour does not
 * pay for a refresh round-trip before it does anything.
 *
 * Idempotent: repeat calls reuse the existing timer. Also refreshes on tab
 * refocus, since timers are throttled (or frozen) in background tabs.
 */
export function startSessionKeepAlive(): () => void {
  if (typeof window === 'undefined') return () => {};
  if (keepAliveTimer !== null) return stopSessionKeepAlive;

  const tick = () => {
    // No session yet (or signed out) — nothing to keep alive.
    if (!readStoredSession()?.refresh_token) return;
    void ensureFreshAccessToken(KEEPALIVE_REFRESH_WINDOW_MS).catch(() => {
      /* offline / transient: the next tick retries */
    });
  };

  keepAliveTimer = setInterval(tick, KEEPALIVE_INTERVAL_MS);

  // A backgrounded tab has its timers throttled, so it can return to the
  // foreground with an already-stale token. Top up as soon as it's visible.
  document.addEventListener('visibilitychange', onVisible);
  return stopSessionKeepAlive;
}

function onVisible(): void {
  if (document.visibilityState === 'visible') {
    if (!readStoredSession()?.refresh_token) return;
    void ensureFreshAccessToken(KEEPALIVE_REFRESH_WINDOW_MS).catch(() => {});
  }
}

export function stopSessionKeepAlive(): void {
  if (keepAliveTimer !== null) {
    clearInterval(keepAliveTimer);
    keepAliveTimer = null;
  }
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', onVisible);
  }
}

export { authFetch, ensureFreshAccessToken, refreshAccessToken };

// ---- Dashboard management (list / create / edit / delete / import / export)
//
// These back the React /dashboards page. Mirrors the endpoints today's
// Dash management page consumes (see depictio/dash/layouts/dashboards_management.py).

/** Permissions block embedded in each dashboard list entry. Shapes match
 *  what the FastAPI `/dashboards/list` endpoint returns after Pydantic
 *  serialization — `_id` is a string here, not an ObjectId. */
export interface DashboardPermissionsUser {
  _id?: string;
  id?: string;
  email: string;
}
/** Group snapshot embedded in permissions blocks ({id, name} only —
 *  membership always resolves live server-side). */
export interface PermissionsGroup {
  _id?: string;
  id?: string;
  name: string;
}
export interface DashboardPermissions {
  owners?: DashboardPermissionsUser[];
  viewers?: DashboardPermissionsUser[];
  editors?: DashboardPermissionsUser[];
  group_owners?: PermissionsGroup[];
  group_editors?: PermissionsGroup[];
  group_viewers?: PermissionsGroup[];
}

/** Full dashboard list entry. Superset of `DashboardSummary` — the same
 *  list endpoint backs both the in-dashboard tab nav (which only needs the
 *  Summary fields) and the management page (which needs metadata + perms). */
export interface DashboardListEntry extends DashboardSummary {
  subtitle?: string;
  icon_variant?: string;
  is_public?: boolean;
  is_main_tab?: boolean;
  workflow_system?: string;
  last_saved_ts?: string;
  permissions?: DashboardPermissions;
  /** Which template revision this dashboard was last imported from; absent on
   *  one built in the viewer or imported from a plain file. A listing's project
   *  `template_origin` is a different thing (see `DashboardData`). */
  template_origin?: DashboardTemplateOrigin | null;
  /** The dashboard this one was duplicated from (#1584); absent on anything
   *  that is not a copy. Set by the server on creation, never by a later save. */
  copied_from?: { dashboard_id: string; title?: string } | null;
  /** Shape can drift slightly per backend version — keep it permissive. */
  [key: string]: unknown;
}

export async function listDashboards(
  includeChildTabs = true,
): Promise<DashboardListEntry[]> {
  const res = await authFetch(`${API_BASE}/dashboards/list?include_child_tabs=${includeChildTabs}`);
  if (!res.ok) await throwHttpError(res, 'Failed to list dashboards');
  const data = await res.json();
  return Array.isArray(data) ? data : (data?.dashboards ?? []);
}

/** Full project entry — covers list + detail responses. The /projects/get/all
 *  and /projects/get/from_id endpoints both return this shape after Pydantic
 *  serialization (Project / ProjectResponse). Keep permissive — backend
 *  versions vary on which optional fields are stamped. */
export interface ProjectListEntry {
  _id?: string;
  id?: string;
  name: string;
  project_type?: 'basic' | 'advanced';
  /** User override of the detected layout; null/absent = detect. */
  layout?: 'runs' | 'pipeline' | 'tables' | null;
  is_public?: boolean;
  /** Visitors may download its dashboards' offline copy (#1480). Written only
   *  by `setPublicOfflineDownload`. */
  /** The owner's choice; null/absent: the instance default
   *  (`features.static_export_public_download_default`). */
  public_offline_download?: boolean | null;
  /** Visitors from the instance's internal networks may read it without
   *  signing in (#1526). Written only by `setInternalAnonymousRead`. */
  internal_anonymous_read?: boolean;
  /** With `is_public`: anyone, without an account, may read it (the "Public"
   *  visibility). Written only by `setProjectVisibility`. */
  anonymous_read?: boolean | null;
  /** Creation time, UTC "YYYY-MM-DD HH:MM:SS". */
  registration_time?: string;
  /** Last modification time, UTC. Empty when never edited since creation. */
  last_modified?: string;
  yaml_config_path?: string | null;
  data_management_platform_project_url?: string | null;
  permissions?: DashboardPermissions;
  workflows?: WorkflowEntry[];
  /** Which Depictio version produced the project, and where it was imported from. */
  provenance?: ProjectProvenance | null;
  /** Set while a migration/admin has frozen the published dashboards. */
  published_lock?: PublishedLock | null;
  pending_owner_email?: string | null;
  [key: string]: unknown;
}

/** One import of a project bundle into an instance. */
export interface ImportHop {
  source_instance: string;
  source_depictio_version: string | null;
  bundle_format_version: number | null;
  exported_at: string | null;
  imported_at: string;
  target_depictio_version: string;
  bundle_sha256: string | null;
  migration_request_id: string | null;
  via: 'push' | 'cli' | 'zip';
}

export interface ProjectProvenance {
  /** Null/absent on projects created before version tracking. */
  created_with_version: string | null;
  imported_from: ImportHop[];
}

export interface PublishedLock {
  locked_at: string;
  locked_by_id: string | null;
  locked_by_email: string | null;
  reason: string | null;
  source: 'migration' | 'admin';
  migration_request_id: string | null;
  dashboard_ids: string[];
}

export async function listProjects(): Promise<ProjectListEntry[]> {
  const res = await authFetch(`${API_BASE}/projects/get/all`);
  if (!res.ok) return [];
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

/** Fetch one project by ID. The response includes embedded workflows + DCs
 *  and (when skip_enrichment=false, the default) a `delta_locations` map per
 *  data-collection. Mirrors the Dash `api_call_fetch_project_by_id` helper. */
export async function fetchProject(
  projectId: string,
  options: { skipEnrichment?: boolean } = {},
): Promise<{ project: ProjectListEntry; delta_locations: Record<string, string> }> {
  const params = new URLSearchParams({ project_id: projectId });
  if (options.skipEnrichment) params.set('skip_enrichment', 'true');
  const res = await authFetch(`${API_BASE}/projects/get/from_id?${params}`);
  if (!res.ok) await throwHttpError(res, `Failed to fetch project ${projectId}`);
  const data = await res.json();
  // skip_enrichment=true returns the project dict directly; the default
  // returns {project, delta_locations}. Normalize to the wrapped shape.
  if (data && typeof data === 'object' && 'project' in data) {
    return {
      project: data.project as ProjectListEntry,
      delta_locations: (data.delta_locations ?? {}) as Record<string, string>,
    };
  }
  return { project: data as ProjectListEntry, delta_locations: {} };
}

/** One row of the ingestion report's expected-vs-identified DC table.
 *  Mirrors `IngestionDataCollection` in the backend ingestion_report module. */
export interface IngestionDataCollection {
  data_collection_tag: string;
  type: string | null;
  optional: boolean;
  /** 'identified' | 'found_zero' | 'gated_out' */
  status: string;
  removal_reason: string | null;
  files_found: number;
  files_new: number;
  /** Files whose content changed since the previous scan. */
  files_updated: number;
  files_skipped: number;
  files_failed: number;
  ingested: boolean;
  /** Delta-table storage path for aggregated/recipe DCs (no source files). */
  table_location: string | null;
  /** For recipe-derived DCs: the input paths / upstream collections it aggregates from. */
  source_inputs: string[];
  /** Recipe reference for transformed/derived DCs (e.g. "qiime2/taxonomy_composition.py"). */
  recipe: string | null;
  /** GitHub link to the recipe source file. */
  recipe_url: string | null;
  /** What the recipe computes: its docstring's title and first paragraph. */
  recipe_summary?: string | null;
  recipe_description?: string | null;
  /** The recipe's inputs: collections by tag, files and glob patterns by name and location. */
  recipe_inputs?: RecipeInput[];
}

export interface RecipeInput {
  kind: 'collection' | 'file' | 'pattern' | string;
  name: string;
  path?: string | null;
  /** A pattern's: what the recipe read at ingestion (capped), and how many in
   *  all. Absent or null when the ingestion did not record them. */
  files?: RecipeInputFile[] | null;
  files_total?: number | null;
}

export interface RecipeInputFile {
  /** Relative to the data root; the full location when outside it. */
  name: string;
  path: string;
}

export interface IngestionRun {
  run_tag: string;
  run_location: string | null;
  scan_time: string | null;
  /** 'ok' | 'partial' | 'no_scan' */
  status: string;
  /** Tallies from this run's most recent scan, summed across its DCs. */
  files_total: number;
  files_new: number;
  files_updated: number;
}

export interface IngestionSummary {
  required_total: number;
  required_identified: number;
  required_missing: number;
  optional_total: number;
  optional_identified: number;
  optional_missing: number;
  /** DCs (required or optional) excluded by a template condition / prune. */
  gated: number;
  /** 'ok' | 'partial' | 'missing_required' */
  health: string;
}

export interface IngestionReport {
  project: { id: string; name: string; project_type: string | null };
  template: {
    template_id: string | null;
    template_version: string | null;
    applied_at: string | null;
    data_root: string | null;
  } | null;
  /**
   * Where the expected-collection list came from. 'template_manifest' compares
   * against the manifest frozen when the template was applied; 'live_project'
   * is assembled from the project's current collections, so gated-out
   * collections are unknown rather than zero.
   */
  manifest_source: 'template_manifest' | 'live_project';
  /**
   * What invoked the project's most recent ingestion. 'manual' when someone ran
   * the CLI themselves, otherwise the engine whose completion trigger did (e.g.
   * 'nextflow'). Open vocabulary, so treat an unknown value as a label to show,
   * not a case to handle.
   */
  triggered_by: string;
  /**
   * Identity of the pipeline behind the data, read back from the workflow
   * config. Independent of `triggered_by`: a manually ingested directory still
   * carries a pipeline identity, and a triggered run whose engine left no
   * breadcrumbs carries none. Null when nothing was detected.
   */
  pipeline: {
    engine: string | null;
    name: string | null;
    version: string | null;
    engine_version: string | null;
    tool_count: number;
  } | null;
  variables: Array<{ name: string; value: string }>;
  /** Pipeline run provenance (parameters, thresholds, tool versions), grouped
   *  as the template's ProvenanceSpec laid them out. Empty for projects
   *  ingested before provenance collection existed. */
  run_provenance: Array<{
    group: string;
    entries: Array<{ source: string; key: string; value: string; highlight: boolean }>;
  }>;
  run_provenance_files: string[];
  data_collections: IngestionDataCollection[];
  runs: IngestionRun[];
  summary: IngestionSummary;
  scanned_at: string | null;
}

/** Full ingestion report: what the template execution expected vs. what was
 *  identified per data collection. Backend: GET /projects/ingestion-report/{id}. */
export async function fetchIngestionReport(
  projectId: string,
): Promise<IngestionReport> {
  const res = await authFetch(`${API_BASE}/projects/ingestion-report/${projectId}`);
  if (!res.ok) await throwHttpError(res, `Failed to fetch ingestion report ${projectId}`);
  return (await res.json()) as IngestionReport;
}

export interface RunScan {
  scan_time: string | null;
  files_total: number;
  files_new: number;
  files_updated: number;
  files_skipped: number;
  files_failed: number;
}

/** One pipeline run of a project. `status`: `ok`, `incomplete` (a collection
 *  found nothing in it), `partial` (files failed) or `no_scan`. */
export interface ProjectRun {
  run_tag: string;
  workflow: string | null;
  /** Tells apart two workflows' runs that share a tag; pass it to
   *  `fetchProjectRunFiles`. */
  workflow_id?: string | null;
  run_location: string | null;
  folder_created: string | null;
  folder_modified: string | null;
  registered: string | null;
  run_hash: string | null;
  status: 'ok' | 'incomplete' | 'partial' | 'no_scan' | string;
  files: number;
  dc_files: Record<string, number>;
  scans: RunScan[];
  /** The recipe collections computed from the run, each with how it relates
   *  to the runs: `run` (from this run alone), `aggregate` (recomputed over
   *  every run) or `pipeline` (the pipeline's statistic for this run). */
  dc_outputs?: Record<string, 'run' | 'aggregate' | 'pipeline' | string>;
}

/** The project's runs, their scans and the files each collection found in
 *  each. Backend: GET /projects/project-runs/{id}. */
export async function fetchProjectRuns(projectId: string): Promise<{ runs: ProjectRun[] }> {
  const res = await authFetch(`${API_BASE}/projects/project-runs/${projectId}`);
  if (!res.ok) await throwHttpError(res, `Failed to fetch the runs of project ${projectId}`);
  return (await res.json()) as { runs: ProjectRun[] };
}

/** What one scan found changed in a file: `[before, after]` of each. */
export interface RunFileChange {
  scan: number;
  size: [number | null, number | null] | null;
  modified: [string | null, string | null] | null;
}

/** The samples and modules a MultiQC report's last overwrite added or removed. */
export interface RunReportChange {
  samples_added: string[];
  samples_removed: string[];
  modules_added: string[];
  modules_removed: string[];
}

/** One file of a run: the scans that brought it (`added_in`), found it
 *  changed or failed to read it, as indexes into `RunFiles.scans`. */
export interface RunFile {
  id: string;
  dc_id: string;
  dc_tag: string | null;
  filename: string;
  location: string;
  size: number | null;
  modified: string | null;
  registered: string | null;
  added_in: number | null;
  changed_in: number[];
  failed_in: number[];
  changes: RunFileChange[];
  /** A MultiQC report's: brought by the newest scan of `changed_in`. */
  report_change: RunReportChange | null;
}

export interface RunScanFiles {
  scan_time: string | null;
  new: number;
  changed: number;
  failed: number;
}

export interface RunFiles {
  run_tag: string;
  /** Oldest first, as `ProjectRun.scans`. */
  scans: RunScanFiles[];
  files: RunFile[];
  truncated: boolean;
}

/** The files of one run of a project, with what each scan did to them.
 *  `workflowId` (`ProjectRun.workflow_id`) picks the workflow's run when two
 *  workflows hold a run with that tag; without it their files are mixed.
 *  Backend: GET /projects/project-runs/{id}/files?run_tag=&workflow_id=. */
export async function fetchProjectRunFiles(
  projectId: string,
  runTag: string,
  workflowId?: string | null,
): Promise<RunFiles> {
  const params = new URLSearchParams({ run_tag: runTag });
  if (workflowId) params.set('workflow_id', workflowId);
  const res = await authFetch(`${API_BASE}/projects/project-runs/${projectId}/files?${params}`);
  if (!res.ok) await throwHttpError(res, `Failed to fetch the files of run ${runTag}`);
  return (await res.json()) as RunFiles;
}

/** Lightweight ingestion-health summary for the dashboard banner. Backend:
 *  GET /projects/ingestion-health/{id}. */
export async function fetchIngestionHealth(
  projectId: string,
): Promise<IngestionSummary> {
  const res = await authFetch(`${API_BASE}/projects/ingestion-health/${projectId}`);
  if (!res.ok) await throwHttpError(res, `Failed to fetch ingestion health ${projectId}`);
  return (await res.json()) as IngestionSummary;
}

/** A file registered under a data collection (subset of the backend File doc). */
export interface RegisteredFile {
  filename?: string;
  file_location?: string;
  filesize?: number;
  run_tag?: string | null;
  /** When the file itself last changed (server's local time). */
  modification_time?: string | null;
}

/** List the files registered for a data collection. Backend:
 *  GET /files/list/{data_collection_id}. Used to expand a DC row in the
 *  ingestion report into its identified file names. */
export async function fetchDataCollectionFiles(
  dataCollectionId: string,
): Promise<RegisteredFile[]> {
  const res = await authFetch(`${API_BASE}/files/list/${dataCollectionId}`);
  if (!res.ok) await throwHttpError(res, `Failed to list files for ${dataCollectionId}`);
  return (await res.json()) as RegisteredFile[];
}

/** Fields the projects management Create-modal collects. The backend's
 *  POST /projects/create expects a full Project payload — `createProject`
 *  builds the rest from these inputs (current user as sole owner, empty
 *  workflows, etc.). */
export interface CreateProjectInput {
  name: string;
  project_type: 'basic' | 'advanced';
  is_public: boolean;
  data_collections?: string[];
  yaml_config_path?: string | null;
  description?: string | null;
  data_management_platform_project_url?: string | null;
}

export interface CreateProjectResult {
  success: boolean;
  message: string;
  project_id?: string;
}

/** Create a project. Stamps `permissions.owners` with the current user;
 *  mirrors `api_call_create_project` in
 *  depictio/dash/layouts/api_calls.py:1185. */
export async function createProject(
  input: CreateProjectInput,
): Promise<CreateProjectResult> {
  const me = await fetchCurrentUser();
  if (!me?.id) {
    throw new Error('You must be signed in to create a project.');
  }
  const newId = generateObjectId();
  const ownerEntry = { _id: me.id, email: me.email, is_admin: me.is_admin };
  const payload: Record<string, unknown> = {
    _id: newId,
    name: input.name,
    project_type: input.project_type,
    is_public: input.is_public,
    yaml_config_path: input.yaml_config_path ?? null,
    description: input.description ?? null,
    data_management_platform_project_url:
      input.data_management_platform_project_url ?? null,
    permissions: { owners: [ownerEntry], editors: [], viewers: [] },
    workflows: [],
  };
  const res = await authFetch(`${API_BASE}/projects/create`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to create project');
  const result = (await res.json()) as CreateProjectResult;
  if (!result.success) throw new Error(result.message || 'Project creation failed');
  return { ...result, project_id: result.project_id ?? newId };
}

/** One data collection ingested (or planned, under dry_run) from a manifest. */
export interface ManifestIngestDCResult {
  data_collection_tag: string;
  data_collection_id: string | null;
  entries: number;
  status: 'ingested' | 'failed' | 'planned';
  message: string | null;
}

/** One template dashboard imported (or planned) for a from-manifest project. */
export interface DashboardImportResult {
  path: string;
  success: boolean;
  dashboard_id: string | null;
  title: string | null;
  error: string | null;
}

/** Inputs for POST /projects/from_manifest. The backend injects the
 *  `MANIFEST_URL` template variable from `manifest_url`: never send it via
 *  `variables`. With `dry_run` nothing is created and the report comes back
 *  with `planned` statuses and null ids. */
export interface FromManifestRequest {
  manifest_url: string;
  template_id: string;
  project_name?: string | null;
  variables?: Record<string, string>;
  dry_run?: boolean;
}

/** Report returned by POST /projects/from_manifest, both for real creation
 *  and for a dry-run plan. `success: false` means the project exists but some
 *  collections/dashboards failed (per-row `message`/`error` says why). */
export interface FromManifestReport {
  project_id: string | null;
  project_name: string;
  template_id: string;
  manifest_url: string;
  manifest_entries: number;
  ingestion: ManifestIngestDCResult[];
  dashboards: DashboardImportResult[];
  unmatched_manifest_types: string[];
  pruned_optional_dcs: string[];
  dry_run: boolean;
  success: boolean;
}

/** Create (or, with `dry_run`, plan) a project from a Data Manifest URL.
 *  Backend errors carry actionable `{detail}` strings (rejected URL, unknown
 *  template, duplicate name, unparseable manifest), surfaced verbatim. */
export async function createProjectFromManifest(
  input: FromManifestRequest,
): Promise<FromManifestReport> {
  const res = await authFetch(`${API_BASE}/projects/from_manifest`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create project from manifest');
  return (await res.json()) as FromManifestReport;
}

/** What one data collection of a template resolved to under a run folder.
 *
 *  `matched` is how many sources the server actually found; `missing_sources`
 *  names the ones it looked for and did not find, verbatim, because a data
 *  root set one directory too high (or too low) shows every row at 0 and only
 *  those paths say why. `status` is `ok` when something matched, `empty` when
 *  the location exists but holds nothing, `missing` when it does not exist,
 *  and `pruned` when a template conditional dropped the collection. */
export interface FromRunDCPreview {
  data_collection_tag: string;
  /** `scan` walks a location for files; `recipe` derives a table from sources. */
  kind: 'scan' | 'recipe';
  /** Scan mode (`recursive`, `s3_prefix`, ...); null for a recipe. */
  mode: string | null;
  location: string;
  matched: number;
  missing_sources: string[];
  optional: boolean;
  status: 'ok' | 'empty' | 'missing' | 'pruned';
  /** What a scan looks for, as the template wrote it (a pattern, a file
   *  name, a manifest URL); null for a recipe. Older backends omit it. */
  rule?: string | null;
  /** The first files matched, as real paths or `s3://` URLs; `matched`
   *  counts them all. Older backends omit it. */
  samples?: string[];
  /** The deepest folder holding every file matched, relative to the run
   *  folder (`''` at its top); null when none was. Older backends omit it. */
  found_in?: string | null;
  /** For a recipe: the recipe applied and what each of its inputs found.
   *  Older backends omit it. */
  recipe?: FromRunRecipePreview | null;
  /** The type the template declares (`table`, `multiqc`, `phylogeny`,
   *  `image`...), lower-cased. Older backends omit it. */
  dc_type?: string | null;
  /** Project Builder plans: whether a text table reads as ingestion reads it;
   *  null when it is not one or nothing could be read. */
  ingest_ok?: boolean | null;
  ingest_failed?: number;
  ingest_errors?: { file: string; error: string }[];
}

/** One input a recipe reads: files found by a pattern or a path, another
 *  collection's table, or a URL read at ingestion. `found` is null when it
 *  cannot be told before ingestion (a URL). */
export interface FromRunRecipeSource {
  ref: string;
  kind: 'file' | 'collection' | 'url';
  /** The glob or path looked up (after the template's overrides). */
  pattern: string | null;
  /** The collection whose table is read, for `kind: 'collection'`. */
  dc_ref: string | null;
  optional: boolean;
  matched: number;
  /** The first files matched, as real paths or `s3://` URLs. */
  samples: string[];
  found: boolean | null;
  /** The deepest folder holding every file matched, relative to the run
   *  folder (`''` at its top); null when none was. */
  found_in?: string | null;
}

/** The recipe that builds a table, as the template names it. */
export interface FromRunRecipePreview {
  /** e.g. `nf-core/ampliseq/alpha_diversity.py`. */
  name: string;
  /** First line of the recipe's own description. */
  summary: string | null;
  sources: FromRunRecipeSource[];
}

/** Inputs for POST /projects/from_run. The backend injects the `DATA_ROOT`
 *  template variable from `dataRoot`, so it is never sent via `variables`. With
 *  `dryRun` nothing is created: the report comes back with the per-collection
 *  plan and null ids. */
export interface FromRunRequest {
  /** One pipeline run folder: an `s3://bucket/prefix`, or, when the server
   *  allows local folders (`local_data_roots_enabled`), an absolute path or a
   *  `~/...` path on the server's disk. */
  dataRoot: string;
  /** The template to use; null or absent asks the server to recognise the
   *  pipeline from the folder (see `FromRunReport.detected_template`). A
   *  folder it cannot recognise is a 422 with code `template_not_detected`. */
  templateId?: string | null;
  projectName?: string | null;
  description?: string | null;
  variables?: Record<string, string>;
  dryRun?: boolean;
  /** Connection settings of the private bucket `dataRoot` is in. The run
   *  folder is then read with them alone; a real creation stores them as the
   *  project's storage settings (`FromRunReport.storage_saved`), a dry run
   *  stores nothing. */
  storage?: RunStorageIn | null;
  /** Visibility of the new project. Private (false) unless set: the template
   *  never decides it. */
  isPublic?: boolean;
  /** An inline template (the `template` of `builderTemplate`), in place of
   *  `templateId`: the two are mutually exclusive, so `template_id` is not
   *  sent alongside it. */
  template?: Record<string, unknown> | null;
  /** `templateId` edited in the Project Builder (needs `templateId`). */
  edits?: FromRunTemplateEdits | null;
  /** A local `dataRoot` that holds several runs: the names of its
   *  sub-folders that are runs (`FolderInspection.child_runs`), two or more.
   *  The project is previewed and created from the first; the others are
   *  added as runs before the one ingestion that reads them all. */
  runs?: string[] | null;
}

/** A MultiQC collection of one run whose reports the shared-samples check
 *  did not all read (#1400): it reads the first few a collection matched, and
 *  none when one cannot be read (`checked` 0). No shared sample then means
 *  none among the reports read. */
export interface SamplesCheckGap {
  data_collection_tag: string;
  run: string;
  checked: number;
  reports: number;
}

/** Samples one MultiQC collection finds in more than one run
 *  (`FromRunReport.shared_samples`). */
export interface SharedRunSamples {
  data_collection_tag: string;
  /** The runs naming them, in the request's order. */
  runs: string[];
  count: number;
  /** The first few, sorted. */
  samples: string[];
}

/** Connection settings typed in for a private bucket, before the project
 *  they are for exists (`RunStorageIn` server-side). There is no bucket
 *  field: the bucket is the one the `s3://` location names. An empty
 *  `endpoint_url` means Amazon S3, an empty `region` the default one. The
 *  access key and its secret are required: the server answers 422 without
 *  either. The secret only ever travels in a request body, never in a URL,
 *  and is never echoed back. */
export interface RunStorageIn {
  endpoint_url: string | null;
  region: string | null;
  access_key_id: string | null;
  secret_access_key: string | null;
}

/** How the template chosen for a run relates to the run's own version:
 *  `exact` when the template targets the version that made the run,
 *  `closest` when another version of the same pipeline was chosen, `none`
 *  when the run was recognised but no installed template matches it. */
export type TemplateMatch = 'exact' | 'closest' | 'none';

/** What the server recognised in a run folder (`POST /projects/from_run`
 *  when no template was given, `GET /projects/folder_inspect`). Every field
 *  is null when it could not tell; `template_id` null means no installed
 *  template matches. `version` is the pipeline version that made the run;
 *  `template_version` is the pipeline version the chosen template targets. */
export interface DetectedTemplate {
  template_id: string | null;
  /** e.g. `nf-core/ampliseq`. */
  pipeline: string | null;
  /** Version of the pipeline that made the run. */
  version: string | null;
  /** Workflow engine, e.g. `nextflow`. */
  engine: string | null;
  /** Pipeline version the chosen template targets. Older backends omit it. */
  template_version?: string | null;
  /** Older backends omit it. */
  match?: TemplateMatch | null;
}

/** Report returned by POST /projects/from_run, both for a dry-run plan and
 *  for a real creation. A real run answers as soon as the project and its
 *  dashboards exist and hands back `run_id`: the per-collection ingestion
 *  continues on the workers and is polled with `getManifestRefreshRun`.
 *  `truncated` means the server stopped counting early, so every `matched`
 *  is a lower bound. */
export interface FromRunReport {
  project_id: string | null;
  project_name: string;
  /** The template actually used: the one asked for, with a `latest` alias
   *  expanded to its version, or the one detected from the folder. */
  template_id: string;
  /** Set whenever detection ran (no template in the request), null otherwise. */
  detected_template?: DetectedTemplate | null;
  data_root: string;
  detected_runs: string[];
  /** The sub-folders read as runs when the request named several; the
   *  preview is the first one's. Older backends omit it. */
  runs?: string[] | null;
  /** MultiQC samples named in more than one of `runs`: one collection would
   *  merge them, so a creation is refused (`runs_share_samples`). Empty for
   *  one run; older backends omit it. */
  shared_samples?: SharedRunSamples[];
  /** The runs' collections that check read only some reports of. */
  samples_check_gaps?: SamplesCheckGap[];
  resolved_variables: Record<string, string>;
  data_collections: FromRunDCPreview[];
  /** Empty on a dry run. */
  dashboards: DashboardImportResult[];
  pruned_optional_dcs: string[];
  truncated: boolean;
  /** Ingestion run to poll; null on a dry run. */
  run_id: string | null;
  dry_run: boolean;
  success: boolean;
  /** The request's `storage` was stored as the new project's storage
   *  settings. False on a dry run and without `storage`; older backends
   *  omit it. */
  storage_saved?: boolean;
  /** The run's own records under the data root. Null when no engine
   *  recognised the folder; older backends omit it. */
  run_info?: RunInfoSummary | null;
  /** The files the template is pointed at (its `*_FILE` variables), in the
   *  template's order. Older backends omit it. */
  input_files?: RunInputFile[];
}

/** One file a template variable points at (`SAMPLESHEET_FILE`, ...), as the
 *  dry run resolved it. */
export interface RunInputFile {
  /** The template variable, e.g. `METADATA_FILE`. */
  name: string;
  description: string | null;
  required: boolean;
  /** Real path or `s3://` URL; null when the variable is not set. */
  location: string | null;
  /** The file exists under the data root; null when that cannot be told. */
  found: boolean | null;
  /** Data collections that read it, or that a condition on it switches. */
  used_by: string[];
}

/** Create (or, with `dryRun`, plan) a project from a pipeline run folder.
 *  Backend errors carry actionable `{detail}` strings (unreadable prefix,
 *  unknown template, duplicate name) and they are surfaced verbatim; the
 *  thrown `ApiDetailError` keeps the server's `code` (`template_not_detected`,
 *  `s3_access_denied`, ...). */
export async function createProjectFromRun(
  input: FromRunRequest,
  options: { signal?: AbortSignal } = {},
): Promise<FromRunReport> {
  const res = await authFetch(`${API_BASE}/projects/from_run`, {
    method: 'POST',
    body: JSON.stringify({
      data_root: input.dataRoot,
      ...(input.template
        ? { template: input.template }
        : { template_id: input.templateId ?? null }),
      ...(input.edits && !input.template ? { edits: input.edits } : {}),
      project_name: input.projectName ?? null,
      variables: input.variables ?? {},
      dry_run: Boolean(input.dryRun),
      is_public: Boolean(input.isPublic),
      description: input.description ?? null,
      ...(input.storage ? { storage: input.storage } : {}),
      ...(input.runs && input.runs.length > 1 ? { runs: input.runs } : {}),
    }),
    signal: options.signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create project from run folder');
  return (await res.json()) as FromRunReport;
}

/** One sub-directory in a folder listing (local or S3). */
export interface LocalDirEntry {
  name: string;
  /** Absolute path on the server's disk, or an `s3://bucket/prefix/` URL. */
  path: string;
  /** The folder holds `pipeline_info/` or `multiqc/`, so it is likely the
   *  output folder of one pipeline run. Always false for S3 entries (only
   *  the listing-level flag is known there). */
  looks_like_run: boolean;
  /** The folder holds at least one sub-folder. Always true for S3 entries
   *  (unknown without another request). Older backends omit it: treat absent
   *  as `true`, so the folder can still be opened. */
  has_children?: boolean;
}

/** Response of GET /projects/local_dirs and GET /projects/s3_dirs. Without a
 *  path, `entries` are the allowed roots themselves and `path`, `root` and
 *  `parent` are null. */
export interface LocalDirListing {
  path: string | null;
  /** The allowed root `path` sits under. */
  root: string | null;
  /** Null at a root and for the roots listing. */
  parent: string | null;
  /** Sub-directories only, sorted by name. */
  entries: LocalDirEntry[];
  /** More sub-directories exist than the server lists (500). */
  truncated: boolean;
  /** The listed folder itself holds `pipeline_info/` or `multiqc/`. */
  looks_like_run?: boolean;
}

/** The S3 listing has the local listing's shape; entry paths are
 *  `s3://bucket/prefix/` URLs ending with a slash. */
export type S3DirListing = LocalDirListing;

/** Optional request settings shared by the folder calls. */
export interface FolderRequestOptions {
  /** Cancels the request (a newer selection or keystroke supersedes it). */
  signal?: AbortSignal;
  /** Connection settings of the private bucket an `s3://` location is in.
   *  With them the call goes to the route's POST twin, the settings in the
   *  body (never in the URL), and the location is read with them alone: the
   *  bucket itself is then the browse root. Nothing is stored. */
  storage?: RunStorageIn | null;
}

/** POST one of the folder routes' twins: the GET query fields and the
 *  storage settings in a JSON body. */
function postFolderRoute(
  route: string,
  body: Record<string, unknown>,
  options: FolderRequestOptions,
): Promise<Response> {
  return authFetch(`${API_BASE}/projects/${route}`, {
    method: 'POST',
    body: JSON.stringify({ ...body, storage: options.storage }),
    signal: options.signal,
  });
}

/** List the sub-folders of `path` on the server's disk, or the allowed root
 *  folders when `path` is omitted. Only available when the server allows
 *  local folders (`local_data_roots_enabled`): a 404 means the path is outside
 *  every allowed folder, refused or missing; a 403 means the caller may not
 *  browse. Both carry a plain-English `{detail}`, surfaced verbatim. */
export async function listLocalDirs(
  path?: string | null,
  options: FolderRequestOptions = {},
): Promise<LocalDirListing> {
  const query = path ? `?path=${encodeURIComponent(path)}` : '';
  const res = await authFetch(`${API_BASE}/projects/local_dirs${query}`, {
    signal: options.signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list folders');
  return (await res.json()) as LocalDirListing;
}

/** List the sub-folders (common prefixes) of an `s3://` location the server
 *  may browse, or the allowed locations themselves when `url` is omitted.
 *  Only useful when `remote_browse_enabled`, or with `options.storage` for a
 *  private bucket. A location outside every allowed one is refused with an
 *  S3 code (`s3_refused`, `s3_access_denied`, ...). */
export async function listS3Dirs(
  url?: string | null,
  options: FolderRequestOptions = {},
): Promise<S3DirListing> {
  const query = url ? `?url=${encodeURIComponent(url)}` : '';
  const res =
    url && options.storage
      ? await postFolderRoute('s3_dirs', { url }, options)
      : await authFetch(`${API_BASE}/projects/s3_dirs${query}`, {
          signal: options.signal,
        });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list S3 folders');
  return (await res.json()) as S3DirListing;
}

/** Direct children of one kind (folders or files) in a folder inspection. */
export interface FolderContents {
  /** Everything visible, not only the names below. */
  count: number;
  /** The first 200 (20 on older backends), sorted. */
  names: string[];
}

/** One file of a run's `pipeline_info` that Depictio recognised. */
export interface RunReportFile {
  kind: 'software_versions' | 'params' | 'execution_report' | 'execution_trace' | 'pipeline_dag';
  /** A real path, or an `s3://` URL. */
  location: string;
  name: string;
  /** Bytes; null when unknown. */
  size: number | null;
}

/** What a run folder's `pipeline_info` says about the run. */
export interface RunInfoSummary {
  engine: string | null;
  engine_version: string | null;
  run_name: string | null;
  homepage: string | null;
  /** The run's parameters, long values clipped, at most 200 of them. */
  params: Record<string, string | number | boolean | null>;
  /** How many parameters the run has in all. */
  params_total: number;
  tools_executed: string[];
  reports: RunReportFile[];
  /** Other details the engine's reader kept, as text. */
  extra: Record<string, string>;
  /** The tasks of the run, from its execution trace. Null without a trace
   *  (or a trace with no status); older backends omit it. */
  tasks?: RunTaskSummary | null;
  /** "pipeline version" pairs, when the folder holds runs of more than one
   *  pipeline or version. Older backends omit it. */
  identities_seen?: string[];
  /** How many run sub-folders the identity was read across, when more than
   *  the folder itself. Older backends omit it. */
  runs_scanned?: number | null;
}

/** The tasks of a run, by the status of each task's last attempt. */
export interface RunTaskSummary {
  /** The trace read: a real path or an `s3://` URL. */
  trace: string;
  total: number;
  completed: number;
  cached: number;
  /** Last attempt FAILED or ABORTED. */
  failed: number;
  /** Failed once, then completed (or cached). */
  retried: number;
  /** Last attempt in any other status: the run did not finish them. */
  other: number;
  /** The trace was bigger than the server reads: counts cover its start. */
  partial: boolean;
}

/** Response of POST /projects/run_file_preview: the start of one file of a
 *  run folder. */
export interface RunFilePreview {
  location: string;
  name: string;
  /** Bytes; null when unknown. */
  size: number | null;
  /** `none`: not previewable (binary, an HTML report, too large); `reason`
   *  says why. */
  format: 'table' | 'text' | 'none';
  columns: string[];
  /** Cells as text, long ones clipped. */
  rows: Array<Array<string | null>>;
  columns_total: number;
  /** Known for a parquet file and for a table read in full; null otherwise. */
  rows_total: number | null;
  text: string | null;
  /** Rows, columns or text were cut. */
  truncated: boolean;
  reason: string | null;
  /** column → inferred dtype, when the request asked for it (`inferTypes`)
   *  and the file is a table. Older backends omit it. */
  dtypes?: Record<string, string> | null;
  /** Lines before the table that were not read as part of it (leading `#` lines
   *  a default read drops, or the reader options' `skip_rows`). Project Builder
   *  backends only. */
  skipped_lines?: number;
  /** The first of them. */
  skipped_text?: string[];
  /** With reader options: why ingestion would refuse the file. */
  read_error?: string | null;
}

/** Read the start of one file of a run folder: its first rows as a table, or
 *  its first lines. `location` must be under `dataRoot`; the folder is read
 *  with the same checks as a dry run of `createProjectFromRun`. */
export async function previewRunFile(
  input: {
    dataRoot: string;
    location: string;
    storage?: RunStorageIn | null;
    maxRows?: number;
    /** Ask for each column's dtype (`RunFilePreview.dtypes`). */
    inferTypes?: boolean;
    /** Read a text table with this one-character separator, not the one its
     *  name or text implies. Older backends ignore it. */
    separator?: string | null;
    /** Columns shown of a table (30 when absent); ask for more to see them all. */
    maxColumns?: number;
    /** The collection's reader options (Project Builder): the file is read as
     *  ingestion reads it, no comment line dropped on the side. */
    reader?: Record<string, unknown> | null;
  },
  options: { signal?: AbortSignal } = {},
): Promise<RunFilePreview> {
  const res = await authFetch(`${API_BASE}/projects/run_file_preview`, {
    method: 'POST',
    body: JSON.stringify({
      data_root: input.dataRoot,
      location: input.location,
      max_rows: input.maxRows ?? 20,
      ...(input.storage ? { storage: input.storage } : {}),
      ...(input.inferTypes ? { infer_types: true } : {}),
      ...(input.separator ? { separator: input.separator } : {}),
      ...(input.maxColumns ? { max_columns: input.maxColumns } : {}),
      ...(input.reader ? { reader: input.reader } : {}),
    }),
    signal: options.signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to preview the file');
  return (await res.json()) as RunFilePreview;
}

/** Read the start of the file at a remote `s3://` or `https://` URL, before a
 *  table is made from it. The server fetches it through the same gateway as
 *  `createDataCollectionFromUrl`, so a refused host is refused here first. */
export async function previewRemoteUrl(
  url: string,
  options: { signal?: AbortSignal; maxRows?: number } = {},
): Promise<RunFilePreview> {
  const res = await authFetch(`${API_BASE}/datacollections/url_preview`, {
    method: 'POST',
    body: JSON.stringify({ url, max_rows: options.maxRows ?? 10 }),
    signal: options.signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to preview the URL');
  return (await res.json()) as RunFilePreview;
}

/** Response of GET /projects/folder_inspect: what one folder holds, and the
 *  pipeline and template recognised in it. */
export interface FolderInspection {
  /** The resolved location (a real path, or an `s3://.../` URL). */
  location: string;
  source: 'local' | 's3';
  name: string;
  looks_like_run: boolean;
  /** Run markers present, e.g. `pipeline_info`, `multiqc`. */
  markers: string[];
  folders: FolderContents;
  files: FolderContents;
  /** The listing was cut short, so the counts are a lower bound. */
  truncated: boolean;
  /** Null when no engine recognised the folder (or detection was off). */
  detected: DetectedTemplate | null;
  /** The run's own records, read with the detection. Null when no engine
   *  recognised the folder; older backends omit it. */
  run_info?: RunInfoSummary | null;
  /** A local folder that is not a run itself: its sub-folders that are, by
   *  name. Empty otherwise; older backends omit it. */
  child_runs?: string[];
}

/** Inspect one folder: its direct contents, its run markers and, unless
 *  `detect` is false, the pipeline, version and template recognised in it.
 *  `location` is an absolute path, a `~/...` path or an `s3://` URL. */
export async function inspectFolder(
  location: string,
  options: FolderRequestOptions & { detect?: boolean } = {},
): Promise<FolderInspection> {
  let res: Response;
  if (options.storage) {
    res = await postFolderRoute(
      'folder_inspect',
      { location, detect: options.detect !== false },
      options,
    );
  } else {
    const params = new URLSearchParams({ location });
    if (options.detect === false) params.set('detect', 'false');
    res = await authFetch(`${API_BASE}/projects/folder_inspect?${params.toString()}`, {
      signal: options.signal,
    });
  }
  if (!res.ok) await throwHttpDetailError(res, 'Failed to inspect the folder');
  return (await res.json()) as FolderInspection;
}

/** One run folder found below a location by `findRunFolders`. */
export interface FoundRunFolder {
  location: string;
  name: string;
  /** Path relative to the searched location, e.g. `a/run1`; `.` when the
   *  searched folder is itself a run folder. */
  relative: string;
  markers: string[];
  /** Filled for the first hits of a local search; null otherwise (inspect
   *  the folder on selection instead). */
  detected: DetectedTemplate | null;
}

/** Response of GET /projects/find_runs. */
export interface FindRunsResult {
  location: string;
  runs: FoundRunFolder[];
  /** A bound was hit (depth, folders visited, keys listed or hits kept), so
   *  more run folders may exist. */
  truncated: boolean;
  /** Folders visited (local) or object keys listed (S3). */
  scanned: number;
}

/** Look for run folders (folders holding `pipeline_info/` or `multiqc/`)
 *  below `location`. Bounded server-side; `truncated` says when a bound was
 *  hit. */
export async function findRunFolders(
  location: string,
  options: FolderRequestOptions = {},
): Promise<FindRunsResult> {
  const params = new URLSearchParams({ location });
  const res = options.storage
    ? await postFolderRoute('find_runs', { location }, options)
    : await authFetch(`${API_BASE}/projects/find_runs?${params.toString()}`, {
        signal: options.signal,
      });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to search for run folders');
  return (await res.json()) as FindRunsResult;
}

/** Try storage settings typed in for a private bucket before its project
 *  exists (`POST /projects/storage_test`): the bucket of `location` is
 *  reached, its region detected and one key listed under the location's
 *  prefix. Nothing is stored, the detected region included: put it in the
 *  region field. Settings no read could use, and a failed connection, come
 *  back as `{success: false, message}`; a location that is not `s3://` (422
 *  `s3_refused`), settings without the access key or its secret (422) and a
 *  refusal to the caller (403) throw an `ApiDetailError` carrying the
 *  server's `detail`. */
export async function testRunStorage(
  location: string,
  storage: RunStorageIn,
  options: Pick<FolderRequestOptions, 'signal'> = {},
): Promise<ProjectStorageTestResult> {
  const res = await authFetch(`${API_BASE}/projects/storage_test`, {
    method: 'POST',
    body: JSON.stringify({ location, storage }),
    signal: options.signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'The connection test did not run');
  return (await res.json()) as ProjectStorageTestResult;
}

// ── Project Builder ─────────────────────────────────────────────────────────
//
// `/projects/builder/*`: read a folder one level at a time, suggest a data
// collection for a file, list the files a collection would ingest, and turn
// the assembled draft into a template. Served by the API (authenticated, like
// the run-folder calls) and by `depictio project-builder <dir>`, a thin local
// server without auth where `/context`, `/plan` and `/write` stand in for
// project creation. The draft shapes live in `projectBuilder.ts`.

/** GET /projects/builder/capabilities: what this instance can build. A kind
 *  it does not have is listed unavailable with a reason; the page shows it
 *  disabled and never sends it. */
export interface BuilderCapabilities {
  mode: 'server' | 'standalone';
  dc_types: { type: BuilderDcType; available: boolean; reason: string | null }[];
  /** e.g. csv, tsv, parquet, feather, xls, xlsx (+ spatialdata). */
  table_formats: string[];
  /** The reader (polars) options allowed for csv/tsv tables. */
  reader_options: string[];
  /** The collection types a link may target. */
  link_target_types: string[];
  /** `events_enabled` null: unknown (standalone). */
  realtime: { events_enabled: boolean | null; reason: string | null };
  genomic_tracks: { assemblies: string[]; track_formats: string[] } | null;
  bioimage: { formats: string[] } | null;
}

/** One entry of a builder folder listing. */
export interface BuilderTreeEntry {
  name: string;
  /** Relative to the data root (POSIX). */
  path: string;
  is_dir: boolean;
  /** Bytes; null for a folder or when unknown. */
  size: number | null;
  /** A `*.zarr` folder: one pickable leaf, never opened. */
  store?: 'zarr' | null;
  /** On the default ignore list (pipeline bookkeeping, logs, reports): the
   *  rule that says so, else null. Older backends omit it. */
  ignored?: string | null;
  /** A file over 50 MB: shown with a badge, never added on its own. */
  large?: boolean;
}

/** Response of POST /projects/builder/tree: one folder level. */
export interface BuilderTreeListing {
  /** The folder listed, relative to the data root (`''` at its top). */
  path: string;
  entries: BuilderTreeEntry[];
  /** More entries exist than the server lists. */
  truncated: boolean;
  /** The data root is an `s3://` location. */
  is_remote: boolean;
  /** How to name the data root to a reader. */
  root_label: string;
}

/** A catalog output the suggested file is recognised as. */
export interface BuilderCatalogMatch {
  tool_id: string;
  output_id: string;
  renders: string[];
}

/** Response of POST /projects/builder/suggest: a data collection for a file,
 *  generalised over the other example files given. */
export interface BuilderSuggestion {
  /** The file sits under a run of a sequencing-runs workflow: the pattern is read inside each run. */
  in_run?: boolean;
  path: string;
  tag: string;
  /** null: the file is no table and no other kind of collection reads it
   *  (`reason` says what it is, "not a table (pdf)"). */
  type: BuilderDcType | null;
  /** Why `type` is null. */
  reason?: string | null;
  mode: BuilderScanMode;
  glob: string | null;
  regex: string | null;
  format: string | null;
  separator: string | null;
  catalog: BuilderCatalogMatch[];
  /** The file is a MultiQC parquet. */
  multiqc: boolean;
  /** What a `*.zarr` store holds; null for anything else. */
  store?: BuilderStoreSummary | null;
  /** A track file: its format and the index found next to it. */
  tracks?: { format: string; index: string | null } | null;
  /** A scan whose examples differ in ONE folder: the regex with that folder
   *  as a `{sample}` placeholder, and the wildcard that reads it. */
  path_wildcard?: { pattern: string; wildcards: BuilderWildcard[] } | null;
  /** What the reader should know about the file, e.g. why its suggested
   *  type is not available on this server. */
  warnings?: string[];
  /** The file is on the default ignore list (the rule), and/or over 50 MB. */
  ignored?: string | null;
  large?: boolean;
  /** Reader options the file needs to be read (skipped lines, no header, a
   *  types row, a header one name short); null when it reads as it is. */
  reader?: BuilderReaderOptions | null;
  /** Columns holding numbers written as text (`1,234`, `45%`): ingestion reads them as text. */
  hints?: { column: string; kind: 'thousands' | 'percent' }[];
}

/** What `/suggest` reads of a store: its format, NGFF version and elements. */
export interface BuilderStoreSummary {
  format: 'ome-zarr' | 'spatialdata';
  ngff_version: '0.4' | '0.5' | null;
  /** `images/<name>`. */
  images: string[];
  /** `tables/<name>`. */
  tables: string[];
}

/** `/match`'s checks of a genomic tracks manifest. */
export interface BuilderTracksCheck {
  rows: number;
  columns: string[];
  missing_uri_column: boolean;
  unknown_format: string[];
  duplicate_uris: string[];
  missing_files: string[];
  missing_indexes: string[];
  /** Only part of the manifest was checked. */
  truncated?: boolean;
  /** Absolute or file:// uris, which ingestion does not confine to the data
   *  root. */
  absolute_uris?: string[];
}

/** How one matched file's columns differ from the first file's. */
export interface BuilderSchemaMismatch {
  file: string;
  missing: string[];
  extra: string[];
  /** column → [first file's dtype, this file's dtype]. */
  changed: Record<string, [string, string]>;
}

/** Response of POST /projects/builder/match: exactly the files ingestion
 *  would scan for the collection (same walk, same regex rule, same bounds). */
export interface BuilderMatchResult {
  /** The regex the scan uses; null in single mode. */
  regex: string | null;
  /** Relative to the data root, the first 500. */
  files: string[];
  count: number;
  /** The run folders, for a sequencing-runs workflow. */
  runs: string[];
  truncated: boolean;
  /** column → dtype of the first file; null when it could not be read. */
  schema: Record<string, string> | null;
  /** Every file read shares the schema; null when not checked. */
  consistent: boolean | null;
  mismatches: BuilderSchemaMismatch[];
  /** Columns read as several numeric types, which ingestion widens (no conflict). */
  widened?: Record<string, { types: string[]; as: string }>;
  /** Indexed files whose index was not found next to them. */
  missing_indexes: string[];
  warnings: string[];
  /** Read as ingestion reads them: false when ingestion would refuse a file
   *  (`ingest_errors` names the first ones); null when nothing was judged. */
  ingest_ok?: boolean | null;
  ingest_failed?: number;
  ingest_errors?: { file: string; error: string }[];
  /** The matches are stores (`*.zarr` folders), not files. */
  stores?: boolean;
  /** Genomic tracks only: the manifest's checks. */
  tracks?: BuilderTracksCheck | null;
}

/** Response of POST /projects/builder/template. */
export interface BuilderTemplateResult {
  /** The inline template: what `from_run`, `/plan` and `/write` take. When
   *  the draft edits a shipped template, its own collections and links only
   *  (null when it adds none). */
  template: Record<string, unknown> | null;
  /** The template; for an edit, the shipped template with every edit applied. */
  yaml: string;
  /** `custom/<slug>`, or the shipped template's id. */
  template_id: string;
  warnings: string[];
  /** Collections the edits take out, with why (a dependant of one removed). */
  removed?: Record<string, string>;
  /** The same project as a project file, for `depictio ingest
   *  --project-config-path`: no `template` block, every location on the data
   *  root. Only when the root was sent, and null for an edit of a shipped
   *  template (that stays a template). */
  project_yaml?: string | null;
}

/** How a collection of a shipped template is read: one file, a folder scan,
 *  a recipe built from files and other collections, or derived otherwise
 *  (a join). */
export type BuilderBaseCollectionKind = 'file' | 'scan' | 'recipe' | 'derived' | 'other';

/** One input of a recipe, as the template points it. */
export interface BuilderBaseSource {
  ref: string;
  path: string | null;
  glob_pattern: string | null;
  /** The input is another collection, by tag. */
  dc_ref: string | null;
  optional: boolean;
  /** A file or glob input: it may be repointed. */
  editable: boolean;
}

/** One collection of a shipped template, read-only. */
export interface BuilderBaseCollection {
  tag: string;
  /** `table`, `multiqc`...; lowercase. */
  type: string;
  description: string | null;
  optional: boolean;
  kind: BuilderBaseCollectionKind;
  /** The file (relative to the data root) or the scan's regex, as written. */
  location: string | null;
  /** The `{name}` wildcards a scan's regex must keep. */
  wildcards: string[];
  /** What each wildcard matches, to match an edited pattern the way the scan
   *  reads it. Older backends omit it. */
  wildcard_defs?: Array<{ name: string; regex: string }>;
  /** The template variables its location reads. */
  variables: string[];
  /** What may be edited of its location: a path, a regex, or nothing (a
   *  location that is a variable is set through the variable). */
  edit: 'path' | 'regex' | null;
  recipe: string | null;
  sources: BuilderBaseSource[];
  /** The collections it is built from and cannot do without. */
  needs: string[];
}

export interface BuilderBaseWorkflow {
  name: string;
  engine: string | null;
  engine_version: string | null;
  version: string | null;
  repository_url: string | null;
  catalog: { name: string; url: string } | null;
  structure: BuilderWorkflowStructure;
  runs_regex: string | null;
  collections: BuilderBaseCollection[];
}

export interface BuilderBaseVariable {
  name: string;
  description: string | null;
  required: boolean;
  default: string | null;
}

/** Response of POST /projects/builder/from_template: a shipped template as
 *  the builder shows it, to be edited as a list of changes. */
export interface BuilderTemplateDescription {
  template_id: string;
  title: string | null;
  version: string | null;
  description: string | null;
  workflows: BuilderBaseWorkflow[];
  links: { source_tag: string; target_tag: string }[];
  /** The dashboard files it imports, relative to the template. */
  dashboards: string[];
  variables: BuilderBaseVariable[];
  /** How many conditional rules it carries. */
  conditionals: number;
}

/** A new location for a file or a folder scan of a shipped template. */
export interface BuilderScanEdit {
  path?: string;
  regex?: string;
}

/** A recipe input pointed at another file or files. */
export interface BuilderSourceEdit {
  path?: string;
  glob_pattern?: string;
}

/** What the reader changed of a template's workflow. A new `name` is the
 *  workflow's name in the project (its dashboards follow); an empty
 *  `catalog_name` / `catalog_url` / `repository_url` drops it. */
export interface BuilderWorkflowEdit {
  name?: string;
  version?: string;
  catalog_name?: string;
  catalog_url?: string;
  repository_url?: string;
  engine_version?: string;
}

/** The shipped template a draft edits, and the edits (`POST
 *  /builder/template`'s `base`). */
export interface BuilderTemplateBaseEdits {
  template_id: string;
  remove: string[];
  scans: Record<string, BuilderScanEdit>;
  sources: Record<string, Record<string, BuilderSourceEdit>>;
  /** By workflow name. */
  workflows: Record<string, BuilderWorkflowEdit>;
}

/** `edits` of POST /projects/from_run: the base's edits and the draft's own
 *  collections (the `template` of `builderTemplate`). */
export interface FromRunTemplateEdits extends Omit<BuilderTemplateBaseEdits, 'template_id'> {
  additions: Record<string, unknown> | null;
}

/** Response of POST /projects/builder/metadata: what a workflow's repository
 *  says about it. `sources` names where each piece came from; `blocked` means
 *  the server may not fetch that URL. */
export interface BuilderRepoMetadata {
  name?: string | null;
  engine?: string | null;
  version?: string | null;
  catalog?: { name: string; url: string } | null;
  description?: string | null;
  author?: string | null;
  license?: string | null;
  homepage?: string | null;
  repository_url: string;
  /** Data URIs. */
  logo_light?: string | null;
  logo_dark?: string | null;
  sources: string[];
  blocked?: boolean;
}

/** Response of GET /projects/builder/context (standalone server only). */
export interface BuilderContext {
  mode: 'standalone';
  /** The folder the builder was launched on, absolute. */
  data_root: string;
  /** Where `/write` puts the template bundle. */
  out_dir: string;
  /** The project file `/write` makes, absolute. */
  project_file?: string;
  /** The folder the builder was started from: paths are shown relative to it. */
  launch_dir?: string;
  /** The home folder, for `~/...` display. */
  home?: string;
  writable: boolean;
  /** `depictio ingest <dir> --template <bundle>`. */
  ingest_command?: string | null;
  /** `depictio watch <dir> --template <bundle>`: keeps a realtime project fed. */
  watch_command?: string | null;
}

/** Response of POST /projects/builder/write (standalone server only). */
export interface BuilderWriteResult {
  path: string;
  yaml: string;
  /** e.g. `depictio ingest <dir> --template <bundle>`. */
  ingest_command: string;
  /** e.g. `depictio watch <dir> --template <bundle>`. */
  watch_command?: string | null;
}

/** Response of POST /projects/builder/tracks_manifest: a manifest for track
 *  files (`track_id, sample, format, uri, index_uri, name`), uris relative to
 *  the data root. */
export interface BuilderTracksManifest {
  columns: string[];
  rows: Record<string, string>[];
  tsv: string;
  warnings: string[];
}

/** Request settings shared by the builder calls. */
export interface BuilderRequestOptions {
  signal?: AbortSignal;
}

async function postBuilder<T>(
  route: string,
  body: Record<string, unknown>,
  fallback: string,
  options: BuilderRequestOptions,
): Promise<T> {
  const res = await authFetch(`${API_BASE}/projects/builder/${route}`, {
    method: 'POST',
    body: JSON.stringify(body),
    signal: options.signal,
  });
  if (!res.ok) await throwHttpDetailError(res, fallback);
  return (await res.json()) as T;
}

/** The root as the builder routes take it: connection details only for an
 *  `s3://` location, never an empty object. */
function builderRoot(root: BuilderRootSpec): BuilderRootSpec {
  return root.storage ? { data_root: root.data_root, storage: root.storage } : { data_root: root.data_root };
}

/** What this instance can build (both modes). */
export async function builderCapabilities(
  options: BuilderRequestOptions = {},
): Promise<BuilderCapabilities> {
  const res = await authFetch(`${API_BASE}/projects/builder/capabilities`, { signal: options.signal });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to read what the builder supports');
  return (await res.json()) as BuilderCapabilities;
}

/** List one folder level of the data root (`path` relative to it, `''` for
 *  its top). A private bucket refused for want of its details throws an
 *  `ApiDetailError` with an S3 code (`s3_refused`, `s3_access_denied`). */
export function builderTree(
  root: BuilderRootSpec,
  path: string,
  options: BuilderRequestOptions = {},
): Promise<BuilderTreeListing> {
  return postBuilder('tree', { root: builderRoot(root), path }, 'Failed to list the folder', options);
}

/** Suggest a data collection for `path`, generalised over `examples` (other
 *  files of the same collection, relative to the data root). */
export function builderSuggest(
  root: BuilderRootSpec,
  path: string,
  examples: string[] = [],
  options: BuilderRequestOptions = {},
  workflow: { structure: BuilderWorkflowStructure; runs_regex?: string | null } = { structure: 'flat' },
): Promise<BuilderSuggestion> {
  return postBuilder(
    'suggest',
    {
      root: builderRoot(root),
      path,
      ...(examples.length ? { examples } : {}),
      ...(workflow.structure === 'sequencing-runs'
        ? { structure: workflow.structure, ...(workflow.runs_regex?.trim() ? { runs_regex: workflow.runs_regex } : {}) }
        : {}),
    },
    'Failed to read the file',
    options,
  );
}

/** Response of POST /projects/builder/runs_regex. */
export interface BuilderRunsRegex {
  /** The regex read off the first-level folders; null when they share no shape. */
  regex: string | null;
  /** The folders it matches, sorted. */
  runs: string[];
  /** First-level folders the root holds. */
  folders: number;
  /** Folders it leaves out (a few, by name). */
  skipped: string[];
  truncated: boolean;
}

/** Guess the runs regex of a `sequencing-runs` workflow from the data root's
 *  first-level folders. */
export function builderRunsRegex(
  root: BuilderRootSpec,
  options: BuilderRequestOptions = {},
): Promise<BuilderRunsRegex> {
  return postBuilder('runs_regex', { root: builderRoot(root) }, 'Failed to read the folders', options);
}

/** Response of POST /projects/builder/runs_overview. */
export interface BuilderRunsShape {
  shape: string;
  /** In how many of the runs read the shape is found. */
  runs: number;
  /** A real file of that shape, from the first run that holds it, relative to
   *  the data root: what a collection for the shape is suggested from. */
  example: string;
  /** What a collection for it would be: a table (csv, tsv, parquet), MultiQC,
   *  a text that may be one (`maybe_table`), a type of its own, or no table. */
  kind?: 'table' | 'multiqc' | 'maybe_table' | 'other' | 'not_table';
  /** 0 first: tables, then maybe-tables, other types, then non-tables. */
  rank?: number;
  /** Why it is no table ("not a table (json)"). */
  reason?: string | null;
  /** The example file is over 50 MB: never added on its own. */
  large?: boolean;
}

export interface BuilderRunsOverview {
  regex: string;
  /** Folders of the data root the regex takes as runs. */
  runs_total: number;
  /** The first of them, by name. */
  runs: string[];
  /** How many runs were read for the layout (capped). */
  runs_read: number;
  /** First-level folders the regex leaves out. */
  skipped: string[];
  /** Files seen in the runs read. */
  files: number;
  /** Shapes in all (the layout lists the first ones), and files left aside by
   *  the default ignore list. */
  layout_total?: number;
  ignored_files?: number;
  /** The shapes of the files the runs hold (`*` for a name that belongs to
   *  one run), with how many runs hold each. */
  layout: BuilderRunsShape[];
  /** Runs that hold the whole layout. */
  consistent: number;
  deviating: { run: string; files: number; missing: string[]; extra: string[] }[];
  deviating_total: number;
  /** Something was left unread (many runs, many files, a capped listing). */
  truncated: boolean;
}

/** What a runs regex takes in: the runs, the layout their files share and the
 *  runs that depart from it. */
export function builderRunsOverview(
  root: BuilderRootSpec,
  runsRegex: string,
  options: BuilderRequestOptions = {},
): Promise<BuilderRunsOverview> {
  return postBuilder(
    'runs_overview',
    { root: builderRoot(root), runs_regex: runsRegex },
    'Failed to read the runs',
    options,
  );
}

/** The files `collection` would ingest under `workflow`'s structure. */
export function builderMatch(
  root: BuilderRootSpec,
  workflow: { structure: BuilderWorkflowStructure; runs_regex?: string | null },
  collection: BuilderDcDraft,
  options: BuilderRequestOptions = {},
): Promise<BuilderMatchResult> {
  return postBuilder(
    'match',
    {
      root: builderRoot(root),
      workflow:
        workflow.structure === 'sequencing-runs'
          ? { structure: workflow.structure, runs_regex: workflow.runs_regex ?? null }
          : { structure: workflow.structure },
      collection,
    },
    'Failed to match the files',
    options,
  );
}

/** A link of the draft, as the check reads it. */
export interface BuilderLinkCheckRef {
  source_tag: string;
  source_column: string;
  target_tag: string;
  resolver?: string | null;
  target_field?: string | null;
  pattern?: string | null;
}

/** A link worth making: the values of `source_column` found in the target. */
export interface BuilderLinkSuggestion {
  source_tag: string;
  source_column: string;
  target_tag: string;
  /** The target's column, or `sample_name` for a MultiQC report. */
  target_field: string;
  resolver: string;
  matched: number;
  total: number;
  /** Source values reached, and the target values they reach (three at most). */
  source_examples: string[];
  target_examples: string[];
  /** The source is a metadata table. */
  metadata: boolean;
  /** The target's values were read from a sample of its files: `matched` is a lower bound. */
  partial?: boolean;
}

/** How many source values a link reaches in its target; `unchecked` says why not. */
export interface BuilderLinkCheck {
  status: 'full' | 'partial' | 'none' | 'unchecked';
  matched?: number;
  total?: number;
  /** Source values not reached (the ones reached when all are), three at most. */
  source_examples?: string[];
  /** Target values no source value reaches (the ones reached when all are). */
  target_examples?: string[];
  reason?: string;
  /** Read from a sample of the files, rows or values. */
  sampled?: boolean;
  /** The target was read from a sample: `matched` is a lower bound, and the
   *  `source_examples` are values not verified there, not values known missing. */
  unverified?: boolean;
  /** Files read of the files matched, when the sample is of files. */
  sample?: { read: number; total: number } | null;
}

/** One column of a collection as the files hold it (a bounded sample of all the
 *  matched files, not one), with the other collections that hold its values. */
export interface BuilderColumnInfo {
  name: string;
  dtype: 'String' | 'Int64' | 'Float64';
  /** Distinct values in the sample (at least this many when `capped`). */
  distinct: number;
  capped: boolean;
  /** The first few distinct values, to show. */
  examples: string[];
  /** The first hundred or so, to search in. */
  values: string[];
  /** A scan wildcard: its values come from the file names. */
  from_file_name: boolean;
  matches: { tag: string; field: string; resolver: string; matched: number; total: number }[];
}

/** A column of the source and a field of the target that share values. */
export interface BuilderColumnPair {
  source_column: string;
  target_field: string;
  resolver: string;
  matched: number;
  total: number;
  source_examples: string[];
  target_examples: string[];
  /** The target's values were read from a sample of its files: `matched` is a lower bound. */
  partial?: boolean;
}

/** Response of POST /projects/builder/links_check. */
export interface BuilderLinksCheck {
  suggestions: BuilderLinkSuggestion[];
  /** One per link sent, in order. */
  checks: BuilderLinkCheck[];
  /** The columns of `columnsOf`, wildcards first; empty when not asked for. */
  columns: BuilderColumnInfo[];
  /** The column pairs of `compare` that share values; empty when not asked for. */
  pairs: BuilderColumnPair[];
  collections: Record<string, { problem: string | null; sampled: boolean }>;
}

/** Whether the values of the draft's collections meet: the links worth making
 *  (`suggest`) and each of `links` checked. `collections` carry the files each
 *  matched (root-relative); the server reads a bounded sample of them. */
export function builderLinksCheck(
  root: BuilderRootSpec,
  collections: { collection: BuilderDcDraft; files: string[] }[],
  links: BuilderLinkCheckRef[],
  options: BuilderRequestOptions & {
    suggest?: boolean;
    /** The tag of a collection whose columns are wanted. */
    columnsOf?: string | null;
    /** [source tag, target tag]: the column pairs they share values in. */
    compare?: [string, string] | null;
  } = {},
): Promise<BuilderLinksCheck> {
  const { suggest = true, columnsOf = null, compare = null, ...request } = options;
  return postBuilder(
    'links_check',
    { root: builderRoot(root), collections, links, suggest, columns_of: columnsOf, compare },
    'Failed to check the links',
    request,
  );
}

/** Turn the draft into a template. `remote` is true for an `s3://` root. A
 *  draft breaking a rule is a 422 with code `inline_template_invalid`.
 *  `dataRoot`: the root the draft reads; with it, the answer also holds the
 *  project file (`project_yaml`). */
export function builderTemplate(
  draft: BuilderProjectDraft,
  remote: boolean,
  options: BuilderRequestOptions = {},
  base: BuilderTemplateBaseEdits | null = null,
  dataRoot: string | null = null,
): Promise<BuilderTemplateResult> {
  return postBuilder(
    'template',
    { draft, remote, ...(base ? { base } : {}), ...(dataRoot ? { data_root: dataRoot } : {}) },
    'Failed to build the template',
    options,
  );
}

/** A shipped template (`nf-core/viralrecon/3.0.0`, `latest` aliases
 *  included) as the builder shows it: its collections read-only, to remove,
 *  repoint or add to. */
export function builderFromTemplate(
  templateId: string,
  options: BuilderRequestOptions = {},
): Promise<BuilderTemplateDescription> {
  return postBuilder(
    'from_template',
    { template_id: templateId },
    'Failed to read the template',
    options,
  );
}

/** What a workflow repository says about the workflow. */
export function builderMetadata(
  repoUrl: string,
  options: BuilderRequestOptions = {},
): Promise<BuilderRepoMetadata> {
  return postBuilder('metadata', { repo_url: repoUrl }, 'Failed to fetch the metadata', options);
}

/** The folder a standalone builder was launched on (`depictio
 *  project-builder <dir>`). */
export async function builderContext(options: BuilderRequestOptions = {}): Promise<BuilderContext> {
  const res = await authFetch(`${API_BASE}/projects/builder/context`, { signal: options.signal });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to read the builder context');
  return (await res.json()) as BuilderContext;
}

/** Standalone only: what ingesting the folder with `template` would find, as
 *  a dry-run `FromRunReport` (no project id). */
export function builderPlan(
  template: Record<string, unknown>,
  options: BuilderRequestOptions = {},
): Promise<FromRunReport> {
  return postBuilder('plan', { template }, 'Failed to plan the ingestion', options);
}

/** A manifest for `files` (track files, relative to the data root); the
 *  sample is read with `sampleRegex` when given. Refusals: 422 `tracks_none`,
 *  `tracks_too_many`, `sample_regex_invalid`; 404 `file_missing`. */
export function builderTracksManifest(
  root: BuilderRootSpec,
  files: string[],
  sampleRegex: string | null = null,
  options: BuilderRequestOptions = {},
): Promise<BuilderTracksManifest> {
  return postBuilder(
    'tracks_manifest',
    { root: builderRoot(root), files, ...(sampleRegex ? { sample_regex: sampleRegex } : {}) },
    'Failed to build the manifest',
    options,
  );
}

/** Standalone only: write a manifest as `<bundle dir>/<name>.tsv`; answers
 *  its path relative to the data root. 409 `manifest_exists` unless
 *  `overwrite`; 409 `manifest_outside_root` when the bundle folder is not
 *  inside the data root (download it instead). */
export function builderWriteManifest(
  name: string,
  tsv: string,
  overwrite = false,
  options: BuilderRequestOptions = {},
): Promise<{ path: string }> {
  return postBuilder(
    'write_manifest',
    { name, tsv, ...(overwrite ? { overwrite: true } : {}) },
    'Failed to write the manifest',
    options,
  );
}

/** Standalone only: write the template bundle next to the data. An existing
 *  bundle is a 409 with code `bundle_exists` unless `overwrite`. */
export function builderWrite(
  template: Record<string, unknown>,
  overwrite: boolean,
  options: BuilderRequestOptions = {},
): Promise<BuilderWriteResult> {
  return postBuilder('write', { template, overwrite }, 'Failed to write the template', options);
}

/** Per-DC status of a manifest refresh. A synchronous refresh reports
 *  `ingested` / `failed` (or `planned` under `dry_run`); a polled async run
 *  additionally passes through `dispatched` (queued for a worker) and
 *  `running`. Mirrors `_REFRESH_STEP_TO_DC_STATUS` server-side. */
export type ManifestRefreshStatus =
  | 'ingested'
  | 'failed'
  | 'planned'
  | 'dispatched'
  | 'running'
  /** An optional collection whose source is absent from the run folder: nominal, never a worker task. */
  | 'skipped';

/** One data collection of a manifest refresh (`ManifestIngestDCResult`
 *  server-side). `data_collection_id` is empty for a polled run whose project
 *  has since been deleted. `message` explains a `failed` row, including the
 *  pre-flight skips (manifest unreachable, type dropped from the manifest)
 *  that never reach a worker. */
export interface ManifestRefreshEntry {
  data_collection_tag: string;
  data_collection_id: string | null;
  entries: number;
  status: ManifestRefreshStatus;
  message: string | null;
}

/** Report of POST /projects/refresh_manifest and of the poll endpoint
 *  GET /projects/refresh_manifest/{run_id}. `run_id` is set when the refresh
 *  was fanned out to workers (`async_run`); `success` flips once every row is
 *  `ingested`. */
export interface ManifestRefreshReport {
  project_id: string;
  refreshed: ManifestRefreshEntry[];
  run_id: string | null;
  dry_run: boolean;
  success: boolean;
}

/** Inputs for POST /projects/refresh_manifest. `dataCollectionTag` restricts
 *  the refresh to one re-readable collection (all of them otherwise);
 *  `dryRun` only reports per-DC entry counts; `asyncRun` dispatches the
 *  per-DC re-ingestion to workers and returns a `run_id` to poll with
 *  `getManifestRefreshRun`. */
export interface RefreshManifestInput {
  projectId: string;
  dataCollectionTag?: string | null;
  dryRun?: boolean;
  asyncRun?: boolean;
  /** Read every file again and rebuild every collection. By default only new
   *  or changed files are read, and a collection none of whose files moved is
   *  left as it is. */
  full?: boolean;
}

/** Re-read and re-ingest the data collections whose source this server can
 *  still reach, whatever their scan mode (owners and editors; admins only in
 *  public mode). Backend errors carry actionable `{detail}` strings (nothing
 *  re-readable, unknown tag, no edit permission) and are surfaced verbatim. */
export async function refreshManifest(
  input: RefreshManifestInput,
): Promise<ManifestRefreshReport> {
  const res = await authFetch(`${API_BASE}/projects/refresh_manifest`, {
    method: 'POST',
    body: JSON.stringify({
      project_id: input.projectId,
      data_collection_tag: input.dataCollectionTag ?? null,
      dry_run: Boolean(input.dryRun),
      async_run: Boolean(input.asyncRun),
      full: Boolean(input.full),
    }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to refresh data');
  return (await res.json()) as ManifestRefreshReport;
}

/** Poll an async manifest refresh by the `run_id` that `refreshManifest`
 *  returned. Only the user who started the run (or an admin) may read it. */
export async function getManifestRefreshRun(
  runId: string,
): Promise<ManifestRefreshReport> {
  const res = await authFetch(
    `${API_BASE}/projects/refresh_manifest/${encodeURIComponent(runId)}`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load manifest refresh status');
  return (await res.json()) as ManifestRefreshReport;
}

/** A variable a project template accepts. `MANIFEST_URL` is special-cased by
 *  the from-manifest endpoint and must not be collected from the user. */
export interface TemplateVariable {
  name: string;
  description: string | null;
  required: boolean;
  default: string | null;
}

/** One entry from GET /projects/templates. Only templates with
 *  `manifest_capable` can back the from-manifest flow, and only those with
 *  `run_folder_capable` the from-run-folder flow. */
export interface TemplateInfo {
  template_id: string;
  name: string;
  description: string | null;
  /** The template's own revision, not the pipeline version it targets (that
   *  one is the version segment of `template_id`). */
  version: string | null;
  manifest_capable: boolean;
  variables: TemplateVariable[];
  dashboards: string[];
  /** The template resolves against a run folder and scans under it. Older
   *  backends omit it. */
  run_folder_capable?: boolean;
  /** First id segment, e.g. `nf-core`. Older backends omit it. */
  source?: string | null;
  /** Id without its version, e.g. `nf-core/ampliseq`. Older backends omit it. */
  pipeline?: string | null;
  /** Workflow engine when the template declares it, e.g. `nextflow`. */
  engine?: string | null;
}

/** Envelope returned by GET /projects/templates. */
export interface TemplateListResponse {
  templates: TemplateInfo[];
}

/** List the project templates known to the backend, unwrapping the
 *  `{templates}` envelope. */
export async function listProjectTemplates(): Promise<TemplateInfo[]> {
  const res = await authFetch(`${API_BASE}/projects/templates`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list project templates');
  const body = (await res.json()) as TemplateListResponse;
  return body.templates ?? [];
}

/** Fields editable via the Edit modal. Update-project endpoint accepts a
 *  full Project, so the caller fetches the existing project, merges these
 *  fields, and PUTs the merged document. */
export interface EditProjectInput {
  name?: string;
  data_management_platform_project_url?: string | null;
}

/** Update a project. Fetches current project, merges editable fields, PUTs
 *  the full payload (the backend endpoint requires a complete Project body). */
export async function updateProject(
  projectId: string,
  input: EditProjectInput,
): Promise<void> {
  const { project } = await fetchProject(projectId, { skipEnrichment: true });
  const merged: Record<string, unknown> = { ...project, ...input };
  const res = await authFetch(`${API_BASE}/projects/update`, {
    method: 'PUT',
    body: JSON.stringify(merged),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to update project');
}

/** Cascading delete: the backend removes S3 objects, delta tables, files,
 *  data collections, runs, MultiQC, JBrowse refs, AND child dashboards. */
export async function deleteProject(projectId: string): Promise<void> {
  const params = new URLSearchParams({ project_id: projectId });
  const res = await authFetch(`${API_BASE}/projects/delete?${params}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpError(res, 'Failed to delete project');
}

/** Admin-only: freeze a project's dashboards (published read-only). */
export async function lockProject(
  projectId: string,
  reason?: string,
): Promise<{ success: boolean; published_lock: PublishedLock | null }> {
  const res = await authFetch(`${API_BASE}/projects/${encodeURIComponent(projectId)}/lock`, {
    method: 'POST',
    body: JSON.stringify(reason ? { reason } : {}),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to lock project');
  return res.json();
}

/** Admin-only: lift the published read-only lock. */
export async function unlockProject(
  projectId: string,
  reason?: string,
): Promise<{ success: boolean; published_lock: null }> {
  const res = await authFetch(`${API_BASE}/projects/${encodeURIComponent(projectId)}/unlock`, {
    method: 'POST',
    body: JSON.stringify(reason ? { reason } : {}),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to unlock project');
  return res.json();
}

// ── Server-to-server project push (issue #1303) ────────────────────────────

const MIGRATE_BASE = `${API_BASE}/migrate`;

export type MigrationRequestStatus =
  | 'pending'
  | 'importing'
  | 'imported'
  | 'rejected'
  | 'failed'
  | 'superseded'
  | (string & {});

export type MigrationTransferMode = 'inline' | 'server_side_copy';

export interface MigrationRequestSummary {
  id: string;
  status: MigrationRequestStatus;
  source_name: string;
  source_instance: string | null;
  /** The sender's public URL as its bundle states it (absent on older senders). */
  source_url?: string | null;
  source_depictio_version: string | null;
  requester: { email: string | null; name: string | null };
  project_id: string;
  project_name: string;
  transfer_mode: MigrationTransferMode;
  bundle_bytes: number | null;
  created_at: string;
  updated_at: string;
  conflict: 'none' | 're_push' | 'foreign' | (string & {});
  existing_locked: boolean;
  error_count: number;
  warning_count: number;
  /** How the sender authenticated: a pairing key (reviewed here) or an invite code. */
  credential_type?: 'pairing_key' | 'invite_code' | (string & {});
  invite_id?: string | null;
  /** A failed import the admin may start again. */
  retryable?: boolean;
  /** Why it failed (failed requests only). */
  error?: string | null;
}

export interface MigrationDashboardSummary {
  id: string;
  title: string | null;
  icon: string | null;
  icon_color: string | null;
  /** Set on a child tab: the id of the dashboard it belongs to. */
  parent_dashboard_id: string | null;
}

export interface MigrationDcSummary {
  id: string | null;
  tag: string | null;
  type: string | null;
  description: string | null;
  workflow: string | null;
}

/** Full request document. `report` is a BundleReport dump recomputed against
 *  the current state; its inner shape is loosely typed on purpose. */
export interface MigrationRequestDetail extends Omit<MigrationRequestSummary, 'requester'> {
  requester?: { email: string | null; name: string | null; source_user_id?: string | null };
  message?: string | null;
  report?: {
    errors?: string[];
    warnings?: string[];
    document_counts?: Record<string, number>;
    dashboards_added?: unknown[];
    dashboards_replaced?: unknown[];
    dashboards_removed?: unknown[];
    total_bytes?: number;
    object_count?: number;
    /** The bundle's dashboards, as an admin recognises them. */
    dashboards?: MigrationDashboardSummary[];
    /** The project's data collections, as an admin recognises them. */
    data_collections?: MigrationDcSummary[];
    [k: string]: unknown;
  } | null;
  /** The note typed when the invite was issued (invite pushes only). */
  invite_note?: string | null;
  /** Last characters of the invite code, never the code. */
  invite_code_hint?: string | null;
  requester_has_account: boolean;
  target_depictio_version: string | null;
  lock_imported_default: boolean;
  decision?: { action: string; at: string; reason: string | null } | null;
  result?: { project_id: string; locked: boolean; made_public: boolean } | null;
  error?: string | null;
  superseded_by?: string | null;
  [k: string]: unknown;
}

export async function listMigrationRequests(status?: string): Promise<MigrationRequestSummary[]> {
  const qs = status ? `?${new URLSearchParams({ status })}` : '';
  const res = await authFetch(`${MIGRATE_BASE}/requests/${qs}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list migration requests');
  const body = (await res.json()) as { requests?: MigrationRequestSummary[] };
  return body.requests ?? [];
}

/** Queue new thumbnails for the dashboards an imported request brought in. */
export async function regenerateMigrationThumbnails(
  id: string,
): Promise<{ queued: number; dashboards: number }> {
  const res = await authFetch(`${MIGRATE_BASE}/requests/${encodeURIComponent(id)}/thumbnails`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to queue thumbnails');
  return res.json();
}

export async function getMigrationRequest(id: string): Promise<MigrationRequestDetail> {
  const res = await authFetch(`${MIGRATE_BASE}/requests/${encodeURIComponent(id)}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load migration request');
  return res.json();
}

export async function approveMigrationRequest(
  id: string,
  body: { lock: boolean; make_public: boolean },
): Promise<{ id: string; status: MigrationRequestStatus }> {
  const res = await authFetch(`${MIGRATE_BASE}/requests/${encodeURIComponent(id)}/approve`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to approve migration request');
  return res.json();
}

export async function rejectMigrationRequest(
  id: string,
  reason: string,
): Promise<{ id: string; status: MigrationRequestStatus }> {
  const res = await authFetch(`${MIGRATE_BASE}/requests/${encodeURIComponent(id)}/reject`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to reject migration request');
  return res.json();
}

export async function revalidateMigrationRequest(
  id: string,
): Promise<{ id: string; report: NonNullable<MigrationRequestDetail['report']> }> {
  const res = await authFetch(`${MIGRATE_BASE}/requests/${encodeURIComponent(id)}/revalidate`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to revalidate migration request');
  return res.json();
}

export interface MigrationTarget {
  id: string;
  name: string;
  url: string;
  source: 'env' | 'ui';
  credential_type?: string;
  /** Admin listing only. */
  key_fingerprint?: string;
}

export interface MigrationTargetList {
  targets: MigrationTarget[];
  allow_ui_targets: boolean;
}

export async function listMigrationTargets(): Promise<MigrationTargetList> {
  const res = await authFetch(`${MIGRATE_BASE}/targets/`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list push targets');
  const body = (await res.json()) as Partial<MigrationTargetList>;
  return { targets: body.targets ?? [], allow_ui_targets: !!body.allow_ui_targets };
}

export async function createMigrationTarget(input: {
  name: string;
  url: string;
  pairing_key: string;
}): Promise<MigrationTarget> {
  const res = await authFetch(`${MIGRATE_BASE}/targets/`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to add push target');
  return res.json();
}

export async function deleteMigrationTarget(id: string): Promise<{ deleted: boolean }> {
  const res = await authFetch(`${MIGRATE_BASE}/targets/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete push target');
  return res.json();
}

/** Targets any signed-in user may push to (no fingerprint). */
export async function listPushTargets(): Promise<MigrationTarget[]> {
  const res = await authFetch(`${MIGRATE_BASE}/push/targets`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list push targets');
  const body = (await res.json()) as { targets?: MigrationTarget[] };
  return body.targets ?? [];
}

export type PushRemoteStatus =
  | 'pending'
  | 'importing'
  | 'imported'
  | 'rejected'
  | 'failed'
  | 'expired'
  | 'superseded'
  | (string & {});

/** Where a push goes: a registered target, or a destination URL + invite code
 *  (the code is sent once and never stored by the source). */
export type PushDestination =
  | { target_id: string }
  | { destination_url: string; invite_code: string };

export interface PushInviteInfo {
  lock_on_import: boolean;
  expires_at: string | null;
  /** The project this code already brought, once it has brought one. */
  project_id?: string | null;
  project_name: string | null;
  imports_immediately: boolean;
}

export interface PushPreflightResult {
  target: { id: string; name: string; url?: string };
  remote_info: {
    credential_type?: 'pairing_key' | 'invite_code' | (string & {});
    invite?: PushInviteInfo | null;
    [k: string]: unknown;
  };
  preflight: {
    ok?: boolean;
    conflict?: 'none' | 're_push' | 'foreign' | (string & {});
    existing_project_name?: string | null;
    existing_locked?: boolean;
    requester_has_account?: boolean;
    pending_requests?: number;
    remaining_today?: number;
    max_bundle_bytes?: number;
    transfer_mode?: MigrationTransferMode;
    errors?: string[];
    warnings?: string[];
    [k: string]: unknown;
  };
  transfer_mode: MigrationTransferMode;
  total_bytes: number;
  object_count: number;
  can_push: boolean;
  /** A push of this project is already building or uploading. */
  in_flight?: boolean;
  errors: string[];
  warnings: string[];
}

/** Dry-run a push: validates the destination and reports what would happen. */
export async function checkPush(
  projectId: string,
  destination: PushDestination,
): Promise<PushPreflightResult> {
  const res = await authFetch(`${MIGRATE_BASE}/push/check`, {
    method: 'POST',
    body: JSON.stringify({ project_id: projectId, ...destination }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Push pre-flight failed');
  return res.json();
}

export interface PushDestinations {
  /** Whether ad-hoc destination URL + invite code pushes are allowed. */
  enabled: boolean;
  /** Allowed destination domains (empty: any). */
  domains: string[];
  /** Destination URLs this user pushed to recently (codes are never stored). */
  recent: string[];
}

export async function getPushDestinations(): Promise<PushDestinations> {
  const res = await authFetch(`${MIGRATE_BASE}/push/destinations`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load push destinations');
  const body = (await res.json()) as Partial<PushDestinations>;
  return {
    enabled: !!body.enabled,
    domains: body.domains ?? [],
    recent: body.recent ?? [],
  };
}

export type MigrationPushStatus = 'building' | 'uploading' | 'submitted' | 'failed';

export interface MigrationPush {
  id: string;
  status: MigrationPushStatus | (string & {});
  project_id: string;
  project_name?: string;
  /** `env:x`, a UI target id, or `adhoc` (destination URL + invite code). */
  target_id?: string;
  target_name?: string;
  target_url?: string;
  credential_type?: 'pairing_key' | 'invite_code' | (string & {});
  retry_of?: string | null;
  requested_by_email?: string | null;
  message?: string | null;
  transfer_mode?: MigrationTransferMode;
  bundle_bytes?: number | null;
  remote_request_id?: string | null;
  remote_status?: PushRemoteStatus | null;
  remote_result?: { project_id: string; locked: boolean; made_public: boolean } | null;
  error?: string | null;
  created_at?: string;
  updated_at?: string;
}

export async function startPush(
  projectId: string,
  destination: PushDestination,
  message?: string,
): Promise<{ push_id: string; status: string }> {
  const res = await authFetch(`${MIGRATE_BASE}/push/`, {
    method: 'POST',
    body: JSON.stringify({
      project_id: projectId,
      ...destination,
      ...(message ? { message } : {}),
    }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to start push');
  return res.json();
}

export async function listPushes(projectId?: string): Promise<MigrationPush[]> {
  const qs = projectId ? `?${new URLSearchParams({ project_id: projectId })}` : '';
  const res = await authFetch(`${MIGRATE_BASE}/push/${qs}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list pushes');
  const body = (await res.json()) as { pushes?: MigrationPush[] };
  return body.pushes ?? [];
}

export async function getPush(pushId: string): Promise<MigrationPush> {
  const res = await authFetch(`${MIGRATE_BASE}/push/${encodeURIComponent(pushId)}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load push');
  return res.json();
}

/** Start a failed push again. An ad-hoc push needs its invite code re-entered. */
export async function retryPush(
  pushId: string,
  inviteCode?: string,
): Promise<{ push_id: string; status: string }> {
  const res = await authFetch(`${MIGRATE_BASE}/push/${encodeURIComponent(pushId)}/retry`, {
    method: 'POST',
    body: JSON.stringify(inviteCode ? { invite_code: inviteCode } : {}),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to retry push');
  return res.json();
}

// ── Invite codes (target side, admin only) ──

export type MigrationInviteState = 'active' | 'expired' | 'revoked';

export interface MigrationInvite {
  id: string;
  state: MigrationInviteState;
  lock_on_import: boolean;
  note: string | null;
  /** Last 4 characters of the code. */
  code_hint: string;
  created_at: string;
  created_by_email: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  used_at: string | null;
  last_used_at: string | null;
  use_count: number;
  request_ids: string[];
  /** Set by the first accepted push: the code then carries only this project. */
  project_id: string | null;
  project_name: string | null;
}

export interface MigrationInviteDefaults {
  ttl_days: number;
  max_ttl_days: number;
  lock_on_import: boolean;
}

export interface MigrationInviteList {
  invites: MigrationInvite[];
  inbound_enabled: boolean;
  defaults: MigrationInviteDefaults;
}

export async function listMigrationInvites(): Promise<MigrationInviteList> {
  const res = await authFetch(`${MIGRATE_BASE}/invites`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list invitations');
  const body = (await res.json()) as Partial<MigrationInviteList>;
  return {
    invites: body.invites ?? [],
    inbound_enabled: !!body.inbound_enabled,
    defaults: body.defaults ?? {
      ttl_days: 30,
      max_ttl_days: 365,
      lock_on_import: true,
    },
  };
}

/** The only answer that ever carries the plain code. */
export async function createMigrationInvite(input: {
  lock_on_import: boolean;
  expires_in_hours?: number;
  note?: string;
}): Promise<MigrationInvite & { code: string }> {
  const res = await authFetch(`${MIGRATE_BASE}/invites`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create invitation');
  return res.json();
}

export async function revokeMigrationInvite(id: string): Promise<MigrationInvite> {
  const res = await authFetch(`${MIGRATE_BASE}/invites/${encodeURIComponent(id)}/revoke`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to revoke invitation');
  return res.json();
}

/** Start a failed import again (target side, admin only). */
export async function retryMigrationRequest(
  id: string,
): Promise<{ id: string; status: MigrationRequestStatus }> {
  const res = await authFetch(`${MIGRATE_BASE}/requests/${encodeURIComponent(id)}/retry`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to retry the import');
  return res.json();
}

export async function toggleProjectVisibility(
  projectId: string,
  isPublic: boolean,
): Promise<void> {
  const params = new URLSearchParams({ is_public: isPublic ? 'true' : 'false' });
  const res = await authFetch(
    `${API_BASE}/projects/toggle_public_private/${projectId}?${params}`,
    { method: 'POST', },
  );
  if (!res.ok) await throwHttpError(res, 'Failed to toggle project visibility');
}

/** The three positions of a project's visibility: members only, every
 *  signed-in account of the instance, or anyone without an account. */
export type ProjectVisibility = 'private' | 'instance' | 'public';

/** Move a project to one of the three visibility positions. Owners only;
 *  moving up to `public` needs `acknowledged`. */
export async function setProjectVisibility(
  projectId: string,
  visibility: ProjectVisibility,
  acknowledged = false,
): Promise<{
  success: boolean;
  visibility: ProjectVisibility;
  is_public: boolean;
  anonymous_read: boolean;
}> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/visibility`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ visibility, acknowledged }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to change project visibility');
  return res.json();
}

export interface ProjectPermissionsInput {
  project_id: string;
  permissions: {
    owners?: DashboardPermissionsUser[];
    editors?: DashboardPermissionsUser[];
    viewers?: DashboardPermissionsUser[];
    group_owners?: PermissionsGroup[];
    group_editors?: PermissionsGroup[];
    group_viewers?: PermissionsGroup[];
  };
}

export async function updateProjectPermissions(
  input: ProjectPermissionsInput,
): Promise<void> {
  const res = await authFetch(`${API_BASE}/projects/update_project_permissions`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to update permissions');
}

/** Per-project S3-compatible storage configuration, as returned by the
 *  backend. The secret is write-only: it is stored encrypted server-side and
 *  never echoed back; responses only carry `has_secret`. `bucket` is null
 *  only on a config saved before the bucket became required. */
export interface ProjectStorageConfig {
  endpoint_url: string;
  bucket: string | null;
  region: string;
  access_key_id: string | null;
  has_secret: boolean;
  updated_at: string | null;
}

/** PUT body for the storage config. `bucket` is required (an empty one is
 *  refused with a 422). `region` defaults to `us-east-1` server-side; the
 *  connection test detects the bucket's real region and saves it. Omitting
 *  (or nulling) `secret_access_key` KEEPS the previously stored secret, so
 *  edits don't require retyping it; a non-empty string replaces it. */
export interface ProjectStorageConfigInput {
  endpoint_url: string;
  bucket: string;
  region?: string;
  access_key_id?: string | null;
  secret_access_key?: string | null;
}

/** Result of POST /projects/{id}/storage/test. A failed connection is NOT an
 *  HTTP error: it comes back 200 with `success: false` and a sanitized
 *  message. `detected_region` is set when the test found the bucket's region
 *  (the server has then already saved it on the config); null otherwise,
 *  and absent from servers older than the region detection. */
export interface ProjectStorageTestResult {
  success: boolean;
  message: string;
  detected_region?: string | null;
}

/** Fetch a project's storage config. Returns null when none is set (the
 *  backend answers 404 for "not configured": that's a normal state, not an
 *  error). Other failures (401/403, invalid project) throw with the backend's
 *  `{detail}` string. */
export async function getProjectStorage(
  projectId: string,
): Promise<ProjectStorageConfig | null> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/storage`);
  if (res.status === 404) return null;
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load storage configuration');
  return (await res.json()) as ProjectStorageConfig;
}

/** Create or update a project's storage config (owners only). Backend 400s
 *  and 422s carry actionable `{detail}` strings (a rejected private endpoint
 *  host, a missing bucket), surfaced verbatim. */
export async function setProjectStorage(
  projectId: string,
  input: ProjectStorageConfigInput,
): Promise<ProjectStorageConfig> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/storage`, {
    method: 'PUT',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to save storage configuration');
  return (await res.json()) as ProjectStorageConfig;
}

/** Remove a project's storage config, including the stored secret. */
export async function deleteProjectStorage(projectId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/storage`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to remove storage configuration');
}

/** Test the saved storage credentials against the configured bucket.
 *  Connection failures come back as `{success: false, message}` rather than
 *  throwing; only transport/authorization errors throw. S3 errors raised by
 *  any route carry `{detail, code}` (`s3_refused`, `s3_access_denied`,
 *  `s3_no_such_bucket`, `s3_wrong_region`, `s3_unreachable`, `s3_error`);
 *  the thrown message is the `detail`. */
export async function testProjectStorage(
  projectId: string,
): Promise<ProjectStorageTestResult> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/storage/test`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Storage connection test failed');
  return (await res.json()) as ProjectStorageTestResult;
}

// ---- Groups (user groups: membership, group admins, project sharing)

export interface GroupSummary {
  id: string;
  name: string;
  description?: string | null;
  member_count: number;
  sso_managed: boolean;
}

export interface MyGroup extends GroupSummary {
  is_group_admin: boolean;
  is_pi: boolean;
}

export interface GroupMember {
  id: string;
  email: string;
  display_name?: string | null;
  is_group_admin: boolean;
  is_pi: boolean;
}

export interface GroupDetail {
  id: string;
  name: string;
  description?: string | null;
  sso_managed: boolean;
  pi_id?: string | null;
  /** P.I. designated by email before that person had an account. Applied on
   *  their first login (any auth mode); mutually exclusive with `pi_id`. */
  pending_pi_email?: string | null;
  admin_ids: string[];
  members: GroupMember[];
}

/** Any authenticated user may list groups (names only, for sharing pickers). */
export async function listGroups(): Promise<GroupSummary[]> {
  const res = await authFetch(`${API_BASE}/groups/list`);
  if (!res.ok) await throwHttpError(res, 'Failed to list groups');
  return res.json();
}

export async function listMyGroups(): Promise<MyGroup[]> {
  const res = await authFetch(`${API_BASE}/groups/mine`);
  if (!res.ok) await throwHttpError(res, 'Failed to list your groups');
  return res.json();
}

/** Full detail incl. members — sysadmins, group admins and members only. */
export async function fetchGroup(groupId: string): Promise<GroupDetail> {
  const res = await authFetch(`${API_BASE}/groups/${groupId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch group');
  return res.json();
}

/** One grant behind a person's access: a direct entry or a group's. */
export interface AccessSource {
  kind: 'direct' | 'group';
  role: 'owner' | 'editor' | 'viewer';
  group_id?: string;
  group_name?: string;
}

export interface EffectiveAccessUser {
  id: string;
  email: string;
  display_name?: string | null;
  /** Highest of the person's grants. */
  role: 'owner' | 'editor' | 'viewer';
  /** Every grant, highest first, so the role reads off the first one. */
  sources: AccessSource[];
}

export interface EffectiveAccess {
  users: EffectiveAccessUser[];
  /** The `*` viewer wildcard: every signed-in user. Not a row. */
  everyone_can_view: boolean;
}

/** Everyone a project's grants reach, direct or through a group. Project
 *  owners and sysadmins only: the rows carry group members' emails. */
export async function fetchProjectEffectiveAccess(projectId: string): Promise<EffectiveAccess> {
  const res = await authFetch(`${API_BASE}/projects/effective_access/${projectId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load who can access this project');
  return res.json();
}

export interface GroupMemberPreview {
  id: string;
  email: string;
  display_name?: string | null;
}

/** Members of a group before it is shared with a project. Same gate as the
 *  permissions edit, so a project owner need not belong to the group. */
export async function previewGroupMembers(
  projectId: string,
  groupId: string,
): Promise<{ id: string; name: string; members: GroupMemberPreview[] }> {
  const res = await authFetch(
    `${API_BASE}/projects/group_members_preview/${projectId}/${groupId}`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load the group members');
  return res.json();
}

/** A person a project could be shared with: only what the dialog needs. */
export interface ShareCandidate {
  id: string;
  email: string;
  display_name?: string | null;
}

/** Fewer characters than this are never searched (the server returns nothing). */
export const SHARE_CANDIDATE_MIN_QUERY = 3;

/** People matching part of an email, name or login, for the sharing dialog.
 *  Open to whoever manages the project's sharing, unlike the admin-only user
 *  list, so a non-admin owner or P.I. can find someone in another group. */
export async function searchShareCandidates(
  projectId: string,
  query: string,
): Promise<ShareCandidate[]> {
  const res = await authFetch(
    `${API_BASE}/projects/share_candidates/${projectId}?q=${encodeURIComponent(query)}`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to search users');
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

export async function createGroup(input: {
  name: string;
  description?: string;
  pi_id?: string;
  /** Alternative to `pi_id` for a P.I. with no account yet — an address that
   *  already resolves to a user is applied immediately, otherwise parked. */
  pi_email?: string;
}): Promise<GroupDetail> {
  const res = await authFetch(`${API_BASE}/groups`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create group');
  return res.json();
}

export async function updateGroup(
  groupId: string,
  input: { name?: string; description?: string },
): Promise<GroupDetail> {
  const res = await authFetch(`${API_BASE}/groups/${groupId}`, {
    method: 'PATCH',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to update group');
  return res.json();
}

export async function deleteGroup(groupId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/groups/${groupId}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete group');
}

export async function addGroupMember(
  groupId: string,
  userId: string,
): Promise<GroupDetail> {
  const res = await authFetch(`${API_BASE}/groups/${groupId}/members/${userId}`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to add group member');
  return res.json();
}

export async function removeGroupMember(
  groupId: string,
  userId: string,
): Promise<GroupDetail> {
  const res = await authFetch(`${API_BASE}/groups/${groupId}/members/${userId}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to remove group member');
  return res.json();
}

export async function setGroupAdmin(
  groupId: string,
  userId: string,
  makeAdmin: boolean,
): Promise<GroupDetail> {
  const res = await authFetch(
    `${API_BASE}/groups/${groupId}/admins/${userId}/${makeAdmin ? 'True' : 'False'}`,
    { method: 'POST' },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to update group admin');
  return res.json();
}

/** Sysadmin only: park a P.I. designation on an email address, for someone
 *  who has not signed in yet. An address that already has an account is
 *  applied immediately; `null` clears the parked designation. */
export async function setGroupPendingPI(
  groupId: string,
  email: string | null,
): Promise<GroupDetail> {
  const res = await authFetch(`${API_BASE}/groups/${groupId}/pending-pi`, {
    method: 'POST',
    body: JSON.stringify({ email }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to update pending P.I.');
  return res.json();
}

/** Sysadmin only: designate the group's P.I. (auto-added to members+admins). */
export async function setGroupPI(
  groupId: string,
  userId: string,
): Promise<GroupDetail> {
  const res = await authFetch(`${API_BASE}/groups/${groupId}/pi/${userId}`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to set group P.I.');
  return res.json();
}

/** Upload a project .zip and create the project from its contents.
 *  Hits the migrate router's import-project-zip endpoint (the sibling of
 *  exportProjectZip's /migrate/export-project below). */
export async function importProjectZip(
  file: File,
  overwrite: boolean,
): Promise<{ success: boolean; project_id?: string; message: string }> {
  const formData = new FormData();
  formData.append('file', file);
  const params = new URLSearchParams({ overwrite: overwrite ? 'true' : 'false' });
  // No Content-Type: the browser stamps the multipart boundary itself for a
  // FormData body, and authFetch only defaults the header for string bodies.
  const res = await authFetch(`${API_BASE}/migrate/import-project-zip?${params}`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) await throwHttpError(res, 'Failed to import project');
  return res.json();
}

/** Look up a user by email. Used by the permissions editor to convert an
 *  email entry into a `{_id, email, is_admin}` row before persisting. */
export async function fetchUserByEmail(email: string): Promise<{
  _id: string;
  id?: string;
  email: string;
  is_admin?: boolean;
} | null> {
  const params = new URLSearchParams({ email });
  const res = await authFetch(`${API_BASE}/auth/fetch_user/from_email?${params}`);
  if (res.status === 404) return null;
  if (!res.ok) await throwHttpError(res, 'User lookup failed');
  const data = await res.json();
  if (!data) return null;
  return {
    _id: (data._id ?? data.id) as string,
    id: data.id,
    email: data.email,
    is_admin: Boolean(data.is_admin),
  };
}

/** The filename a `Content-Disposition` header names, else `fallback`.
 *  The RFC 5987 `filename*=UTF-8''…` form wins over the plain `filename=`
 *  (which a server may have reduced to ASCII). */
function filenameFromDisposition(header: string | null, fallback: string): string {
  const extended = header?.match(/filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)/);
  if (extended) {
    try {
      return decodeURIComponent(extended[1].trim());
    } catch {
      // A malformed escape: fall through to the plain form.
    }
  }
  const m = header?.match(/filename\s*=\s*"?([^";]+)"?/);
  return m ? m[1].trim() : fallback;
}

/** Save a successful download response to the user's disk (blob → anchor
 *  click), under the name its `Content-Disposition` gives, else
 *  `fallbackName`. Returns the name used. */
async function saveResponseAs(res: Response, fallbackName: string): Promise<string> {
  const filename = filenameFromDisposition(res.headers.get('Content-Disposition'), fallbackName);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
  return filename;
}

/** Export a project bundle as a ZIP. Backend returns binary content; we
 *  wrap it in a Blob and trigger a browser download. Mirrors the Dash
 *  flow at projects.py:2360 (`/migrate/export-project`). */
export async function exportProjectZip(projectId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/migrate/export-project`, {
    method: 'POST',
    body: JSON.stringify({ project_id: projectId, mode: 'all' }),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to export project');
  await saveResponseAs(res, `depictio_export_${projectId}.zip`);
}

/** POST body for /projects/{id}/export_template. `template_id` is a
 *  slash-separated path (e.g. `my-lab/rnaseq-qc/1`); each segment must match
 *  `[A-Za-z0-9][A-Za-z0-9._-]*`. `data_root` re-parameterizes a local path
 *  prefix as `{DATA_ROOT}` in the exported config; leave it unset for
 *  manifest-driven projects. */
export interface ExportTemplateRequest {
  template_id: string;
  description?: string | null;
  version?: string;
  data_root?: string | null;
}

/** Export a project as a reusable template bundle (owners/editors/admins).
 *  Resolves to the zip Blob; the caller decides how to hand it to the user.
 *  Backend 422s carry meaningful `{detail}` strings (bad template_id format,
 *  or the exported config failing its round-trip self-check), surfaced
 *  verbatim. */
export async function exportProjectTemplate(
  projectId: string,
  payload: ExportTemplateRequest,
): Promise<Blob> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/export_template`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to export template');
  return res.blob();
}

/** MultiQC report list response shape — used to render the DC viewer panel
 *  for multiqc-typed data collections. The backend stamps everything inside
 *  `report` (the embedded MultiQCReport doc) so callers should always read
 *  through that wrapper. */
export interface MultiQCReportSummary {
  report?: {
    id?: string;
    report_id?: string;
    report_name?: string;
    title?: string;
    creation_date?: string;
    processed_at?: string;
    multiqc_version?: string;
    s3_location?: string;
    original_file_path?: string;
    file_size_bytes?: number;
    /** Canonical metadata shape (after backend list response). Counts are
     *  not pre-computed — derive from the array/object lengths. */
    metadata?: {
      /** Raw sample tag list — can run into tens of thousands of entries
       *  for runs with adapter sub-samples. */
      samples?: string[];
      /** Deduplicated sample list — preferred for the "Samples" count. */
      canonical_samples?: string[];
      /** Module list — typically an object keyed by module index ("0", "1"
       *  …); occasionally an array. Use length-of-keys to count. */
      modules?: Record<string, unknown> | unknown[];
      /** Plot list — same shape variations as modules. */
      plots?: Record<string, unknown> | unknown[];
      sample_mappings?: Record<string, unknown>;
      [k: string]: unknown;
    };
    [k: string]: unknown;
  };
  data_collection_tag?: string;
  workflow_name?: string;
}

export interface MultiQCReportsList {
  reports: MultiQCReportSummary[];
  total_count: number;
}

export async function fetchMultiQCByDataCollection(
  dcId: string,
  limit = 50,
): Promise<MultiQCReportsList> {
  const res = await authFetch(`${API_BASE}/multiqc/reports/data-collection/${dcId}?limit=${limit}`);
  if (!res.ok) await throwHttpError(res, 'Failed to fetch MultiQC reports');
  return res.json();
}

/** Rename a data collection (changes data_collection_tag). */
export async function renameDataCollection(
  dcId: string,
  newTag: string,
): Promise<void> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/name`, {
    method: 'PUT',
    body: JSON.stringify({ new_name: newTag }),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to rename data collection');
}

/** Delete a data collection by ID. Cascades to files, delta tables, runs. */
export async function deleteDataCollection(dcId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete data collection');
}

// ── Editing a table a user added ─────────────────────────────────────────

/** Whether a table can be edited in place, and whether the caller may. */
export interface TableEditStatus {
  data_collection_id: string;
  /** The table is one a user added (an upload or a plain table from a folder). */
  table_editable: boolean;
  /** `table_editable`, the caller is an owner or editor, and the project is not published. */
  can_edit: boolean;
  /** The caller is an owner or editor of the project: worth showing a disabled control with `reason`. */
  role_can_edit: boolean;
  /** Why the table cannot be edited now, as a machine-readable code (`pipeline_table`, `url_table`, `published_lock`, …). */
  code: string | null;
  /** Why the table is read-only, for the user. */
  reason: string | null;
  max_rows: number;
  /** Cell edits are unlocked: the table is metadata the project maintains by hand. */
  unlocked: boolean;
  /** The caller may lock or unlock it: an owner or editor, an editable kind of
   *  table, a project that is not published. */
  can_toggle_lock: boolean;
}

export type TableColumnKind =
  | 'string'
  | 'integer'
  | 'float'
  | 'boolean'
  | 'date'
  | 'datetime'
  | 'time'
  | 'other';

export interface TableEditColumn {
  name: string;
  dtype: string;
  kind: TableColumnKind;
  /** False for a column of a type that is shown but cannot be edited. */
  editable: boolean;
}

/** The whole table with the Delta version it was read at. */
export interface TableEditData {
  data_collection_id: string;
  delta_version: number;
  row_count: number;
  max_rows: number;
  columns: TableEditColumn[];
  rows: Record<string, unknown>[];
}

/** One edited cell. `row` is the 0-based position in the version that was read;
 *  a null or blank `value` clears the cell. */
export interface TableCellEdit {
  row: number;
  column: string;
  value: string | number | boolean | null;
}

export interface TableCellError {
  row: number;
  column: string;
  message: string;
}

export interface TableEditResult {
  success: boolean;
  data_collection_id: string;
  changed_cells: number;
  delta_version: number;
  aggregation_version: number | null;
  row_count: number;
  /** What happened to each join that reads this table (empty when none does). */
  joins?: JoinRebuildOutcome[];
}

/** A refused table edit. `code` is `stale_version` (409, someone else saved
 *  first), `invalid_cells` (422, see `cellErrors`), `table_too_large` (413) or
 *  one of the read-only codes (403). */
export class TableEditError extends ApiDetailError {
  readonly cellErrors: TableCellError[];
  /** The table's current Delta version, on `stale_version`. */
  readonly currentVersion: number | null;

  constructor(
    message: string,
    status: number,
    code: string | null,
    cellErrors: TableCellError[] = [],
    currentVersion: number | null = null,
  ) {
    super(message, status, code, message);
    this.name = 'TableEditError';
    this.cellErrors = cellErrors;
    this.currentVersion = currentVersion;
  }
}

async function throwTableEditError(res: Response, prefix: string): Promise<never> {
  let detail: unknown = null;
  try {
    detail = (await res.json())?.detail;
  } catch {
    // non-JSON body
  }
  const body = (detail && typeof detail === 'object' ? detail : {}) as {
    code?: unknown;
    message?: unknown;
    errors?: unknown;
    current_version?: unknown;
  };
  const message =
    typeof detail === 'string'
      ? detail
      : typeof body.message === 'string'
        ? body.message
        : `${prefix}: ${res.status}`;
  throw new TableEditError(
    message,
    res.status,
    typeof body.code === 'string' ? body.code : null,
    Array.isArray(body.errors) ? (body.errors as TableCellError[]) : [],
    typeof body.current_version === 'number' ? body.current_version : null,
  );
}

/** Can this table be edited in place, and may the caller? Cheap (no table read). */
export async function fetchTableEditStatus(dcId: string): Promise<TableEditStatus> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/edit_status`);
  if (!res.ok) await throwTableEditError(res, 'Failed to read the table edit state');
  return res.json();
}

/** Lock or unlock cell edits on a table a user added (locked by default).
 *  Answers the new edit status. Throws `TableEditError`. */
export async function setTableEditLock(dcId: string, unlocked: boolean): Promise<TableEditStatus> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/edit_lock`, {
    method: 'PATCH',
    body: JSON.stringify({ unlocked }),
  });
  if (!res.ok) await throwTableEditError(res, 'Failed to change the table lock');
  return res.json();
}

export interface TableCoordinates {
  lat_column: string | null;
  lon_column: string | null;
}

/** Mark the latitude/longitude columns that make a table a Map source, or
 *  clear them (both null). Throws `TableEditError` (422 codes: `incomplete_pair`,
 *  `same_column`, `unknown_column`, `not_numeric`, `out_of_range`, `not_a_table`). */
export async function setTableCoordinates(
  dcId: string,
  latColumn: string | null,
  lonColumn: string | null,
): Promise<TableCoordinates> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/coordinates`, {
    method: 'PATCH',
    body: JSON.stringify({ lat_column: latColumn, lon_column: lonColumn }),
  });
  if (!res.ok) await throwTableEditError(res, 'Failed to save the map coordinates');
  return res.json();
}

/** The whole table, with the Delta version that `patchTableCells` must be given. */
export async function fetchTableForEdit(dcId: string): Promise<TableEditData> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/edit_data`);
  if (!res.ok) await throwTableEditError(res, 'Failed to load the table');
  return res.json();
}

/** Save cell edits in one new table version, or none. Throws `TableEditError`. */
export async function patchTableCells(
  dcId: string,
  baseVersion: number,
  edits: TableCellEdit[],
): Promise<TableEditResult> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/cells`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ base_version: baseVersion, edits }),
  });
  if (!res.ok) await throwTableEditError(res, 'Failed to save the changes');
  return res.json();
}

export interface TableRestoreResult {
  restored_version: number;
  delta_version: number | null;
  row_count: number;
  joins?: JoinRebuildOutcome[];
}

/** Bring past version `version` back as a new version of the table. Throws `TableEditError`. */
export async function restoreTableVersion(
  dcId: string,
  version: number,
  baseVersion: number,
): Promise<TableRestoreResult> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/restore_version`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ version, base_version: baseVersion }),
  });
  if (!res.ok) await throwTableEditError(res, 'Failed to restore this version');
  return res.json();
}

export type TableMergeMode = 'replace' | 'fill_missing' | 'add_columns';

export interface TableMergeColumn extends TableEditColumn {
  is_new: boolean;
}

export interface TableMergeKeyCandidate {
  column: string;
  matched_rows: number;
  unique_in_table: boolean;
}

/** What a file does to a table: the same report for a preview and for an apply. */
export interface TableMergeReport {
  dry_run: boolean;
  mode: TableMergeMode;
  suggested_mode: TableMergeMode;
  key: string | null;
  key_candidates: TableMergeKeyCandidate[];
  delta_version: number;
  table_rows: number;
  file_rows: number;
  row_count: number;
  matched_rows: number;
  unmatched_file_rows: number;
  unmatched_file_sample: string[];
  filled_cells: number;
  conflicts: number;
  new_columns: string[];
  ignored_columns: string[];
  removed_columns: string[];
  warnings: string[];
  can_apply: boolean;
  reason: string | null;
  changed: { row: number; column: string }[];
  columns: TableMergeColumn[];
  rows: Record<string, unknown>[];
  /** Set on an apply: what happened to each join that reads this table. */
  joins?: JoinRebuildOutcome[];
}

/** Preview (`dryRun`, the default) or apply a file on a table. Throws `TableEditError`. */
export async function mergeTableFile(
  dcId: string,
  file: File,
  options: {
    mode?: TableMergeMode | 'auto';
    key?: string | null;
    /** The Delta version the caller read. Required to apply; a dry run without
     *  it previews against the current table (its report names that version). */
    baseVersion?: number;
    dryRun?: boolean;
  },
): Promise<TableMergeReport> {
  const form = new FormData();
  form.append('file', file);
  form.append('mode', options.mode ?? 'auto');
  if (options.key) form.append('key', options.key);
  if (options.baseVersion != null) form.append('base_version', String(options.baseVersion));
  form.append('dry_run', String(options.dryRun ?? true));
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/merge_file`, {
    method: 'POST',
    body: form,
  });
  if (!res.ok) await throwTableEditError(res, 'Failed to read the file');
  return res.json();
}

export interface CreateDataCollectionUploadInput {
  projectId: string;
  name: string;
  description?: string;
  dataType?: string;
  fileFormat: string;
  separator: string;
  customSeparator?: string | null;
  compression: string;
  hasHeader: boolean;
  file: File;
  // When both are set, the resulting DC is created with a
  // DCTableCoordinatesConfig payload so Map components can bind to it.
  latColumn?: string | null;
  lonColumn?: string | null;
  /** Excel workbooks: the one sheet the collection reads (the first without it). */
  sheetName?: string | null;
}

/** One sheet of an uploaded workbook, from POST /datacollections/excel_sheets. */
export interface ExcelSheetPreview {
  name: string;
  /** A sheet hidden in the workbook. */
  hidden: boolean;
  /** No header and no rows: a table cannot be made from it. */
  empty: boolean;
  row_count: number;
  column_count: number;
  /** The names of the first columns (capped); `column_count` says how many there are. */
  columns: string[];
  /** The first rows, as text, in the order of `columns`. */
  rows: Array<Array<string | null>>;
  /** Set when this sheet could not be read; the others still are. */
  error?: string;
}

export interface ExcelSheetsResponse {
  filename: string;
  file_format: 'xlsx' | 'xls';
  sheets: ExcelSheetPreview[];
}

/** The sheets of a workbook with a column preview each, before a table is made
 *  of any of them. Nothing is stored. */
export async function previewExcelSheets(
  file: File,
  options: { signal?: AbortSignal } = {},
): Promise<ExcelSheetsResponse> {
  const fd = new FormData();
  fd.append('file', file, file.name);
  const res = await authFetch(`${API_BASE}/datacollections/excel_sheets`, {
    method: 'POST',
    body: fd,
    signal: options.signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to read the workbook');
  return (await res.json()) as ExcelSheetsResponse;
}

export interface CreateDataCollectionResult {
  success: boolean;
  message?: string;
  data_collection_id?: string;
  workflow_id?: string;
}

/** Upload a file and create a data collection. Wraps the same scan + process
 *  pipeline as `depictio-cli`, but exposed as a single multipart endpoint. */
export async function createDataCollectionFromUpload(
  input: CreateDataCollectionUploadInput,
): Promise<CreateDataCollectionResult> {
  const fd = new FormData();
  fd.append('project_id', input.projectId);
  fd.append('name', input.name);
  fd.append('description', input.description ?? '');
  fd.append('data_type', input.dataType ?? 'table');
  fd.append('file_format', input.fileFormat);
  fd.append('separator', input.separator);
  if (input.customSeparator) fd.append('custom_separator', input.customSeparator);
  fd.append('compression', input.compression);
  fd.append('has_header', input.hasHeader ? 'true' : 'false');
  if (input.latColumn) fd.append('lat_column', input.latColumn);
  if (input.lonColumn) fd.append('lon_column', input.lonColumn);
  if (input.sheetName) fd.append('sheet_name', input.sheetName);
  fd.append('file', input.file, input.file.name);

  const res = await authFetch(`${API_BASE}/datacollections/create_from_upload`, {
    method: 'POST',
    body: fd,
  });
  if (!res.ok) {
    let detail = '';
    try {
      const body = await res.json();
      detail = body?.detail ?? body?.message ?? '';
    } catch {
      detail = await res.text().catch(() => '');
    }
    throw new Error(detail || `Upload failed: ${res.status}`);
  }
  return res.json();
}

export interface CreateDataCollectionUrlInput {
  projectId: string;
  name: string;
  description?: string;
  dataType?: string;
  fileFormat: string;
  separator: string;
  customSeparator?: string | null;
  compression: string;
  hasHeader: boolean;
  /** Absolute https:// or s3:// URL (http:// only where the server allows it).
   *  Screened server-side by the SSRF gateway. */
  url: string;
  latColumn?: string | null;
  lonColumn?: string | null;
}

/** Create a data collection from a remote URL: the no-upload twin of
 *  `createDataCollectionFromUpload`. The file is fetched server-side, so this
 *  works for data far too large to push through the browser, and for buckets
 *  the browser cannot reach. */
export async function createDataCollectionFromUrl(
  input: CreateDataCollectionUrlInput,
): Promise<CreateDataCollectionResult> {
  const res = await authFetch(`${API_BASE}/datacollections/create_from_url`, {
    method: 'POST',
    body: JSON.stringify({
      project_id: input.projectId,
      name: input.name,
      description: input.description ?? '',
      data_type: input.dataType ?? 'table',
      file_format: input.fileFormat,
      separator: input.separator,
      custom_separator: input.customSeparator ?? null,
      compression: input.compression,
      has_header: input.hasHeader,
      url: input.url,
      lat_column: input.latColumn ?? null,
      lon_column: input.lonColumn ?? null,
    }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create data collection from URL');
  return res.json();
}

/** One file of a folder read by `addTablesFromFolder`. */
export interface FolderTableFile {
  /** Relative to the folder. */
  path: string;
  /** Suggested collection name, unique within the project. */
  name: string;
  format: string | null;
  size: number | null;
  /** False for a file that cannot become a table; `reason` says why. */
  table: boolean;
  reason: string | null;
  compression: string | null;
  /** The project's collection already made from this same file, if any. */
  existing?: { data_collection_id: string; data_collection_tag: string } | null;
}

/** One collection created by a real `addTablesFromFolder`. */
export interface FolderTableCreated {
  path: string;
  data_collection_id: string | null;
  data_collection_tag: string | null;
  /** `skipped`: the file is already a collection of the project
   *  (`error` is "Already in this project", `data_collection_id` the existing one). */
  status: 'ingested' | 'failed' | 'skipped';
  error: string | null;
}

/** Response of POST /projects/{id}/add_tables_from_folder. */
export interface FolderTablesReport {
  location: string;
  source: 'local' | 's3';
  files: FolderTableFile[];
  truncated: boolean;
  /** Empty on a dry run. */
  created: FolderTableCreated[];
  dry_run: boolean;
  storage_saved?: boolean;
}

/** List the table files of a folder (dry run), or create one table
 *  collection per listed `files` path in an existing project. The folder is
 *  read with the same rules as a run folder: an `s3://` prefix, or an allowed
 *  folder on the server's own disk; `storage` for a private bucket. */
export async function addTablesFromFolder(
  projectId: string,
  input: {
    location: string;
    files?: string[] | null;
    dryRun: boolean;
    storage?: RunStorageIn | null;
    recursive?: boolean;
  },
  options: { signal?: AbortSignal } = {},
): Promise<FolderTablesReport> {
  const res = await authFetch(
    `${API_BASE}/projects/${encodeURIComponent(projectId)}/add_tables_from_folder`,
    {
      method: 'POST',
      body: JSON.stringify({
        location: input.location,
        files: input.files ?? null,
        dry_run: input.dryRun,
        storage: input.storage ?? null,
        recursive: input.recursive ?? false,
      }),
      signal: options.signal,
    },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to read the folder');
  return (await res.json()) as FolderTablesReport;
}

/** How a run folder relates to the pipeline of the project it is added to. */
export type AttachRunMatch = 'exact' | 'closest' | 'none' | 'other_pipeline';

/** Response of POST /projects/{id}/attach_run. */
export interface AttachRunReport {
  project_id: string;
  data_root: string;
  /** The project's own pipeline version. */
  template_id: string;
  detected: DetectedTemplate | null;
  match: AttachRunMatch;
  new_runs: string[];
  existing_runs: string[];
  /** What each collection would get from the new folder. */
  data_collections: Array<{
    tag: string;
    matched: number;
    status: 'ok' | 'kept' | 'empty' | 'missing' | 'pruned' | string;
  }>;
  /** Per MultiQC collection, the samples of the new run a report already in
   *  the project names; a real call refuses them (`runs_share_samples`). */
  shared_samples?: SharedRunSamples[];
  /** The new run's collections that check read only some reports of. */
  samples_check_gaps?: SamplesCheckGap[];
  /** Ingestion to poll with `getManifestRefreshRun`; null on a dry run. */
  run_id: string | null;
  dry_run: boolean;
  warnings: string[];
}

/** Check (dry run) or add another run folder of the project's pipeline to a
 *  project made from a pipeline. Refusals come back as `{detail, code}`
 *  (`not_a_pipeline_project`, `other_pipeline`, `already_attached`,
 *  `cannot_attach`, `run_name_clash`); read the code with `apiErrorCode`. */
export async function attachRun(
  projectId: string,
  input: { dataRoot: string; dryRun: boolean; storage?: RunStorageIn | null },
  options: { signal?: AbortSignal } = {},
): Promise<AttachRunReport> {
  const res = await authFetch(
    `${API_BASE}/projects/${encodeURIComponent(projectId)}/attach_run`,
    {
      method: 'POST',
      body: JSON.stringify({
        data_root: input.dataRoot,
        dry_run: input.dryRun,
        storage: input.storage ?? null,
      }),
      signal: options.signal,
    },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to add the run');
  return (await res.json()) as AttachRunReport;
}

/** Fields the management Create-modal collects. Matches the allowlist on
 *  POST /dashboards/save/{id} — we hand the rest of the payload defaults
 *  client-side so the user only fills what's interesting. */
export interface CreateDashboardInput {
  title: string;
  subtitle?: string;
  project_id: string;
  icon?: string;
  icon_color?: string;
  workflow_system?: string;
}

export async function createDashboard(input: CreateDashboardInput): Promise<string> {
  // The save endpoint requires `permissions.owners` to be set — stamp the
  // current user as the sole owner. Mirrors handle_dashboard_creation() in
  // depictio/dash/layouts/dashboards_management.py:2137-2150.
  const me = await fetchCurrentUser();
  if (!me?.id) {
    throw new Error('You must be signed in to create a dashboard.');
  }
  const newId = generateObjectId();
  const ownerEntry = { _id: me.id, email: me.email, is_admin: me.is_admin };
  const payload: Record<string, unknown> = {
    dashboard_id: newId,
    version: 1,
    title: input.title,
    subtitle: input.subtitle ?? '',
    icon: input.icon || 'mdi:view-dashboard',
    icon_color: input.icon_color || 'orange',
    icon_variant: 'filled',
    workflow_system: input.workflow_system || 'none',
    notes_content: '',
    permissions: { owners: [ownerEntry], editors: [], viewers: [] },
    // is_public is server-stamped from the parent project on insert.
    last_saved_ts: '',
    project_id: input.project_id,
    is_main_tab: true,
    tab_order: 0,
  };
  const res = await authFetch(`${API_BASE}/dashboards/save/${newId}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to create dashboard');
  return newId;
}

/** Fields editable via POST /dashboards/edit/{id} — backend's `allowed_fields`
 *  is the source of truth (`routes.py:509`). */
export interface EditDashboardInput {
  title?: string;
  subtitle?: string;
  icon?: string;
  icon_color?: string;
  workflow_system?: string;
}

export async function editDashboard(
  dashboardId: string,
  input: EditDashboardInput,
): Promise<void> {
  const res = await authFetch(`${API_BASE}/dashboards/edit/${dashboardId}`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to edit dashboard');
}

export async function deleteDashboard(dashboardId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/dashboards/delete/${dashboardId}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpError(res, 'Failed to delete dashboard');
}

/** Duplicate a dashboard. Mirrors handle_dashboard_duplication() in
 *  depictio/dash/layouts/dashboards_management.py:2203-2403: fetch the source,
 *  rewrite id/title/permissions, save under a fresh id, then enumerate child
 *  tabs via /dashboards/tabs and clone each one pointing at the new main tab.
 *  Screenshot files are not copied — they'll regenerate the next time the new
 *  dashboard is viewed.
 */
export async function duplicateDashboard(sourceDashboardId: string): Promise<string> {
  const me = await fetchCurrentUser();
  if (!me?.id) {
    throw new Error('You must be signed in to duplicate a dashboard.');
  }
  const source = (await fetchDashboard(sourceDashboardId)) as Record<string, unknown>;
  const newId = generateObjectId();
  const ownerEntry = { _id: me.id, email: me.email, is_admin: me.is_admin };

  const payload: Record<string, unknown> = {
    ...source,
    dashboard_id: newId,
    _id: newId,
    title: `${(source.title as string) || 'Untitled'} (copy)`,
    permissions: { owners: [ownerEntry], editors: [], viewers: [] },
    // is_public is server-stamped from the parent project on insert.
    is_main_tab: true,
    parent_dashboard_id: null,
    tab_order: 0,
    last_saved_ts: '',
    // The server checks the source (same project) and writes its title (#1584).
    copied_from: { dashboard_id: sourceDashboardId },
  };

  const res = await authFetch(`${API_BASE}/dashboards/save/${newId}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to duplicate dashboard');

  // Enumerate child tabs of the source. Endpoint returns 400 when the source
  // is itself a child tab — in that case there's nothing to enumerate, so we
  // silently swallow non-2xx responses.
  try {
    const tabsRes = await authFetch(`${API_BASE}/dashboards/tabs/${sourceDashboardId}`);
    if (tabsRes.ok) {
      const tabsData = (await tabsRes.json()) as {
        child_tabs?: Array<{ dashboard_id: string; tab_order?: number; title?: string }>;
      };
      const childTabs = tabsData.child_tabs ?? [];
      for (const child of childTabs) {
        const childSource = (await fetchDashboard(child.dashboard_id)) as Record<
          string,
          unknown
        >;
        const newChildId = generateObjectId();
        const childPayload: Record<string, unknown> = {
          ...childSource,
          dashboard_id: newChildId,
          _id: newChildId,
          title: child.title ?? (childSource.title as string) ?? 'Tab',
          permissions: { owners: [ownerEntry], editors: [], viewers: [] },
          // is_public is server-stamped from the parent project on insert.
          is_main_tab: false,
          parent_dashboard_id: newId,
          tab_order: child.tab_order ?? (childSource.tab_order as number) ?? 0,
          last_saved_ts: '',
          copied_from: null,
        };
        const childRes = await authFetch(`${API_BASE}/dashboards/save/${newChildId}`, {
          method: 'POST',
          body: JSON.stringify(childPayload),
        });
        if (!childRes.ok) {
          await throwHttpError(childRes, 'Failed to duplicate child tab');
        }
      }
    }
  } catch (err) {
    // Don't leave the new main orphaned with no clear signal if child copy
    // fails — re-throw so the caller's toast surfaces the error.
    throw err;
  }

  return newId;
}

export interface ImportDashboardOptions {
  projectId?: string;
  validateIntegrity?: boolean;
}

export interface ImportDashboardResult {
  success?: boolean;
  dashboard_id?: string;
  message?: string;
  warnings?: unknown[];
  [key: string]: unknown;
}

/** Import a JSON export file. The backend resolves the project via the
 *  embedded `_export_source.project_tag` if `projectId` is omitted. */
export async function importDashboardJson(
  jsonContent: Record<string, unknown>,
  opts: ImportDashboardOptions = {},
): Promise<ImportDashboardResult> {
  const params = new URLSearchParams();
  if (opts.projectId) params.set('project_id', opts.projectId);
  if (opts.validateIntegrity !== undefined) {
    params.set('validate_integrity', String(opts.validateIntegrity));
  }
  const qs = params.toString();
  const res = await authFetch(
    `${API_BASE}/dashboards/import/json${qs ? `?${qs}` : ''}`,
    {
      method: 'POST',
      body: JSON.stringify(jsonContent),
    },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to import dashboard');
  return res.json();
}

/** YAML import accepts a text body (media type `text/plain`). */
export async function importDashboardYaml(
  yamlContent: string,
  opts: { projectId?: string; overwrite?: boolean } = {},
): Promise<ImportDashboardResult> {
  const params = new URLSearchParams();
  if (opts.projectId) params.set('project_id', opts.projectId);
  if (opts.overwrite !== undefined) params.set('overwrite', String(opts.overwrite));
  const qs = params.toString();
  const res = await authFetch(
    `${API_BASE}/dashboards/import/yaml${qs ? `?${qs}` : ''}`,
    // Explicit Content-Type — the body is raw YAML, which authFetch would
    // otherwise default to application/json.
    { method: 'POST', headers: { 'Content-Type': 'text/plain' }, body: yamlContent },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to import YAML dashboard');
  return res.json();
}

/** Validate a JSON export before importing — surfaces structural problems
 *  to the user without committing the import. */
export async function validateDashboardJson(
  jsonContent: Record<string, unknown>,
): Promise<{ valid: boolean; errors?: unknown[] }> {
  const res = await authFetch(`${API_BASE}/dashboards/json/validate`, {
    method: 'POST',
    body: JSON.stringify(jsonContent),
  });
  if (!res.ok) return { valid: false, errors: [`HTTP ${res.status}`] };
  return res.json();
}

/** Trigger a JSON export. Caller is responsible for saving the response to disk. */
export async function exportDashboardJson(
  dashboardId: string,
): Promise<Record<string, unknown>> {
  const res = await authFetch(`${API_BASE}/dashboards/${dashboardId}/json`);
  if (!res.ok) await throwHttpError(res, 'Failed to export dashboard');
  return res.json();
}

// ---- Serverless static export --------------------------------------------
//
// Owner-gated "Export static" flow: preflight tells the user which components
// stay live / degrade / drop before they commit; dispatch + poll mirror the
// advanced-viz Celery job contract; download streams the built single-file
// HTML artifact. Endpoints live under `/serverless/export-static`.

/** One row of the preflight per-component liveness verdict. `tier` mirrors
 *  `StaticTierEntry` in StaticBadgeContext (the badge the bundle itself
 *  renders); `reason`/`detail` explain non-live verdicts. */
/** One tab of a static export's family, as its preflight lists it. */
export interface StaticExportTab {
  id: string;
  title?: string | null;
  tab_order?: number | null;
  is_main_tab?: boolean;
  counts?: Record<string, number>;
}

export interface StaticExportTierRow {
  component_id: string;
  title?: string | null;
  component_type?: string | null;
  tier: 'live' | 'partial' | 'frozen' | 'omitted';
  reason?: string | null;
  detail?: string | null;
  /** Dashboard id of the tab this component sits on, for a tab-family export. */
  tab_id?: string | null;
  /** True while the build can still overturn this row. A provisional row is
   *  undecided, not a verdict.
   *
   *  The preflight now runs the real bind-and-refill decision before it
   *  answers, so no figure comes back provisional from a current API. The field
   *  survives for a viewer talking to an older one, which classified without
   *  reading data: it called every figure frozen and left the build to upgrade
   *  the ones it could redraw. */
  provisional?: boolean;
}

/** Cross-DC link resolution plan for the bundle. */
export interface StaticExportLinkRow {
  link_id: string;
  source: string;
  target: string;
  resolver: string;
  tier: 'A' | 'B' | 'inert';
  enabled: boolean;
  entries: number;
  note?: string | null;
}

/** How big the bundle would be, and which side of the deployment's two
 *  ceilings it lands on — the preflight's answer to "is this worth building?".
 *
 *  Every field is optional: an API older than this block returns nothing at
 *  all, and a report that read no data returns `null` rather than a fabricated
 *  zero. Sizes are bytes; the ceilings are megabytes, because that is how they
 *  are configured, and `0` means that check is disabled.
 *
 *  `estimated_total_bytes` is an UPPER BOUND, not a measurement: the exact
 *  `runtime_bytes` plus a data figure derived from row/column counts before any
 *  compression, which runs roughly 2x high on compressible frames. Present it
 *  as a ceiling ("up to about N MB"), never as a size. */
export interface StaticExportSizeEstimate {
  estimated_total_bytes?: number;
  estimated_data_bytes?: number;
  /** The static runtime every bundle carries whatever its data. Exact, and on
   *  a small dashboard most of the total. */
  runtime_bytes?: number;
  soft_limit_mb?: number;
  hard_limit_mb?: number;
  /** The thresholds already applied, so a caller cannot disagree with the
   *  producer that would run the build. */
  verdict?: 'ok' | 'over_soft_limit' | 'would_be_refused';
}

/** The optional Python runtime (Pyodide) a bundle can embed: which tiles it
 *  makes live and what it adds to the file. */
export interface StaticExportPythonRuntime {
  mode: 'auto' | 'on' | 'off';
  embedded: boolean;
  version: string;
  /** Tiles the runtime would make live (empty: nothing to gain). */
  candidates: string[];
  components: string[];
  bytes: number;
  bytes_if_embedded: number;
  unavailable?: string;
  /** Each candidate's tier without the runtime (what it ships as when it is off). */
  without?: Record<string, { tier: string; reason: string | null; detail: string | null }>;
}

export type PythonRuntimeMode = 'auto' | 'on' | 'off';

export interface StaticExportPreflight {
  dashboard_id: string;
  /** True when the figures were really bound (data read: a caller who may
   *  export); false for the data-free plan everyone else gets. */
  bound?: boolean;
  tiers: StaticExportTierRow[];
  links: StaticExportLinkRow[];
  counts: { live: number; partial: number; frozen: number; omitted: number };
  size_estimate?: StaticExportSizeEstimate | null;
  python_runtime?: StaticExportPythonRuntime | null;
  /** What the file would hold, per collection (empty when not bound). */
  collections?: StaticExportCollection[];
  /** The tabs of the family the bundle carries; tier rows name theirs by id. */
  tabs?: StaticExportTab[];
}

/** One collection a bundle carries, as the binding preflight reads it. */
export interface StaticExportCollection {
  dc_id: string;
  name: string;
  type?: string | null;
  /** The columns its Parquet holds (runtime-derived companions left out). */
  columns: string[];
  rows: number;
  /** Read by a live table: ships every column, not just the ones named. */
  whole: boolean;
}

/** The visitor's offline copy of a public dashboard (#1480), or null when none
 *  can be downloaded (either switch off, private project, download off, or not
 *  built yet: the server answers all of them alike). */
export interface PublicBundleStatus {
  dashboard_id: string;
  available: boolean;
  built_at?: string | null;
  size_bytes?: number | null;
  /** A newer copy is being built; the one offered is the previous. */
  rebuilding: boolean;
  /** Owners only: built from the dashboard and data as they are now. */
  fresh?: boolean;
  status?: string | null;
  error?: string | null;
  /** Present where the instance renders reports: the report + dashboard file
   *  and its PDF, rendered after the bundle. */
  report?: PublicReportStatus;
}

export interface PublicReportStatus {
  available: boolean;
  built_at?: string | null;
  size_bytes?: number | null;
  pdf_available: boolean;
  pdf_size_bytes?: number | null;
  /** A newer report is on its way (the bundle or the report is being made). */
  rebuilding: boolean;
  status?: string | null;
  error?: string | null;
}

/** Which pre-built file a visitor downloads. */
export type PublicCopyFile = 'dashboard' | 'report' | 'pdf';

export async function getPublicBundleStatus(
  dashboardId: string,
): Promise<PublicBundleStatus | null> {
  try {
    const res = await authFetch(`${API_BASE}/serverless/public-bundle/${dashboardId}`);
    if (!res.ok) return null;
    return (await res.json()) as PublicBundleStatus;
  } catch {
    return null;
  }
}

/** Where a visitor's browser downloads the offline copy: a plain link, since the
 *  route needs no credentials and answers with a redirect or an attachment. */
export function publicBundleDownloadUrl(
  dashboardId: string,
  file: PublicCopyFile = 'dashboard',
): string {
  const query = file === 'dashboard' ? '' : `?file=${file}`;
  return `${API_BASE}/serverless/public-bundle/${dashboardId}/download${query}`;
}

/** Let visitors of a public project download its offline copies, or stop. */
export async function setPublicOfflineDownload(
  projectId: string,
  enabled: boolean,
  acknowledged = false,
): Promise<{ public_offline_download: boolean; queued: number }> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/public_offline_download`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled, acknowledged }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to change the offline download');
  return res.json();
}

/** Open a project to anonymous read-only visitors from the instance's internal
 *  networks, or close it (#1526). Owners only; opening needs `acknowledged`. */
export async function setInternalAnonymousRead(
  projectId: string,
  enabled: boolean,
  acknowledged = false,
): Promise<{ success: boolean; internal_anonymous_read: boolean }> {
  const res = await authFetch(`${API_BASE}/projects/${projectId}/internal_anonymous_read`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled, acknowledged }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to change internal read-only access');
  return res.json();
}

export interface StaticExportResult {
  s3_key: string;
  bucket: string;
  size_bytes: number;
  built_at: string;
  /** Pre-signed URL when the deployment can mint one; null otherwise —
   *  callers should prefer the authenticated download endpoint anyway. */
  download_url: string | null;
}

export interface StaticExportJob {
  job_id: string;
  status: 'pending' | 'done' | 'failed';
  result?: StaticExportResult | null;
  error?: string | null;
}

/** Preflight a static export: per-component tier verdicts + link plan.
 *  404 (`detail`) when the dashboard is unknown or not viewable. */
export async function preflightStaticExport(
  dashboardId: string,
  pythonRuntime: PythonRuntimeMode = 'auto',
): Promise<StaticExportPreflight> {
  const res = await authFetch(
    `${API_BASE}/serverless/export-static/${dashboardId}/preflight?python_runtime=${pythonRuntime}`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Static export preflight failed');
  return res.json();
}

/** Dispatch the static-export Celery build. Owner-only (404 otherwise).
 *  Returns a job the caller polls via pollStaticExport(). */
export async function dispatchStaticExport(
  dashboardId: string,
  pythonRuntime: PythonRuntimeMode = 'auto',
  /** An `AnalysisState` (see `analysisState.ts`). */
  state: unknown = null,
): Promise<StaticExportJob> {
  // With a state, the bundle's frozen tiles are computed at that view and the
  // bundle opens on it; without one, at the dashboard's interactive defaults.
  const res = await authFetch(
    `${API_BASE}/serverless/export-static/${dashboardId}?python_runtime=${pythonRuntime}`,
    state
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ state }),
        }
      : { method: 'POST' },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to dispatch static export');
  return res.json();
}

/** Poll a previously-dispatched static export build. */
export async function pollStaticExport(jobId: string): Promise<StaticExportJob> {
  const res = await authFetch(`${API_BASE}/serverless/export-static/status/${jobId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to poll static export');
  return res.json();
}

/** Download the built HTML artifact (409 while not ready) and save it under
 *  the server's name for it (`filename` when the response names none). */
export async function downloadStaticExport(
  jobId: string,
  filename: string,
): Promise<void> {
  const res = await authFetch(`${API_BASE}/serverless/export-static/download/${jobId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to download static export');
  await saveResponseAs(res, filename);
}

/** Whether the server would accept a static export of this dashboard from the
 *  current user: the very rule `dispatchStaticExport` is held to (project
 *  owner), so the button is enabled exactly when the export would go through.
 *  Any failure reads as "no". */
/** The filters an offline bundle opens on (its manifest's `initial_filters`,
 *  the view it was exported at). Always null on a server: the static runtime's
 *  shim answers it in a bundle. */
export function bundleOpeningFilters(): InteractiveFilter[] | null {
  return null;
}

/** Who may export this dashboard: an owner, or (`public`) a visitor of a
 *  public project that offers its copies, whose export is a public build. */
export interface StaticExportAccess {
  allowed: boolean;
  public: boolean;
}

export async function getStaticExportAccess(dashboardId: string): Promise<StaticExportAccess> {
  try {
    const res = await authFetch(
      `${API_BASE}/serverless/export-static/${dashboardId}/can-export`,
    );
    if (!res.ok) return { allowed: false, public: false };
    const body = (await res.json()) as { can_export?: unknown; public?: unknown };
    return { allowed: body.can_export === true, public: body.public === true };
  } catch {
    return { allowed: false, public: false };
  }
}

export async function canExportStatic(dashboardId: string): Promise<boolean> {
  try {
    const res = await authFetch(
      `${API_BASE}/serverless/export-static/${dashboardId}/can-export`,
    );
    if (!res.ok) return false;
    const body = (await res.json()) as { can_export?: unknown };
    return body.can_export === true;
  } catch {
    return false;
  }
}

// ---- Admin (system-wide) helpers ----------------------------------------
//
// These back the React /admin page. Backend already enforces `is_admin`
// on every endpoint; the SPA just renders them when the current user passes
// the same check. Mirrors the calls in `depictio/dash/layouts/admin_management.py`.

/** Subset of `UserBaseUI` we care about in the admin Users tab. Keep it
 *  permissive — extra fields from the backend pass through. */
export interface AdminUser {
  id?: string;
  _id?: string;
  email: string;
  is_admin: boolean;
  is_active?: boolean;
  is_verified?: boolean;
  registration_date?: string | null;
  last_login?: string | null;
  display_name?: string | null;
  login?: string | null;
  sso_provider?: string | null;
  must_change_password?: boolean;
  [key: string]: unknown;
}

export async function listAllUsers(): Promise<AdminUser[]> {
  const res = await authFetch(`${API_BASE}/auth/list`);
  if (!res.ok) await throwHttpError(res, 'Failed to list users');
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

export async function deleteUser(userId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/auth/delete/${userId}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpError(res, 'Failed to delete user');
}

export interface AdminCreateUserInput {
  email: string;
  /** The starting password, sent in plaintext over TLS like login. */
  password: string;
  display_name?: string;
  is_admin?: boolean;
  /** Ask the person to replace the password at their first sign-in. The
   *  server defaults this to true. */
  must_change_password?: boolean;
}

/** Create an account with an initial password (admin only). Throws
 *  Error(<detail>) so the caller can show the server's reason, e.g. the 409
 *  for an email that already has an account. */
export async function adminCreateUser(input: AdminCreateUserInput): Promise<{
  user_id: string;
  email: string;
  is_admin: boolean;
  must_change_password: boolean;
}> {
  const res = await authFetch(`${API_BASE}/auth/admin/create_user`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create the account');
  return res.json();
}

/** Toggle the `is_admin` flag on a user. The backend's path takes the new
 *  value as a literal segment ("True"/"False" — `eval()` over the string in
 *  the Dash callback). We send the Python-style capitalized form for parity. */
export async function setUserAdmin(userId: string, isAdmin: boolean): Promise<void> {
  const flag = isAdmin ? 'True' : 'False';
  const res = await authFetch(
    `${API_BASE}/auth/turn_sysadmin/${userId}/${flag}`,
    { method: 'POST', },
  );
  if (!res.ok) await throwHttpError(res, 'Failed to update admin status');
}

/** Admin variant of project listing — same endpoint as `listProjects()` but
 *  semantically distinct (admins see *all* projects, not just their own).
 *  Kept as a separate function to keep call sites readable. */
export interface AdminProject {
  _id?: string;
  id?: string;
  name: string;
  description?: string;
  is_public?: boolean;
  workflow_system?: string;
  permissions?: DashboardPermissions;
  /** Creation time, UTC, "YYYY-MM-DD HH:MM:SS". */
  registration_time?: string;
  /** Last edit, UTC; empty when never edited since creation. */
  last_modified?: string;
  data_management_platform_project_url?: string | null;
  /** Set while a migration/admin has frozen the published dashboards. */
  published_lock?: PublishedLock | null;
  [key: string]: unknown;
}

export async function listAllProjects(): Promise<AdminProject[]> {
  const res = await authFetch(`${API_BASE}/projects/get/all`);
  if (!res.ok) await throwHttpError(res, 'Failed to list all projects');
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

/** Subset of `DashboardData` we care about in the admin Dashboards tab. */
export interface AdminDashboard {
  _id?: string;
  dashboard_id: string;
  title?: string;
  subtitle?: string;
  icon?: string;
  icon_color?: string;
  is_public?: boolean;
  is_main_tab?: boolean;
  parent_dashboard_id?: string | null;
  main_tab_name?: string;
  project_id?: string;
  last_saved_ts?: string;
  creation_time?: string;
  version?: number;
  workflow_system?: string;
  permissions?: DashboardPermissions;
  stored_metadata?: unknown[];
  [key: string]: unknown;
}

export async function listAllDashboards(
  includeChildTabs = false,
): Promise<AdminDashboard[]> {
  const qs = includeChildTabs ? '?include_child_tabs=true' : '';
  const res = await authFetch(`${API_BASE}/dashboards/list_all${qs}`);
  if (!res.ok) await throwHttpError(res, 'Failed to list all dashboards');
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

/** A seed project currently present in Mongo — minimal shape for the
 *  Maintenance tab's status row. */
export interface ExampleProject {
  id: string;
  name: string;
}

export async function listExampleProjects(): Promise<ExampleProject[]> {
  const res = await authFetch(`${API_BASE}/projects/admin/examples`);
  if (!res.ok) await throwHttpError(res, 'Failed to list example projects');
  const data = await res.json();
  return Array.isArray(data) ? data : [];
}

export async function cleanExampleProjects(): Promise<{ deleted: ExampleProject[] }> {
  const res = await authFetch(`${API_BASE}/projects/admin/clean_examples`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpError(res, 'Failed to clean example projects');
  const data = await res.json();
  const deleted = Array.isArray(data?.deleted) ? (data.deleted as ExampleProject[]) : [];
  return { deleted };
}

// ---- Admin backup & restore (/backup) -----------------------------------
//
// Back the admin Backups tab. All endpoints are admin-gated server side.
// Restore is destructive (per-collection wipe-and-replace) — the UI runs
// validation first and gates the real restore behind a typed confirmation.

/** One entry from GET /backup/list. */
export interface AdminBackupEntry {
  backup_id: string;
  filename: string;
  size_mb: number;
  created: string;
  created_by: string;
  total_documents: number;
  collections: string[];
  depictio_version?: string | null;
  /** False for legacy backups without a .sha256 sidecar; restoring those
   *  requires allow_unverified. */
  has_checksum?: boolean;
  /** True for snapshots taken by the scheduler rather than by an admin. */
  is_automatic?: boolean;
  /** Set only on the backup this deployment's data was last restored from.
   *  ISO timestamp with an explicit UTC offset. */
  restored_at?: string | null;
  restored_by?: string | null;
}

/** GET/PUT /backup/schedule — the scheduled-backup config in force.
 *  Env vars supply the deployment default; anything saved from the admin UI
 *  overrides it and is what the running scheduler reads. */
export interface BackupScheduleStatus {
  enabled: boolean;
  interval_hours: number;
  /** 0 means backups are kept forever. */
  retention_days: number;
  /** Grandfather-father-son tiers applied past retention_days: one backup kept
   *  per ISO week for `weekly_weeks`, then one per calendar month for
   *  `monthly_months`. 0 turns a tier off; both at 0 is a plain age cutoff. */
  weekly_weeks: number;
  monthly_months: number;
  /** "HH:MM" UTC anchor the schedule's slots sit on. Null means a rolling
   *  schedule: due whenever an interval has passed since the last run. */
  time_of_day: string | null;
  /** ISO timestamps with an explicit UTC offset; null before the first run. */
  last_run: string | null;
  next_run: string | null;
  /** True once a value has been saved from the UI, overriding the env default. */
  is_customized?: boolean;
}

export interface BackupCollectionValidation {
  total: number;
  valid: number;
  invalid: number;
  errors: string[];
}

export interface BackupValidationResult {
  success: boolean;
  message: string;
  valid: boolean;
  total_documents: number;
  valid_documents: number;
  invalid_documents: number;
  collections_validated: Record<string, BackupCollectionValidation>;
  errors: string[];
  warnings: string[];
}

export interface BackupCreateResult {
  success: boolean;
  message: string;
  backup_id: string | null;
  total_documents: number;
  collections_backed_up: string[];
  filename: string | null;
}

export interface BackupUploadResult {
  success: boolean;
  message: string;
  backup_id: string | null;
  filename: string | null;
  validation: BackupValidationResult | null;
}

export interface BackupRestoreResult {
  success: boolean;
  message: string;
  restored_collections: Record<string, { count: number; status: string }>;
  total_restored: number;
  errors: string[];
}

export async function listBackups(): Promise<AdminBackupEntry[]> {
  const res = await authFetch(`${API_BASE}/backup/list`);
  if (!res.ok) await throwHttpError(res, 'Failed to list backups');
  const data = await res.json();
  return Array.isArray(data?.backups) ? (data.backups as AdminBackupEntry[]) : [];
}

export async function getBackupSchedule(): Promise<BackupScheduleStatus> {
  const res = await authFetch(`${API_BASE}/backup/schedule`);
  if (!res.ok) await throwHttpError(res, 'Failed to load the backup schedule');
  return res.json();
}

/** Change the schedule. Only the provided fields are updated; the response is
 *  the schedule in force afterwards. Takes effect without an API restart. */
export async function updateBackupSchedule(update: {
  enabled?: boolean;
  intervalHours?: number;
  retentionDays?: number;
  weeklyWeeks?: number;
  monthlyMonths?: number;
  /** "HH:MM" UTC. Pass the empty string to clear the anchor; omit to leave it. */
  timeOfDay?: string;
}): Promise<BackupScheduleStatus> {
  const res = await authFetch(`${API_BASE}/backup/schedule`, {
    method: 'PUT',
    body: JSON.stringify({
      enabled: update.enabled,
      interval_hours: update.intervalHours,
      retention_days: update.retentionDays,
      weekly_weeks: update.weeklyWeeks,
      monthly_months: update.monthlyMonths,
      time_of_day: update.timeOfDay,
    }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to update the backup schedule');
  return res.json();
}

export async function createBackup(): Promise<BackupCreateResult> {
  const res = await authFetch(`${API_BASE}/backup/create`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create backup');
  return res.json();
}

/** Download a backup file to the browser (blob + anchor click, like
 *  `exportProjectZip`). */
export async function downloadBackup(backupId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/backup/download/${backupId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to download backup');
  await saveResponseAs(res, `depictio_backup_${backupId}.json`);
}

/** Upload a backup file; the server stores it as a first-class backup and
 *  returns the validation result alongside the new server-side backup_id. */
export async function uploadBackup(file: File): Promise<BackupUploadResult> {
  const fd = new FormData();
  fd.append('file', file, file.name);
  const res = await authFetch(`${API_BASE}/backup/upload`, { method: 'POST', body: fd });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to upload backup');
  return res.json();
}

export async function validateBackup(backupId: string): Promise<BackupValidationResult> {
  const res = await authFetch(`${API_BASE}/backup/validate`, {
    method: 'POST',
    body: JSON.stringify({ backup_id: backupId }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to validate backup');
  return res.json();
}

/** Restore a backup. DESTRUCTIVE unless dryRun — wipes and replaces every
 *  restored collection. The server refuses backups that fail Pydantic
 *  validation (no skip escape hatch is exposed to the UI on purpose). */
export async function restoreBackup(
  backupId: string,
  opts: { dryRun?: boolean; allowUnverified?: boolean } = {},
): Promise<BackupRestoreResult> {
  const res = await authFetch(`${API_BASE}/backup/restore`, {
    method: 'POST',
    body: JSON.stringify({
      backup_id: backupId,
      dry_run: opts.dryRun ?? false,
      allow_unverified: opts.allowUnverified ?? false,
    }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to restore backup');
  return res.json();
}

// ---- Admin "Log & Task" monitoring (/monitoring) ------------------------
//
// Back the admin Monitoring tab and the Activity page. The task, ingestion and
// agent reads are scoped server side: an admin gets everything, any other real
// user the rows of the projects they can access (redacted, and flagged
// `redacted`, unless they can edit the project). Logs and health are
// admin-only. All of it is refused in public/demo mode, where the SPA hides
// these views too.

/** A persisted Celery task lifecycle record. */
export interface MonitoringTaskEvent {
  task_id: string;
  task_name: string;
  kind: 'figure' | 'screenshot' | 'multiqc' | 'advanced_viz' | 'deltatable' | 'other';
  status: 'pending' | 'started' | 'success' | 'failure' | 'retry' | 'revoked';
  args_repr?: string;
  dashboard_id?: string | null;
  dc_id?: string | null;
  project_id?: string | null;
  run_id?: string | null;
  user_id?: string | null;
  /** True when the reader is only a viewer of the task's project: arguments,
   *  result, logs, traceback and worker are left out. */
  redacted?: boolean;
  queue?: string | null;
  worker?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  error?: string | null;
  traceback?: string | null;
  result_summary?: string | null;
  logs?: string[];
  created_at?: string;
  updated_at?: string;
}

/** A CLI ingestion-run record. */
export interface MonitoringIngestionRun {
  run_id: string;
  source?: 'cli' | 'ui';
  cli_instance_label?: string | null;
  cli_hostname?: string | null;
  cli_version?: string | null;
  user_id?: string | null;
  email?: string | null;
  project_id?: string | null;
  project_name?: string | null;
  command: string;
  command_line?: string | null;
  cli_config_path?: string | null;
  project_config_path?: string | null;
  data_root?: string | null;
  data_collections?: MonitoringIngestionDataCollection[];
  /** Run tags (run folders) this ingestion brought in, e.g. the new runs of
   *  an attach_run. Absent on runs recorded before this existed. */
  run_tags?: string[];
  /** True when the reader is only a viewer of the run's project: commands,
   *  local paths, user details and step messages are left out. */
  redacted?: boolean;
  /** `abandoned`: still `running` when no write arrived within the stale threshold. */
  status: 'running' | 'success' | 'partial' | 'failed' | 'interrupted' | 'abandoned';
  steps?: MonitoringIngestionStep[];
  /** Step currently running (live async ingestion); null for finished runs. */
  current_step?: string | null;
  error?: string | null;
  started_at?: string;
  /** Last write to the record; what the stale sweep measures from. */
  updated_at?: string | null;
  finished_at?: string | null;

  /** How the run was initiated. Absent on runs recorded before this existed,
   *  which the UI shows as "manual" — correct, since nothing else could start
   *  one at the time. */
  trigger?: 'manual' | 'watch' | 'schedule' | 'ui' | null;
  /** Why a watcher fired: the paths whose change triggered this cycle. */
  trigger_reason?: string | null;
  progress?: MonitoringProgress | null;
  counters?: Record<string, number> | null;
  timings?: Record<string, number> | null;
  concurrency?: number | null;
  warnings?: string[];
  errors?: MonitoringIngestionError[];
  errors_truncated?: boolean;
  logs_truncated?: boolean;
}

/** One step of an ingestion run. `counters` is an open dict so the CLI can add
 *  measurements without a server-side schema change. */
export interface MonitoringIngestionStep {
  name: string;
  status: string;
  detail?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  index?: number | null;
  total?: number | null;
  progress?: MonitoringProgress | null;
  counters?: Record<string, number> | null;
  data_collection_tag?: string | null;
  job_id?: string | null;
  error?: string | null;
}

export interface MonitoringProgress {
  current?: number | null;
  total?: number | null;
  /** Only present when the backend can compute a real fraction. The UI must
   *  never synthesise one from a step index — a bar that jumps 0→50→100 across
   *  three very unequal steps is worse than no bar at all. */
  percent?: number | null;
  unit?: string | null;
}

export interface MonitoringIngestionError {
  step?: string | null;
  data_collection_tag?: string | null;
  message: string;
  file_path?: string | null;
  ts?: string | null;
}

/** Per-data-collection summary + local scan paths captured for an ingestion run. */
export interface MonitoringIngestionDataCollection {
  tag: string;
  type?: string | null;
  format?: string | null;
  scan_mode?: string | null;
  scan_pattern?: string | null;
  locations?: string[];
  file_count?: number | null;

  /** Outcome counters. */
  files_new?: number | null;
  files_updated?: number | null;
  files_unchanged?: number | null;
  files_skipped?: number | null;
  files_failed?: number | null;
  rows_written?: number | null;
  delta_version?: number | null;
  duration_ms?: number | null;
  status?: string | null;

  /** Scan diagnostics. These turn a bare "No files found" from a dead end into
   *  something actionable: how much of the tree was walked, how many candidates
   *  the regex rejected, and example paths that were seen but not matched. */
  dirs_walked?: number | null;
  files_seen?: number | null;
  regex_rejected?: number | null;
  skip_reasons?: Record<string, number> | null;
  sample_rejected?: string[];
}

/** A long-running CLI agent (a `depictio watch` process) as the server
 *  last heard from it. Rows expire via TTL a few heartbeats after one dies, so
 *  a listed agent is a live one. */
export interface MonitoringCliAgent {
  agent_id: string;
  instance_label?: string | null;
  hostname?: string | null;
  pid?: number | null;
  cli_version?: string | null;
  project_id?: string | null;
  project_name?: string | null;
  mode?: string | null;
  backend?: string | null;
  watching?: string[];
  status: 'idle' | 'settling' | 'scanning' | 'ingesting' | 'error';
  last_trigger_at?: string | null;
  last_run_id?: string | null;
  last_error?: string | null;
  /** Set while a "Run now" is waiting to be picked up by the agent; cleared the
   *  moment it claims it, which is how the UI can show "requested" briefly. */
  run_requested_at?: string | null;
  run_requested_by?: string | null;
  runs_total?: number | null;
  started_at?: string | null;
  heartbeat_at?: string | null;
  expires_at?: string | null;
}

/** A recent application log line from the capped collection. */
export interface MonitoringAppLog {
  ts: string;
  level: string;
  logger: string;
  source: 'api' | 'celery';
  message: string;
  pathname?: string | null;
  lineno?: number | null;
}

/** Live worker/broker health snapshot. */
export interface MonitoringHealth {
  status: string;
  hostname?: string;
  workers: string[];
  worker_count: number;
  active_count: number;
  events_enabled: boolean;
  live_updates: boolean;
}

/** Monitoring calls go through ``authFetch``, as every endpoint here now does.
 *  The admin "Log & Task" tab is the surface that made it necessary: it polls
 *  unattended for hours, so an access token attached without an expiry check
 *  lapses mid-session and every poll then 401s with FastAPI's "Invalid token",
 *  with nothing to trigger a refresh. */
function monitoringQuery(params: Record<string, string | number | undefined>): string {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') qs.set(key, String(value));
  }
  const s = qs.toString();
  return s ? `?${s}` : '';
}

export async function fetchMonitoringTasks(opts: {
  status?: string;
  kind?: string;
  sinceSeconds?: number;
  limit?: number;
  skip?: number;
} = {}): Promise<MonitoringTaskEvent[]> {
  const qs = monitoringQuery({
    status: opts.status,
    kind: opts.kind,
    since_seconds: opts.sinceSeconds,
    limit: opts.limit,
    skip: opts.skip,
  });
  const res = await authFetch(`${API_BASE}/monitoring/tasks${qs}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load tasks');
  const data = await res.json();
  return Array.isArray(data?.tasks) ? (data.tasks as MonitoringTaskEvent[]) : [];
}

export async function fetchMonitoringTask(taskId: string): Promise<MonitoringTaskEvent> {
  const res = await authFetch(`${API_BASE}/monitoring/tasks/${taskId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load task');
  return (await res.json()) as MonitoringTaskEvent;
}

export async function fetchIngestionRuns(opts: {
  instance?: string;
  status?: string;
  projectId?: string;
  limit?: number;
  skip?: number;
} = {}): Promise<MonitoringIngestionRun[]> {
  const qs = monitoringQuery({
    instance: opts.instance,
    status: opts.status,
    project_id: opts.projectId,
    limit: opts.limit,
    skip: opts.skip,
  });
  const res = await authFetch(`${API_BASE}/monitoring/ingestion${qs}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load ingestion runs');
  const data = await res.json();
  return Array.isArray(data?.runs) ? (data.runs as MonitoringIngestionRun[]) : [];
}

export async function fetchIngestionRun(runId: string): Promise<MonitoringIngestionRun> {
  const res = await authFetch(`${API_BASE}/monitoring/ingestion/${runId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load ingestion run');
  return (await res.json()) as MonitoringIngestionRun;
}

export async function fetchAppLogs(opts: {
  level?: string;
  source?: string;
  limit?: number;
} = {}): Promise<MonitoringAppLog[]> {
  const qs = monitoringQuery({ level: opts.level, source: opts.source, limit: opts.limit });
  const res = await authFetch(`${API_BASE}/monitoring/logs${qs}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load logs');
  const data = await res.json();
  return Array.isArray(data?.logs) ? (data.logs as MonitoringAppLog[]) : [];
}

/** Ingestion-run history for one project, permission-scoped.
 *
 * Distinct from `fetchIngestionRuns`, which is admin-only across all projects.
 * `redacted` tells the UI that operator-machine fields (local paths, hostname,
 * command line) were stripped because the caller is not an owner/editor — worth
 * surfacing, so a viewer understands why those columns are empty rather than
 * assuming the data is missing.
 *
 * A 404 means monitoring is off on this server; treated as an empty history.
 */
export async function fetchProjectIngestionRuns(
  projectId: string,
  opts: { limit?: number; skip?: number } = {},
): Promise<{ runs: MonitoringIngestionRun[]; redacted: boolean }> {
  const qs = monitoringQuery({ limit: opts.limit, skip: opts.skip });
  const res = await authFetch(`${API_BASE}/projects/ingestion-runs/${projectId}${qs}`);
  if (res.status === 404) return { runs: [], redacted: false };
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load ingestion history');
  const data = await res.json();
  return {
    runs: Array.isArray(data?.runs) ? (data.runs as MonitoringIngestionRun[]) : [],
    redacted: Boolean(data?.redacted),
  };
}

/** Whether this project can be re-ingested from the browser.
 *
 *  `enabled` is whether the server offers the feature at all (hide the control
 *  when false); `available` is whether this caller can use it now (disable and
 *  show `reason` when false). A 404 means the server predates the endpoint —
 *  reported as not enabled, which is the correct rendering. */
export interface IngestionTriggerStatus {
  enabled: boolean;
  available: boolean;
  reason: string | null;
  /** Counts for everyone; the paths themselves are sent to admins only. */
  unreachable_count?: number;
  unreachable_locations?: string[];
  outside_roots_count?: number;
  outside_roots?: string[];
}

export async function fetchIngestionTriggerStatus(
  projectId: string,
): Promise<IngestionTriggerStatus> {
  const res = await authFetch(`${API_BASE}/projects/ingestion/trigger-status/${projectId}`);
  if (!res.ok) return { enabled: false, available: false, reason: null };
  return res.json();
}

/** Start a server-side ingestion. Returns the job to poll and the run_id it
 *  will be recorded under. `already_running` means an ingestion for this
 *  project was already in flight and its job was handed back instead. */
export interface IngestionTriggerResult {
  job_id: string;
  run_id: string | null;
  already_running: boolean;
}

export async function triggerProjectIngestion(
  projectId: string,
  opts: { overwrite?: boolean } = {},
): Promise<IngestionTriggerResult> {
  const qs = opts.overwrite ? '?overwrite=true' : '';
  const res = await authFetch(`${API_BASE}/projects/ingestion/trigger/${projectId}${qs}`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to start ingestion');
  return res.json();
}

/** One offloaded job's status. Mirrors the JobStatus model; `poll_after_seconds`
 *  is the server telling the client how long to wait before asking again. */
export interface JobStatusResponse {
  job_id: string;
  kind: string;
  status: 'pending' | 'running' | 'success' | 'failed' | 'cancelled';
  step?: string | null;
  detail?: string | null;
  progress?: { current?: number; total?: number } | null;
  result?: Record<string, unknown> | null;
  error?: string | null;
  poll_after_seconds?: number | null;
}

export async function fetchJob(jobId: string): Promise<JobStatusResponse> {
  const res = await authFetch(`${API_BASE}/jobs/${jobId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to read job status');
  return res.json();
}

/** List live CLI agents (watchers). Admin-scoped, or project-scoped when a
 *  projectId is given. A 404 means this server predates agents — treated as an
 *  empty list rather than an error, so the pane degrades to "none" instead of
 *  showing a failure. */
export async function fetchCliAgents(
  opts: { projectId?: string; limit?: number } = {},
): Promise<MonitoringCliAgent[]> {
  const qs = monitoringQuery({ project_id: opts.projectId, limit: opts.limit });
  const res = await authFetch(`${API_BASE}/monitoring/agents${qs}`);
  if (res.status === 404) return [];
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load watchers');
  const data = await res.json();
  return Array.isArray(data?.agents) ? (data.agents as MonitoringCliAgent[]) : [];
}

/** Ask a running watcher to start a cycle now.
 *
 *  Resolves once the request is *recorded*, not once the cycle finishes: the
 *  agent claims it on its next command poll (a few seconds), so the caller
 *  should refresh rather than expect a result. `agentId` is the stored id from
 *  `fetchCliAgents`. */
export async function triggerCliAgentRun(agentId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/monitoring/agents/${encodeURIComponent(agentId)}/trigger`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to request a run');
}

export async function fetchMonitoringHealth(): Promise<MonitoringHealth> {
  const res = await authFetch(`${API_BASE}/monitoring/health`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load monitoring health');
  return (await res.json()) as MonitoringHealth;
}

/** Read the current app-log capture floor (admin-only). */
export async function fetchLogCaptureLevel(): Promise<string> {
  const res = await authFetch(`${API_BASE}/monitoring/logs/level`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load log level');
  const data = await res.json();
  return typeof data?.level === 'string' ? data.level : 'WARNING';
}

/** Set the runtime app-log capture floor (admin-only). Applies live in the API
 *  process and is broadcast best-effort to Celery workers. */
export async function setLogCaptureLevel(level: string): Promise<string> {
  const res = await authFetch(`${API_BASE}/monitoring/logs/level`, {
    method: 'POST',
    body: JSON.stringify({ level }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to set log level');
  const data = await res.json();
  return typeof data?.level === 'string' ? data.level : level;
}

// ---- Profile + CLI token management (/profile, /cli-agents) -----
//
// These wrap the FastAPI endpoints used by the React profile and CLI agents
// pages. Token create/delete go through bearer-authed `/auth/me/tokens`
// rather than the api-key-gated `/auth/create_token` and `/auth/delete_token`,
// since the browser cannot safely hold the internal API key.

/** Full user record returned by the strict `/auth/me` endpoint. Has the
 *  metadata fields (registration_date, last_login, is_anonymous, is_temporary)
 *  that the profile page renders — `useCurrentUser` only carries a slim
 *  subset for the chrome badge. */
export interface ProfileUser {
  id: string;
  email: string;
  is_admin: boolean;
  is_anonymous: boolean;
  is_temporary: boolean;
  registration_date?: string | null;
  last_login?: string | null;
  /** SSO-provided profile attributes (UserBaseUI.display_name/title) —
   *  present only when populated by sso_sync on OpenID Connect login. */
  display_name?: string | null;
  title?: string | null;
}

export async function fetchCurrentUserFull(): Promise<ProfileUser | null> {
  const res = await authFetch(`${API_BASE}/auth/me`);
  if (!res.ok) return null;
  const data = (await res.json()) as Record<string, unknown>;
  if (!data || typeof data.email !== 'string') return null;
  return {
    id: String(data.id ?? data._id ?? ''),
    email: data.email,
    is_admin: Boolean(data.is_admin),
    is_anonymous: Boolean(data.is_anonymous),
    is_temporary: Boolean(data.is_temporary),
    registration_date: (data.registration_date as string | null | undefined) ?? null,
    last_login: (data.last_login as string | null | undefined) ?? null,
    display_name: (data.display_name as string | null | undefined) ?? null,
    title: (data.title as string | null | undefined) ?? null,
  };
}

/** Change the current user's password. The backend validates the old password
 *  server-side and rejects equal old/new. Throws Error(<detail>) on non-200
 *  so the caller can surface the message verbatim. */
export async function editPassword(oldPassword: string, newPassword: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/auth/edit_password`, {
    method: 'POST',
    body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Password update failed');
}

/** Single-user mode: set the default admin's email and password, the
 *  credentials the password form accepts if the instance goes public.
 *  `currentPassword` is needed once they were set before. Throws
 *  Error(<detail>) on non-200. */
export async function setAdminCredentials(
  email: string,
  newPassword: string,
  currentPassword?: string,
): Promise<{ email: string }> {
  const res = await authFetch(`${API_BASE}/auth/me/admin_credentials`, {
    method: 'POST',
    body: JSON.stringify({
      email,
      new_password: newPassword,
      current_password: currentPassword || null,
    }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Could not save the admin credentials');
  return (await res.json()) as { email: string };
}

// ---- Profile picture -------------------------------------------------------

/** What the server answers after storing a picture. */
export interface AvatarInfo {
  source: 'upload' | 'provider';
  provider: string | null;
  /** Naive-UTC ISO stamp; the same value `/auth/me/optional` then reports as
   *  `avatar_updated_at`. */
  updated_at: string;
}

/** The current user's profile picture, or null when they have none (404).
 *  Fetched as bytes through `authFetch` because an `<img src>` cannot send the
 *  bearer token. */
export async function fetchMyAvatarBlob(): Promise<Blob | null> {
  const res = await authFetch(`${API_BASE}/auth/me/avatar`);
  if (res.status === 404) return null;
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load profile picture');
  return res.blob();
}

/** Replace the current user's picture. The server re-encodes it (square, 256 px
 *  WebP), so any decodable image up to 5 MB is accepted. Throws with the
 *  server's `detail` (too large, not an image, not allowed for this account). */
export async function uploadMyAvatar(file: Blob): Promise<AvatarInfo> {
  const form = new FormData();
  form.append('file', file, 'avatar');
  const res = await authFetch(`${API_BASE}/auth/me/avatar`, { method: 'PUT', body: form });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to upload profile picture');
  return res.json();
}

/** Remove the current user's picture. Idempotent. */
export async function deleteMyAvatar(): Promise<void> {
  const res = await authFetch(`${API_BASE}/auth/me/avatar`, { method: 'DELETE' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to remove profile picture');
}

/** A long-lived CLI token entry — the management page only renders these
 *  metadata fields (the access_token plaintext is shown only once at
 *  creation in DisplayTokenModal). */
export interface CliToken {
  _id: string;
  name: string | null;
  expire_datetime: string;
  token_lifetime: string;
  user_id: string;
}

export async function listLongLivedTokens(): Promise<CliToken[]> {
  const params = new URLSearchParams({ token_lifetime: 'long-lived' });
  const res = await authFetch(`${API_BASE}/auth/list_tokens?${params.toString()}`);
  if (!res.ok) await throwHttpError(res, 'Failed to list tokens');
  const data = await res.json();
  if (!Array.isArray(data)) return [];
  return data.map((t: Record<string, unknown>) => ({
    _id: String(t._id ?? t.id ?? ''),
    name: (t.name as string | null | undefined) ?? null,
    expire_datetime: String(t.expire_datetime ?? ''),
    token_lifetime: String(t.token_lifetime ?? ''),
    user_id: String(t.user_id ?? ''),
  }));
}

/** Created-token payload: includes the plaintext access_token + refresh_token
 *  (only ever returned at creation time). The CLI agents page feeds this
 *  straight into `generateAgentConfig` to render the YAML config. */
export interface CreatedToken {
  _id: string;
  user_id: string;
  access_token: string;
  refresh_token: string;
  token_type: string;
  token_lifetime: string;
  expire_datetime: string;
  refresh_expire_datetime: string;
  name: string | null;
}

export async function createLongLivedToken(name: string): Promise<CreatedToken> {
  const res = await authFetch(`${API_BASE}/auth/me/tokens`, {
    method: 'POST',
    body: JSON.stringify({ name }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create token');
  const t = (await res.json()) as Record<string, unknown>;
  return {
    _id: String(t._id ?? t.id ?? ''),
    user_id: String(t.user_id ?? ''),
    access_token: String(t.access_token ?? ''),
    refresh_token: String(t.refresh_token ?? ''),
    token_type: String(t.token_type ?? 'bearer'),
    token_lifetime: String(t.token_lifetime ?? 'long-lived'),
    expire_datetime: String(t.expire_datetime ?? ''),
    refresh_expire_datetime: String(t.refresh_expire_datetime ?? ''),
    name: (t.name as string | null | undefined) ?? null,
  };
}

export async function deleteLongLivedToken(tokenId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/auth/me/tokens/${encodeURIComponent(tokenId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete token');
}

/** CLI YAML config returned by `/auth/generate_agent_config`. Shape mirrors
 *  the Pydantic `CLIConfig` model — opaque to this layer; the modal just
 *  yaml-dumps it for display. */
export type CliAgentConfig = Record<string, unknown>;

export async function generateAgentConfig(token: CreatedToken): Promise<CliAgentConfig> {
  const res = await authFetch(`${API_BASE}/auth/generate_agent_config`, {
    method: 'POST',
    body: JSON.stringify({
      user_id: token.user_id,
      access_token: token.access_token,
      refresh_token: token.refresh_token,
      token_type: token.token_type,
      token_lifetime: token.token_lifetime,
      expire_datetime: token.expire_datetime,
      refresh_expire_datetime: token.refresh_expire_datetime,
      name: token.name,
    }),
  });
  if (!res.ok) await throwHttpError(res, 'Failed to generate CLI config');
  return (await res.json()) as CliAgentConfig;
}

// =============================================================================
// Cross-DC links (project-level link CRUD + resolver list)
// =============================================================================

/** Resolver kinds the backend supports. Mirrors
 *  `depictio.api.v1.endpoints.links_endpoints.resolvers`. */
export type LinkResolverName =
  | 'direct'
  | 'sample_mapping'
  | 'pattern'
  | 'regex'
  | 'wildcard';

export interface DCLinkConfig {
  resolver: LinkResolverName;
  /** Canonical → variant map for ``sample_mapping``. */
  mappings?: Record<string, string[]>;
  /** Template like ``{sample}.bam`` for ``pattern``. */
  pattern?: string;
  /** Field in the target DC that the resolved values should match. */
  target_field?: string;
  case_sensitive?: boolean;
}

export type LinkTargetType = 'table' | 'multiqc' | 'image' | 'genomic_tracks';

export interface DCLink {
  id: string;
  source_dc_id: string;
  source_column: string;
  target_dc_id: string;
  target_type: LinkTargetType;
  link_config: DCLinkConfig;
  description?: string | null;
  enabled: boolean;
}

export interface CreateLinkInput {
  source_dc_id: string;
  source_column: string;
  target_dc_id: string;
  target_type: LinkTargetType;
  link_config?: DCLinkConfig;
  description?: string;
  enabled?: boolean;
}

export type UpdateLinkInput = Partial<CreateLinkInput>;

export interface ResolverInfo {
  name: LinkResolverName;
  label: string;
  description: string;
}

export async function listProjectLinks(projectId: string): Promise<DCLink[]> {
  const res = await authFetch(`${API_BASE}/links/${projectId}`);
  if (!res.ok) await throwHttpError(res, 'Failed to list project links');
  const body = await res.json();
  // Backend returns either {links: [...]} or [...]; accept both.
  if (Array.isArray(body)) return body as DCLink[];
  return (body?.links ?? []) as DCLink[];
}

export async function createProjectLink(
  projectId: string,
  input: CreateLinkInput,
): Promise<DCLink> {
  const res = await authFetch(`${API_BASE}/links/${projectId}`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create link');
  return (await res.json()) as DCLink;
}

export async function updateProjectLink(
  projectId: string,
  linkId: string,
  input: UpdateLinkInput,
): Promise<DCLink> {
  const res = await authFetch(`${API_BASE}/links/${projectId}/${linkId}`, {
    method: 'PUT',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to update link');
  return (await res.json()) as DCLink;
}

export async function deleteProjectLink(projectId: string, linkId: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/links/${projectId}/${linkId}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete link');
}

// ── Table joins (a join of two table DCs, stored as `joined_<name>`) ────────

export type JoinType = 'left' | 'inner' | 'outer' | 'right';

export interface ProjectJoinEntry {
  name: string;
  left_dc: string;
  right_dc: string;
  on_columns: string[];
  how: JoinType;
  description?: string | null;
  /** Ids are null when a side of the join is gone. */
  left_dc_id: string | null;
  right_dc_id: string | null;
  left_tag: string | null;
  right_tag: string | null;
  result_dc_id: string | null;
  result_tag: string | null;
  result_dc_tag: string | null;
  row_count: number | null;
  column_count: number | null;
  executed_at: string | null;
  /** Set when the last rebuild failed; the joined table is then stale. */
  last_error: string | null;
  last_checked_at: string | null;
  /** Dashboards with a component reading the joined table. */
  dashboards?: JoinDashboardRef[];
}

export interface JoinDashboardRef {
  id: string;
  title: string;
}

/** What a table write did to one join that reads the written table. */
export interface JoinRebuildOutcome {
  join: string | null;
  status: 'rebuilt' | 'unchanged' | 'failed';
  error?: string;
  rows?: number;
  data_collection_id?: string | null;
  /** It had failed before and follows its sources again. */
  recovered?: boolean;
}

export interface ProjectJoinsResponse {
  joins: ProjectJoinEntry[];
  can_edit: boolean;
}

export interface JoinInput {
  name: string;
  left_dc_id: string;
  right_dc_id: string;
  /** Empty = let the server suggest (preview only; create needs columns). */
  on_columns: string[];
  how: JoinType;
}

export interface JoinSideSummary {
  data_collection_id: string;
  tag: string;
  rows: number;
  columns: string[];
  unmatched_rows: number;
  unmatched_sample: string[];
}

export interface JoinRenamedColumn {
  column: string;
  renamed_to: string;
}

export interface JoinPreview {
  name: string;
  name_problem: string | null;
  result_tag: string | null;
  how: JoinType;
  on_columns: string[];
  suggested_on_columns: string[];
  shared_columns: string[];
  left: JoinSideSummary;
  right: JoinSideSummary;
  matched_keys: number;
  joined_rows: number;
  joined_columns: string[];
  sample_rows: Record<string, unknown>[];
  warnings: string[];
  /** Non-key columns in both tables: the right table's copy is kept as `<col>_right`. */
  renamed_columns?: JoinRenamedColumn[];
}

export interface CreateJoinResult {
  success: boolean;
  join: ProjectJoinEntry;
  data_collection_id: string;
  data_collection_tag: string;
  rows: number;
  columns: string[];
  delta_version: number | string | null;
}

export interface DeleteJoinResult {
  success: boolean;
  name: string;
  data_collection_id: string | null;
}

// Errors carry `detail: {code, message}`: `throwHttpDetailError` reduces that
// to the message (readable as is) and exposes the code through
// `apiErrorCode(err)` (no_shared_column, name_taken, join_in_use, ...).

export async function listProjectJoins(projectId: string): Promise<ProjectJoinsResponse> {
  const res = await authFetch(`${API_BASE}/joins/${projectId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to list joins');
  const body = await res.json();
  return {
    joins: (body?.joins ?? []) as ProjectJoinEntry[],
    can_edit: Boolean(body?.can_edit),
  };
}

export async function previewProjectJoin(
  projectId: string,
  input: JoinInput,
  signal?: AbortSignal,
): Promise<JoinPreview> {
  const res = await authFetch(`${API_BASE}/joins/${projectId}/preview`, {
    method: 'POST',
    body: JSON.stringify(input),
    signal,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to preview the join');
  return (await res.json()) as JoinPreview;
}

export async function createProjectJoin(
  projectId: string,
  input: JoinInput,
): Promise<CreateJoinResult> {
  const res = await authFetch(`${API_BASE}/joins/${projectId}`, {
    method: 'POST',
    body: JSON.stringify(input),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create the join');
  return (await res.json()) as CreateJoinResult;
}

export async function deleteProjectJoin(
  projectId: string,
  joinName: string,
): Promise<DeleteJoinResult> {
  const res = await authFetch(
    `${API_BASE}/joins/${projectId}/${encodeURIComponent(joinName)}`,
    { method: 'DELETE' },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete the join');
  return (await res.json()) as DeleteJoinResult;
}

// Static label/description so the dropdown stays readable even when the
// backend returns the bare-name list shape from
// /links/{project_id}/resolvers (response_model=list[str]). Without this,
// the FE indexed `.name` on a plain string and Mantine Select crashed with
// "Each option must have value property".
const RESOLVER_LABELS: Record<string, { label: string; description: string }> = {
  direct: { label: 'Direct', description: 'Pass source value through unchanged.' },
  sample_mapping: {
    label: 'Sample mapping',
    description: 'Expand a canonical sample ID to all of its MultiQC variants.',
  },
  pattern: {
    label: 'Pattern',
    description: 'Substitute the source value into a template like {sample}.bam.',
  },
  regex: {
    label: 'Regex',
    description: 'Match target rows whose target_field matches a regex.',
  },
  wildcard: {
    label: 'Wildcard',
    description: 'Glob-style * / ? match against the target_field.',
  },
};

function normalizeResolver(item: unknown): ResolverInfo | null {
  if (typeof item === 'string') {
    const meta = RESOLVER_LABELS[item] || { label: item, description: '' };
    return { name: item as ResolverInfo['name'], ...meta };
  }
  if (item && typeof item === 'object' && 'name' in item) {
    const o = item as Partial<ResolverInfo>;
    if (!o.name) return null;
    const meta = RESOLVER_LABELS[o.name] || {
      label: o.label || o.name,
      description: o.description || '',
    };
    return {
      name: o.name,
      label: o.label || meta.label,
      description: o.description || meta.description,
    };
  }
  return null;
}

export async function listLinkResolvers(projectId: string): Promise<ResolverInfo[]> {
  const res = await authFetch(`${API_BASE}/links/${projectId}/resolvers`);
  if (!res.ok) await throwHttpError(res, 'Failed to list resolvers');
  const body = await res.json();
  const raw: unknown[] = Array.isArray(body) ? body : (body?.resolvers ?? []);
  return raw
    .map(normalizeResolver)
    .filter((r): r is ResolverInfo => r !== null);
}

/** Aggregated canonical → variants map for a MultiQC DC's reports. Used to
 *  populate the ``sample_mapping`` resolver editor. */
export interface LinkSuggestion {
  source_dc_id: string;
  source_dc_tag: string;
  source_column: string;
  target_dc_id: string;
  target_dc_tag: string;
  target_type: LinkTargetType;
  resolver: LinkResolverName;
  target_field?: string | null;
  /** Distinct source values found in the target, out of `total`. */
  matched: number;
  total: number;
  /** A few source values and what the link reaches with each; empty: missed. */
  examples?: Array<{ source: string; targets: string[] }>;
}

/** Links the given tables could have, from the values they share. */
export async function fetchLinkSuggestions(
  projectId: string,
  sourceDcIds: string[],
): Promise<LinkSuggestion[]> {
  const params = new URLSearchParams(sourceDcIds.map((id) => ['source', id]));
  const res = await authFetch(`${API_BASE}/links/${projectId}/suggestions?${params}`);
  if (!res.ok) await throwHttpError(res, 'Failed to suggest links');
  return (await res.json()) as LinkSuggestion[];
}

export async function fetchMultiQCSampleMappings(
  projectId: string,
  dcId: string,
): Promise<Record<string, string[]>> {
  const res = await authFetch(`${API_BASE}/links/${projectId}/multiqc/${dcId}/sample-mappings`);
  if (!res.ok) await throwHttpError(res, 'Failed to fetch sample mappings');
  const body = await res.json();
  if (body?.sample_mappings && typeof body.sample_mappings === 'object') {
    return body.sample_mappings as Record<string, string[]>;
  }
  return (body ?? {}) as Record<string, string[]>;
}

/** One source value's resolution outcome in the mapping-inspection view. */
export interface LinkMappingPreviewRow {
  source_value: string;
  matched: boolean;
  /** exact | variant | base | source-suffix | passthrough, or the resolver
   *  name for non-sample_mapping resolvers. */
  via: string;
  resolved: string[];
}

export interface LinkMappingPreviewResponse {
  link_id: string;
  resolver: string;
  source_dc_id: string;
  source_column: string;
  target_dc_id: string;
  target_type: string;
  case_sensitive: boolean;
  mappings_source: 'link_config' | 'multiqc_live' | 'none';
  source_values_total: number;
  truncated: boolean;
  matched_count: number;
  unmapped_count: number;
  rows: LinkMappingPreviewRow[];
  orphan_targets: string[];
}

/** Full sample ↔ link mapping table for one link — backs the debug/inspect
 *  view in the link editor (issue #938). */
export async function fetchLinkMappingPreview(
  projectId: string,
  linkId: string,
  limit = 500,
): Promise<LinkMappingPreviewResponse> {
  const res = await authFetch(
    `${API_BASE}/links/${projectId}/${linkId}/mapping-preview?limit=${limit}`,
  );
  if (!res.ok) await throwHttpError(res, 'Failed to fetch mapping preview');
  return res.json();
}

// =============================================================================
// MultiQC DC creation + management (multipart uploads)
// =============================================================================

export interface CreateMultiQCDCInput {
  projectId: string;
  name: string;
  description?: string;
  /** Each File's `name` is expected to carry the ``webkitRelativePath`` so
   *  the backend can group reports by parent folder. The
   *  ``useFolderDropzone`` hook patches this for us. */
  files: File[];
}

export interface MultiQCMutationResult {
  success: boolean;
  message?: string;
  data_collection_id?: string;
  workflow_id?: string;
  ingested_folders?: string[];
  skipped_count?: number;
  deleted_count?: number;
  fetched_from_s3_count?: number;
  cleanup_failed?: number;
}

async function postMultiQCUpload(
  url: string,
  files: File[],
  extraFields: Record<string, string> = {},
): Promise<MultiQCMutationResult> {
  const fd = new FormData();
  for (const [key, value] of Object.entries(extraFields)) fd.append(key, value);
  for (const file of files) fd.append('files', file, file.name);

  const res = await authFetch(url, { method: 'POST', body: fd });
  if (!res.ok) await throwHttpDetailError(res, 'MultiQC upload failed');
  return (await res.json()) as MultiQCMutationResult;
}

export interface CreateAssetDCInput {
  projectId: string;
  name: string;
  /** One file for a map or a tree; any number of images make one collection. */
  kind: 'geojson' | 'phylogeny' | 'image';
  files: File[];
}

/** Create a GeoJSON, phylogeny or image collection from uploaded files. */
export async function createAssetDataCollection(
  input: CreateAssetDCInput,
): Promise<{ data_collection_id?: string }> {
  const fd = new FormData();
  fd.append('project_id', input.projectId);
  fd.append('name', input.name);
  fd.append('kind', input.kind);
  for (const file of input.files) fd.append('files', file, file.name);
  const res = await authFetch(`${API_BASE}/datacollections/create_asset_from_upload`, {
    method: 'POST',
    body: fd,
  });
  if (!res.ok) await throwHttpDetailError(res, 'Upload failed');
  return (await res.json()) as { data_collection_id?: string };
}

export async function createMultiQCDataCollection(
  input: CreateMultiQCDCInput,
): Promise<MultiQCMutationResult> {
  return postMultiQCUpload(
    `${API_BASE}/datacollections/create_multiqc_from_upload`,
    input.files,
    {
      project_id: input.projectId,
      name: input.name,
      description: input.description ?? '',
    },
  );
}

export interface MultiQCUniformityCheckResult {
  success: boolean;
  message?: string;
  report_count: number;
  skipped_count: number;
}

/** Dry-run the MultiQC uniformity validator on a list of parquets without
 *  creating a DC. Returns success on uniform; throws an Error whose `.message`
 *  is the stringified 422 detail (parseable with the same helper the Create
 *  modal uses) when the checks find a mismatch. */
export async function checkMultiQCUniformity(
  files: File[],
): Promise<MultiQCUniformityCheckResult> {
  const fd = new FormData();
  for (const file of files) fd.append('files', file, file.name);
  const res = await authFetch(`${API_BASE}/datacollections/multiqc_uniformity_check`, {
    method: 'POST',
    body: fd,
  });
  if (!res.ok) await throwHttpDetailError(res, 'MultiQC uniformity check failed');
  return (await res.json()) as MultiQCUniformityCheckResult;
}

export async function appendMultiQCFiles(
  dcId: string,
  files: File[],
): Promise<MultiQCMutationResult> {
  return postMultiQCUpload(
    `${API_BASE}/multiqc/reports/data-collection/${dcId}/append`,
    files,
  );
}

export async function replaceMultiQCFiles(
  dcId: string,
  files: File[],
): Promise<MultiQCMutationResult> {
  return postMultiQCUpload(
    `${API_BASE}/multiqc/reports/data-collection/${dcId}/replace`,
    files,
  );
}

/** Wipe every MultiQC report for a DC. Defaults to also deleting the S3
 *  parquets — the manage modal's Clear flow uses this. */
export async function clearMultiQCDC(dcId: string, deleteS3 = true): Promise<void> {
  const url =
    `${API_BASE}/multiqc/reports/data-collection/${dcId}` +
    `?delete_s3_files=${deleteS3 ? 'true' : 'false'}`;
  const res = await authFetch(url, { method: 'DELETE' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to clear MultiQC DC');
}

// =============================================================================
// Table DC manage helpers — append/replace/clear, mirroring the MultiQC ones
// against /datacollections/{dc_id}/append|replace|data
// =============================================================================

export interface TableMutationResult {
  success: boolean;
  message?: string;
  data_collection_id: string;
  rows_total?: number;
  rows_added?: number;
  aggregation_version?: number;
  joins?: JoinRebuildOutcome[];
}

async function postTableUpload(url: string, files: File[]): Promise<TableMutationResult> {
  const fd = new FormData();
  for (const file of files) fd.append('files', file, file.name);

  const res = await authFetch(url, { method: 'POST', body: fd });
  if (!res.ok) await throwHttpDetailError(res, 'Table upload failed');
  return (await res.json()) as TableMutationResult;
}

export async function appendTableFiles(
  dcId: string,
  files: File[],
): Promise<TableMutationResult> {
  return postTableUpload(`${API_BASE}/datacollections/${dcId}/append`, files);
}

export async function replaceTableFiles(
  dcId: string,
  files: File[],
): Promise<TableMutationResult> {
  return postTableUpload(`${API_BASE}/datacollections/${dcId}/replace`, files);
}

/** Wipe every row for a Table DC while keeping the DC definition. */
export async function clearTableDC(dcId: string): Promise<TableMutationResult> {
  const res = await authFetch(`${API_BASE}/datacollections/${dcId}/data`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to clear Table DC');
  return (await res.json()) as TableMutationResult;
}

// =============================================================================
// Catalog compose — matches ingested DCs against catalog entries
// =============================================================================

/** A guide line on a UI figure: a fixed `value`, or a `stat` of `column` over
 *  the rows on show, computed by the server figure builder and named as such
 *  ("median of this table"). Mirrors `ReferenceLine` in
 *  depictio/models/components/lite.py: exactly one of `value` / `stat`. */
export interface FigureReferenceLine {
  axis: 'x' | 'y';
  value?: number | null;
  stat?: ReferenceStat | null;
  column?: string | null;
  label?: string | null;
  /** Where the line's value comes from (tool default, paper, data-defined);
   *  shown in the line's label and hover. */
  source?: string | null;
}

/** The automatic marks a figure draws on itself, declared rather than drawn.
 *  No block: each mark is automatic by figure type. A given block draws only
 *  the marks it turns on, so `{}` draws none.
 *  Mirrors `FigureAnnotations` in depictio/models/components/lite.py. */
export interface FigureAnnotations {
  bar_labels?: 'value' | 'percent' | null;
  group_n?: boolean | null;
  cell_values?: boolean | null;
  hidden_note?: boolean | null;
}

export interface CatalogRender {
  component: string;
  /** Position in the output's full render list (the preview bundle's render id). */
  render_index?: number;
  /** Tool-unique render handle, when declared in the catalog. Combined with the
   *  tool id it forms the `use: <tool>/<id>` snippet (advanced_viz renders). */
  id?: string;
  /** Any component: the tile title and its info popover text ("About this
   *  component"), when the catalog declares them. */
  title?: string;
  description?: string;
  kind?: string;
  roles?: Record<string, string>;
  visu_type?: string;
  /** figure (UI mode): what the chart looks like, for labels only ("bar (count)"
   *  for a histogram over a category). Set by the server from the output's
   *  column types; the figure itself is still built from `visu_type`. */
  display_kind?: string;
  /** Column-valued kwargs are strings; `labels` maps column -> axis title. */
  dict_kwargs?: Record<string, unknown>;
  /** figure (UI mode): guide lines, fixed or at a statistic of the rows on
   *  show. Mirrors `ReferenceLine` in depictio/models/components/lite.py. */
  reference_lines?: FigureReferenceLine[];
  /** figure (UI mode): the automatic marks the figure draws on itself (bar
   *  labels, per-group counts...). Mirrors `FigureAnnotations` in
   *  depictio/models/components/lite.py. */
  annotations?: FigureAnnotations | null;
  column?: string;
  aggregation?: string;
  /** card only: the secondary-metric strip. `aggregations` drives the stats
   *  layouts; the rest configure the categorical / QC / progress ones. Mirrors
   *  `Render` in depictio/models/components/advanced_viz/catalog.py. */
  aggregations?: string[];
  secondary_layout?: string;
  breakdown_col?: string | null;
  top_n_count?: number;
  coverage_max?: number | null;
  threshold_value?: number | null;
  threshold_direction?: string;
  threshold_warn?: number | null;
  attrition_cols?: string[];
  trend_col?: string | null;
  filter_expr?: string | null;
  /** card: what the secondary strip shows ("median, with its spread"). */
  caption?: string;
  /** multiqc only: the report module this render surfaces. */
  section?: string;
  code?: string;
  /** interactive: the widget and the column it filters on. */
  interactive_type?: string;
  column_name?: string;
  /** table: display options. */
  columns?: string[];
  page_size?: number;
  sortable?: boolean;
  filterable?: boolean;
  row_selection_enabled?: boolean;
  row_selection_column?: string;
  /** `single`: a click replaces the picked row instead of adding to it. */
  row_selection_mode?: 'multiple' | 'single';
  /** advanced_viz only: the pre-computed config blob (role bindings + data-derived
   *  viz-control defaults like manhattan `score_threshold`) the catalog preview
   *  rendered with. Persisting it verbatim makes the added component match its
   *  preview. Absent when the render isn't grounded against a fixture. */
  config?: Record<string, unknown>;
}

export interface CatalogOutputMatch {
  output_id: string;
  /** Short display label declared by the catalog (`name:` on the output). */
  name: string;
  /** The tool that produced the numbers, when the catalog tool aggregates
   *  others (MultiQC sections). Null when the tool is the producer. */
  origin_tool?: string | null;
  description: string;
  dc_id: string;
  wf_id: string;
  /** Workflow tag. With `dc_tag` these are the two lines a dashboard tile is
   *  resolved against, so the picker's YAML snippet needs both by name — an id
   *  is not what `workflow_tag:` takes. */
  wf_tag: string;
  dc_tag: string;
  /** Collection type ("table", "multiqc", …) — decides whether the source rows
   *  can be previewed. */
  dc_type?: string | null;
  renders_as: CatalogRender[];
  /** Static provenance from the catalog YAML — what the picker's details
   *  popover shows, so it needs no second request per selected output. */
  mode?: string | null;
  recipe?: string | null;
  fixture?: string | null;
  nf_core_url?: string | null;
  biotools_url?: string | null;
  /** GitHub blob URL of the catalog YAML declaring this output. */
  source_url?: string | null;
  find?: { filename?: string; path_glob?: string };
}

export interface CatalogModule {
  tool_id: string;
  tool_name: string;
  matches: CatalogOutputMatch[];
}

export interface CatalogComposeResponse {
  modules: CatalogModule[];
}

export async function fetchCatalogCompose(
  projectId: string,
): Promise<CatalogComposeResponse> {
  const res = await authFetch(`${API_BASE}/catalog/project/${projectId}/compose`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch catalog compose');
  return (await res.json()) as CatalogComposeResponse;
}

// ---------------------------------------------------------------------------
// Catalog output preview payload (pre-computed from fixture)
// ---------------------------------------------------------------------------

export interface CatalogPreviewRender {
  index: string;
  component_type: string;
  wf_id: string;
  dc_id: string;
  _variant?: string;
  _yaml?: string;
  _binds?: Record<string, string>;
  _error?: string;
  _unsupported?: string;
  _preview_height?: number;
  // figure
  visu_type?: string;
  mode?: string;
  // card
  column_name?: string;
  aggregation?: string;
  aggregations?: string[];
  secondary_layout?: string;
  icon_name?: string;
  icon_color?: string;
  title?: string;
  // advanced_viz
  viz_kind?: string;
  config?: Record<string, unknown>;
  // multiqc
  _multiqc_anchor?: string;
}

export interface CatalogPreviewPayload {
  output: {
    id: string;
    description: string;
    mode?: string;
    recipe?: string;
    fixture?: string;
    nf_core_url?: string;
    n_rows?: number;
    n_cols?: number;
    columns?: string[];
  };
  fixturePreview: { columns: string[]; rows: Record<string, unknown>[]; total: number } | null;
  theme: string;
  renders: CatalogPreviewRender[];
  data: {
    figures: Record<string, { figure: { data: unknown[]; layout: Record<string, unknown> } }>;
    tables: Record<string, { columns: Array<{ field: string; headerName: string; type: string }>; rows: Record<string, unknown>[]; total: number }>;
    cards: {
      values: Record<string, number | null>;
      secondary: Record<string, Record<string, unknown>>;
      aggregations: Record<string, string[]>;
    };
    compute: Record<string, unknown>;
    advancedVizData: Record<string, unknown>;
    multiqc: Record<string, unknown>;
  };
}

export async function fetchCatalogPreviewPayload(
  outputId: string,
): Promise<CatalogPreviewPayload> {
  const res = await authFetch(`${API_BASE}/catalog/output/${outputId}/preview-payload`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch catalog preview');
  return (await res.json()) as CatalogPreviewPayload;
}

// ---------------------------------------------------------------------------
// Component comments & annotations (/comments). Mirrors the Pydantic contract
// in depictio/models/models/comments.py. Threads are internal to a project's
// editors and owners: every endpoint but /published answers 403 to others.
// ---------------------------------------------------------------------------

export type CommentThreadStatus = 'open' | 'resolved' | 'proposed' | 'rejected';

/** What the author was looking at: the viewer's own filter payloads, plus the
 *  selection summary. Stored as-is so the viewer can restore it untranslated. */
export interface CommentViewState {
  filters: InteractiveFilter[];
  selection?: CommentSelection | null;
}

/** Selection attached to a comment: which selection filter(s) were active on
 *  the anchored component, how many rows they held, and the raw filters. */
export interface CommentSelection {
  source?: string;
  count?: number;
  filters?: InteractiveFilter[];
  [key: string]: unknown;
}

export interface CommentAnchor {
  dashboard_id: string;
  /** Null pins the thread to the tab itself. */
  component_index?: string | null;
  component_title?: string | null;
  view_state?: CommentViewState | null;
  component_hash?: string | null;
  data_hashes?: Record<string, string>;
  version_id?: string | null;
  pins?: Record<string, number>;
}

export interface CommentAgentInfo {
  name: string;
  model?: string | null;
  run_id?: string | null;
  /** User id of the person who launched the agent. */
  on_behalf_of?: string | null;
}

export interface CommentAuthor {
  kind: 'human' | 'agent';
  user_id: string;
  email?: string | null;
  agent?: CommentAgentInfo | null;
}

export interface CommentEvidence {
  claim: string;
  query?: string | null;
  values?: Record<string, unknown> | unknown[] | null;
  view_state?: CommentViewState | null;
}

export interface CommentReview {
  decision: 'accepted' | 'rejected';
  by: string;
  at: string;
  reason?: string | null;
}

export interface ThreadComment {
  id: string;
  author: CommentAuthor;
  body: string;
  created_at: string;
  edited_at?: string | null;
  deleted?: boolean;
}

export interface ThreadStaleness {
  component_missing: boolean;
  component_changed: boolean;
  data_changed: boolean;
}

export interface CommentThread {
  id: string;
  project_id: string;
  parent_dashboard_id: string;
  anchor: CommentAnchor;
  annotation?: Annotation | null;
  number?: number | null;
  status: CommentThreadStatus;
  review?: CommentReview | null;
  evidence?: CommentEvidence[] | null;
  dedupe_key?: string | null;
  run_id?: string | null;
  created_by: CommentAuthor;
  created_at: string;
  updated_at: string;
  resolved_by?: string | null;
  resolved_at?: string | null;
  /** A person edited this agent-created thread (its annotation or text). */
  human_edited?: boolean;
  comments: ThreadComment[];
  staleness: ThreadStaleness;
}

export interface ThreadCreatePayload {
  anchor: Pick<CommentAnchor, 'dashboard_id' | 'component_index' | 'component_title' | 'view_state'>;
  body?: string | null;
  annotation?: Annotation | null;
  evidence?: CommentEvidence[] | null;
  dedupe_key?: string | null;
  agent?: CommentAgentInfo | null;
}

export interface AnnotationPatch {
  geometry?: Geometry | null;
  label?: string | null;
  color?: AnnotationColor | null;
  style?: AnnotationStyle | null;
  published?: boolean | null;
}

export interface ThreadUpdatePayload {
  status?: 'open' | 'resolved';
  annotation?: AnnotationPatch;
}

/** Key used in counts for threads pinned to the tab itself. */
export const TAB_THREAD_KEY = '__tab__';

export interface CommentCounts {
  /** Open threads per component index (`__tab__` for tab-level threads). */
  open: Record<string, number>;
  /** Agent proposals awaiting review, same keys. */
  proposed: Record<string, number>;
}

export interface PublishedAnnotation {
  thread_id: string;
  dashboard_id: string;
  component_index: string | null;
  number: number | null;
  kind: AnnotationKind;
  geometry: Geometry;
  label: string;
  color: AnnotationColor;
  style: AnnotationStyle;
  variant?: string | null;
}

export interface ListThreadsOptions {
  /** `tab` (default): this tab only; `family`: every tab of the dashboard. */
  scope?: 'tab' | 'family';
  componentIndex?: string;
  status?: CommentThreadStatus;
}

const COMMENTS_BASE = `${API_BASE}/comments`;
const enc = encodeURIComponent;

async function commentsJson<T>(res: Response, prefix: string): Promise<T> {
  if (!res.ok) await throwHttpDetailError(res, prefix);
  return (await res.json()) as T;
}

/** Whether the current user may read and write comments on this dashboard,
 *  and whether they may also moderate (resolve threads, publish annotations,
 *  review proposals). `can_moderate` is absent from an older API, where every
 *  commenter is an editor. Resolves `{can_comment: false}` rather than
 *  throwing on 401/403/404, so a viewer simply sees no comments UI.
 *  `sign_in_required` marks a public-mode guest on an instance where signing
 *  in would let them comment. */
export async function fetchCommentAccess(
  dashboardId: string,
): Promise<{ can_comment: boolean; can_moderate?: boolean; sign_in_required?: boolean }> {
  const res = await authFetch(`${COMMENTS_BASE}/access/${enc(dashboardId)}`);
  if (res.status === 401 || res.status === 403 || res.status === 404) return { can_comment: false };
  return commentsJson(res, 'Failed to check comment access');
}

export async function fetchCommentThreads(
  dashboardId: string,
  opts: ListThreadsOptions = {},
): Promise<CommentThread[]> {
  const qs = new URLSearchParams();
  if (opts.scope) qs.set('scope', opts.scope);
  if (opts.componentIndex) qs.set('component_index', opts.componentIndex);
  if (opts.status) qs.set('status', opts.status);
  const q = qs.toString();
  const res = await authFetch(`${COMMENTS_BASE}/dashboard/${enc(dashboardId)}${q ? `?${q}` : ''}`);
  return commentsJson(res, 'Failed to load comments');
}

export async function fetchCommentCounts(dashboardId: string): Promise<CommentCounts> {
  const res = await authFetch(`${COMMENTS_BASE}/counts/${enc(dashboardId)}`);
  return commentsJson(res, 'Failed to load comment counts');
}

export async function createCommentThread(payload: ThreadCreatePayload): Promise<CommentThread> {
  const res = await authFetch(`${COMMENTS_BASE}/threads`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  return commentsJson(res, 'Failed to create comment');
}

export async function addThreadComment(threadId: string, body: string): Promise<CommentThread> {
  const res = await authFetch(`${COMMENTS_BASE}/threads/${enc(threadId)}/comments`, {
    method: 'POST',
    body: JSON.stringify({ body }),
  });
  return commentsJson(res, 'Failed to post reply');
}

export async function editThreadComment(
  threadId: string,
  commentId: string,
  body: string,
): Promise<CommentThread> {
  const res = await authFetch(
    `${COMMENTS_BASE}/threads/${enc(threadId)}/comments/${enc(commentId)}`,
    { method: 'PATCH', body: JSON.stringify({ body }) },
  );
  return commentsJson(res, 'Failed to edit comment');
}

export async function deleteThreadComment(
  threadId: string,
  commentId: string,
): Promise<CommentThread | null> {
  const res = await authFetch(
    `${COMMENTS_BASE}/threads/${enc(threadId)}/comments/${enc(commentId)}`,
    { method: 'DELETE' },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete comment');
  return res.status === 204 ? null : ((await res.json().catch(() => null)) as CommentThread | null);
}

export async function updateCommentThread(
  threadId: string,
  patch: ThreadUpdatePayload,
): Promise<CommentThread> {
  const res = await authFetch(`${COMMENTS_BASE}/threads/${enc(threadId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
  return commentsJson(res, 'Failed to update thread');
}

export async function reviewCommentThread(
  threadId: string,
  decision: 'accepted' | 'rejected',
  reason?: string,
): Promise<CommentThread> {
  const res = await authFetch(`${COMMENTS_BASE}/threads/${enc(threadId)}/review`, {
    method: 'POST',
    body: JSON.stringify(reason ? { decision, reason } : { decision }),
  });
  return commentsJson(res, 'Failed to review thread');
}

export async function deleteCommentThread(threadId: string): Promise<void> {
  const res = await authFetch(`${COMMENTS_BASE}/threads/${enc(threadId)}`, { method: 'DELETE' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete thread');
}

/** Published annotations of a tab — the only comment data viewers can read. */
export async function fetchPublishedAnnotations(dashboardId: string): Promise<PublishedAnnotation[]> {
  const res = await authFetch(`${COMMENTS_BASE}/published/${enc(dashboardId)}`);
  return commentsJson(res, 'Failed to load annotations');
}

// ── Dashboard version history ──────────────────────────────────────────────

/** Which mechanism can reproduce a data collection's state at this version.
 *  Depictio's data collections don't share a storage format, so coverage is
 *  genuinely heterogeneous — `none` carries a `reason` the UI shows rather
 *  than implying a fidelity it doesn't have. */
export type DataVersionKind = 'delta' | 'manifest' | 'asset' | 'none';

export type DashboardVersionKind = 'auto' | 'explicit' | 'restore' | 'import';

export interface DataCollectionStamp {
  dc_id: string;
  dc_type?: string;
  workflow_tag?: string;
  data_collection_tag?: string;
  version_kind: DataVersionKind;
  schema_hash?: string;
  columns?: Array<{ name: string; type: string }>;
  row_count?: number | null;
  delta_version?: number | null;
  aggregation_version?: number | null;
  delta_commit_timestamp?: string | null;
  as_of?: string | null;
  manifest_digest?: string | null;
  s3_locations?: string[];
  sample_count?: number | null;
  asset_digest?: string | null;
  asset_key?: string | null;
  asset_bytes?: number | null;
  /** Parts NOT covered by the stamp, e.g. `["image_pixels"]`. */
  unversioned_parts?: string[];
  reason?: string | null;
}

/** Timeline row. Deliberately without `tabs` — the snapshot is ~95% of a
 *  record's bytes and the drawer lists far more often than it opens one. */
export interface DashboardVersionSummary {
  version_id: string;
  family_id: string;
  seq: number;
  kind: DashboardVersionKind;
  label?: string | null;
  pinned: boolean;
  author_id?: string | null;
  author_email?: string | null;
  created_at: string;
  updated_at: string;
  save_count: number;
  content_hash: string;
  tab_count: number;
  component_count: number;
  parent_version_id?: string | null;
  data_version_kinds: Record<string, number>;
}

export interface DashboardVersionListResponse {
  family_id: string;
  total: number;
  /** The entry matching the live dashboard, or null when the live state has
   *  drifted from every stored version. */
  current_version_id: string | null;
  versions: DashboardVersionSummary[];
}

export interface DashboardVersionTab {
  dashboard_id: string;
  is_main_tab: boolean;
  tab_order: number;
  title: string;
  subtitle?: string;
  stored_metadata: Array<Record<string, unknown>>;
  left_panel_layout_data: Array<Record<string, unknown>>;
  right_panel_layout_data: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export interface DashboardVersionDetail extends DashboardVersionSummary {
  project_id: string;
  tabs: DashboardVersionTab[];
  data_collections: DataCollectionStamp[];
}

export interface RestoreVersionResult {
  restored_from: string;
  restored_from_seq: number | null;
  new_version_id: string | null;
  tabs_updated: number;
  tabs_created: number;
  tabs_deleted: number;
  /** Ids of the tabs the restore deleted, from servers that list them. The
   *  count alone cannot say whether the tab being edited was one of them. */
  deleted_tab_ids?: string[];
}

/** Version timeline for a dashboard family, newest first. */
export async function fetchDashboardVersions(
  dashboardId: string,
  opts: { limit?: number; beforeSeq?: number; pinnedOnly?: boolean } = {},
): Promise<DashboardVersionListResponse> {
  const params = new URLSearchParams();
  if (opts.limit != null) params.set('limit', String(opts.limit));
  if (opts.beforeSeq != null) params.set('before_seq', String(opts.beforeSeq));
  if (opts.pinnedOnly) params.set('pinned_only', 'true');
  const qs = params.toString();
  const res = await authFetch(
    `${API_BASE}/dashboards/${dashboardId}/versions${qs ? `?${qs}` : ''}`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch dashboard versions');
  return (await res.json()) as DashboardVersionListResponse;
}

/** One version in full, including the snapshot. */
export async function fetchDashboardVersion(
  versionId: string,
): Promise<DashboardVersionDetail> {
  const res = await authFetch(`${API_BASE}/dashboards/versions/${versionId}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch dashboard version');
  return (await res.json()) as DashboardVersionDetail;
}

/** Take a named snapshot of the current state. */
export async function createDashboardVersion(
  dashboardId: string,
  label?: string | null,
): Promise<{ version_id: string; seq: number; label: string | null }> {
  const res = await authFetch(`${API_BASE}/dashboards/${dashboardId}/versions`, {
    method: 'POST',
    body: JSON.stringify({ label: label ?? null }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to create version');
  return await res.json();
}

/** Pin a version so retention can never remove it. Also seals it, so the next
 *  autosave opens a fresh version rather than rewriting this one. */
export async function pinDashboardVersion(
  versionId: string,
  label?: string | null,
): Promise<DashboardVersionSummary> {
  const res = await authFetch(`${API_BASE}/dashboards/versions/${versionId}/pin`, {
    method: 'POST',
    body: JSON.stringify({ label: label ?? null }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to pin version');
  return (await res.json()) as DashboardVersionSummary;
}

export async function unpinDashboardVersion(
  versionId: string,
): Promise<DashboardVersionSummary> {
  const res = await authFetch(`${API_BASE}/dashboards/versions/${versionId}/pin`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to unpin version');
  return (await res.json()) as DashboardVersionSummary;
}

export async function renameDashboardVersion(
  versionId: string,
  label: string | null,
): Promise<DashboardVersionSummary> {
  const res = await authFetch(`${API_BASE}/dashboards/versions/${versionId}`, {
    method: 'PATCH',
    body: JSON.stringify({ label }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to rename version');
  return (await res.json()) as DashboardVersionSummary;
}

/** Erase a version. Requires owner; a pinned version needs `force`. */
export async function deleteDashboardVersion(
  versionId: string,
  force = false,
): Promise<void> {
  const res = await authFetch(
    `${API_BASE}/dashboards/versions/${versionId}${force ? '?force=true' : ''}`,
    { method: 'DELETE' },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to delete version');
}

/** Put a past version back. Non-destructive: the current state is captured as
 *  a version first, so the restore itself can be undone. */
export async function restoreDashboardVersion(
  versionId: string,
): Promise<RestoreVersionResult> {
  const res = await authFetch(`${API_BASE}/dashboards/versions/${versionId}/restore`, {
    method: 'POST',
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to restore version');
  return (await res.json()) as RestoreVersionResult;
}

export interface CompatibilityCheck {
  dc_id: string;
  data_collection_tag?: string;
  workflow_tag?: string;
  dc_type?: string;
  version_kind?: DataVersionKind;
  delta_version?: number | null;
  found: boolean;
  schema_match: boolean;
  columns_removed: string[];
  columns_added: string[];
  columns_retyped: Array<{ name: string; from: string; to: string }>;
  /** Component indices that reference a column which no longer exists — what
   *  turns a schema diff into something actionable. */
  affected_components: string[];
  issues: string[];
}

export interface CompatibilityReport {
  version_id: string;
  seq: number;
  severity: 'ok' | 'info' | 'warning' | 'error';
  /** Schema drift never blocks a restore; it is shown beforehand instead. */
  renderable: boolean;
  checks: CompatibilityCheck[];
}

/** Whether a version can still render against today's data. */
export async function fetchVersionCompatibility(
  versionId: string,
): Promise<CompatibilityReport> {
  const res = await authFetch(
    `${API_BASE}/dashboards/versions/${versionId}/compatibility`,
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to check version compatibility');
  return (await res.json()) as CompatibilityReport;
}

export interface RestoreComponentResult {
  restored_from: string;
  restored_from_seq: number | null;
  component_index: string;
  /** True when the component had been deleted and was put back. */
  readded: boolean;
  layout_restored: boolean;
  new_version_id: string | null;
}

/**
 * Put one component back, leaving the rest of the dashboard alone.
 *
 * The narrow counterpart to `restoreDashboardVersion`. Recovering a single
 * chart by restoring its whole version also reverts every other component and
 * any work done since, which is rarely what was meant.
 *
 * `restoreLayout` is opt-in: the usual request is "give me back what this
 * showed", and moving neighbours to reinstate an old grid position is a
 * second, unasked-for change.
 */
export async function restoreComponentFromVersion(
  versionId: string,
  /** The tab the component lives on. Required: component ids are only unique
   *  within a tab, and a version holds the whole family. */
  tabId: string,
  componentIndex: string,
  restoreLayout = false,
): Promise<RestoreComponentResult> {
  const res = await authFetch(
    `${API_BASE}/dashboards/versions/${versionId}/restore_component`,
    {
      method: 'POST',
      body: JSON.stringify({
        tab_id: tabId,
        component_index: componentIndex,
        restore_layout: restoreLayout,
      }),
    },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to restore component');
  return (await res.json()) as RestoreComponentResult;
}

// ---- component export (`/export/...`) ---------------------------------------
//
// Serves one component to another site, as a Plotly spec (`json`) or as a
// self-contained offline page (`html`). Only answers when the server has it on
// (`AuthStatusResponse.embed_enabled`).

export type ComponentExportFormat = 'json' | 'html';

/** One entry of `GET /export/dashboards/{id}/components`. */
export interface ComponentExportManifestEntry {
  component_id: string;
  component_type: string;
  viz_kind?: string | null;
  title: string;
  formats: ComponentExportFormat[];
  /** Why there is no Plotly spec for this component, when there is none. */
  json_unavailable_reason?: string;
  /** Why there is no offline page for this component, when there is none. */
  html_unavailable_reason?: string;
}

/** What each component of a dashboard can be exported as. */
export async function fetchExportManifest(
  dashboardId: string,
): Promise<ComponentExportManifestEntry[]> {
  const res = await authFetch(`${API_BASE}/export/dashboards/${dashboardId}/components`);
  if (!res.ok) throw new Error(`Failed to load what this dashboard can export: ${res.status}`);
  return res.json();
}

export interface ComponentExportParams {
  format: ComponentExportFormat;
  theme: 'light' | 'dark';
  filters?: InteractiveFilter[];
  controls?: Record<string, unknown>;
}

/**
 * The viewer's filters, cut to what the export reads, so a URL with a filter
 * stays readable and short.
 *
 * A filter in the viewer carries its control's whole description twice (top
 * level and `metadata`) plus nulls. The render path reads `column_name`,
 * `interactive_component_type`, `value` and `filter_expr`; link resolution
 * reads `dc_id` and `source` at either level, and `selection_column` only
 * under `metadata`, so that one key keeps its nesting.
 */
export function compactExportFilters(filters: InteractiveFilter[]): Record<string, unknown>[] {
  return filters.map((f) => {
    const meta = (f.metadata ?? {}) as Record<string, unknown>;
    const out: Record<string, unknown> = { index: f.index, value: f.value };
    const pick = (key: string) => (f as unknown as Record<string, unknown>)[key] ?? meta[key];
    for (const key of ['column_name', 'interactive_component_type', 'dc_id', 'source', 'filter_expr']) {
      const value = pick(key);
      if (value !== undefined && value !== null && value !== '') out[key] = value;
    }
    if (meta.selection_column) out.metadata = { selection_column: meta.selection_column };
    return out;
  });
}

/**
 * Path, from the site root, of one component's export. The SPA and the API
 * share an origin, so prefixing `window.location.origin` makes it absolute.
 */
export function componentExportPath(
  dashboardId: string,
  componentId: string,
  params: ComponentExportParams,
): string {
  const query = new URLSearchParams({ format: params.format, theme: params.theme });
  if (params.filters && params.filters.length > 0) {
    query.set('filters', JSON.stringify(compactExportFilters(params.filters)));
  }
  if (params.controls && Object.keys(params.controls).length > 0) {
    query.set('controls', JSON.stringify(params.controls));
  }
  return (
    `${API_BASE}/export/dashboards/${encodeURIComponent(dashboardId)}` +
    `/components/${encodeURIComponent(componentId)}?${query}`
  );
}

// ── What changed since the reader's last visit (#1397) ─────────────────────
//
// A signed-in reader's mark lives on the server. An anonymous or temporary
// reader's lives in the browser: the server returns `current_baseline` and
// reads it back from the request body. `since` / `beforeRun` ask for a
// read-only view that never moves a mark.

export type MarkMode = 'sticky' | 'previous_visit';

/** Opaque to the client: stored and sent back as is. */
export type ReaderBaseline = Record<string, unknown> & { seen_at: string };
export type DismissedComponents = Record<string, { fingerprint: string | null; data_token: string | null }>;

export interface DataChange {
  dc_id: string;
  dc_type: string;
  workflow_tag: string;
  data_collection_tag: string;
  kind: 'refreshed' | 'emptied';
  new_run_tags: string[];
  touched_run_tags: string[];
  /** A recipe collection's relation to the runs (see ProjectRun.dc_outputs). */
  run_scope?: string | null;
  /** Runs the reader had seen whose rows a recomputation over every run
   *  rewrote: "seen before" holds new values for them. */
  recomputed_run_tags?: string[];
  /** Delta collections: the runs the reader had seen (absent on MultiQC). */
  seen_run_tags?: string[];
  /** Delta collections: when, and by whom, each new run was written. `at` is
   *  the last commit's, a later run's when several arrived since the mark. */
  run_at?: Record<string, string | null>;
  run_by?: Record<string, string[]>;
  rows_before?: number | null;
  rows_after?: number | null;
  rows_added?: number;
  commits?: number;
  delta_from?: number | null;
  delta_to?: number | null;
  reports_added?: number;
  reports_refreshed?: number;
  reports_removed?: number;
  new_samples?: string[];
  new_sample_count?: number;
  /** MultiQC collections: the new samples of each new run. A sample that
   *  reports of several runs name is under none. */
  new_samples_by_run?: Record<string, string[]>;
  /** MultiQC collections: the samples the reader had seen that are still
   *  there, the other side of the split. Null when either side is too long
   *  to list in full. */
  seen_samples?: string[] | null;
  ingestion_run_ids: string[];
  by: string[];
  at: string | null;
}

export interface FailedIngestion {
  run_id: string;
  status: string;
  run_tags: string[];
  data_collection_tags: string[];
  at: string | null;
}

export interface DashboardChange {
  kind:
    | 'component_added'
    | 'component_edited'
    | 'component_removed'
    | 'tab_added'
    | 'tab_removed'
    | 'tab_renamed';
  tab_id: string;
  tab_title: string;
  component_index?: string;
  component_type?: string | null;
  component_title?: string;
  key?: string;
  authors: string[];
  version_id: string | null;
  seq: number | null;
  at: string | null;
}

export interface CommentChange {
  thread_id: string;
  tab_id: string | null;
  component_index: string | null;
  component_title: string | null;
  number: number | null;
  kind: 'thread' | 'reply';
  author: string | null;
  at: string | null;
  excerpt: string;
}

export interface DashboardChangeSet {
  family_id: string;
  first_visit: boolean;
  since: string | null;
  approximate: boolean;
  data: DataChange[];
  failed_ingestions: FailedIngestion[];
  dashboard: DashboardChange[];
  comments: CommentChange[];
  /** `tabId:componentIndex` -> why it is marked. */
  changed_components: Record<string, Array<'definition' | 'data'>>;
  baseline_version_id: string | null;
  /** Runs that are one group of the dashboard's pinned colours, in that
   *  group's colour (epic #1399). Other runs take a colour of the palette. */
  run_colors?: Record<string, string>;
  server_held: boolean;
  mark_mode: MarkMode;
  current_baseline?: ReaderBaseline;
}

export interface ProjectRunChange {
  workflow_id: string;
  run_tag: string;
  run_location: string | null;
  registered: string | null;
}

export interface ProjectDashboardChange {
  family_id: string;
  title: string;
  versions: number;
  authors: string[];
  seq?: number;
  version_id?: string;
}

export interface ProjectChangeSet {
  project_id: string;
  first_visit: boolean;
  since: string | null;
  data: DataChange[];
  new_runs: ProjectRunChange[];
  failed_ingestions: FailedIngestion[];
  dashboards: ProjectDashboardChange[];
  server_held: boolean;
  current_baseline?: ReaderBaseline;
}

export interface ChangesQuery {
  baseline?: ReaderBaseline | null;
  dismissed?: DismissedComponents | null;
  since?: string | null;
  beforeRun?: string | null;
}

function changesBody(q: ChangesQuery): string {
  const body: Record<string, unknown> = {};
  if (q.baseline) body.baseline = q.baseline;
  if (q.dismissed && Object.keys(q.dismissed).length) body.dismissed = q.dismissed;
  if (q.since) body.since = q.since;
  if (q.beforeRun) body.before_run = q.beforeRun;
  return JSON.stringify(body);
}

const JSON_HEADERS = { 'Content-Type': 'application/json' };

export async function fetchDashboardChanges(
  dashboardId: string,
  q: ChangesQuery = {},
): Promise<DashboardChangeSet> {
  const res = await authFetch(`${API_BASE}/changes/dashboard/${dashboardId}`, {
    method: 'POST',
    headers: JSON_HEADERS,
    body: changesBody(q),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch changes');
  return (await res.json()) as DashboardChangeSet;
}

export async function recordDashboardVisit(
  dashboardId: string,
): Promise<{ persisted: boolean; moved?: boolean }> {
  const res = await authFetch(`${API_BASE}/changes/dashboard/${dashboardId}/visit`, { method: 'PUT' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to record the visit');
  return res.json();
}

/** No keys: everything is seen (the mark moves to now). Keys: only those components. */
export async function markDashboardSeen(
  dashboardId: string,
  componentKeys?: string[],
): Promise<{ persisted: boolean; baseline?: ReaderBaseline; dismissed?: DismissedComponents }> {
  const res = await authFetch(`${API_BASE}/changes/dashboard/${dashboardId}/seen`, {
    method: 'PUT',
    headers: JSON_HEADERS,
    body: JSON.stringify(componentKeys ? { component_keys: componentKeys } : {}),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to mark as seen');
  return res.json();
}

export async function fetchProjectChanges(
  projectId: string,
  q: ChangesQuery = {},
): Promise<ProjectChangeSet> {
  const res = await authFetch(`${API_BASE}/changes/project/${projectId}`, {
    method: 'POST',
    headers: JSON_HEADERS,
    body: changesBody(q),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch project changes');
  return (await res.json()) as ProjectChangeSet;
}

export async function recordProjectVisit(projectId: string): Promise<{ persisted: boolean }> {
  const res = await authFetch(`${API_BASE}/changes/project/${projectId}/visit`, { method: 'PUT' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to record the visit');
  return res.json();
}

export async function markProjectSeen(
  projectId: string,
): Promise<{ persisted: boolean; baseline?: ReaderBaseline }> {
  const res = await authFetch(`${API_BASE}/changes/project/${projectId}/seen`, { method: 'PUT' });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to mark as seen');
  return res.json();
}

export interface TimelineEvent {
  type: 'ingestion' | 'version' | 'comment';
  at: string;
  id: string;
  by?: string | null;
  // ingestion
  status?: string;
  command?: string | null;
  trigger?: string | null;
  run_tags?: string[];
  collections?: string[];
  rows_written?: number;
  // version / comment
  family_id?: string;
  dashboard_title?: string;
  seq?: number;
  kind?: string;
  label?: string | null;
  component_count?: number;
  tab_id?: string | null;
  component_title?: string | null;
  excerpt?: string;
}

export async function fetchProjectTimeline(
  projectId: string,
  opts: { before?: string | null; types?: Array<TimelineEvent['type']>; limit?: number } = {},
): Promise<{ events: TimelineEvent[]; next_before: string | null }> {
  const params = new URLSearchParams();
  if (opts.before) params.set('before', opts.before);
  if (opts.types?.length) params.set('types', opts.types.join(','));
  if (opts.limit) params.set('limit', String(opts.limit));
  const qs = params.toString();
  const res = await authFetch(`${API_BASE}/changes/project/${projectId}/timeline${qs ? `?${qs}` : ''}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch the project timeline');
  return res.json();
}

export async function fetchChangesPrefs(): Promise<{
  mark_mode: MarkMode;
  default_mark_mode: MarkMode;
  server_held: boolean;
}> {
  const res = await authFetch(`${API_BASE}/changes/prefs`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch preferences');
  return res.json();
}

export async function saveChangesPrefs(markMode: MarkMode): Promise<{ persisted: boolean; mark_mode: MarkMode }> {
  const res = await authFetch(`${API_BASE}/changes/prefs`, {
    method: 'PUT',
    headers: JSON_HEADERS,
    body: JSON.stringify({ mark_mode: markMode }),
  });
  if (!res.ok) await throwHttpDetailError(res, 'Failed to save preferences');
  return res.json();
}

export interface InboxItem {
  scope_kind: 'dashboard' | 'project';
  scope_id: string;
  title: string;
  new_run_tags: string[];
  /** As `DashboardChangeSet.run_colors`, for the new runs. */
  run_colors?: Record<string, string>;
  refreshed: string[];
  dashboard_versions: number;
  at: string | null;
}

export async function fetchChangesInbox(): Promise<{
  items: InboxItem[];
  server_held: boolean;
  /** The projects of every mark, news or not: whose ingestions the bell listens for. */
  followed_project_ids?: string[];
}> {
  const res = await authFetch(`${API_BASE}/changes/inbox`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to fetch notifications');
  return res.json();
}

// ── One component, before and after (#1397) ────────────────────────────────

/** Fields every `component_diff` answer carries. */
export interface ComponentDiffMeta {
  component_key?: string;
  /** The dashboard version the baseline saw; the 'before' definition renders from it. */
  baseline_version_id?: string | null;
  /** The reader saw another definition of this component than the live one. */
  definition_changed?: boolean;
  since?: string;
  /** Delta commits compared (figure and advanced viz). */
  delta_from?: number;
  delta_to?: number;
  /** The collection did not move between the two commits. */
  unchanged?: boolean;
  truncated?: boolean;
}

export interface DiffPoint {
  key: string | null;
  x: unknown;
  y: unknown;
  color?: unknown;
}

export interface DiffPointsMove {
  key: string;
  before: DiffPoint;
  after: DiffPoint;
}

export interface DiffPoints extends ComponentDiffMeta {
  supported: true;
  shape: 'points';
  key_column: string | null;
  x: string;
  y: string;
  color: string | null;
  counts: { added: number; removed: number; changed: number; before: number; after: number };
  added: DiffPoint[];
  removed: DiffPoint[];
  changed: DiffPointsMove[];
}

export interface DiffGroup {
  /** Column -> value, for the x column and the colour column when present. */
  group: Record<string, unknown>;
  before: number | null;
  after: number | null;
  status: 'added' | 'removed' | 'changed';
}

export interface DiffGroups extends ComponentDiffMeta {
  supported: true;
  shape: 'groups';
  group_columns: string[];
  x: string | null;
  color: string | null;
  metric: 'sum' | 'count' | 'median';
  value_column: string | null;
  counts: { added: number; removed: number; changed: number; same: number };
  groups: DiffGroup[];
}

export interface DiffSamples extends ComponentDiffMeta {
  supported: true;
  shape: 'samples';
  counts: { added: number; removed: number; before: number; after: number };
  added: string[];
  removed: string[];
  /** The reports the reader saw that still exist: the Before pane's `report_sets`. */
  report_ids_before?: string[];
}

export interface DiffRow {
  key: string | null;
  values: Record<string, unknown>;
}

export interface DiffRowChange {
  key: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
}

export interface DiffRows extends ComponentDiffMeta {
  supported: true;
  shape: 'rows';
  key_column: string | null;
  value_columns: string[];
  counts: { added: number; removed: number; changed: number; before: number; after: number };
  added: DiffRow[];
  removed: DiffRow[];
  changed: DiffRowChange[];
  viz_kind?: string;
}

export interface DiffUnsupported extends ComponentDiffMeta {
  supported: false;
  reason: string;
}

export type ComponentDiff = DiffPoints | DiffGroups | DiffSamples | DiffRows | DiffUnsupported;

export type SupportedComponentDiff = Exclude<ComponentDiff, DiffUnsupported>;

/**
 * Which points, bars, samples or rows of one component changed since the
 * reader's baseline. The body carries the same baseline fields as the change
 * set (a signed-in reader sends none), plus the filters the figure is drawn
 * with so the comparison covers the same slice.
 */
export async function fetchComponentDiff(
  dashboardId: string,
  componentId: string,
  query: ChangesQuery & { filters?: InteractiveFilter[] | Array<Record<string, unknown>> } = {},
  signal?: AbortSignal,
): Promise<ComponentDiff> {
  const body = JSON.parse(changesBody(query)) as Record<string, unknown>;
  if (query.filters && query.filters.length) body.filters = query.filters;
  const res = await authFetch(
    `${API_BASE}/changes/component_diff/${encodeURIComponent(dashboardId)}/${encodeURIComponent(componentId)}`,
    { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify(body), signal },
  );
  if (!res.ok) await throwHttpDetailError(res, 'Failed to compare with your last visit');
  return (await res.json()) as ComponentDiff;
}

// ── Usage statistics (Admin > Activity > Usage; `/analytics`) ────────────────

export type UsageGranularity = 'day' | 'week' | 'month' | 'year';

/** One period of `UsageReport.series`. Mirrors `UsagePoint` in models/usage.py. */
export interface UsagePoint {
  period_start: string;
  active_users: number;
  new_users: number;
  returning_users: number;
  logins: number;
  logins_by_method: Record<string, number>;
  visitors: number;
  new_visitors: number;
  returning_visitors: number;
  visitors_fp: number;
  unique_ips: number;
  pageviews: number;
  dashboard_views: number;
  /** Offline-bundle downloads of a dashboard (daily total, no visitor attached). */
  downloads: number;
  temporary_users: number;
  signups: number;
  new_projects: number;
  new_dashboards: number;
  ingestions: number;
}

export interface UsageReport {
  granularity: UsageGranularity;
  start: string;
  end: string;
  generated_at: string;
  mode: 'single_user' | 'public' | 'multi_user';
  geoip_available: boolean;
  archived_periods: number;
  timezone: string;
  totals: Record<string, number>;
  kpis: Record<string, { current: number; previous: number }>;
  series: UsagePoint[];
  breakdowns: Record<string, Array<Record<string, string | number>>>;
  hours_heatmap: number[][];
}

export interface UsageQuery {
  granularity: UsageGranularity;
  periods?: number;
  start?: string;
  end?: string;
}

function usageQueryString(q: UsageQuery, format?: 'csv'): string {
  const params = new URLSearchParams({ granularity: q.granularity });
  if (q.periods) params.set('periods', String(q.periods));
  if (q.start) params.set('start', q.start);
  if (q.end) params.set('end', q.end);
  if (format) params.set('format', format);
  return params.toString();
}

/** The usage report (admin-only). */
export async function fetchUsageReport(q: UsageQuery): Promise<UsageReport> {
  const res = await authFetch(`${API_BASE}/analytics/usage?${usageQueryString(q)}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to load usage statistics');
  return (await res.json()) as UsageReport;
}

/** The report's series as CSV text (admin-only). */
export async function fetchUsageCsv(q: UsageQuery): Promise<string> {
  const res = await authFetch(`${API_BASE}/analytics/usage?${usageQueryString(q, 'csv')}`);
  if (!res.ok) await throwHttpDetailError(res, 'Failed to export usage statistics');
  return res.text();
}

const VISITOR_KEY = 'depictio-visitor-id';
const USAGE_OPT_OUT_KEY = 'depictio-usage-opt-out';
/** The browser id is renewed after 13 months (CNIL audience-measurement rule). */
const VISITOR_ID_MAX_AGE_MS = 395 * 24 * 3600 * 1000;

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** True when this browser refuses usage statistics: its own opt-out, Do Not
 *  Track or Global Privacy Control. The server checks the headers too. */
export function isUsageOptedOut(): boolean {
  const nav = navigator as Navigator & { globalPrivacyControl?: boolean };
  if (nav.doNotTrack === '1' || nav.globalPrivacyControl === true) return true;
  return storage()?.getItem(USAGE_OPT_OUT_KEY) === '1';
}

/** Opt this browser out of (or back into) usage statistics. Opting out also
 *  forgets the browser id. */
export function setUsageOptOut(optOut: boolean): void {
  const s = storage();
  if (!s) return;
  if (optOut) {
    s.setItem(USAGE_OPT_OUT_KEY, '1');
    s.removeItem(VISITOR_KEY);
  } else {
    s.removeItem(USAGE_OPT_OUT_KEY);
  }
}

function visitorId(): string | null {
  const s = storage();
  if (!s) return null; // storage blocked: not counted, never an error
  try {
    const stored = JSON.parse(s.getItem(VISITOR_KEY) || 'null') as { id?: string; at?: number } | null;
    if (
      stored?.id &&
      /^[0-9a-f-]{36}$/i.test(stored.id) &&
      typeof stored.at === 'number' &&
      Date.now() - stored.at < VISITOR_ID_MAX_AGE_MS
    ) {
      return stored.id;
    }
  } catch {
    /* a pre-expiry plain string, or garbage: renew below */
  }
  try {
    // randomUUID needs a secure context; setItem can throw (quota, private mode).
    const id = crypto.randomUUID();
    s.setItem(VISITOR_KEY, JSON.stringify({ id, at: Date.now() }));
    return id;
  } catch {
    return null;
  }
}

/** Fire-and-forget navigation beacon. Never redirects, never throws. */
export function sendUsageHit(hit: { path_kind: string; dashboard_id?: string | null }): void {
  if (isUsageOptedOut()) return;
  const id = visitorId();
  if (!id) return;
  const session = readStoredSession();
  const token = typeof session?.access_token === 'string' ? session.access_token : null;
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  void fetch(`${API_BASE}/analytics/hit`, {
    method: 'POST',
    headers,
    keepalive: true,
    body: JSON.stringify({
      visitor_id: id,
      path_kind: hit.path_kind,
      dashboard_id: hit.dashboard_id ?? null,
      referrer: document.referrer || null,
      lang: navigator.language || null,
    }),
  }).catch(() => undefined);
}
