/**
 * What the runs regex takes in, read from the folders as the scan will read
 * them: how many runs, the layout their files share (a `*` stands for a name
 * that belongs to one run, a sample), and the runs that depart from it. It
 * re-reads when the regex changes, so typing shows its effect.
 *
 * Two parts, for two steps of the builder: the `summary` (the workflow step:
 * how many runs, which ones, which differ) and the `contents` (the collections
 * step: what every run contains, with Add / Add all).
 */
import React, { useEffect, useState } from 'react';
import { Alert, Anchor, Badge, Button, Collapse, Group, Loader, Paper, Stack, Text, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { builderRunsOverview, useBrandAccents } from 'depictio-react-core';
import type { BuilderRootSpec, BuilderRunsOverview } from 'depictio-react-core';

import { NameChip, StatusBadge } from '../../badges';
import type { RunsShapeToAdd } from '../collections/addFromRuns';

const READ_DELAY_MS = 400;

type State =
  | { status: 'idle' }
  | { status: 'loading'; previous: BuilderRunsOverview | null }
  | { status: 'ready'; overview: BuilderRunsOverview }
  | { status: 'error'; message: string };

/** The overview a state holds, or the last one while a new read is under way. */
function shownOverview(state: State): BuilderRunsOverview | null {
  if (state.status === 'ready') return state.overview;
  if (state.status === 'loading') return state.previous;
  return null;
}

function useRunsOverview(root: BuilderRootSpec, regex: string): State {
  const [state, setState] = useState<State>({ status: 'idle' });
  const location = root.data_root;
  const storageKey = JSON.stringify(root.storage ?? null);

  useEffect(() => {
    const trimmed = regex.trim();
    if (!trimmed) {
      setState({ status: 'idle' });
      return undefined;
    }
    const controller = new AbortController();
    setState((prev) => ({ status: 'loading', previous: shownOverview(prev) }));
    const timer = window.setTimeout(() => {
      builderRunsOverview(root, trimmed, { signal: controller.signal })
        .then((overview) => {
          if (!controller.signal.aborted) setState({ status: 'ready', overview });
        })
        .catch((err: Error) => {
          if (!controller.signal.aborted) setState({ status: 'error', message: err.message });
        });
    }, READ_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
    // `root.storage` is a fresh object per render; its key decides.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location, storageKey, regex]);

  return state;
}

type RunsLayout = 'none' | 'consistent' | 'mixed';

const LAYOUT_BADGE: Record<RunsLayout, { color: string; icon: string }> = {
  none: { color: 'red', icon: 'mdi:alert-circle-outline' },
  consistent: { color: 'green', icon: 'mdi:check' },
  mixed: { color: 'yellow', icon: 'mdi:alert-outline' },
};

function layoutLabel(layout: RunsLayout, overview: BuilderRunsOverview): string {
  const total = overview.runs_read;
  switch (layout) {
    case 'none':
      return 'No folder matches the regex';
    case 'consistent':
      return `Same layout in ${overview.runs_total === total ? 'every run' : `the ${total} runs read`}`;
    case 'mixed':
      return `${overview.deviating_total} of ${total} runs differ`;
  }
}

const Chips: React.FC<{ names: string[]; total: number; dimmed?: boolean }> = ({ names, total, dimmed }) => (
  <Group gap={4} wrap="wrap">
    {names.map((name) => (
      <NameChip key={name} dimmed={dimmed}>
        {name}
      </NameChip>
    ))}
    {total > names.length && (
      <Text size="xs" c="dimmed">
        and {total - names.length} more
      </Text>
    )}
  </Group>
);

/** Shapes listed before "Show all": a full pipeline output has a few hundred. */
const SHAPES_PAGE = 40;

const ADD_TIP = 'Opens the collection form for this file, in every run';

interface RunsPanelProps {
  root: BuilderRootSpec;
  regex: string;
  /** `summary`: the runs taken in; `contents`: what every run contains. */
  part?: 'summary' | 'contents';
  /** File (relative to the root) → the tag of the collection that reads it. */
  claimed?: Map<string, string>;
  /** Open the collection form on this file. */
  onAddShape?: (example: string) => void;
  /** Create one collection per shape, no form; resolves when done. */
  onAddAll?: (shapes: RunsShapeToAdd[]) => Promise<void>;
}

export const RunsPanel: React.FC<RunsPanelProps> = ({
  root,
  regex,
  part = 'summary',
  claimed,
  onAddShape,
  onAddAll,
}) => {
  const summary = part === 'summary';
  const accent = useBrandAccents();
  const state = useRunsOverview(root, regex);
  const [showRuns, setShowRuns] = useState(false);
  const [showDiffs, setShowDiffs] = useState(false);
  const [addingAll, setAddingAll] = useState(false);
  const [allShapes, setAllShapes] = useState(false);

  if (state.status === 'idle') return null;
  if (state.status === 'error') {
    // The summary says it; the contents step has nothing to list.
    if (!summary) return null;
    return (
      <Alert color="red" variant="light" p="xs" data-testid="builder-runs-error">
        <Text size="xs">{state.message}</Text>
      </Alert>
    );
  }
  const overview = shownOverview(state);
  if (!overview) {
    if (!summary) return null;
    return (
      <Group gap={6} data-testid="builder-runs-panel" data-state="loading">
        <Loader size={12} />
        <Text size="xs" c="dimmed">
          Reading the runs...
        </Text>
      </Group>
    );
  }
  if (!summary && overview.layout.length === 0) return null;
  const loading = state.status === 'loading';
  const none = overview.runs_total === 0;
  let layout: RunsLayout = 'mixed';
  if (none) layout = 'none';
  else if (overview.deviating_total === 0) layout = 'consistent';
  const badge = LAYOUT_BADGE[layout];
  const total = overview.runs_read;
  const canAdd = Boolean(onAddShape);
  const tagOf = (example: string) => claimed?.get(example) ?? null;
  // Never added on their own: what is no table, and what is over 50 MB.
  const addable = (item: BuilderRunsOverview['layout'][number]) =>
    Boolean(item.example) && item.kind !== 'not_table' && !item.large;
  const uncovered = overview.layout.filter((item) => addable(item) && !tagOf(item.example));
  const shown = allShapes ? overview.layout : overview.layout.slice(0, SHAPES_PAGE);
  const single = overview.runs_total === 1;
  const addAll = () => {
    if (!onAddAll) return;
    setAddingAll(true);
    onAddAll(uncovered.map(({ shape, example }) => ({ shape, example }))).finally(() => setAddingAll(false));
  };

  return (
    <Paper
      withBorder
      radius="md"
      p="sm"
      style={{ opacity: loading ? 0.6 : 1 }}
      data-testid={summary ? 'builder-runs-panel' : 'builder-runs-contents'}
      data-state={layout}
    >
      <Stack gap="xs">
        {summary && (
          <Group gap="xs" wrap="wrap">
            <Icon icon="mdi:folder-multiple-outline" width={18} />
            <Text size="sm" fw={600} data-testid="builder-runs-count">
              {overview.runs_total} run{overview.runs_total === 1 ? '' : 's'} taken in
            </Text>
            {overview.skipped.length > 0 && (
              <Text size="xs" c="dimmed">
                {overview.skipped.length} other folder{overview.skipped.length === 1 ? '' : 's'} left out
              </Text>
            )}
            {loading && <Loader size={12} />}
            <StatusBadge ml="auto" color={badge.color} data-testid="builder-runs-status">
              {layoutLabel(layout, overview)}
            </StatusBadge>
          </Group>
        )}

        {summary && none && (
          <Text size="xs" c="dimmed">
            The regex is read against the name of each folder directly under the data root. Press Detect to
            have it read from the folders.
          </Text>
        )}

        {!summary && overview.layout.length > 0 && (
          <Stack gap={4} data-testid="builder-runs-layout">
            <Text size="xs" fw={700} c="dimmed" tt="uppercase">
              {single ? 'What this run contains' : 'What every run contains'}
            </Text>
            <Text size="xs" c="dimmed">
              {single ? (
                <>
                  Every file of the run ({overview.files.toLocaleString()}), grouped by shape. A <b>*</b> stands
                  for a name that changes from one sample to the next.
                </>
              ) : (
                <>
                  Every file of the {total} run{total === 1 ? '' : 's'} read ({overview.files.toLocaleString()} in
                  all), grouped by shape. A <b>*</b> stands for a name that changes from one sample or run to the
                  next. The count says in how many runs the shape is found: fewer than {total} means the other runs
                  do not have it.
                </>
              )}{' '}
              Tables come first.
              {(overview.ignored_files ?? 0) > 0 &&
                ` ${overview.ignored_files?.toLocaleString()} files of the pipeline's own bookkeeping (pipeline_info, logs, reports, BAMs) are left out.`}
            </Text>
            {onAddAll && uncovered.length > 0 && (
              <Button
                size="compact-sm"
                variant="light"
                color={accent.secondary}
                loading={addingAll}
                onClick={addAll}
                leftSection={<Icon icon="mdi:playlist-plus" width={16} />}
                style={{ alignSelf: 'flex-start' }}
                data-testid="builder-runs-add-all"
              >
                Add all as collections
              </Button>
            )}
            {shown.map((item) => {
              const full = item.runs === total;
              const notTable = item.kind === 'not_table';
              const tag = item.example ? tagOf(item.example) : null;
              return (
                <Group key={item.shape} gap="xs" wrap="nowrap" data-testid="builder-runs-shape" data-shape={item.shape}>
                  <Icon
                    icon={full ? 'mdi:check-circle-outline' : 'mdi:alert-circle-outline'}
                    width={14}
                    color={full ? 'var(--mantine-color-green-6)' : 'var(--mantine-color-yellow-7)'}
                  />
                  <Text
                    size="xs"
                    ff="monospace"
                    truncate
                    style={{ minWidth: 0, flex: 1, opacity: notTable ? 0.55 : undefined }}
                    title={item.shape}
                  >
                    {item.shape}
                  </Text>
                  {notTable && (
                    <Badge size="xs" variant="light" color="gray" tt="none" style={{ flexShrink: 0 }} data-testid="builder-runs-shape-not-table">
                      {item.reason ?? 'not a table'}
                    </Badge>
                  )}
                  {item.large && (
                    <Badge size="xs" variant="light" color="orange" tt="none" style={{ flexShrink: 0 }} data-testid="builder-runs-shape-large">
                      large
                    </Badge>
                  )}
                  <Text size="xs" c={full ? 'dimmed' : 'yellow.8'} style={{ flexShrink: 0 }}>
                    {single
                      ? ''
                      : full
                        ? 'in every run'
                        : `in ${item.runs} of ${total} runs (${total - item.runs} without)`}
                  </Text>
                  {canAdd && tag && (
                    <Tooltip label={`Read by “${tag}”`} withArrow>
                      <Badge
                        size="sm"
                        variant="light"
                        color={accent.secondary}
                        tt="none"
                        leftSection={<Icon icon="mdi:database-check" width={12} />}
                        style={{ flexShrink: 0 }}
                        data-testid="builder-runs-shape-tag"
                      >
                        {tag}
                      </Badge>
                    </Tooltip>
                  )}
                  {canAdd && !tag && addable(item) && (
                    <Tooltip label={ADD_TIP} withArrow>
                      <Button
                        size="compact-xs"
                        variant="light"
                        color={accent.secondary}
                        disabled={addingAll}
                        onClick={() => onAddShape?.(item.example)}
                        leftSection={<Icon icon="mdi:plus" width={13} />}
                        style={{ flexShrink: 0 }}
                        data-testid="builder-runs-shape-add"
                      >
                        Add
                      </Button>
                    </Tooltip>
                  )}
                </Group>
              );
            })}
            {overview.layout.length > SHAPES_PAGE && (
              <Anchor
                c={accent.secondary}
                size="xs"
                component="button"
                type="button"
                onClick={() => setAllShapes((v) => !v)}
                style={{ alignSelf: 'flex-start' }}
                data-testid="builder-runs-all-shapes"
              >
                {allShapes
                  ? `Show the first ${SHAPES_PAGE} shapes only`
                  : `Show all ${(overview.layout_total ?? overview.layout.length).toLocaleString()} shapes`}
              </Anchor>
            )}
          </Stack>
        )}

        {summary && overview.deviating.length > 0 && (
          <>
            <Anchor
              c={accent.secondary}
              size="xs"
              component="button"
              type="button"
              onClick={() => setShowDiffs((v) => !v)}
              style={{ alignSelf: 'flex-start' }}
              data-testid="builder-runs-diffs-toggle"
            >
              {showDiffs ? 'Hide' : 'Show'} the runs that differ
            </Anchor>
            <Collapse in={showDiffs}>
              <Stack gap={6} data-testid="builder-runs-diffs">
                {overview.deviating.map((d) => (
                  <div key={d.run}>
                    <Text size="xs" fw={600} ff="monospace">
                      {d.run}{' '}
                      <Text span size="xs" c="dimmed" ff="inherit">
                        ({d.files} file{d.files === 1 ? '' : 's'})
                      </Text>
                    </Text>
                    {d.missing.length > 0 && (
                      <Text size="xs" c="dimmed">
                        missing: {d.missing.join(', ')}
                      </Text>
                    )}
                    {d.extra.length > 0 && (
                      <Text size="xs" c="dimmed">
                        only here: {d.extra.join(', ')}
                      </Text>
                    )}
                  </div>
                ))}
                {overview.deviating_total > overview.deviating.length && (
                  <Text size="xs" c="dimmed">
                    and {overview.deviating_total - overview.deviating.length} more
                  </Text>
                )}
              </Stack>
            </Collapse>
          </>
        )}

        {summary && overview.runs.length > 0 && (
          <>
            <Anchor
              c={accent.secondary}
              size="xs"
              component="button"
              type="button"
              onClick={() => setShowRuns((v) => !v)}
              style={{ alignSelf: 'flex-start' }}
              data-testid="builder-runs-list-toggle"
            >
              {showRuns ? 'Hide' : 'Show'} the runs and the folders left out
            </Anchor>
            <Collapse in={showRuns}>
              <Stack gap={6} data-testid="builder-runs-list">
                <Chips names={overview.runs} total={overview.runs_total} />
                {overview.skipped.length > 0 && (
                  <>
                    <Text size="xs" c="dimmed">
                      Not runs:
                    </Text>
                    <Chips names={overview.skipped} total={overview.skipped.length} dimmed />
                  </>
                )}
              </Stack>
            </Collapse>
          </>
        )}

        {summary && overview.truncated && (
          <Text size="xs" c="dimmed">
            Large data root: only part of it was read for this summary.
          </Text>
        )}
      </Stack>
    </Paper>
  );
};
