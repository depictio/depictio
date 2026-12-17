import { useEffect, useState } from 'react';

import { AUTH_SESSION_EVENT, fetchAuthStatus } from 'depictio-react-core';
import type { AuthStatusResponse, SsoProvider } from 'depictio-react-core';

import { syncMyAvatar } from '../chrome/account/avatar';

/**
 * Calls /depictio/api/v1/auth/me/optional to identify the current user.
 * Anonymous-tolerant: returns null on missing/invalid token (HTTP 200 with
 * body `null`, or any non-2xx). The strict `/auth/me` would 401 for anon —
 * the React viewer needs the optional variant so the badge degrades to
 * "Sign In" instead of erroring.
 *
 * Goes through `fetchAuthStatus` rather than `authFetch` on purpose: this is
 * an identity *probe*, and `authFetch` would refresh the token before asking,
 * i.e. answer "who am I?" by first making sure the answer is "somebody". The
 * chrome that owns this hook is mounted on `/auth` too, so a minting probe
 * signs a just-logged-out user straight back in. See `fetchAuthStatus`.
 */

export interface CurrentUser {
  /** MongoDB ObjectId of the user. Required for project permissions checks
   *  (owners/editors/viewers lists store user IDs). Optional for forward
   *  compat with older backends that didn't stamp it. */
  id?: string;
  email: string;
  is_admin: boolean;
  /** A public-mode guest (a temporary account), as opposed to a signed-in user. */
  is_temporary?: boolean;
  /** Someone chose this account's credentials (see `AuthStatusResponse`). */
  credentials_claimed?: boolean;
}

export type AuthMode = 'standard' | 'single_user' | 'unauthenticated';

export interface UseCurrentUserResult {
  user: CurrentUser | null;
  authMode: AuthMode;
  /** True when the server is configured for unauthenticated public access
   *  (`DEPICTIO_AUTH_PUBLIC_MODE=true`). Visitors are auto-minted temp users
   *  on boot, so `authMode` stays 'standard' — this flag is the only signal
   *  we get that the server is in a special public deployment. */
  isPublicMode: boolean;
  /** True when the server is in demo mode (a public_mode variant with a
   *  curated set of read-only example dashboards). */
  isDemoMode: boolean;
  /** Enabled OpenID Connect providers a visitor can sign in with. */
  ssoProviders: SsoProvider[];
  /** Public mode offers guests an "Admin sign-in" link to the password form
   *  (`DEPICTIO_AUTH_PUBLIC_ADMIN_SIGN_IN`). */
  publicAdminSignIn: boolean;
  /** True when the server is in development mode (DEPICTIO_DEV_MODE=true).
   *  Used to suppress the walkthrough during local dev — devs hot-reload
   *  constantly and don't need the tour relaunching on every version bump. */
  isDevMode: boolean;
  /** Explicit walkthrough kill switch (DEPICTIO_WALKTHROUGH_DISABLED=true).
   *  Independent of dev mode — for deployments that just don't want the
   *  onboarding overlay at all (embedded iframes, staging used for
   *  screenshot capture, internal demos with their own narration). */
  walkthroughDisabled: boolean;
  /** True when the server runs in single-admin mode (no login UI). */
  isSingleUserMode: boolean;
  /** TTL of a temporary public-mode user, in hours. Used by the walkthrough
   *  to tell visitors how long a duplicated dashboard / temporary session
   *  will live. Falls back to 24 when the backend didn't supply a value. */
  temporaryUserExpiryHours: number;
  /** Sub-hour TTL component for temporary public-mode users. */
  temporaryUserExpiryMinutes: number;
  /** True when the server enables the docked inspector panel
   *  (`DEPICTIO_VIEWER_INSPECTOR_ENABLED=true`). While false, the component
   *  info and notes surfaces stay in their existing popover and drawer. */
  inspectorEnabled: boolean;
  /** Deployment default for the /dashboards view, or null when the backend
   *  does not send one. Only applies to someone who never picked a view. */
  dashboardsDefaultView: string | null;
  /** True when the server may read run folders from its own disk: the
   *  "From a run folder" tab then accepts a local path and offers a folder
   *  browser. False on older backends that do not send the flag. */
  localDataRootsEnabled: boolean;
  /** True when the server may browse S3 locations an administrator listed:
   *  the run tab's folder browser then offers an S3 side. False on older
   *  backends that do not send the flag. */
  remoteBrowseEnabled: boolean;
  /** True when the component export API answers: every tile then offers
   *  "Export / embed". False on older backends that do not send the flag. */
  embedEnabled: boolean;
  /** Non-admin users are kept from writing figure code on this server. */
  codeFiguresLocked: boolean;
  /** True when some site may frame an embed. False means an iframe snippet
   *  would be refused by the embed's own CSP. */
  embedFramingEnabled: boolean;
  loading: boolean;
}

/**
 * One identity probe for every mounted user of this hook. About thirty
 * components call it, and each used to send its own `/auth/me/optional`: a
 * dashboard page sent a dozen at boot, which the server answered one after
 * another, holding up the dashboard's own requests behind them. Mounts share
 * the request in flight and reuse its answer for `SHARED_PROBE_TTL_MS`; a
 * component mounted later than that asks again, as before, so a page left
 * open still notices an expired session. Signing in or out drops the shared
 * answer (`AUTH_SESSION_EVENT`).
 */
const SHARED_PROBE_TTL_MS = 30_000;
let sharedProbe: { startedAt: number; promise: Promise<AuthStatusResponse> } | null = null;

// A sign-in or sign-out without a navigation must not reuse the old answer.
if (typeof window !== 'undefined') {
  window.addEventListener(AUTH_SESSION_EVENT, () => {
    sharedProbe = null;
  });
}

function probeAuthStatus(): { startedAt: number; promise: Promise<AuthStatusResponse> } {
  const now = Date.now();
  if (sharedProbe && now - sharedProbe.startedAt < SHARED_PROBE_TTL_MS) return sharedProbe;
  const probe = { startedAt: now, promise: fetchAuthStatus() };
  // A failed probe is not reused: the next mount asks again.
  probe.promise.catch(() => {
    if (sharedProbe === probe) sharedProbe = null;
  });
  sharedProbe = probe;
  return probe;
}

/**
 * Hand the boot's own identity check to the shared probe. `bootstrapSession`
 * asks `/auth/me/optional` before anything renders; when that answer is the
 * session the page goes on with (no token minted or dropped after it), the
 * first mount reuses it instead of asking the same question again.
 */
export function primeAuthStatus(status: AuthStatusResponse, startedAt: number): void {
  sharedProbe = { startedAt, promise: Promise.resolve(status) };
}

export function useCurrentUser(): UseCurrentUserResult {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [authMode, setAuthMode] = useState<AuthMode>('standard');
  const [isPublicMode, setIsPublicMode] = useState<boolean>(false);
  const [isDemoMode, setIsDemoMode] = useState<boolean>(false);
  const [ssoProviders, setSsoProviders] = useState<SsoProvider[]>([]);
  const [publicAdminSignIn, setPublicAdminSignIn] = useState<boolean>(false);
  const [isDevMode, setIsDevMode] = useState<boolean>(false);
  const [walkthroughDisabled, setWalkthroughDisabled] = useState<boolean>(false);
  const [isSingleUserMode, setIsSingleUserMode] = useState<boolean>(false);
  const [temporaryUserExpiryHours, setTemporaryUserExpiryHours] = useState<number>(24);
  const [temporaryUserExpiryMinutes, setTemporaryUserExpiryMinutes] = useState<number>(0);
  const [inspectorEnabled, setInspectorEnabled] = useState<boolean>(false);
  const [dashboardsDefaultView, setDashboardsDefaultView] = useState<string | null>(null);
  const [localDataRootsEnabled, setLocalDataRootsEnabled] = useState<boolean>(false);
  const [remoteBrowseEnabled, setRemoteBrowseEnabled] = useState<boolean>(false);
  const [embedEnabled, setEmbedEnabled] = useState<boolean>(false);
  const [codeFiguresLocked, setCodeFiguresLocked] = useState<boolean>(false);
  const [embedFramingEnabled, setEmbedFramingEnabled] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // `startedAt` is the shared request's, so the avatar store can still
        // tell an answer sent before a picture change from one sent after.
        const { startedAt, promise } = probeAuthStatus();
        const data = await promise;
        if (cancelled) return;
        setAuthMode((data.auth_mode as AuthMode) ?? 'standard');
        setIsPublicMode(Boolean(data.is_public_mode));
        setIsDemoMode(Boolean(data.is_demo_mode));
        setSsoProviders(data.sso_providers ?? []);
        setPublicAdminSignIn(Boolean(data.public_admin_sign_in));
        setIsDevMode(Boolean(data.is_dev_mode));
        setWalkthroughDisabled(Boolean(data.walkthrough_disabled));
        setIsSingleUserMode(Boolean(data.is_single_user_mode));
        setInspectorEnabled(Boolean(data.inspector_enabled));
        setLocalDataRootsEnabled(Boolean(data.local_data_roots_enabled));
        setRemoteBrowseEnabled(Boolean(data.remote_browse_enabled));
        setEmbedEnabled(Boolean(data.embed_enabled));
        setCodeFiguresLocked(Boolean(data.code_figures_locked));
        setEmbedFramingEnabled(Boolean(data.embed_framing_enabled));
        setDashboardsDefaultView(
          typeof data.dashboards_default_view === 'string'
            ? data.dashboards_default_view
            : null,
        );
        if (typeof data.temporary_user_expiry_hours === 'number') {
          setTemporaryUserExpiryHours(data.temporary_user_expiry_hours);
        }
        if (typeof data.temporary_user_expiry_minutes === 'number') {
          setTemporaryUserExpiryMinutes(data.temporary_user_expiry_minutes);
        }
        const u = data.user;
        setUser(
          u?.email
            ? {
                id: u.id,
                email: u.email,
                is_admin: Boolean(u.is_admin),
                is_temporary: Boolean(u.is_temporary),
                credentials_claimed: Boolean(u.credentials_claimed),
              }
            : null,
        );
        // Feeds the shared avatar store (`chrome/account/avatar.ts`); anonymous
        // visitors and users without a picture clear it (no fetch).
        syncMyAvatar(u?.email ? (u.avatar_updated_at ?? null) : null, { startedAt });
      } catch {
        if (!cancelled) setUser(null);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  return {
    user,
    authMode,
    isPublicMode,
    isDemoMode,
    ssoProviders,
    publicAdminSignIn,
    isDevMode,
    walkthroughDisabled,
    isSingleUserMode,
    temporaryUserExpiryHours,
    temporaryUserExpiryMinutes,
    inspectorEnabled,
    dashboardsDefaultView,
    localDataRootsEnabled,
    remoteBrowseEnabled,
    embedEnabled,
    codeFiguresLocked,
    embedFramingEnabled,
    loading,
  };
}
