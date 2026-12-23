import React, { useMemo, useState } from 'react';
import {
  Badge,
  Button,
  Checkbox,
  Group,
  Menu,
  ScrollArea,
  Stack,
  Table,
  Text,
  TextInput,
  UnstyledButton,
} from '@mantine/core';
import { useLocalStorage } from '@mantine/hooks';
import { Icon } from '@iconify/react';
import type { LabDataset, LabFile } from 'depictio-react-core';

import { formatDate } from '../../lib/datetime';
import { fileSize } from '../fromRun/fileSize';
import { plural } from '../fromRun/plural';
import { fileColumns, sortFiles } from './columns';
import type { FileColumn, FileSort } from './columns';
import { fileKind } from './format';
import { LabId } from './LabId';
import { DATASET_ICON, EmptyNote, LightIcon, fileLook } from './LabIcons';

const SHOWN = 200;
const DEFAULT_COLUMNS = ['Dataset', 'Dataset ID', 'Sample', 'Assay', 'Size'];

const SortHead: React.FC<{
  column: FileColumn;
  sort: FileSort | null;
  onSort: (sort: FileSort | null) => void;
}> = ({ column, sort, onSort }) => {
  const active = sort?.name === column.name;
  const next = !active ? { name: column.name, down: false } : sort.down ? null : { ...sort, down: true };
  return (
    <Table.Th
      ta={column.right ? 'right' : undefined}
      aria-sort={active ? (sort.down ? 'descending' : 'ascending') : 'none'}
      style={{ whiteSpace: 'nowrap' }}
    >
      <UnstyledButton fz="inherit" fw="inherit" onClick={() => onSort(next)}>
        <Group gap={4} wrap="nowrap" component="span">
          {column.name}
          <Icon
            icon={active ? (sort.down ? 'mdi:arrow-down' : 'mdi:arrow-up') : 'mdi:unfold-more-horizontal'}
            width={13}
            style={{ opacity: active ? 1 : 0.4 }}
          />
        </Group>
      </UnstyledButton>
    </Table.Th>
  );
};

/** Choose files among the listed ones: by kind, by name, by what is said of
 *  their dataset, or one by one. */
export const LabFilesPicker: React.FC<{
  files: LabFile[];
  /** Null while they are being read. */
  datasets: LabDataset[] | null;
  selected: ReadonlySet<string>;
  onChange: (selected: Set<string>) => void;
  /** Files above it cannot be copied. */
  maxFileBytes: number;
}> = ({ files, datasets, selected, onChange, maxFileBytes }) => {
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState<string | null>(null);
  const [sort, setSort] = useState<FileSort | null>(null);
  const [shownNames, setShownNames] = useLocalStorage({
    key: 'depictio-lab-columns',
    defaultValue: DEFAULT_COLUMNS,
  });

  const columns = useMemo(() => fileColumns(files, datasets ?? []), [files, datasets]);
  const shown = columns.filter((column) => shownNames.includes(column.name));

  const kinds = useMemo(() => {
    const counts = new Map<string, number>();
    for (const file of files) counts.set(fileKind(file.path), (counts.get(fileKind(file.path)) ?? 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1]);
  }, [files]);

  const matching = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const found = files.filter(
      (file) =>
        (!kind || fileKind(file.path) === kind) &&
        (!needle ||
          file.path.toLowerCase().includes(needle) ||
          columns.some((column) => column.text(file).toLowerCase().includes(needle))),
    );
    return sortFiles(found, columns, sort);
  }, [files, columns, kind, search, sort]);

  const tooLarge = (file: LabFile) => (file.size ?? 0) > maxFileBytes;
  const selectable = matching.filter((file) => !tooLarge(file));
  const chosen = selectable.filter((file) => selected.has(file.id)).length;
  const all = selectable.length > 0 && chosen === selectable.length;

  const set = (targets: LabFile[], on: boolean) => {
    const next = new Set(selected);
    for (const file of targets) {
      if (on) next.add(file.id);
      else next.delete(file.id);
    }
    onChange(next);
  };

  const cell = (column: FileColumn, file: LabFile) => {
    if (column.name === 'Size' && tooLarge(file)) {
      return (
        <Badge color="orange" variant="light" tt="none">
          {fileSize(file.size)}: too large
        </Badge>
      );
    }
    if (column.ids) {
      return (
        <Stack gap={0}>
          {column.ids(file).map((id) => (
            <LabId key={id} id={id} />
          ))}
        </Stack>
      );
    }
    const text = column.name === 'Size' ? (fileSize(file.size) ?? 'unknown') : column.text(file);
    return (
      <Text size="sm" c={column.name === 'Size' ? undefined : 'dimmed'} truncate title={text} maw={260}>
        {column.date && text ? formatDate(text) : text}
      </Text>
    );
  };

  return (
    <Stack gap="sm">
      <Group gap="xs" data-testid="lab-files-summary">
        <Badge variant="light" tt="none" leftSection={<Icon icon="mdi:file-multiple-outline" width={12} />}>
          {plural(files.length, 'file')}
        </Badge>
        <Badge variant="light" tt="none" leftSection={<Icon icon={DATASET_ICON} width={10} />}>
          {plural(new Set(files.flatMap((file) => file.dataset_ids)).size, 'dataset')}
        </Badge>
        <Badge variant="light" tt="none" leftSection={<Icon icon="mdi:harddisk" width={12} />}>
          {fileSize(files.reduce((sum, file) => sum + (file.size ?? 0), 0))}
        </Badge>
      </Group>
      <Group gap="xs" wrap="nowrap">
        <TextInput
          placeholder="Search a file, a dataset or its metadata"
          aria-label="Search a file, a dataset or its metadata"
          leftSection={<Icon icon="mdi:magnify" width={18} />}
          value={search}
          onChange={(event) => setSearch(event.currentTarget.value)}
          style={{ flex: 1 }}
        />
        <Menu position="bottom-end" withinPortal closeOnItemClick={false}>
          <Menu.Target>
            <Button
              variant="default"
              leftSection={<Icon icon="mdi:view-column-outline" width={16} />}
              loading={datasets === null}
              data-testid="lab-columns"
            >
              Columns
            </Button>
          </Menu.Target>
          <Menu.Dropdown>
            <ScrollArea.Autosize mah={340} type="auto">
              <Stack gap="xs" p="xs" miw={200}>
                {columns.map((column) => (
                  <Checkbox
                    key={column.name}
                    size="xs"
                    label={column.name}
                    checked={shownNames.includes(column.name)}
                    onChange={(event) => {
                      const on = event.currentTarget.checked;
                      setShownNames((names) =>
                        on ? [...names, column.name] : names.filter((name) => name !== column.name),
                      );
                    }}
                  />
                ))}
              </Stack>
            </ScrollArea.Autosize>
            <Menu.Divider />
            <Menu.Item
              leftSection={<Icon icon="mdi:restore" width={14} />}
              onClick={() => setShownNames(DEFAULT_COLUMNS)}
            >
              Usual columns
            </Menu.Item>
          </Menu.Dropdown>
        </Menu>
      </Group>
      {kinds.length > 1 && (
        <Group gap={6} data-testid="lab-file-kinds">
          <Button
            size="compact-xs"
            variant={kind === null ? 'light' : 'default'}
            leftSection={<Icon icon="mdi:file-multiple-outline" width={14} />}
            onClick={() => setKind(null)}
            aria-pressed={kind === null}
          >
            All ({files.length})
          </Button>
          {kinds.slice(0, 12).map(([name, count]) => (
            <Button
              key={name}
              size="compact-xs"
              variant={kind === name ? 'light' : 'default'}
              leftSection={<Icon icon={fileLook(name).icon} width={11} />}
              onClick={() => setKind(kind === name ? null : name)}
              aria-pressed={kind === name}
            >
              {name} ({count})
            </Button>
          ))}
        </Group>
      )}
      <Checkbox
        checked={all}
        indeterminate={chosen > 0 && !all}
        disabled={selectable.length === 0}
        onChange={() => set(selectable, !all)}
        label={`Select ${matching.length === files.length ? 'all' : 'the matching'} files (${selectable.length})`}
        data-testid="lab-select-all"
      />
      <ScrollArea.Autosize mah="calc(100dvh - 420px)" mih={260} type="auto" offsetScrollbars>
        <Table highlightOnHover verticalSpacing={6} stickyHeader data-testid="lab-files">
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={36} />
              <SortHead column={{ name: 'File', text: (file) => file.path }} sort={sort} onSort={setSort} />
              {shown.map((column) => (
                <SortHead key={column.name} column={column} sort={sort} onSort={setSort} />
              ))}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {matching.slice(0, SHOWN).map((file) => (
              <Table.Tr key={file.id}>
                <Table.Td>
                  <Checkbox
                    checked={selected.has(file.id)}
                    disabled={tooLarge(file)}
                    onChange={(event) => set([file], event.currentTarget.checked)}
                    aria-label={`Select ${file.path}`}
                  />
                </Table.Td>
                <Table.Td miw={300}>
                  <Group gap="xs" wrap="nowrap">
                    <LightIcon {...fileLook(file.path)} size="sm" width={11} />
                    <Text size="sm" style={{ overflowWrap: 'anywhere' }}>
                      {file.path}
                    </Text>
                  </Group>
                </Table.Td>
                {shown.map((column) => (
                  <Table.Td
                    key={column.name}
                    ta={column.right ? 'right' : undefined}
                    style={{ whiteSpace: 'nowrap' }}
                  >
                    {cell(column, file)}
                  </Table.Td>
                ))}
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
        {matching.length === 0 && (
          <EmptyNote icon="mdi:file-search-outline">No file matches.</EmptyNote>
        )}
      </ScrollArea.Autosize>
      {matching.length > SHOWN && (
        <Text size="xs" c="dimmed">
          Showing the first {SHOWN} of {plural(matching.length, 'file')}. The selection covers all of
          them.
        </Text>
      )}
    </Stack>
  );
};
