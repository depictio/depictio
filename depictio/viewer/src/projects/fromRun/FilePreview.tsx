/**
 * A file of a run folder, written relative to the folder, that opens onto
 * its first rows: a table for a CSV, TSV or parquet file, the first lines for
 * a text file, and why not for a report or a binary file. The server reads
 * the start of the file only (`previewRunFile`), with the checks of a dry
 * run, and the answer is kept per file while the page lives.
 *
 * The run folder, and the connection details of the private bucket it may be
 * in, come from `RunFileScope`, set once around a plan. A scope that asks for
 * types (`inferTypes`, the Project Builder) shows each column's dtype under
 * its name.
 */
import React, { createContext, useContext, useEffect, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Code,
  Collapse,
  Group,
  Loader,
  ScrollArea,
  Stack,
  Table,
  Text,
  Tooltip,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import { previewRunFile, relativeToRunFolder, Z_LAYERS } from 'depictio-react-core';
import type { RunFilePreview, RunStorageIn } from 'depictio-react-core';

import { fileSize } from './fileSize';
import { FolderPath } from './FolderPath';
import { plural } from './plural';

interface RunFileScopeValue {
  dataRoot: string;
  storage: RunStorageIn | null;
  /** Ask the server for each column's dtype. */
  inferTypes?: boolean;
}

const RunFileScopeContext = createContext<RunFileScopeValue | null>(null);

/** The run folder the files below are read from. */
export const RunFileScope: React.FC<{
  dataRoot: string;
  storage?: RunStorageIn | null;
  inferTypes?: boolean;
  children: React.ReactNode;
}> = ({ dataRoot, storage = null, inferTypes = false, children }) => (
  <RunFileScopeContext.Provider value={{ dataRoot, storage, inferTypes }}>
    {children}
  </RunFileScopeContext.Provider>
);

export function useRunFileScope(): RunFileScopeValue | null {
  return useContext(RunFileScopeContext);
}

const previews = new Map<string, RunFilePreview>();

export type RunFilePreviewState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'error'; error: string }
  | { status: 'ready'; preview: RunFilePreview };

/** How many columns a wide table is asked for when the reader wants them all. */
export const ALL_COLUMNS = 1000;

function usePreview(
  scope: RunFileScopeValue | null,
  location: string | null,
  separator: string | null = null,
  maxColumns: number | null = null,
  reader: Record<string, unknown> | null = null,
): RunFilePreviewState {
  const readerKey = reader ? JSON.stringify(reader) : '';
  // A scope asking for types keeps its answers apart: one without them would
  // otherwise be served from the cache. So does a separator the reader chose,
  // and a wider table.
  const key =
    scope && location
      ? `${scope.dataRoot}\n${location}${scope.inferTypes ? '\ntypes' : ''}${separator ? `\nsep:${separator}` : ''}${maxColumns ? `\ncols:${maxColumns}` : ''}${reader ? `\nreader:${readerKey}` : ''}`
      : null;
  const [state, setState] = useState<RunFilePreviewState>(() => {
    const known = key ? previews.get(key) : undefined;
    if (!key) return { status: 'idle' };
    return known ? { status: 'ready', preview: known } : { status: 'loading' };
  });
  useEffect(() => {
    if (!key || !scope || !location) {
      setState({ status: 'idle' });
      return undefined;
    }
    const known = previews.get(key);
    if (known) {
      setState({ status: 'ready', preview: known });
      return undefined;
    }
    const controller = new AbortController();
    setState({ status: 'loading' });
    previewRunFile(
      {
        dataRoot: scope.dataRoot,
        location,
        storage: scope.storage,
        ...(scope.inferTypes ? { inferTypes: true } : {}),
        ...(separator ? { separator } : {}),
        ...(maxColumns ? { maxColumns } : {}),
        ...(reader ? { reader } : {}),
      },
      { signal: controller.signal },
    )
      .then((preview) => {
        previews.set(key, preview);
        if (!controller.signal.aborted) setState({ status: 'ready', preview });
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) {
          setState({ status: 'error', error: err.message || 'The file could not be read.' });
        }
      });
    return () => controller.abort();
    // `storage` belongs to the run folder; the key decides.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state;
}

/** The start of `location`, read below the folder of the `RunFileScope`
 *  around the caller; `idle` without a scope or a location. For a page that
 *  needs the columns too (the Project Builder), shown with
 *  `RunFilePreviewView`. `separator`: the one the reader chose for a text
 *  table; the preview is read again when it changes. `maxColumns`: more than
 *  the first 30 columns of a wide table (`ALL_COLUMNS`: all of them).
 *  `reader`: the collection's reader options; the file is then read as
 *  ingestion reads it (nothing dropped on the side). */
export function useRunFilePreview(
  location: string | null,
  separator: string | null = null,
  maxColumns: number | null = null,
  reader: Record<string, unknown> | null = null,
): RunFilePreviewState {
  return usePreview(useRunFileScope(), location, separator, maxColumns, reader);
}

/** "First 20 rows of 1 240 · 14 of 30 columns · 12.3 KB". */
function tableFooter(preview: RunFilePreview): string {
  const parts: string[] = [];
  const shown = preview.rows.length;
  if (preview.rows_total !== null && preview.rows_total > shown) {
    parts.push(`First ${shown} rows of ${preview.rows_total.toLocaleString()}`);
  } else if (preview.rows_total === null && preview.truncated) {
    parts.push(`First ${plural(shown, 'row')}`);
  } else {
    parts.push(plural(shown, 'row'));
  }
  if (preview.columns_total > preview.columns.length) {
    parts.push(`${preview.columns.length} of ${preview.columns_total} columns`);
  }
  const size = fileSize(preview.size);
  if (size) parts.push(size);
  return parts.join(' · ');
}

/** A column shown at the left of a table preview that the file itself does not
 *  hold: a scan wildcard, read from the file's name. */
export interface PreviewLeadingColumn {
  name: string;
  /** What the previewed file gives it; null when the pattern does not match it. */
  value: string | null;
  dtype?: string;
  /** Why it is there, under the name. */
  badge?: string;
}

/** "Skipped 2 comment lines": what is before the table and not part of it. */
const SkippedLines: React.FC<{ preview: RunFilePreview }> = ({ preview }) => {
  const n = preview.skipped_lines ?? 0;
  if (n <= 0) return null;
  const shown = (preview.skipped_text ?? []).join('\n');
  return (
    <Tooltip label={shown || 'Lines before the table'} withArrow multiline maw={420} disabled={!shown}>
      <Text size="xs" c="dimmed" data-testid="file-preview-skipped" style={{ width: 'fit-content' }}>
        <Icon icon="mdi:skip-next-outline" width={13} style={{ verticalAlign: 'text-bottom' }} /> Skipped{' '}
        {plural(n, 'line')} before the table
        {shown ? `: ${shown.length > 90 ? `${shown.slice(0, 90)}...` : shown.replace(/\n/g, ' / ')}` : ''}
      </Text>
    </Tooltip>
  );
};

/** The preview itself: a table, the first lines, or why it is not shown.
 *  `leading`: columns that come from the file name, shown first. `onToggleAllColumns`:
 *  makes "14 of 30 columns" actionable. */
export const PreviewBody: React.FC<{
  preview: RunFilePreview;
  leading?: PreviewLeadingColumn[];
  allColumns?: boolean;
  onToggleAllColumns?: () => void;
}> = ({ preview, leading = [], allColumns = false, onToggleAllColumns }) => {
  if (preview.format === 'none') {
    return (
      <Stack gap={2}>
        <Text
          size="xs"
          c={preview.read_error ? 'red' : 'dimmed'}
          data-testid="file-preview-none"
          data-read-error={preview.read_error ? 'true' : undefined}
        >
          {preview.reason || 'This file cannot be previewed.'}
          {fileSize(preview.size) ? ` (${fileSize(preview.size)})` : ''}
        </Text>
        <SkippedLines preview={preview} />
      </Stack>
    );
  }
  if (preview.format === 'text') {
    return (
      <Stack gap={4}>
        <ScrollArea.Autosize mah={220} type="auto" offsetScrollbars>
          <Code block fz="xs" data-testid="file-preview-text">
            {preview.text ?? ''}
          </Code>
        </ScrollArea.Autosize>
        <Text size="xs" c="dimmed">
          {[preview.truncated ? 'The first lines' : 'The whole file', fileSize(preview.size)]
            .filter(Boolean)
            .join(' · ')}
        </Text>
      </Stack>
    );
  }
  return (
    <Stack gap={4}>
      {/* The scrollbars stay on screen: overlay ones hide, and a wide table
          then looks cut off rather than scrollable. A plain ScrollArea, its
          height capped on the viewport: `ScrollArea.Autosize` grows to the
          width of the table inside it and never scrolls sideways. */}
      <ScrollArea
        type="always"
        scrollbars="xy"
        offsetScrollbars
        viewportProps={{ style: { maxHeight: 260 } }}
        data-testid="file-preview-scroll"
      >
        <Table
          // Explicit: a table inside a fixed-layout table (the checks, the
          // plan) inherits its layout otherwise, and its columns overlap.
          layout="auto"
          striped
          withTableBorder
          withColumnBorders
          verticalSpacing={2}
          horizontalSpacing={6}
          fz="xs"
          data-testid="file-preview-table"
          style={{ whiteSpace: 'nowrap', width: 'max-content', minWidth: '100%' }}
        >
          <Table.Thead>
            <Table.Tr>
              {leading.map((column) => (
                <Table.Th
                  key={`leading-${column.name}`}
                  ff="monospace"
                  style={{ background: 'var(--mantine-color-teal-light)' }}
                  data-testid="file-preview-leading-column"
                  data-column={column.name}
                >
                  {column.name}
                  {column.badge && (
                    <Badge display="block" size="xs" variant="light" color="teal" radius="sm" tt="none" fw={500} mt={2}>
                      {column.badge}
                    </Badge>
                  )}
                  {column.dtype && (
                    <Badge display="block" size="xs" variant="light" color="gray" radius="sm" tt="none" fw={500} mt={2}>
                      {column.dtype}
                    </Badge>
                  )}
                </Table.Th>
              ))}
              {preview.columns.map((column, index) => {
                const dtype = preview.dtypes?.[column];
                return (
                  // Column names repeat in some reports; the position keeps keys unique.
                  // eslint-disable-next-line react/no-array-index-key
                  <Table.Th key={`${index}-${column}`} ff="monospace">
                    {column}
                    {dtype && (
                      <Badge
                        display="block"
                        size="xs"
                        variant="light"
                        color="gray"
                        radius="sm"
                        tt="none"
                        fw={500}
                        mt={2}
                        maw="none"
                        styles={{ label: { overflow: 'visible', textOverflow: 'clip' } }}
                        data-testid="file-preview-dtype"
                        data-column={column}
                      >
                        {dtype}
                      </Badge>
                    )}
                  </Table.Th>
                );
              })}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {preview.rows.map((row, r) => (
              // eslint-disable-next-line react/no-array-index-key
              <Table.Tr key={r}>
                {leading.map((column) => (
                  <Table.Td
                    key={`leading-${column.name}`}
                    ff="monospace"
                    fw={600}
                    c={column.value === null ? 'dimmed' : undefined}
                    style={{ background: 'var(--mantine-color-teal-light)' }}
                  >
                    {column.value ?? 'no match'}
                  </Table.Td>
                ))}
                {row.map((cell, c) => (
                  // eslint-disable-next-line react/no-array-index-key
                  <Table.Td key={c} ff="monospace" c={cell === null ? 'dimmed' : undefined}>
                    {cell ?? 'null'}
                  </Table.Td>
                ))}
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </ScrollArea>
      <SkippedLines preview={preview} />
      <Group gap={6} wrap="wrap">
        <Text size="xs" c="dimmed" data-testid="file-preview-footer">
          {tableFooter(preview)}
          {leading.length > 0 && ` · ${plural(leading.length, 'column')} from the file name`}
        </Text>
        {onToggleAllColumns && (preview.columns_total > preview.columns.length || allColumns) && (
          <Button
            size="compact-xs"
            variant="subtle"
            color="gray"
            onClick={onToggleAllColumns}
            data-testid="file-preview-all-columns"
          >
            {allColumns ? 'Show the first columns only' : `Show all ${preview.columns_total} columns`}
          </Button>
        )}
      </Group>
    </Stack>
  );
};

/** The first rows of `location`, read below the folder of the `RunFileScope`
 *  around it; nothing without one. */
export const FilePreviewPanel: React.FC<{ location: string }> = ({ location }) => {
  const scope = useRunFileScope();
  return scope ? <PreviewPanel scope={scope} location={location} /> : null;
};

const PreviewPanel: React.FC<{ scope: RunFileScopeValue; location: string }> = ({
  scope,
  location,
}) => <RunFilePreviewView state={usePreview(scope, location)} />;

/** A preview already read (`useRunFilePreview`): the rows, a loader or why
 *  not; nothing while idle. */
export const RunFilePreviewView: React.FC<{
  state: RunFilePreviewState;
  leading?: PreviewLeadingColumn[];
  allColumns?: boolean;
  onToggleAllColumns?: () => void;
}> = ({ state, leading, allColumns, onToggleAllColumns }) => {
  if (state.status === 'idle') return null;
  return (
    <Stack
      gap={4}
      py={4}
      // The panel is as wide as where it is shown, whatever the width of the
      // table in it: a wide table scrolls inside it instead of widening the
      // list or the plan around it.
      style={{ contain: 'inline-size', minWidth: 0 }}
      data-testid="file-preview"
      data-state={state.status}
      aria-live="polite"
    >
      {state.status === 'loading' && (
        <Group gap="xs" wrap="nowrap">
          <Loader size="xs" />
          <Text size="xs" c="dimmed">
            Reading the start of the file...
          </Text>
        </Group>
      )}
      {state.status === 'error' && (
        <Alert
          color="yellow"
          variant="light"
          p="xs"
          icon={<Icon icon="mdi:alert-outline" width={14} />}
          data-testid="file-preview-error"
        >
          <Text size="xs">{state.error}</Text>
        </Alert>
      )}
      {state.status === 'ready' && (
        <PreviewBody
          preview={state.preview}
          leading={leading}
          allColumns={allColumns}
          onToggleAllColumns={onToggleAllColumns}
        />
      )}
    </Stack>
  );
};

/** The eye that opens a file onto its first rows, and closes it again. */
export const FilePreviewToggle: React.FC<{
  open: boolean;
  onToggle: () => void;
  /** What is previewed, when the file is not named beside the eye. */
  label?: string;
  testId?: string;
}> = ({ open, onToggle, label, testId = 'file-preview-toggle' }) => {
  const words = open ? 'Hide the preview' : label ?? 'Preview the first rows';
  return (
    <Tooltip label={words} withArrow multiline maw={320} zIndex={Z_LAYERS.tooltip}>
      <ActionIcon
        size="sm"
        variant={open ? 'light' : 'subtle'}
        color={open ? undefined : 'gray'}
        onClick={(event) => {
          // A row that opens on a click of its own keeps still.
          event.stopPropagation();
          onToggle();
        }}
        aria-expanded={open}
        aria-label={words}
        data-testid={testId}
      >
        <Icon icon={open ? 'mdi:eye-off-outline' : 'mdi:eye-outline'} width={14} />
      </ActionIcon>
    </Tooltip>
  );
};

interface RunFilePathProps {
  location: string;
  /** Longest shortened form, in characters. */
  maxLength?: number;
  testId?: string;
}

/** A file of the run folder: its path relative to the folder, the real path
 *  a hover and a click away, and its first rows one click away. Without a
 *  `RunFileScope` around it, the path alone. */
export const RunFilePath: React.FC<RunFilePathProps> = ({ location, maxLength = 88, testId }) => {
  const scope = useRunFileScope();
  const [open, setOpen] = useState(false);
  const relative = scope ? relativeToRunFolder(scope.dataRoot, location) : null;
  const label = relative === null || relative === '' ? undefined : relative;
  return (
    <Stack gap={0} style={{ minWidth: 0 }} data-testid={testId} data-location={location}>
      <Group gap={2} wrap="nowrap" style={{ minWidth: 0 }}>
        <FolderPath location={location} label={label} maxLength={maxLength} />
        {scope && <FilePreviewToggle open={open} onToggle={() => setOpen((o) => !o)} />}
      </Group>
      {scope && (
        <Collapse in={open}>
          {/* Mounted while open; the answer is kept per file, so opening it
              again asks nothing. */}
          {open && <PreviewPanel scope={scope} location={location} />}
        </Collapse>
      )}
    </Stack>
  );
};
