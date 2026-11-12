/**
 * Check for moving a figure set aside during AI composition onto the dashboard.
 *
 * Run:  cd depictio/viewer && pnpm run check:setaside
 *
 * Executes the real `moveSetAsideToDashboard`: the entry leaves
 * `set_aside_metadata`, lands in `stored_metadata`, at the bottom of its own
 * section's grid (y is section-relative), with the builder's default size; an
 * index already on the tab is refused and nothing moves.
 */

import { moveSetAsideToDashboard } from '../src/setAside.ts';

let failures = 0;
function check(label, ok, detail) {
  if (!ok) failures++;
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}`);
  if (!ok && detail !== undefined) console.log(`        ${JSON.stringify(detail)}`);
}

const fig = (index, extra = {}) => ({ index, component_type: 'figure', tag: `t-${index}`, ...extra });
const base = () => ({
  stored_metadata: [
    fig('a', { section: 'QC' }),
    fig('b', { section: 'QC' }),
    fig('c', { section: 'Other' }),
    fig('d'),
    { index: 'f', component_type: 'interactive', section: 'QC' },
  ],
  grid_sections: [{ name: 'QC' }, { name: 'Other' }],
  right_panel_layout_data: [
    { i: 'box-a', x: 0, y: 0, w: 4, h: 5 },
    { i: 'box-b', x: 4, y: 0, w: 4, h: 3 },
    { i: 'box-c', x: 0, y: 0, w: 4, h: 9 },
    { i: 'box-d', x: 0, y: 0, w: 8, h: 2 },
  ],
  left_panel_layout_data: [{ i: 'box-f', x: 0, y: 0, w: 1, h: 2 }],
  set_aside_metadata: [
    fig('s1', { section: 'QC', title: 'Aside one' }),
    fig('s2', { section: 'Nowhere' }),
    { index: 's3', component_type: 'card', tag: 'kpi' },
    fig('a', { tag: 'clash' }),
  ],
});

const layoutOf = (d, id) => d.right_panel_layout_data.find((l) => l.i === `box-${id}`);

// Placement in a section: under that section's members only, not under 'Other'.
const r1 = moveSetAsideToDashboard(base(), 's1');
check('moves into stored_metadata', r1.status === 'added' && r1.dashboard.stored_metadata.some((m) => m.index === 's1'));
check('leaves set_aside_metadata', !r1.dashboard.set_aside_metadata.some((m) => m.index === 's1'), r1.dashboard.set_aside_metadata);
check('keeps the other set-aside entries', r1.dashboard.set_aside_metadata.length === 3);
check('section kept, y under the section members (5), figure size 4x5', JSON.stringify(layoutOf(r1.dashboard, 's1')) === JSON.stringify({ i: 'box-s1', x: 0, y: 5, w: 4, h: 5 }), layoutOf(r1.dashboard, 's1'));
check('the interactive in the same section does not count', layoutOf(r1.dashboard, 's1').y === 5);

// Unknown section: dropped, placed under the unsectioned members.
const r2 = moveSetAsideToDashboard(base(), 's2');
const s2 = r2.dashboard.stored_metadata.find((m) => m.index === 's2');
check('unknown section is dropped', s2.section === undefined, s2);
check('unsectioned lands under unsectioned members (2)', layoutOf(r2.dashboard, 's2').y === 2, layoutOf(r2.dashboard, 's2'));

// A card gets the card size.
const r3 = moveSetAsideToDashboard(base(), 's3');
check('card takes the card default size 2x2', layoutOf(r3.dashboard, 's3').w === 2 && layoutOf(r3.dashboard, 's3').h === 2, layoutOf(r3.dashboard, 's3'));

// Collision: refused, nothing moved.
const before = base();
const r4 = moveSetAsideToDashboard(before, 'a');
check('index collision is refused', r4.status === 'collision');
check('input is untouched', JSON.stringify(before) === JSON.stringify(base()));

check('unknown index is missing', moveSetAsideToDashboard(base(), 'zzz').status === 'missing');

// Breakpoint-keyed layout keeps its shape.
const keyed = base();
keyed.right_panel_layout_data = { lg: keyed.right_panel_layout_data, md: [] };
const r5 = moveSetAsideToDashboard(keyed, 's1');
check('breakpoint-keyed layout keeps its shape', !Array.isArray(r5.dashboard.right_panel_layout_data) && r5.dashboard.right_panel_layout_data.lg.some((l) => l.i === 'box-s1') && r5.dashboard.right_panel_layout_data.md.length === 1);

// Floating map: no grid entry.
const floating = base();
floating.set_aside_metadata = [{ index: 'm1', component_type: 'map', placement: 'floating' }];
const r6 = moveSetAsideToDashboard(floating, 'm1');
check('floating map gets no grid entry', r6.status === 'added' && !layoutOf(r6.dashboard, 'm1'));

process.exit(failures ? 1 : 0);
