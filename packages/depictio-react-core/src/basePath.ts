/**
 * The URL path the app is served under behind a proxy such as
 * `/user/<name>/proxy/8058` on JupyterHub; `''` at the root of a host.
 *
 * The server writes it into `index.html` as `<meta name="depictio-base">`. The
 * app's own paths (`/dashboards`, `/depictio/api/...`) are written from the root
 * and pass through {@link appUrl} where they leave the app: navigation, `href`,
 * `src`, `fetch`, WebSocket. `window.location.pathname` is read back through
 * {@link appPathname}. `basePathSinks.test.ts` refuses a site that skips this.
 */

export function withBasePath<T extends string | null | undefined>(base: string, path: T): T {
  if (!base || typeof path !== 'string') return path;
  if (!path.startsWith('/') || path.startsWith('//')) return path;
  const under = path === base || ['/', '?', '#'].some((c) => path.startsWith(`${base}${c}`));
  return (under ? path : `${base}${path}`) as T;
}

export function stripBasePath(base: string, pathname: string): string {
  if (!base) return pathname;
  if (pathname === base) return '/';
  return pathname.startsWith(`${base}/`) ? pathname.slice(base.length) : pathname;
}

export const BASE_PATH: string =
  (typeof document !== 'undefined' &&
    document.querySelector('meta[name="depictio-base"]')?.getAttribute('content')) ||
  '';

/** `path` as the browser must request it. Safe to apply twice, or to any URL. */
export function appUrl<T extends string | null | undefined>(path: T): T {
  return withBasePath(BASE_PATH, path);
}

/** `window.location.pathname` as the app routes it, without the proxy prefix. */
export function appPathname(): string {
  return stripBasePath(BASE_PATH, window.location.pathname);
}
