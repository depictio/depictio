/**
 * Live preview for the Text builder. Renders the canonical TextRenderer so
 * what the user sees here matches what the viewer/editor will render after
 * save — no data fetching needed.
 */
import React, { useEffect, useState } from 'react';
import { Code, Divider, Group, Stack, Text } from '@mantine/core';
import {
  bulkComputeCards,
  CategoryColorsContext,
  fetchDashboard,
  listTextVariables,
  TextRenderer,
} from 'depictio-react-core';
import type { DashboardSummary, StoredMetadata, TextValueSpec } from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import PreviewPanel from '../shared/PreviewPanel';
import PreviewTabLinks from '../shared/PreviewTabLinks';

const TextPreview: React.FC<{ tabs: DashboardSummary[] }> = ({ tabs }) => {
  const config = useBuilderStore((s) => s.config) as {
    title?: string;
    order?: number | string;
    alignment?: string;
    vertical_alignment?: string;
    body?: string;
    surface?: StoredMetadata['surface'];
    accent?: string;
    values?: Record<string, TextValueSpec> | null;
  };
  const componentId = useBuilderStore((s) => s.componentId);
  const dashboardId = useBuilderStore((s) => s.dashboardId);
  const mode = useBuilderStore((s) => s.mode);
  const dashboardFilters = useBuilderStore((s) => s.dashboardFilters);

  // A saved component's values come from the same bulk-compute call the
  // dashboard's text tile makes, under the filters the editor holds. A new
  // component has nothing saved to compute, so it keeps the name chips.
  const saved = mode === 'edit' && !!dashboardId && !!componentId;
  const [live, setLive] = useState<Record<string, unknown> | null>(null);
  const [loading, setLoading] = useState(false);
  // The dashboard's pinned colours, for a `{{legend:column}}` key: the viewer
  // provides them from the dashboard document, so the builder does the same.
  const [colorSource, setColorSource] = useState<Awaited<ReturnType<typeof fetchDashboard>> | null>(null);
  useEffect(() => {
    if (!saved || !dashboardId) return;
    let cancelled = false;
    fetchDashboard(dashboardId)
      .then((d) => {
        if (!cancelled) setColorSource(d);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [saved, dashboardId]);
  useEffect(() => {
    if (!saved || !dashboardId || !componentId) return;
    const ctl = new AbortController();
    setLoading(true);
    bulkComputeCards(dashboardId, dashboardFilters, [componentId], undefined, ctl.signal)
      .then((res) => {
        const v = res.values?.[componentId];
        setLive(v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
      })
      .catch(() => {
        if (!ctl.signal.aborted) setLive({});
      })
      .finally(() => {
        if (!ctl.signal.aborted) setLoading(false);
      });
    return () => ctl.abort();
  }, [saved, dashboardId, componentId, dashboardFilters]);

  // Synthesize a minimal StoredMetadata for the renderer. wf_id / dc_id are
  // intentionally omitted — text components don't need data binding.
  const fakeMetadata: StoredMetadata = {
    index: componentId ?? 'preview',
    component_type: 'text',
    title: config.title ?? '',
    order:
      typeof config.order === 'number'
        ? config.order
        : config.order
          ? Number(config.order)
          : 1,
    alignment: config.alignment ?? 'left',
    vertical_alignment: config.vertical_alignment ?? 'center',
    body: config.body ?? '',
    surface: config.surface ?? 'none',
    accent: config.accent,
    values: config.values ?? undefined,
  };
  const variables = saved ? listTextVariables(config, live) : [];

  return (
    <CategoryColorsContext.Provider value={colorSource}>
    <PreviewPanel minHeight={200}>
      {/* With the tab family, `tab:` accents, tab links and tab tiles render
          as they will on the dashboard instead of as plain text. */}
      <PreviewTabLinks tabs={tabs}>
        {/* A saved component shows its computed values; a new one has none to
            compute, so each shows as its name. */}
        <TextRenderer
          metadata={fakeMetadata}
          placeholder
          valueChips={!saved}
          liveValues={saved ? live : undefined}
          liveLoading={loading}
        />
      </PreviewTabLinks>
      {variables.length > 0 ? (
        <Stack gap={6} mt="md" data-testid="text-variables">
          <Divider label="Variables" labelPosition="left" />
          {variables.map((v) => (
            <Group key={v.key} gap={8} wrap="nowrap" align="baseline">
              <Code>{`{{${v.key}}}`}</Code>
              <Text size="xs" c="dimmed" truncate style={{ flex: 1 }}>
                {v.definition}
              </Text>
              {v.kind === 'legend' ? null : (
                <Text size="sm" fw={600}>
                  {v.value}
                </Text>
              )}
            </Group>
          ))}
        </Stack>
      ) : null}
    </PreviewPanel>
    </CategoryColorsContext.Provider>
  );
};

export default TextPreview;
