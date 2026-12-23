// REQUIRED FIRST: registers the bundled Iconify icons. Without it every
// <Icon/> tries to fetch its data from the public Iconify API, which the
// deployed CSP blocks, and all icons render empty. See src/icons.ts.
import './icons';

import React, { Suspense } from 'react';
import ReactDOM from 'react-dom/client';
import { MantineProvider, useMantineColorScheme } from '@mantine/core';
import { Notifications } from '@mantine/notifications';
import { DatesProvider } from '@mantine/dates';
import '@mantine/core/styles.css';
import '@mantine/notifications/styles.css';
import '@mantine/carousel/styles.css';
// REQUIRED: @mantine/dates ships its own stylesheet. Without it, the
// DatePickerInput renders with broken/partial styling — the calendar
// dropdown is unstyled and the closed input doesn't look like the Mantine
// docs / DMC equivalent. This must come AFTER core/styles.css so the
// dates-package overrides apply.
import '@mantine/dates/styles.css';
// REQUIRED: @mantine/tiptap ships its own stylesheet for the RichTextEditor.
// Without it, the toolbar's ControlsGroup/Bold/Italic/etc. controls render
// as un-styled invisible boxes and the editor surface has no border or
// padding, producing a large empty gap inside the NotesFooter drawer.
import '@mantine/tiptap/styles.css';
// Inter, self-hosted: the minimal figure style sets it as the plot's font
// (style_presets.MINIMAL_FONT_FAMILY). A subset downloads only when a figure
// draws a glyph from it.
import '@fontsource-variable/inter';
import './styles/app.css';

// A deploy (or a rebuild under `depictio local`) replaces the hashed chunks: a
// page opened before it then fails to import a lazy chunk ("Failed to fetch
// dynamically imported module"). Reload once onto the new bundle; the session
// flag stops a loop when the chunk is missing for another reason.
window.addEventListener('vite:preloadError', (event) => {
  try {
    if (sessionStorage.getItem('depictio:chunk-reload')) return;
    sessionStorage.setItem('depictio:chunk-reload', '1');
  } catch {
    return;
  }
  event.preventDefault();
  window.location.reload();
});
window.addEventListener('load', () => {
  try {
    window.setTimeout(() => sessionStorage.removeItem('depictio:chunk-reload'), 10_000);
  } catch {
    // Storage blocked: the guard above already returned.
  }
});

// Each route tree is its own async chunk. Only one tree renders per page load
// (resolveTree picks it by pathname), so eagerly importing all thirteen forced
// the entry bundle to carry every route's dependencies — including the
// plotly/tiptap/ag-grid the builder and project-detail previews pull in — onto
// the dashboard viewer's boot path. Lazy imports keep the viewer route from
// downloading the editor/builder stack (and vice-versa); Vite fetches the
// chosen tree's chunk on demand behind the Suspense boundary below.
const App = React.lazy(() => import('./App'));
const EditorApp = React.lazy(() => import('./EditorApp'));
const ReportEditorApp = React.lazy(() => import('./report-editor/ReportEditorApp'));
import { rememberReturnTo } from './auth/postAuthTarget';
const AuthApp = React.lazy(() => import('./auth/AuthApp'));
const DashboardsApp = React.lazy(() => import('./dashboards/DashboardsApp'));
const ProjectsApp = React.lazy(() => import('./projects/ProjectsApp'));
const ProjectDetailApp = React.lazy(() => import('./projects/detail/ProjectDetailApp'));
const PermissionsApp = React.lazy(() => import('./projects/detail/PermissionsApp'));
const AboutApp = React.lazy(() => import('./about/AboutApp'));
const AdminApp = React.lazy(() => import('./admin/AdminApp'));
const ProfileApp = React.lazy(() => import('./profile/ProfileApp'));
const ActivityApp = React.lazy(() => import('./activity/ActivityApp'));
const GroupsApp = React.lazy(() => import('./groups/GroupsApp'));
const ComponentFrameApp = React.lazy(() => import('./component-frame/ComponentFrameApp'));
const CreateComponentPage = React.lazy(() => import('./builder/CreateComponentPage'));
const EditComponentPage = React.lazy(() => import('./builder/EditComponentPage'));
const LabImportPage = React.lazy(() => import('./projects/labData/LabImportPage'));
const ProjectBuilderPage = React.lazy(() => import('./projects/builder/ProjectBuilderPage'));
import { isLabImportPath } from './projects/labData/route';
import { matchEditorRoute } from './builder/routeMatch';
import { isProjectBuilderPath, isStandaloneBuilder } from './projects/builder/mode';
import {
  ErrorBoundary,
  clearSession,
  createTemporaryUser,
  fetchAuthStatus,
  fetchPublicConfig,
  getAnonymousSession,
  isInternalReadonly,
  leaveInternalReadonly,
  persistSession,
  startSessionKeepAlive,
  validateSession,
  appUrl,
  appPathname,
} from 'depictio-react-core';
import { UiScaleContext, useChromeStyle } from 'depictio-react-core';
import BootSplash from './components/BootSplash';
import { brandCssVariablesResolver, buildDepictioTheme } from './theme';
import { readStoredScheme } from './hooks/useColorScheme';
import {
  createColorSchemeManager,
  getEmbedColorScheme,
  onParentColorScheme,
} from './lib/embedColorScheme';
import { useUiScalePref } from './hooks/useUiScalePref';
import { primeAuthStatus } from './hooks/useCurrentUser';
import { BrandingContext, getBranding, setBranding, subscribeBranding } from './branding';
import { setFeedback } from './feedback';
import { initGoogleAnalytics } from './googleAnalytics';
import { trackPageView } from './usageBeacon';
import { CoachHost } from './coach';
import { MigrationPushHost } from './projects/MigrationPushHost';
import AdminCredentialsNotice from './profile/AdminCredentialsNotice';
import InternalReadonlyMarker from './auth/InternalReadonlyMarker';

/** Served by `depictio project-builder <dir>` (or `vite dev` with
 *  VITE_PROJECT_BUILDER_STANDALONE=1): every route is the builder, and none
 *  of the server's auth, config or onboarding exists. */
const STANDALONE_BUILDER = isStandaloneBuilder();

// Client-side route resolution. FastAPI serves index.html for all paths under
// /dashboard/, /dashboard-edit/, /auth, /dashboards,
// /about, and /admin — we pick the right tree at boot.
function resolveTree(): React.ReactElement {
  if (STANDALONE_BUILDER) {
    return <ProjectBuilderPage mode="standalone" />;
  }
  if (appPathname().startsWith('/auth')) {
    return <AuthApp />;
  }
  // The report editor lives under /dashboard-report/, which is neither the
  // /dashboards listing nor an editor route: match it before both.
  if (/^\/dashboard-report\/[^/]+/.test(appPathname())) {
    return <ReportEditorApp />;
  }
  if (appPathname().startsWith('/dashboards')) {
    return <DashboardsApp />;
  }
  if (appPathname().startsWith('/projects')) {
    // /projects                  → list page
    // /projects/build            → project builder (before the detail match)
    // /projects/import-lab-data  → import from LabID (before the detail match)
    // /projects/{id}             → data-collections detail
    // /projects/{id}/permissions → permissions editor
    if (isProjectBuilderPath(appPathname())) {
      return <ProjectBuilderPage mode="server" />;
    }
    if (isLabImportPath(appPathname())) {
      return <LabImportPage />;
    }
    if (
      /\/projects\/[^/]+\/permissions(\/|$)/.test(appPathname())
    ) {
      return <PermissionsApp />;
    }
    const detailMatch = appPathname().match(/^\/projects\/[^/]+/);
    return detailMatch ? <ProjectDetailApp /> : <ProjectsApp />;
  }
  if (appPathname().startsWith('/about')) {
    return <AboutApp />;
  }
  if (appPathname().startsWith('/admin')) {
    return <AdminApp />;
  }
  if (appPathname().startsWith('/profile')) {
    return <ProfileApp />;
  }
  if (appPathname().startsWith('/activity')) {
    return <ActivityApp />;
  }
  if (appPathname().startsWith('/groups')) {
    return <GroupsApp />;
  }
  if (appPathname().startsWith('/cli-agents')) {
    // CLI agents became a section of the account settings page. Rewrite the
    // address before rendering so a refresh, bookmark or copied link stays on
    // the new URL; replace (not push) so Back does not return to a redirect.
    // The query string rides along (`?chrome=base`, `?no-walkthrough=1`).
    window.history.replaceState(
      window.history.state,
      '',
      appUrl(`/profile${window.location.search}#cli-agents`),
    );
    return <ProfileApp />;
  }
  if (appPathname().startsWith('/embed/')) {
    // One component, standalone — for headless figure extraction and notebook embeds.
    return <ComponentFrameApp />;
  }
  const route = matchEditorRoute(appPathname());
  if (!route) return <App />;
  if (route.kind === 'create') {
    return (
      <CreateComponentPage
        dashboardId={route.dashboardId}
        newComponentId={route.newComponentId}
      />
    );
  }
  if (route.kind === 'edit') {
    return (
      <EditComponentPage
        dashboardId={route.dashboardId}
        componentId={route.componentId}
      />
    );
  }
  return <EditorApp />;
}

// Mirrors depictio/dash/layouts/shared_app_shell.py:create_app_shell MantineProvider config.
// Initial value comes from localStorage — same key/parser as useColorScheme, so
// the boot-time read and the hook's hydration can never disagree. A scheme
// handed down by an embedding page wins (see lib/embedColorScheme.ts).
function readInitialColorScheme(): 'light' | 'dark' {
  return getEmbedColorScheme() ?? readStoredScheme() ?? 'light';
}

// One instance for the page: MantineProvider re-subscribes when it changes.
const colorSchemeManager = createColorSchemeManager();

/** Applies the scheme a parent frame posts (docs embeds), without touching the
 *  viewer's stored preference. Renders nothing. */
function ParentColorSchemeBridge() {
  const { setColorScheme } = useMantineColorScheme();
  // Mantine hands out a new `setColorScheme` on every render; a ref keeps one
  // subscription for the life of the page instead of re-subscribing each time.
  const setRef = React.useRef(setColorScheme);
  setRef.current = setColorScheme;
  React.useEffect(() => onParentColorScheme((scheme) => setRef.current(scheme)), []);
  return null;
}

/**
 * Theme + UI-scale + branding root. Rebuilds the Mantine theme whenever the
 * instance brand theme resolves (cached in localStorage for a flash-free first
 * paint on return visits; the /utils/public-config fetch updates it
 * in-flight). The font-size preference deliberately does NOT touch the theme:
 * it scales dashboard content only (see useContentScaleStyle), never the app
 * chrome. The numeric scale reaches the non-Mantine content surfaces (Plotly
 * fonts, AG Grid row metrics) via UiScaleContext; the branding reaches
 * logo/title consumers via BrandingContext.
 *
 * Surfaces (page/nav/section backgrounds, heading color) travel as CSS
 * variables rather than theme fields: a brand needs a light *and* a dark value
 * for each, which is exactly what `cssVariablesResolver` is for.
 */
function ThemeRoot({
  children,
  standalone = false,
}: {
  children: React.ReactNode;
  /** The standalone builder: no onboarding to run and no server to push from. */
  standalone?: boolean;
}) {
  const { scale } = useUiScalePref();
  const branding = React.useSyncExternalStore(subscribeBranding, getBranding);
  const chrome = useChromeStyle().themeOverrides;
  const theme = React.useMemo(
    () => buildDepictioTheme({ brand: branding, chrome }),
    [branding, chrome],
  );
  const cssVariablesResolver = React.useMemo(
    () => brandCssVariablesResolver(branding),
    [branding],
  );

  return (
    <UiScaleContext.Provider value={scale}>
      <BrandingContext.Provider value={branding}>
        <MantineProvider
          theme={theme}
          cssVariablesResolver={cssVariablesResolver}
          colorSchemeManager={colorSchemeManager}
          defaultColorScheme={readInitialColorScheme()}
        >
          <ParentColorSchemeBridge />
          {/* DatesProvider is required for @mantine/dates components to pick up
              locale + first-day-of-week settings. Matches what DMC does
              internally for ``dmc.DatePickerInput``. */}
          <DatesProvider settings={{ locale: 'en', firstDayOfWeek: 1 }}>
            <Notifications position="bottom-right" />
            <ErrorBoundary>
              <Suspense fallback={<BootSplash />}>{children}</Suspense>
            </ErrorBoundary>
            {!standalone && (
              <>
                <CoachHost />
                <MigrationPushHost />
                <AdminCredentialsNotice />
                <InternalReadonlyMarker />
              </>
            )}
          </DatesProvider>
        </MantineProvider>
      </BrandingContext.Provider>
    </UiScaleContext.Provider>
  );
}

// Boot-time session bootstrap. Four jobs:
//   1. Refresh the JWT if it's near expiry, so the first network request of
//      the session never carries a stale token.
//   2. Mint+persist a session if one isn't in localStorage yet:
//      - Single-user mode: anonymous-but-admin session.
//      - Public/demo mode: a fresh temporary user (no anonymous intermediate).
//      Covers direct navigation to auth-required routes without first
//      visiting /auth.
//   3. Verify the locally-stored token actually authenticates against the
//      backend — ``validateSession`` only checks the access_token isn't
//      expired locally, so a token revoked server-side (e.g. JWT secret
//      rotated by a docker rebuild) would otherwise pass. We confirm by
//      asking ``/auth/me/optional`` and re-mint or redirect when the
//      backend doesn't recognize the user.
//   4. Standard mode without a valid session — redirect to /auth so the
//      user lands on the login form instead of a broken /dashboards
//      where every API call 401s. Unless they chose internal read-only
//      access and the server still offers it (#1526).
/** Cross-origin hand-off: the Dash app's beta-switcher pill links here
 *  with a `#auth=<base64-utf8 JSON>` fragment carrying the session it
 *  has in its own localStorage (different origin, so we can't read it
 *  directly). Decode, persist into THIS origin's localStorage, then
 *  strip the fragment from the URL so it doesn't leak via history
 *  share-links or appear in the address bar. Errors are swallowed —
 *  malformed fragments just fall through to the normal bootstrap path,
 *  which will redirect to /auth if no valid session is reachable. */
function consumeCrossOriginSessionHandoff(): void {
  if (!window.location.hash || !window.location.hash.includes('auth=')) return;
  try {
    const params = new URLSearchParams(window.location.hash.slice(1));
    const encoded = params.get('auth');
    if (!encoded) return;
    const decoded = decodeURIComponent(escape(window.atob(encoded)));
    const session = JSON.parse(decoded);
    // Permissive cast: the Dash app's stored shape is a SessionPayload
    // superset, but TS doesn't know that statically. Validate the
    // required `access_token` so a malformed payload doesn't blow up
    // the bootstrap.
    if (
      session &&
      typeof session === 'object' &&
      typeof session.access_token === 'string'
    ) {
      persistSession(session as unknown as Parameters<typeof persistSession>[0]);
    }
  } catch (err) {
    console.warn('[auth] cross-origin session hand-off failed:', err);
  } finally {
    // Always strip the fragment so the URL bar / shareable link don't
    // carry the token after consumption — even on parse failure.
    const { pathname, search } = window.location;
    window.history.replaceState(null, '', pathname + search);
  }
}

/** Bounce to the gate, remembering the page that was asked for so the visitor
 *  lands there rather than on the listing once they are through. */
function redirectToAuth(): void {
  rememberReturnTo();
  window.location.replace(appUrl('/auth'));
}

/** An admin created this account with a password the person did not choose:
 *  open their profile on the password form until they replace it. A nudge, not a
 *  lock — the page they land on is the only one that needs no other call. */
function redirectToPasswordChangeIfRequired(user: { must_change_password?: boolean }): void {
  if (!user.must_change_password) return;
  if (appPathname().startsWith('/profile')) return;
  window.location.replace(appUrl('/profile#password'));
}

async function bootstrapSession(): Promise<void> {
  if (appPathname().startsWith('/auth')) return;

  // Run BEFORE validateSession so a freshly-handed-off token is the one
  // we check against the backend.
  consumeCrossOriginSessionHandoff();

  const localValid = await validateSession();
  let status;
  const probeStartedAt = Date.now();
  try {
    status = await fetchAuthStatus();
  } catch (err) {
    console.error('Auth bootstrap: failed to read /auth/me/optional', err);
    redirectToAuth();
    return;
  }

  // Has a local token AND backend resolved a user → session is good.
  if (localValid && status.user) {
    primeAuthStatus(status, probeStartedAt);
    redirectToPasswordChangeIfRequired(status.user);
    return;
  }

  // Either no local token, or local token is stale/revoked. Drop it before
  // re-establishing so the next call doesn't reuse the bad token.
  if (!status.user) {
    try { clearSession(); } catch { /* ignore */ }
  }

  try {
    if (status.is_single_user_mode) {
      const session = await getAnonymousSession();
      persistSession(session);
      return;
    }
    if (status.is_public_mode) {
      // A protected public instance has no session to hand out until the
      // visitor has passed the shared code, so go to the gate rather than
      // spend a round-trip on a mint the backend is going to refuse.
      if (status.public_access_code_required) {
        redirectToAuth();
        return;
      }
      const session = await createTemporaryUser();
      persistSession(session);
      return;
    }
    // Standard mode, no valid session. A visitor who chose to browse
    // read-only from an internal network (#1526) carries on while the server
    // still offers it to this request; anyone else goes to the sign-in page,
    // which offers that choice whenever it stands.
    if (status.internal_readonly?.available && isInternalReadonly()) return;
    leaveInternalReadonly();
    redirectToAuth();
  } catch (err) {
    console.error('Auth bootstrap failed:', err);
    // Fail safe: when bootstrap can't recover, route to /auth so the user
    // sees an actionable login form rather than a silently broken SPA.
    redirectToAuth();
  }
}

/** Load per-deployment frontend config and act on it. Never blocks the render.
 *
 * Fire-and-forget on purpose: analytics is not worth a millisecond of time to
 * first paint, and a backend that doesn't serve `/utils/public-config` (an older
 * version) must leave the app entirely unaffected. */
function bootstrapPublicConfig(): void {
  void fetchPublicConfig()
    .then((config) => {
      const ga = config.google_analytics;
      if (ga?.enabled && ga.tracking_id) {
        initGoogleAnalytics(ga.tracking_id);
      }
      // Instance brand theme: push into the theme root's store + localStorage
      // cache. `undefined` means an older backend without the field — leave
      // whatever the cache holds rather than un-branding a live UI.
      if (config.branding !== undefined) {
        setBranding(config.branding);
      }
      // Opt-in feedback link. Absent on a backend that predates it, which is
      // the same as a deployment that configured none: no button.
      setFeedback(config.feedback ?? null);
    })
    .catch(() => undefined);
}

// Bare SPA root → dashboards list. Vite/FastAPI mount the SPA at
// `/dashboard/` so asset URLs resolve correctly, but that path on its
// own has no dashboard id to render. Bounce unparameterized hits (`/`,
// `/dashboard`, `/dashboard/`) to the list page; if the visitor
// isn't logged in, `bootstrapSession` on the next load routes them through
// `/auth`, and `AuthApp.POST_AUTH_REDIRECT` brings them back here.
const isBareRoot = /^\/(dashboard\/?)?$/.test(appPathname());
if (STANDALONE_BUILDER) {
  // No session, public config or keep-alive: the standalone server has no
  // auth, and every route (`/` included) renders the builder.
  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <ThemeRoot standalone>{resolveTree()}</ThemeRoot>
    </React.StrictMode>,
  );
} else if (isBareRoot) {
  // The query rides along so a `?chrome=` look-and-feel pick survives the hop.
  window.location.replace(appUrl(`/dashboards${window.location.search}`));
} else {
  bootstrapPublicConfig();
  bootstrapSession().finally(() => {
    // Keep the access token fresh for the whole page session. Without this a
    // long-open view (dashboard filters, admin monitoring) outlives the 1h
    // token and every subsequent request 401s with "Invalid token".
    startSessionKeepAlive();
    // After the session exists, so the visit is tied to the signed-in user.
    trackPageView();
    ReactDOM.createRoot(document.getElementById('root')!).render(
      <React.StrictMode>
        <ThemeRoot>{resolveTree()}</ThemeRoot>
      </React.StrictMode>,
    );
  });
}
