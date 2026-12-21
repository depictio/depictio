/**
 * "Break cards down by group" opens off in a static bundle.
 *
 * The offline bulk compute ignores the group options, so a switch that read on
 * would promise a breakdown the cards never show. The shim's own
 * `CARDS_DEFAULT` overrides the one `export *` brings from the live module;
 * `useSelectionGroups` and `canResetAnalysis` read it through the module swap
 * (`static-runtime.ts`), which maps `selectionGroups.ts` to the shim.
 *
 * Run like the other viewer tests:
 *   pnpm --filter depictio-react-core exec vitest run --root ../../depictio/viewer tests/static-runtime
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

import * as live from '../../../../packages/depictio-react-core/src/selectionGroups';
import * as shim from '../../src/static-runtime/selectionGroupsShim';

describe('offline "Break cards down by group" default', () => {
  it('is off in the shim and on in the live module', () => {
    expect(shim.CARDS_DEFAULT).toBe(false);
    expect(live.CARDS_DEFAULT).toBe(true);
  });

  it('still re-exports the rest of the live module', () => {
    expect(shim.COLOR_BY_NONE).toBe(live.COLOR_BY_NONE);
    expect(shim.labelGroupKey).toBe(live.labelGroupKey);
  });

  it('is the module the static build swaps in for selectionGroups.ts', () => {
    const plugin = readFileSync(
      new URL('../../vite-plugins/static-runtime.ts', import.meta.url),
      'utf8',
    );
    expect(plugin).toMatch(/CORE_SRC, 'selectionGroups\.ts'\)\]: path\.join\(RUNTIME, 'selectionGroupsShim\.ts'\)/);
  });
});
