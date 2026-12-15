/**
 * Who sees Code Mode open in the figure builder. Run like advancedVizEdit.test.ts:
 *   cd packages/depictio-react-core && NO_COLOR=1 npx vitest run --root ../../depictio/viewer tests/builder/codeAccess.test.ts
 */
import { describe, expect, it } from 'vitest';
import {
  CODE_LOCKED_REASON,
  CODE_PUBLIC_REASON,
  NO_CODE_RIGHTS_REASON,
  codeClosedReason,
  resolveCodeAccess,
  type CodeAccessInput,
} from '../../src/hooks/codeAccess';

const base: CodeAccessInput = {
  canRunCode: true,
  isPublicMode: false,
  isDemoMode: false,
  codeFiguresLocked: false,
  isAdmin: false,
};

describe('resolveCodeAccess', () => {
  it('opens Code Mode when the server says the user may run code', () => {
    expect(resolveCodeAccess(base).canEditCode).toBe(true);
  });

  it('closes it for an owner who is not allowed to run code, whatever owns the dashboard', () => {
    expect(resolveCodeAccess({ ...base, canRunCode: false }).canEditCode).toBe(false);
  });

  it('closes it in public and demo deployments', () => {
    expect(resolveCodeAccess({ ...base, isPublicMode: true }).canEditCode).toBe(false);
    expect(resolveCodeAccess({ ...base, isDemoMode: true }).canUseCodeMode).toBe(false);
  });

  it('closes it under the instance lock, except for an administrator', () => {
    expect(resolveCodeAccess({ ...base, codeFiguresLocked: true }).canEditCode).toBe(false);
    expect(resolveCodeAccess({ ...base, codeFiguresLocked: true, isAdmin: true }).canEditCode).toBe(
      true,
    );
  });
});

describe('codeClosedReason', () => {
  it('is empty when Code Mode is open', () => {
    expect(codeClosedReason(base)).toBe('');
  });

  it('points a user without editor rights to copying the dashboard into a project they edit', () => {
    const reason = codeClosedReason({ ...base, canRunCode: false });
    expect(reason).toBe(NO_CODE_RIGHTS_REASON);
    expect(reason).toContain('editor rights on this project');
    expect(reason).not.toContain('dashboard owners');
  });

  it('names the lock and the deployment mode when those are the cause', () => {
    expect(codeClosedReason({ ...base, codeFiguresLocked: true })).toBe(CODE_LOCKED_REASON);
    expect(codeClosedReason({ ...base, isPublicMode: true })).toBe(CODE_PUBLIC_REASON);
  });
});
