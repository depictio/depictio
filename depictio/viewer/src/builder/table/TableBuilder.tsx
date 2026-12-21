/**
 * Table builder. Mirrors design_table() in
 * depictio/dash/modules/table_component/frontend.py — the Dash version has no
 * form fields and renders the table directly. Here we expose only minimal
 * display options plus an optional column-visibility editor, both tucked into
 * collapsible sections so the live preview is the focal point.
 *
 * cols_json shape mirrors AG Grid column configs validated by
 * depictio/models/validation/ag_grid.py.
 */
import React, { useEffect, useMemo } from 'react';
import { Checkbox, NumberInput, ScrollArea, Stack, Table } from '@mantine/core';
import { useBuilderStore } from '../store/useBuilderStore';
import CrossFilterSection from '../shared/CrossFilterSection';
import DesignShell from '../shared/DesignShell';
import { BuilderSection, BuilderSections, SwitchField } from '../shared/BuilderSections';
import DescriptionSection from '../shared/DescriptionSection';
import PlacementSection from '../shared/PlacementSection';
import TablePreview from './TablePreview';
import TableFormatSection from './TableFormatSection';

type ColCfg = { hide?: boolean; pinned?: 'left' | 'right' | null };

const TableBuilder: React.FC = () => {
  const cols = useBuilderStore((s) => s.cols);
  const config = useBuilderStore((s) => s.config) as {
    cols_json?: Record<string, ColCfg>;
    striped?: boolean;
    compact?: boolean;
    export_csv?: boolean;
    page_size?: number;
    row_selection_enabled?: boolean;
    row_selection_column?: string;
  };
  const patchConfig = useBuilderStore((s) => s.patchConfig);

  // Initialize cols_json with all visible by default if not yet populated.
  useEffect(() => {
    if (!config.cols_json && cols.length) {
      const initial: Record<string, ColCfg> = {};
      for (const c of cols) initial[c.name] = { hide: false };
      patchConfig({
        cols_json: initial,
        striped: true,
        compact: false,
        export_csv: true,
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cols.length]);

  const colsJson = config.cols_json || {};
  const visibleCount = useMemo(
    () =>
      cols.filter((c) => (colsJson[c.name]?.hide ?? false) !== true).length,
    [cols, colsJson],
  );

  const form = (
    <BuilderSections builder="table" required={[]}>
      <BuilderSection
        value="display"
        icon="mdi:table-cog"
        title="Display options"
        subtitle="Row striping, density, CSV export and page size"
      >
        <Stack gap="md">
          <SwitchField
            label="Striped rows"
            description="Alternate row shading, easier to follow across wide tables."
            checked={config.striped ?? true}
            onChange={(checked) => patchConfig({ striped: checked })}
          />
          <SwitchField
            label="Compact rows"
            description="Tighter rows, more of them on screen."
            checked={config.compact ?? false}
            onChange={(checked) => patchConfig({ compact: checked })}
          />
          <SwitchField
            label="CSV export"
            description="Lets viewers download the table as CSV."
            checked={config.export_csv ?? true}
            onChange={(checked) => patchConfig({ export_csv: checked })}
          />
          <NumberInput
            label="Rows per page"
            description="Server-paged; larger pages fetch more rows per request"
            min={1}
            max={500}
            clampBehavior="strict"
            value={config.page_size ?? 100}
            onChange={(v) =>
              patchConfig({ page_size: typeof v === 'number' ? v : 100 })
            }
          />
        </Stack>
      </BuilderSection>

      <BuilderSection
        value="columns"
        icon="mdi:table-column"
        title={`Columns visibility (${visibleCount}/${cols.length} visible)`}
        subtitle="Which of the data collection's columns the table shows"
      >
        <ScrollArea h={320} type="auto" offsetScrollbars>
          <Table withTableBorder withColumnBorders verticalSpacing={4}>
            <Table.Thead>
              <Table.Tr>
                <Table.Th w={120}>Visible</Table.Th>
                <Table.Th>Column</Table.Th>
                <Table.Th>Type</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {cols.map((c) => {
                const cfg = colsJson[c.name] ?? { hide: false };
                return (
                  <Table.Tr key={c.name}>
                    <Table.Td>
                      <Checkbox
                        checked={!cfg.hide}
                        onChange={(e) => {
                          const next = {
                            ...colsJson,
                            [c.name]: {
                              ...cfg,
                              hide: !e.currentTarget.checked,
                            },
                          };
                          patchConfig({ cols_json: next });
                        }}
                      />
                    </Table.Td>
                    <Table.Td>{c.name}</Table.Td>
                    <Table.Td>{c.type}</Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        </ScrollArea>
      </BuilderSection>

      <BuilderSection
        value="formatting"
        icon="mdi:format-color-fill"
        title="Formatting"
        subtitle="Data bars, colour scale, rules and a pinned summary row"
      >
        <TableFormatSection />
      </BuilderSection>

      <CrossFilterSection
        enabled={Boolean(config.row_selection_enabled)}
        onEnabledChange={(checked) =>
          patchConfig({ row_selection_enabled: checked })
        }
        column={config.row_selection_column}
        onColumnChange={(name) =>
          patchConfig({ row_selection_column: name })
        }
        columnLabel="Row column"
        columnDescription="Column to extract from selected rows"
      />

      <DescriptionSection />
      <PlacementSection />
    </BuilderSections>
  );

  return <DesignShell formSlot={form} previewSlot={<TablePreview />} />;
};

export default TableBuilder;
