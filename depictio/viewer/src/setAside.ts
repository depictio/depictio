/**
 * Moving a figure set aside during AI composition onto the dashboard, as a pure
 * transform of the tab's document.
 *
 * A composition run keeps the figures that passed every gate but did not make
 * the dashboard in `set_aside_metadata` (same shape as `stored_metadata`
 * entries, no layout). The editor settings' "Set aside during composition" section hands
 * one back here and saves what comes out through the ordinary `/save` path.
 * Kept free of React and of the network so the placement rules can be checked.
 */
// Deep imports, not the package barrel: `dev/set_aside_check.mjs` bundles this
// file for Node, and the barrel drags in the whole React/Mantine tree.
import { defaultLayoutForType } from '../../../packages/depictio-react-core/src/api';
import type { DashboardData, StoredMetadata } from '../../../packages/depictio-react-core/src/api';
import { isFloatingComponent } from '../../../packages/depictio-react-core/src/components/mapPanel/panelKinds';
import {
  extractLayoutItems,
  stripBoxPrefix,
} from '../../../packages/depictio-react-core/src/utils/leftPanelLayout';
import type { Layout } from 'react-grid-layout';

export type SetAsideMove =
  /** `dashboard` holds the component in `stored_metadata`, laid out at the
   *  bottom of its section, and no longer lists it as set aside. */
  | { status: 'added'; dashboard: DashboardData; component: StoredMetadata }
  /** A component of the tab already uses this index: nothing moves. */
  | { status: 'collision'; component: StoredMetadata }
  /** The index is not in `set_aside_metadata`. */
  | { status: 'missing' };

const sectionOf = (m: StoredMetadata): string =>
  typeof m.section === 'string' ? m.section.trim() : '';

/** Filters live in the left panel and their own section namespace, everything
 *  else in the grid (`sectionMutations.isFilterMember` makes the same split). */
const isFilter = (m: StoredMetadata): boolean => m.component_type === 'interactive';

/** Does the tab have a section of this name for this kind of component,
 *  declared in its section list or only used by a component? */
function hasSection(d: DashboardData, name: string, filter: boolean): boolean {
  const declared = (filter ? d.filter_sections : d.grid_sections) ?? [];
  if (declared.some((s) => s.name === name)) return true;
  return (d.stored_metadata ?? []).some((m) => isFilter(m) === filter && sectionOf(m) === name);
}

/**
 * Append `make(bottom)` to a layout array, or to each breakpoint of a
 * breakpoint-keyed layout, keeping the container's shape. `bottom` is the row
 * under the items `isSibling` selects: a section's grid starts at its own
 * row 0, so a section-relative y is measured from its members only.
 */
function appendAtBottom(
  layoutData: unknown,
  isSibling: (item: Layout) => boolean,
  make: (bottom: number) => Layout,
): unknown {
  const place = (items: Layout[]) => {
    const bottom = items
      .filter(isSibling)
      .reduce((max, it) => Math.max(max, (Number(it.y) || 0) + (Number(it.h) || 0)), 0);
    return [...items, make(bottom)];
  };
  if (!layoutData || Array.isArray(layoutData)) {
    return place(extractLayoutItems(layoutData));
  }
  if (typeof layoutData === 'object') {
    const out: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(layoutData as Record<string, unknown>)) {
      out[key] = Array.isArray(value) ? place(value as Layout[]) : value;
    }
    return out;
  }
  return place([]);
}

/**
 * Move the set-aside entry `index` into the tab's `stored_metadata`, at the
 * bottom of its section's grid with the size a newly built component of that
 * type gets (`defaultLayoutForType`, as the component builder does).
 *
 * The entry keeps its section when the tab has one of that name and is
 * unsectioned otherwise: an unknown name would otherwise conjure an
 * undeclared section. A floating map or structure gets no grid entry, since
 * its family-wide panel draws it.
 */
export function moveSetAsideToDashboard(d: DashboardData, index: string): SetAsideMove {
  const aside = d.set_aside_metadata ?? [];
  const found = aside.find((m) => String(m.index) === String(index));
  if (!found) return { status: 'missing' };
  const metadata = d.stored_metadata ?? [];
  if (metadata.some((m) => String(m.index) === String(found.index))) {
    return { status: 'collision', component: found };
  }

  // A JSON round trip: the save sends JSON anyway, and the component must share
  // no nested object with the set-aside list it leaves.
  const component = JSON.parse(JSON.stringify(found)) as StoredMetadata;
  const scratch = component as Record<string, unknown>;
  delete scratch._id;
  delete scratch.id;

  const filter = isFilter(component);
  const section = sectionOf(component);
  if (!section || !hasSection(d, section, filter)) delete component.section;
  else component.section = section;

  const next: DashboardData = {
    ...d,
    stored_metadata: [...metadata, component],
    set_aside_metadata: aside.filter((m) => m !== found),
  };

  if (!filter && isFloatingComponent(component)) return { status: 'added', dashboard: next, component };

  const panel = filter ? 'left' : 'right';
  const key = filter ? 'left_panel_layout_data' : 'right_panel_layout_data';
  const siblings = new Set(
    metadata
      .filter((m) => isFilter(m) === filter && sectionOf(m) === (component.section ?? ''))
      .map((m) => String(m.index)),
  );
  next[key] = appendAtBottom(
    d[key],
    (item) => siblings.has(stripBoxPrefix(String(item.i))),
    (bottom) => ({
      i: `box-${component.index}`,
      ...defaultLayoutForType(String(component.component_type || ''), panel, bottom),
    }),
  );
  return { status: 'added', dashboard: next, component };
}
