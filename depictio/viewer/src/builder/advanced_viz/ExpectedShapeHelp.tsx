/**
 * "What shape should my table have?" for the kinds whose input is not obvious
 * from a column role: a Sankey reads steps as columns, a heatmap reads either a
 * matrix or a long list of pairs.
 *
 * Shows the kind's one-line summary, why the bound table may not fit (the
 * suggestion engine's reasons, in words), and for each example a small preview
 * with a button that downloads it as CSV. The CSV is generated here from the
 * descriptor's rows (`exampleCsv`), so the file and the preview cannot differ.
 */
import React from 'react';
import { Alert, Button, Group, Paper, Stack, Table, Text } from '@mantine/core';
import { Icon } from '@iconify/react';
import type { KindExampleTable, KindExpectedShape } from 'depictio-react-core';

import { exampleCsv } from './kindPicker';

/** Rows shown in an example's preview; the downloaded file holds them all. */
const PREVIEW_ROWS = 4;

/** Save `example` as a CSV file through a transient link. */
export function downloadExampleCsv(example: KindExampleTable): void {
  const blob = new Blob([exampleCsv(example)], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = example.filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

const ExampleCard: React.FC<{ example: KindExampleTable }> = ({ example }) => (
  <Paper withBorder p="xs" radius="md" data-testid={`shape-example-${example.id}`}>
    <Stack gap={6}>
      <Group justify="space-between" wrap="nowrap" align="flex-start">
        <div style={{ minWidth: 0 }}>
          <Text size="sm" fw={600}>
            {example.label}
          </Text>
          <Text size="xs" c="dimmed">
            {example.description}
          </Text>
        </div>
        <Button
          size="compact-xs"
          variant="light"
          leftSection={<Icon icon="tabler:download" width={14} height={14} />}
          onClick={() => downloadExampleCsv(example)}
          data-testid={`shape-example-download-${example.id}`}
          style={{ flexShrink: 0 }}
        >
          Example CSV
        </Button>
      </Group>
      <div style={{ overflowX: 'auto' }}>
        <Table withTableBorder withColumnBorders fz="xs" layout="auto">
          <Table.Thead>
            <Table.Tr>
              {example.header.slice(0, 6).map((h) => (
                <Table.Th key={h} style={{ whiteSpace: 'nowrap' }}>
                  {h}
                </Table.Th>
              ))}
              {example.header.length > 6 ? <Table.Th>…</Table.Th> : null}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {example.rows.slice(0, PREVIEW_ROWS).map((row, i) => (
              <Table.Tr key={i}>
                {row.slice(0, 6).map((cell, j) => (
                  <Table.Td key={j} style={{ whiteSpace: 'nowrap' }}>
                    {cell}
                  </Table.Td>
                ))}
                {row.length > 6 ? <Table.Td>…</Table.Td> : null}
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </div>
      {example.rows.length > PREVIEW_ROWS ? (
        <Text size="xs" c="dimmed">
          First {PREVIEW_ROWS} of {example.rows.length} lines.
        </Text>
      ) : null}
    </Stack>
  </Paper>
);

const ExpectedShapeHelp: React.FC<{
  label: string;
  shape: KindExpectedShape;
  /** Why the bound table does not fit this kind (empty when it does). */
  whyNot?: string[];
}> = ({ label, shape, whyNot = [] }) => (
  <Stack gap="xs" data-testid="expected-shape-help">
    <Text fw={600} size="sm">
      What {label} expects
    </Text>
    <Text size="xs" c="dimmed">
      {shape.summary}
    </Text>
    {whyNot.length > 0 ? (
      <Alert color="orange" variant="light" title="Why this table may not fit">
        <ul style={{ margin: 0, paddingLeft: 16 }}>
          {whyNot.map((line) => (
            <li key={line}>
              <Text size="xs">{line}</Text>
            </li>
          ))}
        </ul>
      </Alert>
    ) : null}
    {shape.examples.map((example) => (
      <ExampleCard key={example.id} example={example} />
    ))}
  </Stack>
);

export default ExpectedShapeHelp;
