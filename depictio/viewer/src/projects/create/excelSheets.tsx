/**
 * Excel workbooks in the drop zone: a workbook holds one table per sheet, so
 * dropping one lists its sheets (with a column preview, read by the server) and
 * lets the reader pick the ones to add.
 *
 * Everything downstream (the upload, the results list, the project name) works
 * on files, so each picked sheet is one *sheet file*: a `File` wrapping the same
 * bytes as the workbook, tagged with its sheet in a `WeakMap`. The upload then
 * sends the workbook once per sheet with a `sheet_name`, and the collection takes
 * the sheet's name.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ActionIcon, Badge, Checkbox, Collapse, Group, Loader, Paper, Stack, Table, Text } from '@mantine/core';
import { Icon } from '@iconify/react';

import { previewExcelSheets } from 'depictio-react-core';
import type { ExcelSheetPreview } from 'depictio-react-core';

import { DcTypeIcon } from '../dcTypeIcon';
import { baseName, stemOf } from './tableFiles';

/** Where a sheet file comes from. */
interface SheetSource {
  workbook: File;
  sheet: string;
  /** How many sheets of the workbook can become a table. */
  usable: number;
}

const sheetSources = new WeakMap<File, SheetSource>();

/** The sheet a file stands for; undefined for a file that is not a sheet. */
export const sheetOf = (file: File): string | undefined => sheetSources.get(file)?.sheet;

/** The workbook a sheet file was cut from. */
export const workbookOf = (file: File): File | undefined => sheetSources.get(file)?.workbook;

export const isWorkbook = (file: File): boolean => /\.xlsx?$/i.test(baseName(file.name));

/** What a file is called in a list: a sheet is "workbook.xlsx, Sheet". */
export function fileLabel(file: File): string {
  const source = sheetSources.get(file);
  return source ? `${baseName(file.name)}, ${source.sheet}` : baseName(file.name);
}

/** The name a file's collection starts from: the sheet of a workbook that has
 *  several, else the file's own stem. */
export function collectionStem(file: File): string {
  const source = sheetSources.get(file);
  return source && source.usable > 1 ? source.sheet : stemOf(file.name);
}

export interface WorkbookState {
  status: 'loading' | 'ready' | 'error';
  sheets: ExcelSheetPreview[];
  /** Sheet names to add. */
  selected: string[];
  error?: string;
}

/** A sheet that can become a table: it has a header and was read. */
const usableSheet = (sheet: ExcelSheetPreview): boolean => !sheet.empty && !sheet.error;

export interface Workbooks {
  state: Map<File, WorkbookState>;
  /** Some workbook's sheets are still being read: its tables are not known yet. */
  reading: boolean;
  /** The sheet files of a workbook: one per picked sheet, in sheet order. */
  sheetFiles: (workbook: File) => File[];
  toggle: (workbook: File, sheet: string, on: boolean) => void;
}

/** The sheets of each workbook in `workbooks`, read once each. */
export function useWorkbooks(workbooks: File[]): Workbooks {
  const [state, setState] = useState<Map<File, WorkbookState>>(new Map());
  const requested = useRef(new Set<File>());
  const made = useRef(new Map<File, Map<string, File>>());

  useEffect(() => {
    for (const workbook of workbooks) {
      if (requested.current.has(workbook)) continue;
      requested.current.add(workbook);
      const set = (next: WorkbookState) => setState((prev) => new Map(prev).set(workbook, next));
      set({ status: 'loading', sheets: [], selected: [] });
      previewExcelSheets(workbook)
        .then((read) =>
          set({
            status: 'ready',
            sheets: read.sheets,
            // Visible sheets with rows in them: hidden ones are usually scratch,
            // and a header alone makes an empty table (still there to tick).
            selected: read.sheets
              .filter((s) => usableSheet(s) && !s.hidden && s.row_count > 0)
              .map((s) => s.name),
          }),
        )
        .catch((err: Error) =>
          set({ status: 'error', sheets: [], selected: [], error: err.message || 'This workbook could not be read.' }),
        );
    }
  }, [workbooks]);

  const sheetFiles = useCallback(
    (workbook: File): File[] => {
      const read = state.get(workbook);
      if (!read || read.status !== 'ready') return [];
      let byName = made.current.get(workbook);
      if (!byName) {
        byName = new Map();
        made.current.set(workbook, byName);
      }
      const usable = read.sheets.filter(usableSheet).length;
      const cache = byName;
      return read.sheets
        .filter((s) => read.selected.includes(s.name) && usableSheet(s))
        .map((s) => {
          let file = cache.get(s.name);
          if (!file) {
            // The same bytes, kept as one object per sheet so every list that
            // keys on a file keeps its row when another sheet is ticked.
            file = new File([workbook], workbook.name, { type: workbook.type, lastModified: workbook.lastModified });
            sheetSources.set(file, { workbook, sheet: s.name, usable });
            cache.set(s.name, file);
          }
          return file;
        });
    },
    [state],
  );

  const toggle = useCallback((workbook: File, sheet: string, on: boolean) => {
    setState((prev) => {
      const read = prev.get(workbook);
      if (!read) return prev;
      const kept = read.selected.filter((n) => n !== sheet);
      return new Map(prev).set(workbook, { ...read, selected: on ? [...kept, sheet] : kept });
    });
  }, []);

  // A workbook dropped and not answered yet stands for tables still unknown:
  // adding meanwhile would leave it out without a word.
  const reading = workbooks.some((w) => {
    const read = state.get(w);
    return !read || read.status === 'loading';
  });

  return useMemo(() => ({ state, reading, sheetFiles, toggle }), [state, reading, sheetFiles, toggle]);
}

const MAX_COLUMN_NAMES = 12;
const MAX_PREVIEW_COLUMNS = 8;

const SheetPreviewTable: React.FC<{ sheet: ExcelSheetPreview }> = ({ sheet }) => {
  const columns = sheet.columns.slice(0, MAX_PREVIEW_COLUMNS);
  return (
    <Table.ScrollContainer minWidth={0} type="native">
      <Table withTableBorder withColumnBorders fz="xs" data-testid="workbook-sheet-preview">
        <Table.Thead>
          <Table.Tr>
            {columns.map((c) => (
              <Table.Th key={c}>{c}</Table.Th>
            ))}
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {sheet.rows.map((row, r) => (
            <Table.Tr key={r}>
              {columns.map((c, i) => (
                <Table.Td key={c}>{row[i] ?? ''}</Table.Td>
              ))}
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
};

const SheetChoice: React.FC<{
  sheet: ExcelSheetPreview;
  index: number;
  checked: boolean;
  disabled: boolean;
  testId: string;
  onChange: (on: boolean) => void;
}> = ({ sheet, index, checked, disabled, testId, onChange }) => {
  const [showRows, setShowRows] = useState(false);
  const usable = usableSheet(sheet);
  const names = sheet.columns.slice(0, MAX_COLUMN_NAMES);
  const more = sheet.column_count - names.length;
  return (
    <Stack gap={2} data-testid={`${testId}-sheet-${index}`} data-sheet={sheet.name}>
      <Group gap="xs" wrap="nowrap" justify="space-between">
        <Checkbox
          size="xs"
          checked={checked && usable}
          disabled={disabled || !usable}
          onChange={(e) => onChange(e.currentTarget.checked)}
          label={
            <Group gap={6} wrap="nowrap">
              <Text size="sm" fw={500}>
                {sheet.name}
              </Text>
              {sheet.hidden && (
                <Badge size="xs" variant="light" color="gray">
                  hidden
                </Badge>
              )}
            </Group>
          }
          data-testid={`${testId}-sheet-${index}-check`}
        />
        {usable && (
          <ActionIcon
            size="xs"
            variant="subtle"
            color="gray"
            onClick={() => setShowRows((v) => !v)}
            aria-label={showRows ? 'Hide the first rows' : 'Show the first rows'}
          >
            <Icon icon={showRows ? 'mdi:eye-off-outline' : 'mdi:eye-outline'} width={14} />
          </ActionIcon>
        )}
      </Group>
      {usable ? (
        <Text size="xs" c="dimmed" lineClamp={2} pl={24}>
          {sheet.column_count} {sheet.column_count === 1 ? 'column' : 'columns'}, {sheet.row_count}{' '}
          {sheet.row_count === 1 ? 'row' : 'rows'}: {names.join(', ')}
          {more > 0 ? `, +${more} more` : ''}
        </Text>
      ) : (
        <Text size="xs" c="dimmed" pl={24}>
          {sheet.error ?? 'Empty sheet: nothing to add'}
        </Text>
      )}
      {usable && (
        <Collapse in={showRows} pl={24}>
          <SheetPreviewTable sheet={sheet} />
        </Collapse>
      )}
    </Stack>
  );
};

/** One dropped workbook: its sheets, each with its columns, to tick. */
export const WorkbookRow: React.FC<{
  file: File;
  index: number;
  read: WorkbookState | undefined;
  submitting: boolean;
  onToggle: (sheet: string, on: boolean) => void;
  onRemove: () => void;
}> = ({ file, index, read, submitting, onToggle, onRemove }) => {
  const testId = `files-item-${index}`;
  const picked = read?.selected.length ?? 0;
  return (
    <Paper withBorder p="xs" radius="sm" data-testid={testId} data-kind="table" data-workbook="true">
      <Stack gap="xs">
        <Group justify="space-between" wrap="nowrap" gap="xs">
          <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
            <DcTypeIcon type="table" withTooltip={false} />
            <Stack gap={0} style={{ minWidth: 0 }}>
              <Text size="sm" lineClamp={1}>
                {baseName(file.name)}
              </Text>
              <Text size="xs" c="dimmed" data-testid={`${testId}-summary`}>
                {!read || read.status === 'loading'
                  ? 'Reading the sheets'
                  : read.status === 'error'
                    ? 'Excel workbook'
                    : `Excel workbook: ${picked} of ${read.sheets.length} ${read.sheets.length === 1 ? 'sheet' : 'sheets'} added, one table each`}
              </Text>
            </Stack>
          </Group>
          <Group gap={4} wrap="nowrap">
            {(!read || read.status === 'loading') && <Loader size={12} />}
            <ActionIcon
              size="xs"
              variant="subtle"
              color="red"
              onClick={onRemove}
              disabled={submitting}
              aria-label="Remove file"
            >
              <Icon icon="mdi:close" width={14} />
            </ActionIcon>
          </Group>
        </Group>
        {read?.status === 'error' && (
          <Text size="xs" c="red" data-testid={`${testId}-error`}>
            {read.error}
          </Text>
        )}
        {read?.status === 'ready' && (
          <Stack gap="xs" pl="xs">
            {read.sheets.map((sheet, i) => (
              <SheetChoice
                key={sheet.name}
                sheet={sheet}
                index={i}
                checked={read.selected.includes(sheet.name)}
                disabled={submitting}
                testId={testId}
                onChange={(on) => onToggle(sheet.name, on)}
              />
            ))}
          </Stack>
        )}
      </Stack>
    </Paper>
  );
};
