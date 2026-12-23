/**
 * The token of a lab data platform, kept by this browser tab so that it is
 * typed once: the pages of the app are full loads, and memory does not survive
 * one. `sessionStorage` goes with the tab and is never sent anywhere by
 * itself; the server keeps no copy. Signing out forgets it, so does the
 * platform refusing it, and it is not used past `KEEP_MS`.
 */
const KEY = 'depictio-lab-tokens';
const KEEP_MS = 8 * 60 * 60 * 1000;

type Kept = Record<string, { token: string; until: number }>;

function read(): Kept {
  try {
    const kept: unknown = JSON.parse(window.sessionStorage.getItem(KEY) ?? '{}');
    return kept && typeof kept === 'object' ? (kept as Kept) : {};
  } catch {
    return {};
  }
}

function write(kept: Kept): void {
  try {
    if (Object.keys(kept).length) window.sessionStorage.setItem(KEY, JSON.stringify(kept));
    else window.sessionStorage.removeItem(KEY);
  } catch {
    // Private mode or a full quota: the token is asked for again.
  }
}

export function keptLabToken(platform: string, now = Date.now()): string {
  const entry = read()[platform];
  if (!entry) return '';
  if (typeof entry.token === 'string' && entry.until > now) return entry.token;
  forgetLabToken(platform);
  return '';
}

export function keepLabToken(platform: string, token: string, now = Date.now()): void {
  write({ ...read(), [platform]: { token, until: now + KEEP_MS } });
}

/** Forget one platform's token, or every token (signing out). */
export function forgetLabToken(platform?: string): void {
  const { [platform ?? '']: _gone, ...rest } = read();
  write(platform === undefined ? {} : rest);
}
