/**
 * The dashboard-only export's preflight, as the unified export modal draws it:
 * the tiles by tab (the ones that lose something first leading), the counts
 * (undecided rows kept apart from the settled ones), the Python-off fallback
 * and the header line that mirrors the report output's.
 */
import { describe, expect, it } from 'vitest';
import type { StaticExportPreflight, StaticExportTierRow } from 'depictio-react-core';
import {
  approxMB,
  effectiveRows,
  isProvisional,
  staticCounts,
  staticFileName,
  staticSummaryLine,
  staticTileGroups,
} from '../../src/components/export/staticExportView';

const row = (over: Partial<StaticExportTierRow> & { component_id: string }): StaticExportTierRow => ({
  tier: 'live',
  tab_id: 't1',
  ...over,
});

const preflight = (over: Partial<StaticExportPreflight> = {}): StaticExportPreflight => ({
  dashboard_id: 'd',
  tiers: [],
  links: [],
  counts: { live: 0, partial: 0, frozen: 0, omitted: 0 },
  tabs: [
    { id: 't2', title: 'Second', tab_order: 1 },
    { id: 't1', title: 'First', tab_order: 0 },
  ],
  ...over,
});

const explain = (tier: string) => `explain:${tier}`;

describe('isProvisional', () => {
  it('trusts the endpoint when it says', () => {
    expect(isProvisional(row({ component_id: 'a', provisional: false, tier: 'frozen' }))).toBe(false);
    expect(isProvisional(row({ component_id: 'a', provisional: true }))).toBe(true);
  });
  it('infers it for an older API: a figure frozen on a binding miss', () => {
    expect(
      isProvisional(
        row({ component_id: 'a', tier: 'frozen', component_type: 'figure', reason: 'binding_miss' }),
      ),
    ).toBe(true);
    expect(isProvisional(row({ component_id: 'a', tier: 'frozen', component_type: 'card' }))).toBe(false);
  });
});

describe('staticCounts and staticSummaryLine', () => {
  const rows = [
    row({ component_id: '1' }),
    row({ component_id: '2', tier: 'partial' }),
    row({ component_id: '3', tier: 'frozen', provisional: false }),
    row({ component_id: '4', tier: 'omitted' }),
    row({ component_id: '5', tier: 'frozen', provisional: true }),
  ];
  it('keeps undecided rows out of the settled tiers', () => {
    expect(staticCounts(rows)).toEqual({
      live: 1,
      partial: 1,
      frozen: 1,
      omitted: 1,
      undecided: 1,
      interactive: 2,
      fixed: 2,
      total: 5,
    });
  });
  it('reads like the report output header', () => {
    expect(staticSummaryLine(staticCounts(rows))).toBe(
      '5 tiles · 2 interactive · 2 as pictures · 1 undecided',
    );
    expect(staticSummaryLine(staticCounts([row({ component_id: '1' })]))).toBe(
      '1 tile · 1 interactive',
    );
  });
});

describe('effectiveRows', () => {
  const pf = preflight({
    tiers: [row({ component_id: 'py' }), row({ component_id: 'plain' })],
    python_runtime: {
      without: { py: { tier: 'frozen', reason: 'needs_python' } },
    } as unknown as StaticExportPreflight['python_runtime'],
  });
  it('shows the Python tiles live while the runtime is on', () => {
    expect(effectiveRows(pf, true).map((r) => r.tier)).toEqual(['live', 'live']);
  });
  it('reads them as they ship without the runtime when it is off', () => {
    expect(effectiveRows(pf, false).map((r) => r.tier)).toEqual(['frozen', 'live']);
  });
});

describe('staticTileGroups', () => {
  const rows = [
    row({ component_id: 'live1', tab_id: 't1' }),
    row({ component_id: 'frozen1', tab_id: 't1', tier: 'frozen', provisional: false }),
    row({ component_id: 'live2', tab_id: 't2', title: 'Two' }),
    row({ component_id: 'omit', tab_id: 't1', tier: 'omitted' }),
  ];
  const groups = staticTileGroups(preflight(), rows, explain, 'undecided note');

  it('orders tabs as the dashboard does, not as the rows come', () => {
    expect(groups.map((g) => g.title)).toEqual(['First', 'Second']);
  });
  it('leads each tab with the tiles that lose something', () => {
    expect(groups[0].items.map((i) => i.id)).toEqual(['omit', 'frozen1', 'live1']);
  });
  it('explains in the reader words, never the raw reason', () => {
    expect(groups[0].items[1]).toMatchObject({ status: 'frozen', note: 'explain:frozen' });
    expect(groups[1].items[0]).toMatchObject({ title: 'Two', status: 'live' });
  });
  it('marks a provisional row undecided with its own note', () => {
    const g = staticTileGroups(
      preflight(),
      [row({ component_id: 'f', tier: 'frozen', provisional: true })],
      explain,
      'undecided note',
    );
    expect(g[0].items[0]).toMatchObject({ status: 'undecided', note: 'undecided note' });
  });
});

describe('sizes and names', () => {
  it('rounds to whole megabytes, never below 1', () => {
    expect(approxMB(10)).toBe('1 MB');
    expect(approxMB(60 * 1024 * 1024)).toBe('60 MB');
  });
  it('names the downloaded file after the dashboard', () => {
    expect(staticFileName('nf-core/viralrecon: run 1', 'abc')).toBe(
      'depictio-nf-core_viralrecon_run_1.html',
    );
    expect(staticFileName(null, 'abc')).toBe('depictio-abc.html');
  });
});
