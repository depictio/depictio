/**
 * Who may write figure code, as the builder shows it. The server decides
 * (`can_run_code` on the dashboard it returns, the same rule that refuses a
 * preview or a save); this only turns that answer, the deployment mode and the
 * instance lock into what the Code Mode toggle and editor offer.
 */

export const NO_CODE_RIGHTS_REASON =
  'Running figure code requires editor rights on this project. ' +
  'Copy the dashboard into a project you edit.';
export const CODE_LOCKED_REASON = 'Writing figure code is turned off on this server.';
export const CODE_PUBLIC_REASON = 'Code Mode is unavailable in public / demo deployments.';

export interface CodeAccessInput {
  /** `can_run_code` of the fetched dashboard; false until it is known. */
  canRunCode: boolean;
  isPublicMode: boolean;
  isDemoMode: boolean;
  codeFiguresLocked: boolean;
  isAdmin: boolean;
}

export interface CodeAccess {
  /** Toggle into figure Code Mode is allowed (false in public/demo). */
  canUseCodeMode: boolean;
  /** New figure code is refused for this user (the instance lock, bar admins). */
  codeWriteLocked: boolean;
  /** Editing the Code Mode editor and executing code is allowed. */
  canEditCode: boolean;
}

export function resolveCodeAccess(input: CodeAccessInput): CodeAccess {
  const canUseCodeMode = !input.isPublicMode && !input.isDemoMode;
  const codeWriteLocked = input.codeFiguresLocked && !input.isAdmin;
  return {
    canUseCodeMode,
    codeWriteLocked,
    canEditCode: canUseCodeMode && input.canRunCode && !codeWriteLocked,
  };
}

/** Why Code Mode is closed to this user, or '' when it is open. */
export function codeClosedReason(input: CodeAccessInput): string {
  const access = resolveCodeAccess(input);
  if (access.canEditCode) return '';
  if (!access.canUseCodeMode) return CODE_PUBLIC_REASON;
  if (access.codeWriteLocked) return CODE_LOCKED_REASON;
  return NO_CODE_RIGHTS_REASON;
}
