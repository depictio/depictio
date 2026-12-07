/**
 * Project visibility in three positions (Permissions page).
 *
 * - **Private**: members only (`is_public` off).
 * - **Instance**: every signed-in account of the instance (`is_public` on).
 * - **Public**: anyone, without an account (`is_public` and `anonymous_read`).
 *
 * Behind sign-in, Public needs the instance switch
 * (`DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED`, `features.anonymous_public_projects`).
 * On a public-mode instance `is_public` already means everyone, so a public
 * project reads as Public and Instance is not offered: anyone there can get a
 * guest account. Single-user mode has no one else to open a project to.
 *
 * Pure functions, so `dev/visibility_check.mjs` can run them.
 */

import type { ProjectVisibility } from 'depictio-react-core';

export const VISIBILITY_ORDER: ProjectVisibility[] = ['private', 'instance', 'public'];

export const VISIBILITY_LABEL: Record<ProjectVisibility, string> = {
  private: 'Private',
  instance: 'Instance',
  public: 'Public',
};

export interface VisibilityContext {
  /** `DEPICTIO_AUTH_PUBLIC_MODE`. */
  publicMode: boolean;
  /** `DEPICTIO_AUTH_SINGLE_USER_MODE`. */
  singleUserMode: boolean;
  /** `features.anonymous_public_projects` from `/utils/server-info`. */
  anonymousPublicEnabled: boolean;
}

/** The position a stored project is in (mirrors `project_visibility` server-side). */
export function visibilityOf(
  project: { is_public?: boolean | null; anonymous_read?: boolean | null } | null | undefined,
  ctx: Pick<VisibilityContext, 'publicMode'>,
): ProjectVisibility {
  if (!project || project.is_public !== true) return 'private';
  if (ctx.publicMode || project.anonymous_read === true) return 'public';
  return 'instance';
}

/** Why a position cannot be chosen here, or null when it can. A project
 *  already in a position may always stay there (and leave it). */
export function unavailableReason(
  target: ProjectVisibility,
  current: ProjectVisibility,
  ctx: VisibilityContext,
): string | null {
  if (target === current) return null;
  if (target === 'instance' && ctx.publicMode) {
    return 'Instance is not offered on a public instance: anyone can get a guest account there, so every signed-in account means everyone.';
  }
  if (target === 'public' && !ctx.publicMode) {
    if (ctx.singleUserMode) {
      return 'Public is not offered on a single-user instance: there is nobody else to open the project to.';
    }
    if (!ctx.anonymousPublicEnabled) {
      return 'Public projects are not enabled on this instance: an administrator must allow them (DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED).';
    }
  }
  return null;
}

/** Whether moving from `current` to `target` opens the project wider. */
export function isUpward(current: ProjectVisibility, target: ProjectVisibility): boolean {
  return VISIBILITY_ORDER.indexOf(target) > VISIBILITY_ORDER.indexOf(current);
}

/** Moving up asks for confirmation (Public: an explicit acknowledgement);
 *  moving down is immediate. */
export function needsConfirmation(current: ProjectVisibility, target: ProjectVisibility): boolean {
  return isUpward(current, target);
}

export function needsAcknowledgement(
  current: ProjectVisibility,
  target: ProjectVisibility,
): boolean {
  return target === 'public' && current !== 'public';
}

/** Who can read the project in a position, in one sentence. */
export function visibilityDescription(v: ProjectVisibility, ctx: VisibilityContext): string {
  if (v === 'private') return 'Only listed members can view this project.';
  if (v === 'instance') return 'Anyone signed in to this instance can view this project.';
  if (!ctx.publicMode && !ctx.anonymousPublicEnabled) {
    return 'Anyone, without an account, may view it once an administrator allows public projects; until then, anyone signed in can.';
  }
  return 'Anyone can view this project without an account, read-only.';
}

/** Whether the internal read-only row (#1526) still means something: it adds
 *  visitors from the internal networks, which Public already covers. Shown
 *  anyway while it is on, so an owner can always close it. */
export function showInternalReadonlyRow(v: ProjectVisibility, internalEnabled: boolean): boolean {
  return v !== 'public' || internalEnabled;
}
