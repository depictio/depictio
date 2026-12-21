/**
 * "Break cards down by value": a column's values as the group definitions the
 * card comparison already takes.
 *
 * The compare endpoint knows one thing, groups: a name, a column, the values
 * that belong to it. A column is that with one group per value, so colouring by
 * a column and breaking cards down by it need no second contract and no server
 * change: each value becomes `{ name: value, column_name, values: [value] }`,
 * drawn in the colour the figures already give that value.
 *
 * The server keeps at most `MAX_SERVER_GROUPS` groups, silently. A column with
 * more values than that is refused here instead, with the reason, so the panel
 * can say why the switch is off rather than show a truncated breakdown.
 */

import type { BulkComputeOptions } from './api';
import { MAX_SERVER_GROUPS } from './sessionAnnotations';
import type { ColorByState, GroupRenderDef } from './selectionGroups';

/** Mirrors the server's `MAX_NAME_LENGTH`: a longer name is cut on the wire. */
const NAME_LIMIT = 80;
/** The server drops a group literally named "Other" (the label of ungrouped rows). */
const RESERVED_NAME = 'Other';
const HEX = /^#[0-9a-fA-F]{6}$/;

export type ColumnBreakdown =
  | { ok: true; groups: GroupRenderDef[] }
  | {
      ok: false;
      /** The column's values are not known yet: a wait, not a refusal. */
      pending: boolean;
      /** Why the switch is off, in the words the panel shows. */
      reason: string;
    };

/** What `useColorByColumnRender` resolves: the column and the colour of each value. */
export interface ColumnRenderLike {
  columnName: string;
  colorMap?: Record<string, string>;
  dcId?: string;
}

/** A group name no other group of the breakdown shares, within the server's limit. */
function uniqueName(value: string, taken: Set<string>): string {
  const base = (value.trim() === RESERVED_NAME ? `${RESERVED_NAME} (value)` : value.trim()).slice(
    0,
    NAME_LIMIT,
  );
  if (!taken.has(base)) return base;
  for (let i = 2; ; i += 1) {
    const suffix = ` ${i}`;
    const candidate = base.slice(0, NAME_LIMIT - suffix.length) + suffix;
    if (!taken.has(candidate)) return candidate;
  }
}

/**
 * One group per value of the active column, in the order and colours of its
 * `colorMap`. Refused (never truncated) above `MAX_SERVER_GROUPS` values.
 */
export function columnValueGroups(render: ColumnRenderLike | undefined): ColumnBreakdown {
  const entries = Object.entries(render?.colorMap ?? {}).filter(([value]) => value.trim() !== '');
  if (!render || entries.length === 0) {
    return { ok: false, pending: true, reason: 'Reading the values of this column…' };
  }
  if (entries.length > MAX_SERVER_GROUPS) {
    return {
      ok: false,
      pending: false,
      reason: `Too many values (${entries.length}) to break cards down by ${render.columnName}; at most ${MAX_SERVER_GROUPS}.`,
    };
  }
  const taken = new Set<string>();
  const groups = entries.map(([value, color]): GroupRenderDef => {
    const name = uniqueName(value, taken);
    taken.add(name);
    return {
      name,
      column_name: render.columnName,
      values: [value],
      // The server falls back to its palette for anything but #rrggbb.
      color: HEX.test(color) ? color : '',
      ...(render.dcId ? { dc_id: render.dcId } : {}),
    };
  });
  return { ok: true, groups };
}

/**
 * The `bulkComputeCards` options for the card breakdown, whichever source
 * drives it: the saved groups under "Groups" (`groupOptions`, already gated by
 * the hook), the column's values under "Column". `undefined` means cards are
 * computed as one overall value.
 */
export function cardBulkOptions(input: {
  colorBy: ColorByState;
  compareInCards: boolean;
  showOverall: boolean;
  groupOptions: BulkComputeOptions | undefined;
  columnRender: ColumnRenderLike | undefined;
}): BulkComputeOptions | undefined {
  const { colorBy, compareInCards, showOverall, groupOptions, columnRender } = input;
  if (colorBy.kind !== 'column') return groupOptions;
  if (!compareInCards) return undefined;
  const breakdown = columnValueGroups(columnRender);
  if (!breakdown.ok) return undefined;
  // Rows with no value in the column are not a group of their own: "Other"
  // would be a bucket of blanks beside the values.
  return { groups: breakdown.groups, compareGroups: true, showOther: false, showOverall };
}
