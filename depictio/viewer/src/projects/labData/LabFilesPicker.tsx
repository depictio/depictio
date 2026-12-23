import React, { useMemo, useState } from 'react';
import { Badge, Button, Checkbox, Group, ScrollArea, Stack, Table, Text, TextInput } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { LabFile } from 'depictio-react-core';

import { fileSize } from '../fromRun/fileSize';
import { plural } from '../fromRun/plural';
import { fileKind } from './format';
import { EmptyNote, LightIcon, fileLook } from './LabIcons';

const SHOWN = 200;

/** Choose files among the listed ones: by kind, by name, or one by one. */
export const LabFilesPicker: React.FC<{
  files: LabFile[];
  selected: ReadonlySet<string>;
  onChange: (selected: Set<string>) => void;
  /** Files above it cannot be copied. */
  maxFileBytes: number;
}> = ({ files, selected, onChange, maxFileBytes }) => {
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState<string | null>(null);

  const kinds = useMemo(() => {
    const counts = new Map<string, number>();
    for (const file of files) counts.set(fileKind(file.path), (counts.get(fileKind(file.path)) ?? 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1]);
  }, [files]);

  const matching = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return files.filter(
      (file) =>
        (!kind || fileKind(file.path) === kind) &&
        (!needle ||
          file.path.toLowerCase().includes(needle) ||
          file.datasets.some((name) => name.toLowerCase().includes(needle))),
    );
  }, [files, kind, search]);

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

  return (
    <Stack gap="sm">
      <TextInput
        placeholder="Search a file or a dataset"
        aria-label="Search a file or a dataset"
        leftSection={<Icon icon="mdi:magnify" width={18} />}
        value={search}
        onChange={(event) => setSearch(event.currentTarget.value)}
      />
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
      <ScrollArea.Autosize mah="calc(100dvh - 520px)" mih={220}>
        <Table highlightOnHover verticalSpacing={6} stickyHeader>
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={36} />
              <Table.Th>File</Table.Th>
              <Table.Th>Dataset</Table.Th>
              <Table.Th ta="right">Size</Table.Th>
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
                <Table.Td>
                  <Group gap="xs" wrap="nowrap">
                    <LightIcon {...fileLook(file.path)} size="sm" width={11} />
                    <Text size="sm" style={{ overflowWrap: 'anywhere' }}>
                      {file.path}
                    </Text>
                  </Group>
                </Table.Td>
                <Table.Td>
                  <Text size="sm" c="dimmed">
                    {file.datasets.join(', ')}
                  </Text>
                </Table.Td>
                <Table.Td ta="right" style={{ whiteSpace: 'nowrap' }}>
                  {tooLarge(file) ? (
                    <Badge color="orange" variant="light" tt="none">
                      {fileSize(file.size)}: too large
                    </Badge>
                  ) : (
                    <Text size="sm">{fileSize(file.size) ?? 'unknown'}</Text>
                  )}
                </Table.Td>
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
