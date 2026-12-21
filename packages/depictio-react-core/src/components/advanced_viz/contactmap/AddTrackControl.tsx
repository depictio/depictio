/**
 * "Add track" for a Hi-C tile (plot settings): the tracks on the matrix, a way
 * to drop one, and a short form that offers the project's genomic tables with
 * the columns already guessed. The result goes through `onChange` into the
 * tile's `tracks`, which the track resolver reads as it reads an authored one
 * (a dashboard in edit mode persists it with the normal component save; a
 * viewer keeps it for the session).
 */
import React, { useEffect, useMemo, useState } from 'react';
import { ActionIcon, Button, Group, Stack, Text, TextInput } from '@mantine/core';

import { fetchProjectFromDashboard } from '../../../api';
import { appPathname } from '../../../basePath';
import type { WorkflowEntry } from '../../../api';
import { fetchSpecsCached, normaliseSpecs } from '../../../dcSpecs';
import { VizSelect } from '../controls/VizControls';
import type { ContactMapTrackConfig } from './contactMapConfig';
import { buildTrack, suggestTrackBinding, trackCandidates } from './trackSuggest';
import type { ColumnInfo, TrackBinding, TrackCandidate } from './trackSuggest';

export interface AddTrackControlProps {
  tracks: readonly ContactMapTrackConfig[];
  onChange: (next: ContactMapTrackConfig[]) => void;
  /** The tile's own collection (never offered). */
  dcId?: string;
  /** The assembly ships a gene lane: `genes` can be added with no table. */
  genesAvailable: boolean;
}

/** The dashboard id in the address (`/dashboard/{id}`, `/dashboard-edit/{id}`). */
function dashboardIdFromPath(): string | null {
  const m = /\/dashboard(?:-edit)?\/([0-9a-f]{24})/.exec(appPathname());
  return m ? m[1] : null;
}

/** The workflows of the tile's project, asked through the dashboard in the
 *  address (it works for an anonymous reader and on a single-user instance).
 *  Resolves `[]` away from a dashboard page. */
async function projectWorkflows(): Promise<WorkflowEntry[]> {
  const dashboardId = dashboardIdFromPath();
  if (!dashboardId) return [];
  try {
    return (await fetchProjectFromDashboard(dashboardId)).project.workflows;
  } catch {
    return [];
  }
}

/** The project's tables, with their columns. Resolves `[]` on any failure. */
async function loadCandidates(): Promise<TrackCandidate[]> {
  const inProject = await projectWorkflows();
  const tables: Array<{ wf_id: string; dc_id: string; tag: string }> = [];
  for (const wf of inProject) {
    for (const dc of wf.data_collections ?? []) {
      if (String(dc.config?.type ?? '').toLowerCase() !== 'table') continue;
      tables.push({ wf_id: wf._id, dc_id: dc._id, tag: dc.data_collection_tag ?? dc._id });
    }
  }
  const out = await Promise.all(
    tables.map(async (t): Promise<TrackCandidate | null> => {
      const specs = await fetchSpecsCached(t.dc_id);
      if (!specs) return null;
      const columns: ColumnInfo[] = normaliseSpecs(specs)
        .filter((s): s is { name: string; type?: string } => typeof s.name === 'string')
        .map((s) => ({ name: s.name, type: s.type }));
      return { ...t, columns };
    }),
  );
  return out.filter((c): c is TrackCandidate => c !== null);
}

const asOptions = (columns: readonly ColumnInfo[], none?: string) => [
  ...(none ? [{ value: '', label: none }] : []),
  ...columns.map((c) => ({ value: c.name, label: c.name })),
];

const AddTrackControl: React.FC<AddTrackControlProps> = ({
  tracks,
  onChange,
  dcId,
  genesAvailable,
}) => {
  const [all, setAll] = useState<TrackCandidate[] | null>(null);
  const [adding, setAdding] = useState(false);
  useEffect(() => {
    if (!adding || all !== null) return undefined;
    let cancelled = false;
    void loadCandidates().then((c) => {
      if (!cancelled) setAll(c);
    });
    return () => {
      cancelled = true;
    };
  }, [adding, all]);

  const candidates = useMemo(() => trackCandidates(all ?? [], dcId, tracks), [all, dcId, tracks]);
  const hasGenes = tracks.some((t) => t.kind === 'genes');

  const [picked, setPicked] = useState<string>('');
  const [draft, setDraft] = useState<(TrackBinding & { label: string }) | null>(null);
  const candidate = candidates.find((c) => c.dc_id === picked) ?? null;

  const pick = (id: string) => {
    setPicked(id);
    const c = candidates.find((x) => x.dc_id === id);
    const guess = c ? suggestTrackBinding(c.columns) : null;
    setDraft(guess ? { ...guess, label: '' } : null);
  };

  const reset = () => {
    setAdding(false);
    setPicked('');
    setDraft(null);
  };

  const add = () => {
    if (!candidate || !draft) return;
    const track = buildTrack(candidate, draft);
    if (!track) return;
    onChange([...tracks, track]);
    reset();
  };

  const canAdd = Boolean(candidate && draft && (draft.kind !== 'bars' || draft.value_col));

  return (
    <Stack gap={6} data-testid="hic-add-track">
      {tracks.map((t, i) => (
        <Group key={`${t.kind}:${t.dc_id ?? ''}:${i}`} gap={6} wrap="nowrap" justify="space-between">
          <Text size="xs" truncate title={t.label ?? t.kind}>
            {t.label || t.kind} <Text span size="xs" c="dimmed">({t.kind})</Text>
          </Text>
          <ActionIcon
            size="xs"
            variant="subtle"
            color="gray"
            aria-label={`Remove track ${t.label || t.kind}`}
            onClick={() => onChange(tracks.filter((_, j) => j !== i))}
          >
            ×
          </ActionIcon>
        </Group>
      ))}
      {!adding ? (
        <Group gap={6}>
          <Button size="compact-xs" variant="light" onClick={() => setAdding(true)} data-testid="hic-add-track-open">
            Add track
          </Button>
          {genesAvailable && !hasGenes ? (
            <Button
              size="compact-xs"
              variant="subtle"
              onClick={() => onChange([...tracks, { kind: 'genes', label: 'genes' }])}
            >
              Add genes
            </Button>
          ) : null}
        </Group>
      ) : (
        <Stack gap={6}>
          {all === null ? (
            <Text size="xs" c="dimmed">Looking for tables with a position column...</Text>
          ) : candidates.length === 0 ? (
            <Text size="xs" c="dimmed">
              No other table of this project has a chromosome and a start column.
            </Text>
          ) : (
            <VizSelect
              label="Table"
              value={picked}
              onChange={(v) => pick(v ?? '')}
              data={[{ value: '', label: 'Pick a table' }, ...candidates.map((c) => ({ value: c.dc_id, label: c.tag }))]}
              allowDeselect={false}
            />
          )}
          {candidate && draft ? (
            <>
              <VizSelect
                label="Draw as"
                value={draft.kind}
                onChange={(v) => setDraft({ ...draft, kind: v === 'bars' ? 'bars' : 'rect' })}
                data={[
                  { value: 'bars', label: 'Bars (a value per bin)' },
                  { value: 'rect', label: 'Intervals (domains, peaks)' },
                ]}
                allowDeselect={false}
              />
              <VizSelect
                label="Chromosome"
                value={draft.chrom_col}
                onChange={(v) => v && setDraft({ ...draft, chrom_col: v })}
                data={asOptions(candidate.columns)}
                allowDeselect={false}
              />
              <VizSelect
                label="Start"
                value={draft.start_col}
                onChange={(v) => v && setDraft({ ...draft, start_col: v })}
                data={asOptions(candidate.columns)}
                allowDeselect={false}
              />
              <VizSelect
                label="End"
                value={draft.end_col ?? ''}
                onChange={(v) => setDraft({ ...draft, end_col: v || null })}
                data={asOptions(candidate.columns, 'None')}
                allowDeselect={false}
              />
              {draft.kind === 'bars' ? (
                <VizSelect
                  label="Value"
                  value={draft.value_col ?? ''}
                  onChange={(v) => setDraft({ ...draft, value_col: v || null })}
                  data={asOptions(candidate.columns, 'Pick a column')}
                  allowDeselect={false}
                />
              ) : null}
              <TextInput
                size="xs"
                placeholder={`Label (default: ${draft.kind === 'bars' ? (draft.value_col ?? 'value') : candidate.tag})`}
                value={draft.label}
                onChange={(e) => setDraft({ ...draft, label: e.currentTarget.value })}
              />
            </>
          ) : null}
          <Group gap={6}>
            <Button size="compact-xs" onClick={add} disabled={!canAdd} data-testid="hic-add-track-confirm">
              Add
            </Button>
            <Button size="compact-xs" variant="subtle" color="gray" onClick={reset}>
              Cancel
            </Button>
          </Group>
        </Stack>
      )}
    </Stack>
  );
};

export default AddTrackControl;
