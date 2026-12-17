/**
 * Catalog gallery: every tool's outputs, in three views.
 *
 * `split` (the default) is a two-pane browser — tool/output rail on the left, the
 * selected output rendering live on the right. It is the default because this is a
 * catalogue of *visualisations*, and the list views show none: they are text and
 * badges until you click through, so the page never answered its own question
 * ("what does this look like?") without a navigation. The split view answers it on
 * load. `cards` and `table` remain for scanning the whole catalogue at once.
 *
 * Component-type + kind badges, a has-fixture chip, clickable EDAM tags. Search +
 * filters are client-side over the embedded metadata; the type/kind filter and
 * search reach inside `advanced_viz` to the kind (e.g. volcano). Styling mirrors
 * the Depictio viewer (Card/ThemeIcon, Mantine tokens — no hex chrome).
 */
import React, { useMemo, useState } from 'react';
import {
  ActionIcon,
  Anchor,
  Badge,
  Box,
  Button,
  Card,
  Collapse,
  Divider,
  Group,
  Input,
  MultiSelect,
  Paper,
  Pill,
  ScrollArea,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  ThemeIcon,
  Title,
  Tooltip,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import { Columns2, LayoutGrid, PanelLeftClose, PanelLeftOpen, Table2 } from 'lucide-react';
import {
  CATALOG_ACCENT,
  IdentityLink,
  TypeBadge,
  CATEGORIES,
  CategoryTag,
  categoryOf,
  lastSeg,
  logoFor,
  metaFor,
  useCatalogPaper,
} from './shared';
import type { OutputEntry, ToolEntry } from './shared';
import OutputView from './OutputView';
import CatalogHeader from './CatalogHeader';
import ReleaseBar from './ReleaseBar';
import { isPipeline, isWordmark, logoFor as toolLogo, ToolMark } from './toolMarks';

type ViewMode = 'tools' | 'split' | 'table';
type SortCol = 'tool' | 'output' | 'fixture';
type SortDir = 'asc' | 'desc';
const ACCENT = CATALOG_ACCENT;

/** Said once under the facets, because the three of them do not count the same
 *  thing: a component type and a visualisation kind belong to a render, a tool
 *  owns outputs. */
const UNIT_HINT = 'Type and kind counts are renders; tool counts are outputs.';

/** Everything a free-text search should match for one output: its id/description,
 *  mode, recipe, find rule, fixture columns, and every render's variant + bindings
 *  (so searching a column like "CHROM" or a kind like "volcano" finds it). */
const searchBlob = (tool: ToolEntry, e: OutputEntry): string => {
  const o = e.output;
  const parts: string[] = [tool.id, tool.name, categoryOf(tool).label, o.id, o.description || '', o.mode || '', o.recipe || ''];
  if (o.find) parts.push(JSON.stringify(o.find));
  if (o.columns) parts.push(...o.columns);
  for (const r of e.renders) {
    if (r._variant) parts.push(r._variant as string);
    const binds = r._binds as Record<string, string> | undefined;
    if (binds) parts.push(...Object.keys(binds), ...Object.values(binds));
  }
  return parts.join(' ').toLowerCase();
};

/** Component types, and — separately — the `advanced_viz` kinds (volcano,
 *  manhattan…). Kind is ONLY the advanced_viz `_variant`; a figure's plotly mode
 *  ("code"/"box") or a card aggregation is not a "kind" and gets no kind badge. */
const renderTags = (entry: OutputEntry): { types: string[]; kinds: string[] } => {
  const types: string[] = [];
  const kinds: string[] = [];
  for (const r of entry.renders) {
    const t = r.component_type as string;
    if (t && !types.includes(t)) types.push(t);
    if (t === 'advanced_viz') {
      const v = r._variant as string;
      if (v && !kinds.includes(v)) kinds.push(v);
    }
  }
  return { types, kinds };
};

/** Drop the redundant `<tool>_` prefix from an output id within its tool section
 *  (e.g. under "qiime2", `qiime2_alpha_diversity` → `alpha_diversity`). The full id
 *  stays the referenceable handle (tooltip + what `catalog preview <id>` takes). */
const shortId = (toolId: string, outId: string) =>
  outId.startsWith(`${toolId}_`) ? outId.slice(toolId.length + 1) : outId;

const FixtureChip: React.FC<{ has?: string | null }> = ({ has }) => (
  <Badge
    size="xs"
    variant="light"
    color={has ? 'teal' : 'gray'}
    leftSection={<Icon icon={has ? 'mdi:check-circle' : 'mdi:close-circle'} width={11} />}
  >
    {has ? 'fixture' : 'no fixture'}
  </Badge>
);

/** Component-type badges (Figure, Card, Advanced viz…). */
const TypeBadges: React.FC<{ types: string[] }> = ({ types }) => (
  <>
    {types.map((t) => (
      <TypeBadge key={t} type={t} size="xs" />
    ))}
  </>
);

/** Advanced-viz kind badges (volcano, manhattan…) — empty for non-advanced_viz. */
const KindBadges: React.FC<{ kinds: string[] }> = ({ kinds }) =>
  kinds.length ? (
    <>
      {kinds.map((k) => (
        <Badge key={k} size="xs" variant="dot" color="gray">
          {k}
        </Badge>
      ))}
    </>
  ) : (
    <Text size="xs" c="dimmed">
      —
    </Text>
  );

const OpenTitle: React.FC<{ entry: OutputEntry; label: string; onOpen: (id: string) => void }> = ({
  entry,
  label,
  onOpen,
}) => (
  <Tooltip label={entry.output.id} withinPortal openDelay={400}>
    {entry.ok ? (
      <Anchor
        component="button"
        type="button"
        fw={600}
        size="sm"
        ta="left"
        style={{ wordBreak: 'break-word', lineHeight: 1.25 }}
        onClick={() => onOpen(entry.output.id)}
      >
        {label}
      </Anchor>
    ) : (
      <Text fw={600} size="sm" style={{ wordBreak: 'break-word' }}>
        {label}
      </Text>
    )}
  </Tooltip>
);

const OpenButton: React.FC<{ entry: OutputEntry; onOpen: (id: string) => void }> = ({
  entry,
  onOpen,
}) => (
  <Button
    size="xs"
    variant="light"
    rightSection={<Icon icon="mdi:arrow-right" width={14} />}
    disabled={!entry.ok}
    onClick={() => onOpen(entry.output.id)}
    style={{ flexShrink: 0 }}
  >
    Open
  </Button>
);

const ToolNameLink: React.FC<{ tool: ToolEntry; inheritFont?: boolean }> = ({
  tool,
  inheritFont,
}) => {
  const href = tool.nf_core_url || tool.homepage || undefined;
  if (!href)
    return (
      <Text fw={inheritFont ? undefined : 500} size={inheritFont ? undefined : 'sm'} span>
        {tool.name}
      </Text>
    );
  return (
    <Anchor
      href={href}
      target="_blank"
      rel="noreferrer"
      title={href}
      inherit={inheritFont}
      size={inheritFont ? undefined : 'sm'}
      fw={inheritFont ? undefined : 500}
      onClick={(e) => e.stopPropagation()}
    >
      {tool.name}
    </Anchor>
  );
};

const OutputCard: React.FC<{ tool: ToolEntry; entry: OutputEntry; onOpen: (id: string) => void }> = ({
  tool,
  entry,
  onOpen,
}) => {
  const out = entry.output;
  const { types, kinds } = renderTags(entry);
  const meta = metaFor(types[0] || '');
  return (
    <Card
      withBorder
      radius="md"
      shadow="sm"
      padding="md"
      className="cp-card"
      style={{ opacity: entry.ok ? 1 : 0.6 }}
    >
      <Group justify="space-between" wrap="nowrap" align="flex-start" mb={6}>
        <Group gap="sm" wrap="nowrap" align="flex-start" style={{ minWidth: 0, flex: 1 }}>
          <ThemeIcon size={40} radius="md" variant="light" color={meta.color} style={{ flexShrink: 0 }}>
            <Icon icon={meta.icon} width={22} />
          </ThemeIcon>
          <Group gap={6} wrap="wrap" align="baseline" style={{ minWidth: 0 }}>
            <OpenTitle entry={entry} label={shortId(tool.id, out.id)} onOpen={onOpen} />
            {out.mode ? (
              <Badge size="xs" variant="outline" color="gray">
                {out.mode}
              </Badge>
            ) : null}
          </Group>
        </Group>
        <OpenButton entry={entry} onOpen={onOpen} />
      </Group>
      {out.description ? (
        <Text size="xs" c="dimmed" lineClamp={2}>
          {out.description}
        </Text>
      ) : null}
      <Group gap={6} wrap="wrap" mt="xs">
        <TypeBadges types={types} />
        {kinds.map((k) => (
          <Badge key={k} size="xs" variant="dot" color="gray">
            {k}
          </Badge>
        ))}
      </Group>
      <Group gap={6} wrap="wrap" mt={6}>
        <FixtureChip has={out.fixture} />
      </Group>
      {!entry.ok && entry.error ? (
        <Text size="xs" c="red.6" lineClamp={2} mt={6}>
          {entry.error}
        </Text>
      ) : null}
    </Card>
  );
};

/** The module revision beside a tool's name, in the rail and the cards view: the
 *  gallery's one display of it (an output's own versions are its VersionChip). */
const ToolVersion: React.FC<{ version?: string | null }> = ({ version }) =>
  version ? (
    <Text span className="cp-tool-ver" title={`Revision ${version} of this depictio catalog module (not the tool's own version)`}>
      module v{version}
    </Text>
  ) : null;

/** One card per tool: its mark, name, version, counts and the kinds of
 *  component it ships. A click narrows the browser to that tool. Pipeline
 *  entries come after the tools, in their own group. */
const ToolGrid: React.FC<{ groups: { tool: ToolEntry; entries: OutputEntry[] }[]; onPick: (id: string) => void }> = ({
  groups,
  onPick,
}) => {
  const card = ({ tool, entries }: { tool: ToolEntry; entries: OutputEntry[] }) => {
    const types = [...new Set(entries.flatMap((e) => e.renders.map((r) => String(r.component_type))))];
    const renders = entries.reduce((n, e) => n + e.renders.length, 0);
    const logo = toolLogo(tool);
    return (
      <Card
        key={tool.id}
        withBorder
        radius="md"
        shadow="sm"
        padding="md"
        className="cp-card cp-tool-card"
        style={{ textAlign: 'left' }}
        component="button"
        type="button"
        onClick={() => onPick(tool.id)}
      >
        <Group justify="space-between" wrap="nowrap" align="flex-start" gap="sm">
          <Group gap="sm" wrap="nowrap" align="center" style={{ minWidth: 0 }}>
            <ToolMark tool={tool} size={logo && isPipeline(tool) ? 30 : 36} />
            {!(logo && isWordmark(tool)) && (
              <Text fw={700} size="sm" truncate>
                {tool.name}
              </Text>
            )}
          </Group>
          <ToolVersion version={tool.version} />
        </Group>
        <Box mt={8}>
          <CategoryTag stage={tool.stage} />
        </Box>
        <Text size="xs" c="dimmed" mt={6} ta="left">
          {entries.length} output{entries.length === 1 ? '' : 's'} · {renders} renders
        </Text>
        {tool.description ? (
          <Text size="xs" lineClamp={2} mt={4} ta="left">
            {tool.description}
          </Text>
        ) : null}
        <Group gap={4} mt={8} wrap="wrap">
          <TypeBadges types={types} />
        </Group>
      </Card>
    );
  };
  const tools = groups.filter((g) => !isPipeline(g.tool));
  const pipelines = groups.filter((g) => isPipeline(g.tool));
  return (
    <Stack gap="lg">
      {tools.length > 0 && <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="md">{tools.map(card)}</SimpleGrid>}
      {pipelines.length > 0 && (
        <div>
          <Text size="xs" fw={700} tt="uppercase" c="dimmed" mb="xs" style={{ letterSpacing: '0.06em' }}>
            nf-core pipeline entries
          </Text>
          <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="md">
            {pipelines.map(card)}
          </SimpleGrid>
        </div>
      )}
    </Stack>
  );
};

const ToolSection: React.FC<{
  tool: ToolEntry;
  entries: OutputEntry[];
  opened: boolean;
  onToggle: (id: string) => void;
  onOpen: (id: string) => void;
}> = ({ tool, entries, opened, onToggle, onOpen }) => (
  <Card withBorder radius="md" padding={0} className="cp-section">
    <Group
      justify="space-between"
      wrap="nowrap"
      gap="sm"
      px="md"
      py="sm"
      style={{ cursor: 'pointer' }}
      onClick={() => onToggle(tool.id)}
    >
      <Group gap="xs" wrap="nowrap" align="center" style={{ minWidth: 0 }}>
        <ActionIcon variant="subtle" color="gray" aria-label={opened ? 'Collapse' : 'Expand'}>
          <Icon
            icon="mdi:chevron-right"
            width={20}
            style={{ transform: opened ? 'rotate(90deg)' : 'none', transition: 'transform 150ms' }}
          />
        </ActionIcon>
        <Title order={4} style={{ lineHeight: 1.1 }}>
          {tool.name}
        </Title>
        <CategoryTag stage={tool.stage} />
        <ToolVersion version={tool.version} />
        <Badge size="sm" variant="light" color="gray" radius="sm">
          {entries.length}
        </Badge>
      </Group>
      {tool.biotools_url ? (
        <Box onClick={(e) => e.stopPropagation()}>
          <IdentityLink
            href={tool.biotools_url}
            icon="mdi:wrench-outline"
            label={`bio.tools: ${lastSeg(tool.biotools_url)}`}
          />
        </Box>
      ) : null}
    </Group>
    <Collapse in={opened}>
      <Divider />
      {/* Sized by the width actually available, not by a viewport breakpoint.
          Mantine's responsive `cols` resolve against the document viewport, and
          in the docs this document IS the iframe — around 700px wide, under the
          `sm` breakpoint — so every card fell back to `base: 1` and drew full
          width however much room the page had. */}
      <Box
        p="md"
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))',
          gap: 'var(--mantine-spacing-md)',
        }}
      >
        {entries.map((e) => (
          <OutputCard key={e.output.id} tool={tool} entry={e} onOpen={onOpen} />
        ))}
      </Box>
    </Collapse>
  </Card>
);

interface FlatRow {
  tool: ToolEntry;
  entry: OutputEntry;
}

const FlatTable: React.FC<{
  groups: { tool: ToolEntry; entries: OutputEntry[] }[];
  onOpen: (id: string) => void;
}> = ({ groups, onOpen }) => {
  const { accentVar } = useCatalogPaper();
  const [sort, setSort] = useState<{ col: SortCol; dir: SortDir } | null>(null);

  const rows: FlatRow[] = groups.flatMap((g) => g.entries.map((entry) => ({ tool: g.tool, entry })));

  let sorted = rows; // default: tool-grouped declaration order
  if (sort) {
    const key = (r: FlatRow): string | number => {
      if (sort.col === 'tool') return r.tool.name.toLowerCase();
      if (sort.col === 'fixture') return r.entry.output.fixture ? 1 : 0;
      return r.entry.output.id.toLowerCase();
    };
    const factor = sort.dir === 'asc' ? 1 : -1;
    sorted = [...rows].sort((a, b) => {
      const ka = key(a);
      const kb = key(b);
      return ka < kb ? -factor : ka > kb ? factor : 0;
    });
  }

  const onSort = (col: SortCol) =>
    setSort((prev) =>
      prev && prev.col === col
        ? { col, dir: prev.dir === 'asc' ? 'desc' : 'asc' }
        : { col, dir: 'asc' },
    );

  const SortTh: React.FC<{ col: SortCol; width: string; children: React.ReactNode }> = ({
    col,
    width,
    children,
  }) => {
    const active = sort?.col === col;
    return (
      <Table.Th style={{ width, cursor: 'pointer', userSelect: 'none' }} onClick={() => onSort(col)}>
        <Group gap={4} wrap="nowrap">
          <span>{children}</span>
          <Icon
            icon={
              active
                ? sort?.dir === 'asc'
                  ? 'mdi:arrow-up'
                  : 'mdi:arrow-down'
                : 'mdi:unfold-more-horizontal'
            }
            width={13}
            color={active ? accentVar : 'var(--mantine-color-dimmed)'}
          />
        </Group>
      </Table.Th>
    );
  };

  return (
    <Card withBorder radius="md" padding={0} className="cp-table">
      <Table.ScrollContainer minWidth={820}>
        <Table highlightOnHover verticalSpacing="sm" horizontalSpacing="md" stickyHeader>
          <Table.Thead>
            <Table.Tr>
              <SortTh col="tool" width="13%">
                Tool
              </SortTh>
              <Table.Th style={{ width: '15%' }}>Category</Table.Th>
              <SortTh col="output" width="20%">
                Output
              </SortTh>
              <Table.Th style={{ width: '22%' }}>Components</Table.Th>
              <Table.Th style={{ width: '14%' }}>Kind</Table.Th>
              <SortTh col="fixture" width="10%">
                Fixture
              </SortTh>
              <Table.Th style={{ width: '8%' }} />
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {sorted.map(({ tool, entry }) => {
              const { types, kinds } = renderTags(entry);
              return (
                <Table.Tr key={entry.output.id} style={{ opacity: entry.ok ? 1 : 0.6 }}>
                  <Table.Td>
                    <ToolNameLink tool={tool} />
                  </Table.Td>
                  <Table.Td>
                    <CategoryTag stage={tool.stage} />
                  </Table.Td>
                  <Table.Td>
                    <Group gap={6} wrap="wrap" align="baseline">
                      <OpenTitle entry={entry} label={shortId(tool.id, entry.output.id)} onOpen={onOpen} />
                      {entry.output.mode ? (
                        <Badge size="xs" variant="outline" color="gray">
                          {entry.output.mode}
                        </Badge>
                      ) : null}
                    </Group>
                  </Table.Td>
                  <Table.Td>
                    <Group gap={6} wrap="wrap">
                      <TypeBadges types={types} />
                    </Group>
                  </Table.Td>
                  <Table.Td>
                    <Group gap={6} wrap="wrap">
                      <KindBadges kinds={kinds} />
                    </Group>
                  </Table.Td>
                  <Table.Td>
                    <FixtureChip has={entry.output.fixture} />
                  </Table.Td>
                  <Table.Td>
                    <OpenButton entry={entry} onOpen={onOpen} />
                  </Table.Td>
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
    </Card>
  );
};

/** One output as a row in the split browser's left rail: the short id, then the
 *  component types it renders as and any advanced-viz kinds. Deliberately terser
 *  than the card — the rail is a navigation surface, the pane carries the detail. */
const RailRow: React.FC<{
  toolId: string;
  entry: OutputEntry;
  selected: boolean;
  onClick: () => void;
}> = ({ toolId, entry, selected, onClick }) => {
  const { types, kinds } = renderTags(entry);
  const { paper } = useCatalogPaper();
  return (
    <Box
      component="button"
      type="button"
      onClick={onClick}
      px="sm"
      py={6}
      className="cp-row"
      data-selected={selected || undefined}
      aria-current={selected ? 'true' : undefined}
      style={{
        display: 'block',
        width: '100%',
        textAlign: 'left',
        border: 'none',
        cursor: 'pointer',
        // Paper draws the row from catalog-paper.css: a rounded row, the open
        // one an accent wash.
        ...(paper
          ? {}
          : {
              background: selected ? 'var(--mantine-color-default-hover)' : 'transparent',
              borderLeft: `2px solid ${selected ? `var(--mantine-color-${ACCENT}-6)` : 'transparent'}`,
            }),
      }}
    >
      <Text
        size="sm"
        fw={selected ? 600 : 400}
        lineClamp={1}
        c={selected && !paper ? ACCENT : undefined}
        className="cp-row-title"
      >
        {entry.output.name || shortId(toolId, entry.output.id)}
      </Text>
      <Group gap={4} mt={2} wrap="wrap">
        {types.map((t) => (
          <Box
            key={t}
            w={6}
            h={6}
            style={{ borderRadius: '50%', background: metaFor(t).color, flexShrink: 0 }}
          />
        ))}
        {kinds.map((k) => (
          <Text key={k} size="10px" c="dimmed" style={{ lineHeight: 1.4 }}>
            {k}
          </Text>
        ))}
        {entry.output.output_version &&
        entry.output.output_version === entry.output.module_version ? (
          <Text
            span
            className="cp-row-changed"
            title={`Changed in this module revision, ${entry.output.output_version}`}
          >
            changed in {entry.output.output_version}
          </Text>
        ) : null}
      </Group>
    </Box>
  );
};

/** The split browser's left rail: filters on top, then one collapsible section
 *  per tool. Scrolls on its own so the pane beside it keeps its own position. */
const Rail: React.FC<{
  groups: { tool: ToolEntry; entries: OutputEntry[] }[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  collapsed: Set<string>;
  onToggle: (id: string) => void;
  filters: React.ReactNode;
  width: number;
  onHide: () => void;
}> = ({ groups, selectedId, onSelect, collapsed, onToggle, filters, width, onHide }) => (
  <Box
    className="cp-rail"
    id="cp-rail"
    style={{
      width,
      flexShrink: 0,
      display: 'flex',
      flexDirection: 'column',
      minHeight: 0,
      borderRight: '1px solid var(--mantine-color-default-border)',
    }}
  >
    <Box
      px="sm"
      py="sm"
      className="cp-rail-head"
      style={{ borderBottom: '1px solid var(--mantine-color-default-border)', flexShrink: 0 }}
    >
      <Group gap={6} wrap="nowrap" align="flex-start">
        <Box style={{ flex: 1, minWidth: 0 }}>{filters}</Box>
        <Tooltip label="Hide the list" withArrow openDelay={300}>
          <ActionIcon
            variant="subtle"
            color="gray"
            size={36}
            radius="md"
            className="cp-rail-hide"
            onClick={onHide}
            aria-label="Hide the list"
            aria-controls="cp-rail"
            aria-expanded
          >
            <PanelLeftClose size={18} strokeWidth={1.8} />
          </ActionIcon>
        </Tooltip>
      </Group>
    </Box>
    {/* Native overflow, not Mantine's ScrollArea: this document is embedded in a
        fixed-height iframe on the docs site, where a custom-scrollbar container
        has previously failed to take the wheel. */}
    <Box className="cp-rail-list" style={{ flex: 1, minHeight: 0, overflowY: 'auto' }}>
      {groups.length === 0 ? (
        <Text size="sm" c="dimmed" ta="center" py="xl">
          No outputs match your filters.
        </Text>
      ) : (
        groups.map((g) => {
          const opened = !collapsed.has(g.tool.id);
          return (
            <Box
              key={g.tool.id}
              className="cp-tool"
              style={{ borderBottom: '1px solid var(--mantine-color-default-border)' }}
            >
              <Box
                component="button"
                type="button"
                onClick={() => onToggle(g.tool.id)}
                px="sm"
                py={8}
                className="cp-tool-head"
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 6,
                  width: '100%',
                  border: 'none',
                  background: 'transparent',
                  cursor: 'pointer',
                }}
              >
                <Icon
                  icon={opened ? 'mdi:chevron-down' : 'mdi:chevron-right'}
                  width={15}
                  color="var(--mantine-color-dimmed)"
                />
                <Text size="sm" fw={700} lineClamp={1} style={{ flex: 1, textAlign: 'left' }}>
                  {g.tool.name}
                </Text>
                <CategoryTag stage={g.tool.stage} compact />
                <ToolVersion version={g.tool.version} />
                <Badge size="xs" variant="light" color="gray" circle className="gp-tag-plain cp-count">
                  {g.entries.length}
                </Badge>
              </Box>
              <Collapse in={opened}>
                <Box pb={4}>
                  {g.entries.map((e) => (
                    <RailRow
                      key={e.output.id}
                      toolId={g.tool.id}
                      entry={e}
                      selected={e.output.id === selectedId}
                      onClick={() => onSelect(e.output.id)}
                    />
                  ))}
                </Box>
              </Collapse>
            </Box>
          );
        })
      )}
    </Box>
  </Box>
);

/** The rail's width and whether it shows, kept in this browser across visits. */
const RAIL_KEY = 'depictio-catalog-rail';
const RAIL_MIN = 220;
const RAIL_MAX = 560;
const RAIL_DEFAULT = 320;
const clampRail = (w: number) => Math.min(RAIL_MAX, Math.max(RAIL_MIN, Math.round(w)));

function readRail(): { width: number; hidden: boolean } {
  try {
    const v = JSON.parse(localStorage.getItem(RAIL_KEY) || '{}');
    return {
      width: typeof v.width === 'number' ? clampRail(v.width) : RAIL_DEFAULT,
      hidden: v.hidden === true,
    };
  } catch {
    return { width: RAIL_DEFAULT, hidden: false };
  }
}

function useRail() {
  const [state, setState] = useState(readRail);
  React.useEffect(() => {
    try {
      localStorage.setItem(RAIL_KEY, JSON.stringify(state));
    } catch {
      /* storage blocked: the rail still works for this visit */
    }
  }, [state]);
  return {
    ...state,
    setWidth: (width: number) => setState((s) => ({ ...s, width: clampRail(width) })),
    setHidden: (hidden: boolean) => setState((s) => ({ ...s, hidden })),
  };
}

/** The handle between the rail and the pane: drag it, or focus it and use the
 *  arrow keys (Home/End for the bounds); a double click restores the default. */
const RailResizer: React.FC<{ width: number; onWidth: (w: number) => void }> = ({
  width,
  onWidth,
}) => {
  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = width;
    const el = e.currentTarget;
    el.setPointerCapture(e.pointerId);
    el.dataset.dragging = '';
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    const move = (ev: PointerEvent) => onWidth(startW + ev.clientX - startX);
    const up = () => {
      delete el.dataset.dragging;
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerup', up);
      el.removeEventListener('pointercancel', up);
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerup', up);
    el.addEventListener('pointercancel', up);
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    const step = e.shiftKey ? 64 : 16;
    if (e.key === 'ArrowLeft') onWidth(width - step);
    else if (e.key === 'ArrowRight') onWidth(width + step);
    else if (e.key === 'Home') onWidth(RAIL_MIN);
    else if (e.key === 'End') onWidth(RAIL_MAX);
    else return;
    e.preventDefault();
  };
  return (
    <div
      className="cp-resizer"
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the list"
      aria-controls="cp-rail"
      aria-valuemin={RAIL_MIN}
      aria-valuemax={RAIL_MAX}
      aria-valuenow={width}
      tabIndex={0}
      onPointerDown={onPointerDown}
      onKeyDown={onKeyDown}
      onDoubleClick={() => onWidth(RAIL_DEFAULT)}
    />
  );
};

/** The rail folded away: a slim strip that brings it back. */
const RailStrip: React.FC<{ onShow: () => void; count: number }> = ({ onShow, count }) => (
  <Box className="cp-rail-strip">
    <Tooltip label="Show the list" withArrow position="right" openDelay={300}>
      <ActionIcon
        variant="subtle"
        color="gray"
        size={36}
        radius="md"
        onClick={onShow}
        aria-label="Show the list"
        aria-controls="cp-rail"
        aria-expanded={false}
      >
        <PanelLeftOpen size={18} strokeWidth={1.8} />
      </ActionIcon>
    </Tooltip>
    <Text className="cp-rail-strip-label" size="xs" c="dimmed" fw={600}>
      {count} outputs
    </Text>
  </Box>
);

const Gallery: React.FC<{
  tools: ToolEntry[];
  /** Currently open output, or null. Owned by the app shell so the History API
   *  keeps driving it (#output= deep links, back/forward). */
  selected?: string | null;
  onOpen: (id: string | null) => void;
  theme?: string;
  /** Tool ids to pre-filter on (from a `#tool=` deep link). */
  initialToolFilter?: string[];
  /** Back to the site's front page (the rose and "Tools catalog" in the bar). */
  onHome?: () => void;
  /** The shell's part of showing the tool list: drop the open output and the
   *  tool/type/category routes from its state and the URL. */
  onShowTools?: () => void;
  /** Component types to pre-filter on (from a `#type=` link, the front page's cards). */
  initialTypeFilter?: string[];
  initialCategoryFilter?: string[];
}> = ({ tools, selected = null, onOpen, theme, initialToolFilter, onHome, onShowTools, initialTypeFilter, initialCategoryFilter }) => {
  const { paper, tone } = useCatalogPaper();
  const [query, setQuery] = useState('');
  const [typeFilter, setTypeFilter] = useState<string[]>(initialTypeFilter ?? []);
  const [kindFilter, setKindFilter] = useState<string[]>([]);
  const [toolFilter, setToolFilter] = useState<string[]>(initialToolFilter ?? []);
  const [categoryFilter, setCategoryFilter] = useState<string[]>(initialCategoryFilter ?? []);
  const [fixtureOnly, setFixtureOnly] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  // Nothing open: the tool grid. An output named by the URL: the browser.
  const [viewMode, setViewMode] = useState<ViewMode>(selected || initialToolFilter?.length ? 'split' : 'tools');
  // Track collapsed sections (default: all open — a fresh tool shows expanded).
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const rail = useRail();

  // A histogram of the catalog, so the facets convey its shape. Type and kind
  // count RENDERS — they are properties of a render, and one output ships four
  // cards — so the type counts sum to the catalogue's render total and the kind
  // counts to its advanced-viz renders. Tool counts outputs, which is what a
  // tool owns and what the rail's section badges already show. Each facet says
  // which of the two it is; leaving that unsaid is what made the numbers read
  // as arbitrary.
  const { typeOptions, kindOptions, toolOptions } = useMemo(() => {
    const typeCt = new Map<string, number>();
    const kindCt = new Map<string, number>();
    const bump = (m: Map<string, number>, k: string) => m.set(k, (m.get(k) || 0) + 1);
    tools.forEach((t) =>
      t.outputs.forEach((o) =>
        o.renders.forEach((r) => {
          const type = r.component_type as string;
          if (!type) return;
          bump(typeCt, type);
          const variant = r._variant as string;
          if (type === 'advanced_viz' && variant) bump(kindCt, variant);
        }),
      ),
    );
    return {
      typeOptions: [...typeCt].map(([v, n]) => ({ value: v, label: metaFor(v).name, count: n })),
      kindOptions: [...kindCt].map(([v, n]) => ({ value: v, label: `${v} (${n})` })),
      toolOptions: tools.map((t) => ({ value: t.id, label: `${t.name} (${t.outputs.length})` })),
    };
  }, [tools]);

  // Outputs and renders both, everywhere the catalogue states its size. An
  // output is a table of numbers until something draws it, so "137 outputs"
  // undersells a catalogue that ships 547 ready visualisations — and it is the
  // visualisations a reader came to browse.
  const { totalOutputs, totalRenders, noFixtureCount } = useMemo(() => {
    let outputs = 0;
    let renders = 0;
    let noFixture = 0;
    for (const t of tools) {
      for (const o of t.outputs) {
        outputs += 1;
        renders += o.renders.length;
        if (!o.output.fixture) noFixture += 1;
      }
    }
    return { totalOutputs: outputs, totalRenders: renders, noFixtureCount: noFixture };
  }, [tools]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tools
      .filter((t) => toolFilter.length === 0 || toolFilter.includes(t.id))
      .filter((t) => categoryFilter.length === 0 || categoryFilter.includes(categoryOf(t).id))
      .map((t) => {
        const entries = t.outputs.filter((o) => {
          if (fixtureOnly && !o.output.fixture) return false;
          const { types, kinds } = renderTags(o);
          if (typeFilter.length && !typeFilter.some((f) => types.includes(f))) return false;
          if (kindFilter.length && !kindFilter.some((f) => kinds.includes(f))) return false;
          if (q && !searchBlob(t, o).includes(q)) return false;
          return true;
        });
        return { tool: t, entries };
      })
      .filter((g) => g.entries.length > 0);
  }, [tools, query, typeFilter, kindFilter, toolFilter, categoryFilter, fixtureOnly]);

  const hasFilters =
    query.trim() !== '' ||
    typeFilter.length > 0 ||
    kindFilter.length > 0 ||
    toolFilter.length > 0 ||
    categoryFilter.length > 0 ||
    fixtureOnly;
  const clearAll = () => {
    setQuery('');
    setTypeFilter([]);
    setKindFilter([]);
    setToolFilter([]);
    setCategoryFilter([]);
    setFixtureOnly(false);
  };

  /** The "Tools" key of the bar: the tool list, whatever is open. An opened
   *  output, a tool picked from the front page and every filter are dropped,
   *  from the page and from the URL, and the page starts at its top. */
  const showToolList = () => {
    clearAll();
    setViewMode('tools');
    onShowTools?.();
    requestAnimationFrame(() => {
      window.scrollTo(0, 0);
      document
        .querySelectorAll<HTMLElement>('.cp-main, .gp-main, .cp-pane')
        .forEach((el) => {
          el.scrollTop = 0;
        });
    });
  };

  const shown = groups.reduce((n, g) => n + g.entries.length, 0);
  // The renders the facets actually select, not every render the surviving
  // outputs happen to carry: tick "Advanced viz 100" and the line has to read
  // 100, or the chip and the count contradict each other on the same screen.
  // Type and kind both narrow, except when both are set — "cards and volcanoes"
  // is a union, and reading it as an intersection would report zero.
  const shownRenders = useMemo(() => {
    const both = typeFilter.length > 0 && kindFilter.length > 0;
    let n = 0;
    for (const g of groups) {
      for (const e of g.entries) {
        for (const r of e.renders) {
          const type = r.component_type as string;
          const byType = typeFilter.length === 0 || typeFilter.includes(type);
          const byKind =
            kindFilter.length === 0 ||
            (type === 'advanced_viz' && kindFilter.includes(r._variant as string));
          if (both ? byType || byKind : byType && byKind) n += 1;
        }
      }
    }
    return n;
  }, [groups, typeFilter, kindFilter]);
  const shownToolIds = groups.map((g) => g.tool.id);
  const allCollapsed = shownToolIds.length > 0 && shownToolIds.every((id) => collapsed.has(id));

  const toggle = (id: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const expandAll = () => setCollapsed(new Set());
  const collapseAll = () => setCollapsed(new Set(shownToolIds));

  // The pane needs something to show on load: an empty right half is the same
  // "no visualisation on the page" failure the split view exists to fix. The
  // fallback does not touch history, so a #output= deep link still wins and the
  // back/forward buttons keep their meaning.
  const flatEntries = useMemo(() => groups.flatMap((g) => g.entries), [groups]);
  const paneEntry = flatEntries.find((e) => e.output.id === selected) ?? flatEntries[0];
  const paneId = paneEntry?.output.id ?? null;
  const paneToolId = groups.find((g) => g.entries.some((e) => e.output.id === paneId))?.tool.id;

  const activeFilterCount =
    typeFilter.length + kindFilter.length + toolFilter.length + categoryFilter.length + (fixtureOnly ? 1 : 0);

  /** How much of the catalogue is on screen, in one wording used everywhere it
   *  is stated: the rail, the page header, and the top bar's totals. Outputs and
   *  renders always travel together and always in that order, so the two numbers
   *  can be compared between places instead of re-read. */
  const countLine = hasFilters
    ? `${shown} / ${totalOutputs} outputs · ${shownRenders} / ${totalRenders} renders`
    : `${totalOutputs} outputs · ${totalRenders} renders`;

  /** The one filter surface: stacked inside the rail's collapse, and a single
   *  wrapping toolbar row on a page.
   *
   * It used to exist twice and the copies had drifted (Kind and Tool searchable
   * in one, not the other), and both hid every count one click inside a
   * dropdown, so a panel written to "convey the catalog's shape at a glance"
   * conveyed nothing until opened. Component type is a chip row now: six values,
   * counts on their faces, one click to apply. Kind and Tool stay dropdowns
   * because 25 and 37 values are a list, not a shape.
   *
   * The page copy takes `search` so the text field sits in the same row as the
   * dropdowns instead of above them: as a labelled full-width field over two
   * half-page selects it was a form the height of the first tool section, and
   * the catalogue it filters started below the fold.
   *
   * `UNIT_HINT` states the units once for all three facets. A type or a kind is
   * a property of a render, not of an output — one output ships four cards — so
   * those count renders and add up to the catalogue's render total; a tool owns
   * outputs, which is what the section badges show. Leaving that unsaid was the
   * confusing part: six numbers that summed to neither total. */
  const categoryOptions = useMemo(() => {
    const n = new Map<string, number>();
    for (const t of tools) n.set(categoryOf(t).id, (n.get(categoryOf(t).id) ?? 0) + 1);
    return CATEGORIES.filter((c) => n.has(c.id)).map((c) => ({ value: c.id, label: c.label, count: n.get(c.id) ?? 0 }));
  }, [tools]);

  const facetPanel = (layout: 'stack' | 'row', search?: React.ReactNode) => {
    const wide = layout === 'row';
    const selects = (
      <>
        <MultiSelect
          label="Category"
          placeholder={`any of ${categoryOptions.length}`}
          data={categoryOptions}
          value={categoryFilter}
          onChange={setCategoryFilter}
          comboboxProps={{ width: 320, position: 'bottom-start' }}
          renderOption={({ option }) => (
            <CategoryTag stage={option.value} count={categoryOptions.find((c) => c.value === option.value)?.count} />
          )}
          size="xs"
          w={wide ? 210 : undefined}
          searchable
          clearable
        />
        <MultiSelect
          label="Visualisation kind"
          placeholder={`any of ${kindOptions.length}`}
          data={kindOptions}
          value={kindFilter}
          onChange={setKindFilter}
          size="xs"
          w={wide ? 210 : undefined}
          searchable
          clearable
        />
        <MultiSelect
          label="Tool"
          placeholder={`any of ${toolOptions.length}`}
          data={toolOptions}
          value={toolFilter}
          onChange={setToolFilter}
          size="xs"
          w={wide ? 210 : undefined}
          searchable
          clearable
        />
      </>
    );
    const types = (
      <Input.Wrapper label="Component type" size="xs">
        <Group gap={6} h={36} align="center" wrap="nowrap">
          {typeOptions.map((o) => (
            <TypeBadge
              key={o.value}
              type={o.value}
              count={o.count}
              active={typeFilter.includes(o.value)}
              onClick={() =>
                setTypeFilter(
                  typeFilter.includes(o.value) ? typeFilter.filter((x) => x !== o.value) : [...typeFilter, o.value],
                )
              }
            />
          ))}
        </Group>
      </Input.Wrapper>
    );
    // Only offered when it can remove something. Every bundled output has a
    // fixture today, so an always-inert switch is one more control to read
    // past; a new output that ships without one brings it back.
    const fixture =
      noFixtureCount > 0 ? (
        <Switch
          size="xs"
          label="Has a fixture"
          description={`${noFixtureCount} without`}
          checked={fixtureOnly}
          onChange={(e) => setFixtureOnly(e.currentTarget.checked)}
        />
      ) : null;
    const hint = (
      <Text size="xs" c="dimmed">
        {UNIT_HINT}
      </Text>
    );
    if (wide) {
      return (
        <Stack gap={8}>
          <Group gap="md" align="flex-end" wrap="wrap">
            {search}
            {selects}
            {types}
            {fixture}
          </Group>
          {hint}
        </Stack>
      );
    }
    return (
      <Stack gap="sm">
        {types}
        {selects}
        {fixture}
        {hint}
      </Stack>
    );
  };

  const railFilters = (
    <Stack gap={6}>
      <TextInput
        placeholder="Search tool, output or kind…"
        leftSection={<Icon icon="mdi:magnify" width={16} />}
        value={query}
        onChange={(e) => setQuery(e.currentTarget.value)}
        size="xs"
      />
      <Group justify="space-between" wrap="nowrap" gap={6}>
        {/* Opens in place rather than in a popover. The rail is 300px inside a
            fixed-height iframe, and a dropdown wide enough to hold the facets
            covered the list it filters and ran off the bottom of the document. */}
        <Button
          size="compact-xs"
          variant={activeFilterCount ? 'light' : 'subtle'}
          color={activeFilterCount ? tone : 'gray'}
          leftSection={<Icon icon="mdi:filter-variant" width={14} />}
          rightSection={
            <Icon icon={filtersOpen ? 'mdi:chevron-up' : 'mdi:chevron-down'} width={14} />
          }
          onClick={() => setFiltersOpen((v) => !v)}
        >
          {activeFilterCount ? `Filters (${activeFilterCount})` : 'Filters'}
        </Button>
        {hasFilters ? (
          <Button size="compact-xs" variant="subtle" color="gray" onClick={clearAll}>
            Clear
          </Button>
        ) : null}
      </Group>
      <Text size="xs" c="dimmed">
        {countLine}
      </Text>
      <Collapse in={filtersOpen}>
        <Box pt={6} pb={4}>
          {facetPanel('stack')}
        </Box>
      </Collapse>
    </Stack>
  );

  const viewIcon = (mdi: string, Lucide: typeof Columns2) =>
    paper ? <Lucide size={15} strokeWidth={1.8} /> : <Icon icon={mdi} width={15} />;

  const viewControl = (
    <SegmentedControl
      size="xs"
      className="cp-views"
      value={viewMode}
      onChange={(v) => (v === 'tools' ? showToolList() : setViewMode(v as ViewMode))}
      data={[
        {
          value: 'tools',
          label: (
            // Also on a click of the key already pressed: "Tools" while the
            // tool list shows a filter is still a way back to the whole list.
            <Group gap={6} wrap="nowrap" onClick={viewMode === 'tools' ? showToolList : undefined}>
              {viewIcon('mdi:view-grid-outline', LayoutGrid)}
              <span>Tools</span>
            </Group>
          ),
        },
        {
          value: 'split',
          label: (
            <Group gap={6} wrap="nowrap">
              {viewIcon('mdi:view-split-vertical', Columns2)}
              <span>Browse</span>
            </Group>
          ),
        },
        {
          value: 'table',
          label: (
            <Group gap={6} wrap="nowrap">
              {viewIcon('mdi:table', Table2)}
              <span>Table</span>
            </Group>
          ),
        },
      ]}
    />
  );

  /* One compact bar, and the page's only branding.
   *
   * What it replaced repeated the logo and title of the docs hero directly above
   * the iframe, under a third name again ("Depictio Modules" where the page, the
   * nav and the app all say catalog), and it laid a nowrap row of hero text,
   * a count badge and a full-width button across a viewport it did not fit: at
   * iframe width both the badge and the button clipped mid-word. Here the two
   * right-hand groups never shrink and the title is what gives way. */

  /* Paper: depictio's Paper bar, as Tool Studio draws it (CatalogHeader): the
   * rose, "Tools catalog" with the totals after it, the view switch, the
   * credit and the icon keys (Tool Studio, docs, source). */
  const paperTopBar = (
    <CatalogHeader
      onHome={onHome ?? showToolList}
      context={`${tools.length} tools · ${totalOutputs} outputs · ${totalRenders} renders`}
      extras={
        <>
          <ReleaseBar />
          {viewControl}
        </>
      }
    />
  );

  const classicTopBar = (
    <Group
      h={48}
      px="md"
      justify="space-between"
      wrap="nowrap"
      gap="md"
      style={{
        borderBottom: '1px solid var(--mantine-color-default-border)',
        flexShrink: 0,
      }}
    >
      <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
        <img
          src={logoFor(theme)}
          alt="Depictio"
          style={{ height: 20, width: 'auto', flexShrink: 0 }}
        />
        <Text fw={700} size="sm" style={{ whiteSpace: 'nowrap' }}>
          Tools Catalog
        </Text>
        <Text size="xs" c="dimmed" lineClamp={1}>
          · {tools.length} tools · {totalOutputs} outputs · {totalRenders} renders
        </Text>
      </Group>
      <Group gap="xs" wrap="nowrap" style={{ flexShrink: 0 }}>
        <ReleaseBar />
        {viewControl}
        {/* Tool Studio — the no-backend web app to author a new tool entry.
            Hosted on GitHub Pages from the depictio-tool-studio showcase repo. */}
        <Button
          component="a"
          href="https://depictio.github.io/depictio-tool-studio/"
          target="_blank"
          rel="noreferrer"
          size="xs"
          variant="light"
          color={ACCENT}
          leftSection={<Icon icon="mdi:plus-box-outline" width={16} />}
          visibleFrom="md"
        >
          Contribute a tool
        </Button>
        <Tooltip label="Contribute a tool">
          <ActionIcon
            component="a"
            href="https://depictio.github.io/depictio-tool-studio/"
            target="_blank"
            rel="noreferrer"
            variant="light"
            color={ACCENT}
            hiddenFrom="md"
          >
            <Icon icon="mdi:plus-box-outline" width={16} />
          </ActionIcon>
        </Tooltip>
      </Group>
    </Group>
  );

  const topBar = paper ? paperTopBar : classicTopBar;

  // ── Split browser ────────────────────────────────────────────────────────
  if (viewMode === 'split') {
    return (
      <Box
        className={paper ? 'gp-shell cp-shell' : undefined}
        data-view="split"
        style={{
          height: '100vh',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}
      >
        {topBar}
        <Group
          gap={0}
          wrap="nowrap"
          align="stretch"
          className="cp-split"
          style={{ flex: 1, minHeight: 0 }}
        >
          {rail.hidden ? (
            <RailStrip
              onShow={() => rail.setHidden(false)}
              count={groups.reduce((n, g) => n + g.entries.length, 0)}
            />
          ) : (
            <>
              <Rail
                groups={groups}
                selectedId={paneId}
                onSelect={onOpen}
                collapsed={collapsed}
                onToggle={toggle}
                filters={railFilters}
                width={rail.width}
                onHide={() => rail.setHidden(true)}
              />
              <RailResizer width={rail.width} onWidth={rail.setWidth} />
            </>
          )}
          <Box className="cp-pane" style={{ flex: 1, minWidth: 0, minHeight: 0, overflowY: 'auto' }}>
            {paneEntry ? (
              <OutputView
                key={paneEntry.output.id}
                entry={paneEntry}
                theme={theme}
                variant="pane"
                toolId={paneToolId}
                toolStage={tools.find((t) => t.id === paneToolId)?.stage ?? null}
              />
            ) : (
              <Stack align="center" justify="center" h="100%" gap="sm" p="xl">
                <ThemeIcon size={48} radius="xl" variant="light" color="gray">
                  <Icon icon="mdi:filter-remove-outline" width={26} />
                </ThemeIcon>
                <Text c="dimmed">No outputs match your filters.</Text>
                {hasFilters ? (
                  <Button variant="light" color={tone} size="xs" onClick={clearAll}>
                    Clear all filters
                  </Button>
                ) : null}
              </Stack>
            )}
          </Box>
        </Group>
      </Box>
    );
  }

  // ── Page views: an opened output takes the whole document ────────────────
  if (selected) {
    const entry = flatEntries.find((e) => e.output.id === selected)
      ?? tools.flatMap((t) => t.outputs).find((e) => e.output.id === selected);
    if (entry) {
      const owner = tools.find((t) => t.outputs.some((o) => o.output.id === selected));
      return (
        <OutputView
          key={selected}
          entry={entry}
          theme={theme}
          toolId={owner?.id}
          onBack={() => onOpen(null)}
          toolStage={owner?.stage ?? null}
        />
      );
    }
  }

  return (
    <Box className={paper ? 'gp-shell cp-shell' : undefined} data-view={viewMode}>
      {topBar}
      <Box
        p="lg"
        className={paper ? 'gp-main cp-main' : undefined}
        style={paper ? undefined : { maxWidth: 1280, margin: '0 auto' }}
      >
       <Box className={paper ? 'gp-page' : undefined}>
        <Paper
          withBorder
          radius="md"
          p="sm"
          bg={paper ? undefined : 'var(--mantine-color-default-hover)'}
          className="cp-facets"
        >
          {facetPanel(
            'row',
            <TextInput
              label="Search"
              placeholder="tool, output or kind…"
              leftSection={<Icon icon="mdi:magnify" width={16} />}
              value={query}
              onChange={(e) => setQuery(e.currentTarget.value)}
              size="xs"
              w={240}
            />,
          )}
        </Paper>

        <Group justify="space-between" align="center" mt="sm" wrap="wrap">
          <Text size="xs" c="dimmed">
            {countLine}
          </Text>
        </Group>

        {hasFilters ? (
          <Group gap={6} mt="sm" wrap="wrap" align="center">
            <Text size="xs" c="dimmed" fw={600}>
              Filters
            </Text>
            {query.trim() ? (
              <Pill withRemoveButton onRemove={() => setQuery('')}>
                “{query.trim()}”
              </Pill>
            ) : null}
            {typeFilter.map((v) => (
              <Pill key={v} withRemoveButton onRemove={() => setTypeFilter(typeFilter.filter((x) => x !== v))}>
                {metaFor(v).name}
              </Pill>
            ))}
            {kindFilter.map((v) => (
              <Pill key={v} withRemoveButton onRemove={() => setKindFilter(kindFilter.filter((x) => x !== v))}>
                {v}
              </Pill>
            ))}
            {categoryFilter.map((v) => (
              <Pill key={v} withRemoveButton onRemove={() => setCategoryFilter(categoryFilter.filter((x) => x !== v))}>
                {categoryOf({ stage: v }).label}
              </Pill>
            ))}
            {toolFilter.map((v) => (
              <Pill key={v} withRemoveButton onRemove={() => setToolFilter(toolFilter.filter((x) => x !== v))}>
                {tools.find((t) => t.id === v)?.name || v}
              </Pill>
            ))}
            {fixtureOnly ? (
              <Pill withRemoveButton onRemove={() => setFixtureOnly(false)}>
                has fixture
              </Pill>
            ) : null}
            <Button size="compact-xs" variant="subtle" color="gray" onClick={clearAll}>
              Clear all
            </Button>
          </Group>
        ) : null}

        <Divider my="md" />

        {groups.length === 0 ? (
          <Stack align="center" py="xl" gap="sm">
            <ThemeIcon size={48} radius="xl" variant="light" color="gray">
              <Icon icon="mdi:filter-remove-outline" width={26} />
            </ThemeIcon>
            <Text c="dimmed">No outputs match your filters.</Text>
            {hasFilters ? (
              <Button
                variant="light"
                color={tone}
                size="xs"
                leftSection={<Icon icon="mdi:filter-off-outline" width={14} />}
                onClick={clearAll}
              >
                Clear all filters
              </Button>
            ) : null}
          </Stack>
        ) : viewMode === 'table' ? (
          <FlatTable groups={groups} onOpen={onOpen} />
        ) : (
          <ToolGrid
            groups={groups}
            onPick={(id) => {
              setToolFilter([id]);
              setViewMode('split');
              const first = groups.find((g) => g.tool.id === id)?.entries[0];
              if (first) onOpen(first.output.id);
            }}
          />
        )}
       </Box>
      </Box>
    </Box>
  );
};

export default Gallery;
