/**
 * The columns view of the file preview: one row per column of the collection
 * as its files hold it (a bounded sample of all of them): name, dtype, how
 * many distinct values, a few examples, and which other collections hold the
 * same values (`matches samplesheet.sample · 3/3`). The scan's wildcards come
 * first, marked "from file name". A search box filters by name or value.
 */
import React, { useMemo, useState } from 'react';
import { Alert, Badge, Group, Loader, ScrollArea, Stack, Table, Text, TextInput } from '@mantine/core';
import { Icon } from '@iconify/react';

import type { BuilderColumnInfo } from 'depictio-react-core';

import type { ColumnProfile } from './useColumnProfile';

/** A value shortened for the table; the whole one is its hover. */
const CUT = 28;
const cut = (value: string) => (value.length > CUT ? `${value.slice(0, CUT - 1)}…` : value);

const ColumnRow: React.FC<{ column: BuilderColumnInfo }> = ({ column }) => (
  <Table.Tr data-testid="builder-column-row" data-column={column.name}>
    <Table.Td>
      <Group gap={6} wrap="nowrap">
        <Text size="xs" ff="monospace" fw={600}>
          {column.name}
        </Text>
        {column.from_file_name && (
          <Badge size="xs" variant="light" color="teal" radius="sm" tt="none" fw={500} data-testid="builder-column-from-name">
            from file name
          </Badge>
        )}
      </Group>
    </Table.Td>
    <Table.Td style={{ whiteSpace: 'nowrap', width: 1 }}>
      {/* The full dtype name (String, Int64, Float64): the badge never cuts it. */}
      <Badge
        size="xs"
        variant="light"
        color="gray"
        radius="sm"
        tt="none"
        fw={500}
        maw="none"
        styles={{ label: { overflow: 'visible', textOverflow: 'clip' } }}
        data-testid="builder-column-dtype"
      >
        {column.dtype}
      </Badge>
    </Table.Td>
    <Table.Td>
      <Text size="xs" ta="right" data-testid="builder-column-distinct">
        {column.distinct.toLocaleString()}
        {column.capped ? '+' : ''}
      </Text>
    </Table.Td>
    <Table.Td>
      <Group gap={4} wrap="wrap">
        {column.examples.map((value) => (
          <Badge key={value} size="xs" variant="default" radius="sm" tt="none" fw={400} ff="monospace" title={value}>
            {cut(value)}
          </Badge>
        ))}
      </Group>
    </Table.Td>
    <Table.Td>
      <Group gap={4} wrap="wrap">
        {column.matches.slice(0, 3).map((m) => (
          <Badge
            key={`${m.tag}.${m.field}`}
            size="xs"
            variant="light"
            color={m.matched === m.total ? 'green' : 'yellow'}
            radius="sm"
            tt="none"
            fw={500}
            data-testid="builder-column-match"
            data-target={m.tag}
            data-field={m.field}
            data-matched={m.matched}
            data-total={m.total}
          >
            matches {m.tag}.{m.field} · {m.matched}/{m.total}
          </Badge>
        ))}
        {column.matches.length > 3 && (
          <Text size="xs" c="dimmed">
            +{column.matches.length - 3} more
          </Text>
        )}
      </Group>
    </Table.Td>
  </Table.Tr>
);

export const ColumnsView: React.FC<{ profile: ColumnProfile }> = ({ profile }) => {
  const [query, setQuery] = useState('');
  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return profile.columns;
    return profile.columns.filter(
      (c) => c.name.toLowerCase().includes(needle) || c.values.some((v) => v.toLowerCase().includes(needle)),
    );
  }, [profile.columns, query]);

  if (profile.status === 'loading' && profile.columns.length === 0) {
    return (
      <Group gap="xs" data-testid="builder-columns-loading">
        <Loader size="xs" />
        <Text size="xs" c="dimmed">
          Reading the columns of every matched file...
        </Text>
      </Group>
    );
  }
  if (profile.status === 'error' || profile.problem) {
    return (
      <Alert color="yellow" variant="light" p="xs" icon={<Icon icon="mdi:alert-outline" width={14} />} data-testid="builder-columns-error">
        <Text size="xs">{profile.problem ?? 'The columns could not be read.'}</Text>
      </Alert>
    );
  }
  if (profile.status === 'idle' || profile.columns.length === 0) {
    return (
      <Text size="xs" c="dimmed" data-testid="builder-columns-empty">
        The columns show once the collection matches files.
      </Text>
    );
  }
  return (
    <Stack gap={6} data-testid="builder-columns-view" style={{ opacity: profile.status === 'loading' ? 0.6 : 1 }}>
      <TextInput
        size="xs"
        placeholder="Search a column name or a value"
        value={query}
        onChange={(e) => setQuery(e.currentTarget.value)}
        leftSection={<Icon icon="mdi:magnify" width={14} />}
        data-testid="builder-columns-search"
      />
      <ScrollArea.Autosize mah={320} type="always" scrollbars="xy" offsetScrollbars>
        <Table layout="auto" striped withTableBorder verticalSpacing={3} horizontalSpacing={6} fz="xs">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Column</Table.Th>
              <Table.Th>Type</Table.Th>
              <Table.Th ta="right">Distinct</Table.Th>
              <Table.Th>Examples</Table.Th>
              <Table.Th>Also in</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {shown.map((column) => (
              <ColumnRow key={column.name} column={column} />
            ))}
            {shown.length === 0 && (
              <Table.Tr>
                <Table.Td colSpan={5}>
                  <Text size="xs" c="dimmed">
                    No column or value matches &ldquo;{query}&rdquo;.
                  </Text>
                </Table.Td>
              </Table.Tr>
            )}
          </Table.Tbody>
        </Table>
      </ScrollArea.Autosize>
      <Text size="xs" c="dimmed" data-testid="builder-columns-footer">
        {profile.columns.length} columns, read from a sample of the matched files
        {query.trim() ? ` · ${shown.length} shown` : ''}
      </Text>
    </Stack>
  );
};
