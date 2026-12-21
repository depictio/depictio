/**
 * Group bands of a table tile: with an analysis grouping active (the
 * dashboard-wide "Color by"), each row is tinted with its group's colour and a
 * legend names the groups.
 *
 * Pure: a row belongs to the first group whose column the row carries and
 * whose values hold the row's value there. A group made on another data
 * collection is left out unless it names a column this table has (the row
 * carries it); nothing here asks the server, so a grouping never costs a
 * request. `colorByColumn` ("Color by <column>") bands the same way, one band
 * per value of that column.
 */
import type { GroupRenderState } from '../selectionGroups';

export interface RowGroup {
  name: string;
  color: string;
}

function cellKey(v: unknown): string | null {
  return v === null || v === undefined || v === '' ? null : String(v);
}

/** The group a row falls in, or null (no grouping, ungrouped row). */
export function rowGroup(
  row: Record<string, unknown> | undefined,
  render: GroupRenderState | undefined,
  dcId?: string,
): RowGroup | null {
  if (!row || !render) return null;
  if (render.colorByGroup) {
    for (const g of render.groups) {
      if (g.dc_id && dcId && g.dc_id !== dcId) continue;
      const key = cellKey(row[g.column_name]);
      if (key !== null && g.values.includes(key)) return { name: g.name, color: g.color };
    }
    return null;
  }
  const by = render.colorByColumn;
  if (by?.colorMap) {
    const key = cellKey(row[by.columnName]);
    const color = key === null ? undefined : by.colorMap[key];
    if (key !== null && color) return { name: key, color };
  }
  return null;
}

/** The legend: groups (or values of the "Color by" column) in order, colours as drawn. */
export function groupLegend(render: GroupRenderState | undefined): RowGroup[] {
  if (!render) return [];
  if (render.colorByGroup) return render.groups.map((g) => ({ name: g.name, color: g.color }));
  const map = render.colorByColumn?.colorMap;
  return map ? Object.entries(map).map(([name, color]) => ({ name, color })) : [];
}

/** Whether banding is on at all (a grouping with at least one group / colour). */
export function hasGroupBands(render: GroupRenderState | undefined): boolean {
  return groupLegend(render).length > 0;
}

/** Row style of a band: a left edge in the group colour and a faint tint of it. */
export function bandStyle(group: RowGroup | null): Record<string, string> | undefined {
  if (!group) return undefined;
  return {
    boxShadow: `inset 3px 0 0 ${group.color}`,
    backgroundColor: `color-mix(in srgb, ${group.color} 10%, transparent)`,
  };
}
