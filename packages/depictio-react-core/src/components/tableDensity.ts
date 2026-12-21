/**
 * Row density of a table tile: how tall its rows and header are.
 *
 * View-only. A reader picks it from the tile; nothing is saved to the
 * dashboard. The default is what the tile drew before: `compact` for a table
 * whose author set `compact`, otherwise `comfortable` (AG Grid's own heights).
 */
export type TableDensity = 'compact' | 'cozy' | 'comfortable';

export const TABLE_DENSITIES: readonly TableDensity[] = ['compact', 'cozy', 'comfortable'];

/** Row and header heights in px at a font scale of 1. `null` leaves AG Grid's own. */
export const DENSITY_PX: Record<TableDensity, { row: number | null; header: number | null }> = {
  compact: { row: 28, header: 32 },
  cozy: { row: 32, header: 38 },
  comfortable: { row: null, header: null },
};

/** The same heights as AG Grid would draw them, for the tile's height demand. */
const NATURAL_PX = { row: 42, header: 48 };

export function defaultDensity(
  compact: boolean | undefined,
  formatted?: boolean,
): TableDensity {
  // A formatted table draws its bars as the cell background, so it needs no
  // room around them: rows as dense as a MultiQC table's.
  if (compact) return 'compact';
  return formatted ? 'cozy' : 'comfortable';
}

export function isTableDensity(value: unknown): value is TableDensity {
  return typeof value === 'string' && (TABLE_DENSITIES as readonly string[]).includes(value);
}

export function densityRowHeight(density: TableDensity, uiScale: number): number | undefined {
  const px = DENSITY_PX[density].row;
  return px == null ? undefined : Math.round(px * uiScale);
}

export function densityHeaderHeight(density: TableDensity, uiScale: number): number | undefined {
  const px = DENSITY_PX[density].header;
  return px == null ? undefined : Math.round(px * uiScale);
}

/** Header and row heights the tile's content demand is computed from. */
export function densityDemandPx(
  density: TableDensity,
  uiScale: number,
): { row: number; header: number } {
  const { row, header } = DENSITY_PX[density];
  return {
    row: Math.round((row ?? NATURAL_PX.row) * uiScale),
    header: Math.round((header ?? NATURAL_PX.header) * uiScale),
  };
}

const storageKey = (dashboardId: string, index: string) =>
  `depictio.table.density.${dashboardId}.${index}`;

export function readStoredDensity(dashboardId: string, index: string): TableDensity | null {
  try {
    const v = window.localStorage.getItem(storageKey(dashboardId, index));
    return isTableDensity(v) ? v : null;
  } catch {
    return null;
  }
}

export function storeDensity(dashboardId: string, index: string, density: TableDensity): void {
  try {
    window.localStorage.setItem(storageKey(dashboardId, index), density);
  } catch {
    /* private window or blocked storage: the choice lasts until reload */
  }
}
