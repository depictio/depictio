import React, { useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Badge,
  Box,
  Button,
  ColorSwatch,
  Group,
  HoverCard,
  Paper,
  Popover,
  SegmentedControl,
  Select,
  Stack,
  Switch,
  Text,
  TextInput,
  Tooltip,
  UnstyledButton,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import type { InteractiveFilter, StoredMetadata } from '../../api';
import { useGroupReach, type ReachTile } from '../../groupReach';
import { requestRevealComponent } from '../../reveal';
import {
  useColorByColumnRender,
  type ColorByColumn,
  type ColorByColumnRender,
} from '../../hooks/useColorByColumns';
import { columnValueGroups } from '../../columnGroups';
import {
  COLOR_BY_NONE,
  selectableSelectionFilters,
  type ColorByState,
  type GroupingDisplay,
  type SelectionGroup,
} from '../../selectionGroups';
import { isMySelections, MY_SELECTIONS } from '../../mySelections';
import { LABEL_SCOPE, type LabelScope } from '../../sessionAnnotations';
import { Z_LAYERS } from '../../zLayers';
import GroupColorSwatches from '../GroupColorSwatches';
import GroupingSteps from './GroupingSteps';
import PendingGroupForm from './PendingGroupForm';
import ValueListPreview from './ValueListPreview';
import {
  cardsCopy,
  colourByView,
  describeGroupSize,
  formatShare,
  panelBlocks,
  CARDS_NEED_COLUMN_HINT,
  figureDisplayMode,
  figureDisplayValue,
  summarizeReach,
  summarizeSource,
  type ColourByView,
  type FigureDisplay,
  type PendingView,
} from './groupingPanelModel';
import './selectionGroupsPanel.css';
import { groupPreview, selectionCapableCount } from './groupingGuide';

export interface SelectionGroupsPanelProps {
  /** The dashboard's *user* filters — scanned for active selections to save.
   *  Group-derived filters never appear here; the apps compose those at the
   *  fetch boundary. */
  filters: InteractiveFilter[];
  /** Full stored_metadata, to label the source selection in the picker and
   *  the datasets in the column select. */
  components: StoredMetadata[];
  groups: SelectionGroup[];
  colorBy: ColorByState;
  /** Categorical columns offered in the "Color by column" select, with the
   *  data collections each belongs to (drives the per-dataset option groups
   *  on multi-dataset dashboards). */
  colorByColumns: ColorByColumn[];
  compareInCards: boolean;
  /** Overlay ("color") vs small-multiples ("facet") display of the override. */
  displayMode: GroupingDisplay;
  /** Whether ungrouped rows render as gray "Other" (groups mode). */
  showOther: boolean;
  /** Whether card comparisons include the "All rows" reference entry. */
  showOverall: boolean;
  /** Returns the created group, or null when the selection can't become one
   *  (over the value cap, no resolvable column). Null keeps the selection. */
  onCreateGroup: (
    filter: InteractiveFilter,
    name: string,
    color: string,
  ) => SelectionGroup | null | Promise<SelectionGroup | null>;
  /** Called with the source selection filter after a group is saved; the app
   *  routes it to its normal filter-change handler with an empty value so the
   *  `(index, source)` slot frees up for the next selection. */
  onClearSelection: (filter: InteractiveFilter) => void;
  /** Patch a group's name and/or color. */
  onUpdateGroup: (id: string, patch: { name?: string; color?: string }) => void;
  onDeleteGroup: (id: string) => void;
  onToggleGroupFilter: (id: string) => void;
  onColorByChange: (next: ColorByState) => void;
  onCompareInCardsChange: (on: boolean) => void;
  onDisplayModeChange: (mode: GroupingDisplay) => void;
  onShowOtherChange: (on: boolean) => void;
  onShowOverallChange: (on: boolean) => void;
  /** The reader's label columns (Metadata panel). One of them can drive the
   *  groups: its labels become the groups. `blocked` says why one cannot. */
  labelColumns?: LabelColumnChoice[];
  /** Compare by this label column, or by none (null). */
  onPickLabelColumn?: (id: string | null) => void;
  /** Why the last `onCreateGroup` returned null, when there is a specific reason. */
  createFailure?: () => string | null;
  /** The groups a new one must not share a name or colour with: the active
   *  column's and the labels of the other "My selections" columns. Defaults to
   *  `groups`. */
  namingGroups?: SelectionGroup[];
  /** A sentence the panel keeps until dismissed (a migration, labels moved). */
  notice?: PanelNotice | null;
  onDismissNotice?: () => void;
  /** Labels live in memory only (an offline file): they last until the page closes. */
  ephemeral?: boolean;
  /** Scroll a tile into view (by component index) when its name is clicked in
   *  the "Reaches" list. Without it the panel scrolls to the tile itself. */
  onFocusTile?: (componentId: string) => void;
  /** Open the Metadata panel, where the active source is shared or unshared. */
  onOpenMetadata?: () => void;
  /** Rows each group covers, by group id, with its table's rows. Absent (or
   *  missing a group) when unread: the card then counts keys and says "values". */
  groupRows?: Record<string, { rows: number; totalRows: number }>;
}

export interface PanelNotice {
  id: number;
  text: string;
  undo?: () => void;
}

export interface LabelColumnChoice {
  id: string;
  name: string;
  active: boolean;
  blocked: string | null;
  /** Where the column lives, shown beside its name. */
  scope?: LabelScope;
}

/** The icon of where a label column lives, with its sentence on hover. */
const ScopeIcon: React.FC<{ scope: LabelScope }> = ({ scope }) => (
  <Tooltip withinPortal label={LABEL_SCOPE[scope].tip} multiline w={240} zIndex={Z_LAYERS.tooltip + 1}>
    <span style={{ display: 'inline-flex' }} data-testid={`label-scope-${scope}`}>
      <Icon icon={LABEL_SCOPE[scope].icon} width={14} height={14} aria-label={LABEL_SCOPE[scope].short} />
    </span>
  </Tooltip>
);

/** One row of the "Label column" list: the name, then where the column lives. */
const LabelOption: React.FC<{ name: string; scope?: LabelScope; blocked: string | null }> = ({
  name,
  scope,
  blocked,
}) => (
  <Group gap={8} wrap="nowrap" justify="space-between" style={{ width: '100%' }}>
    <Box style={{ minWidth: 0 }}>
      <Text size="sm" truncate>
        {name}
      </Text>
      {blocked && (
        <Text size="xs" c="dimmed">
          {blocked}
        </Text>
      )}
    </Box>
    {scope && (
      <Group gap={4} wrap="nowrap" style={{ flexShrink: 0, opacity: 0.75 }}>
        <Icon icon={LABEL_SCOPE[scope].icon} width={13} height={13} />
        <Text size="xs" c="dimmed">
          {LABEL_SCOPE[scope].short}
        </Text>
      </Group>
    )}
  </Group>
);

const COLOR_BY_NONE_VALUE = '__depictio_none__';
/** Marks a label column among the data's own in the "A column" select. */
const LABEL_VALUE_PREFIX = '__label__:';

// The panel sits in a 440px drawer, not a header popover, so it reads at the
// theme's own sizes rather than a step below them.
const CONTROL_LABEL_STYLES = { label: { fontSize: 13 } } as const;

/** One option of a panel switch: a light icon before the label. When the panel
 *  is narrow the label folds away (CSS container query) and the tooltip, which
 *  every option carries, names it. */
const SegOption: React.FC<{ icon: string; text: string; tip: string }> = ({ icon, text, tip }) => (
  <Tooltip label={tip} withArrow multiline w={230} openDelay={400} zIndex={Z_LAYERS.tooltip + 1}>
    <span className="dc-ap-seg-opt" aria-label={text}>
      <Icon icon={icon} width={14} height={14} aria-hidden />
      <span className="dc-ap-seg-text">{text}</span>
    </span>
  </Tooltip>
);

/** A delimited block of the panel (Figures, Cards): a light icon, the title and
 *  a one-line hint on top, its controls underneath. */
const PanelSection: React.FC<{
  icon: string;
  title: string;
  hint: string;
  testId: string;
  children: React.ReactNode;
}> = ({ icon, title, hint, testId, children }) => (
  <section className="dc-ap-block dc-ap-section" data-testid={testId}>
    <div className="dc-ap-section-head">
      <span className="dc-ap-section-icon" aria-hidden>
        <Icon icon={icon} width={16} height={16} />
      </span>
      <div className="dc-ap-section-titles">
        <Text size="sm" fw={600} className="dc-ap-label">
          {title}
        </Text>
        <Text size="xs" c="dimmed" className="dc-ap-section-hint">
          {hint}
        </Text>
      </div>
    </div>
    <div className="dc-ap-section-body">{children}</div>
  </section>
);

/** A column's values, each with the colour the figures give it: the preview of
 *  what "Colour by a column" is about to do. */
const MAX_COLUMN_CHIPS = 8;
/** How long the panel waits for a first tile to answer before saying none did. */
const REACH_WAIT_MS = 4000;
const ColumnValueChips: React.FC<{ render: ColorByColumnRender | undefined }> = ({ render }) => {
  const entries = Object.entries(render?.colorMap ?? {});
  if (entries.length === 0) return null;
  const shown = entries.slice(0, MAX_COLUMN_CHIPS);
  return (
    <Group gap={6} wrap="wrap" mt={8} className="dc-ap-chips-row" data-testid="analysis-column-values">
      {shown.map(([value, color]) => (
        <Badge
          key={value}
          tt="none"
          size="sm"
          variant="outline"
          color="gray"
          className="dc-ap-source-badge"
          leftSection={<ColorSwatch color={color} size={9} withShadow={false} />}
        >
          {value}
        </Badge>
      ))}
      {entries.length > shown.length && (
        <Text size="xs" c="dimmed">
          +{entries.length - shown.length} more
        </Text>
      )}
    </Group>
  );
};

/**
 * "Analysis" panel, two questions in order:
 *
 * 1. **Colour by** None / Groups / Column. Everything below it depends on that
 *    choice and what does not apply is hidden (`panelBlocks`). Groups holds the
 *    grouping source, the way to make groups and the group cards; Column the
 *    column picker with its values and their colours.
 * 2. **Figures** Overlay / Split: how figures draw the groups or column.
 * 3. **Cards** "Break cards down by group" (by value under Column; on until the
 *    reader chooses): whether summary cards show their metric per group or per
 *    value of the column, up to the server's group cap. Two separate
 *    questions, so two controls.
 *
 * One `ColorByState` backs Colour by, so groups and a column are mutually
 * exclusive by construction. Saving a group clears the selection it came from,
 * which is what lets a user lasso the next cohort while keeping the first: the
 * dashboard's selection protocol only holds one live selection per component.
 */
const SelectionGroupsPanel: React.FC<SelectionGroupsPanelProps> = ({
  filters,
  components,
  groups,
  colorBy,
  colorByColumns,
  compareInCards,
  displayMode,
  showOther,
  showOverall,
  onCreateGroup,
  onClearSelection,
  onUpdateGroup,
  onDeleteGroup,
  onToggleGroupFilter,
  onColorByChange,
  onCompareInCardsChange,
  onDisplayModeChange,
  onShowOtherChange,
  onShowOverallChange,
  labelColumns = [],
  onPickLabelColumn,
  createFailure,
  namingGroups,
  notice = null,
  onDismissNotice,
  ephemeral = false,
  onFocusTile,
  onOpenMetadata,
  groupRows,
}) => {
  // Per-row edit popover (name + color); null when no row is being edited.
  const [editingId, setEditingId] = useState<string | null>(null);
  // The list of groups folds away, and a group's detail (what it is made of, the
  // sample list) opens on its own: switching between label columns replaces the
  // whole list, and a column of twelve groups with their samples is a screen.
  // Every group starts compact, like a filter card: its name and size are the
  // title row, the values open on demand.
  const [detailToggled, setDetailToggled] = useState<ReadonlySet<string>>(new Set());
  const toggleDetail = (id: string) =>
    setDetailToggled((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const [editName, setEditName] = useState('');
  // The last column the user coloured by. Picking "A column" on the segmented
  // control restores it rather than reopening an empty Select — flipping
  // between the two overrides to compare them is the common move.
  const [lastColumn, setLastColumn] = useState<string | null>(null);
  // A segment chosen before it can take effect: Groups with no group yet (the
  // source picker lives inside it), Column with no column picked. `colorBy`
  // stays `none` meanwhile, so without this the segment would snap back the
  // instant it was clicked.
  const [pending, setPending] = useState<PendingView>(null);
  useEffect(() => {
    if (colorBy.kind === 'none') return;
    if (colorBy.kind === 'column') setLastColumn(colorBy.columnName);
    setPending(null);
  }, [colorBy]);
  // The first group made while Groups is pending turns the colouring on.
  useEffect(() => {
    if (pending === 'groups' && groups.length > 0) {
      setPending(null);
      onColorByChange({ kind: 'groups' });
    }
  }, [pending, groups.length, onColorByChange]);
  const view = colourByView(colorBy, pending);
  const blocks = panelBlocks(view, { columnChosen: colorBy.kind === 'column', compareInCards });
  const figureDisplay = figureDisplayValue(displayMode);
  // The column's values with their colours: the chips below the picker, and the
  // groups the cards break down by (one per value, within the server's cap).
  const columnRender = useColorByColumnRender(colorBy, colorByColumns);
  const columnBreakdown = columnValueGroups(columnRender);
  const cards = cardsCopy(view);
  // Over the cap the breakdown cannot happen, so the switch reads off and says
  // why; while the values load it only waits.
  const cardsRefused = view === 'column' && !columnBreakdown.ok && !columnBreakdown.pending;
  const cardsHint = !columnBreakdown.ok && cardsRefused ? columnBreakdown.reason : null;
  const pickColourBy = (next: string) => {
    const to = next as ColourByView;
    if (to === 'column') {
      // Keep whatever column was last picked; otherwise wait for the picker
      // rather than guessing one.
      if (lastColumn) {
        setPending(null);
        onColorByChange({ kind: 'column', columnName: lastColumn });
      } else {
        setPending('column');
        onColorByChange(COLOR_BY_NONE);
      }
      return;
    }
    if (to === 'groups' && groups.length === 0) {
      setPending('groups');
      onColorByChange(COLOR_BY_NONE);
      return;
    }
    setPending(null);
    onColorByChange(to === 'groups' ? { kind: 'groups' } : COLOR_BY_NONE);
  };
  const pickFigureDisplay = (next: string) =>
    onDisplayModeChange(figureDisplayMode(next as FigureDisplay));

  const candidates = useMemo(() => selectableSelectionFilters(filters), [filters]);
  // How many tiles here could ever feed a group — quoted by the guide's first
  // step, so it speaks about this dashboard rather than the feature at large.
  const selectableCount = useMemo(() => selectionCapableCount(components), [components]);
  // Tiles report whether the groups reached them (see `groupReach`): the panel
  // names the ones that did, and warns when every tile that answered said no.
  const groupReach = useGroupReach();
  const reachActive = colorBy.kind === 'column' || (colorBy.kind === 'groups' && groups.length > 0);
  // Tiles further down the page answer only as they mount, and a tab may hold
  // none that can answer at all: after a short wait, say that instead of
  // "Checking" for good.
  const [reachWaited, setReachWaited] = useState(false);
  const waiting = reachActive && groupReach.reported === 0;
  useEffect(() => {
    if (!waiting) {
      setReachWaited(false);
      return undefined;
    }
    const t = window.setTimeout(() => setReachWaited(true), REACH_WAIT_MS);
    return () => window.clearTimeout(t);
  }, [waiting]);
  const reach = useMemo(
    () =>
      summarizeReach(groupReach, reachActive, {
        subject: colorBy.kind === 'column' ? 'column' : 'groups',
        waited: reachWaited,
      }),
    [groupReach, reachActive, colorBy.kind, reachWaited],
  );
  const focusTile = (id: string) => {
    if (onFocusTile) {
      onFocusTile(id);
      return;
    }
    requestRevealComponent(id);
    const el = document.querySelector<HTMLElement>(`[data-component-index="${CSS.escape(id)}"]`);
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  };

  // Column options, grouped per dataset when the dashboard spans several data
  // collections — a bare column name is ambiguous there ("which dataset's
  // `sample`?"). Columns present in more than one DC go under "Shared
  // columns": the override applies to every figure whose frame carries the
  // column, so pinning them to one dataset would under-promise.
  const activeLabel = labelColumns.find((l) => l.active);
  // The groups below are the labels of the active column: rename and delete act
  // on the labels themselves only for "My selections" (the reader's own).
  const activeIsMine = Boolean(activeLabel && isMySelections({ name: activeLabel.name }));
  const labelItems = useMemo(
    () =>
      labelColumns.map((l) => ({
        value: LABEL_VALUE_PREFIX + l.id,
        label: l.name,
        disabled: Boolean(l.blocked),
      })),
    [labelColumns],
  );
  const columnSelectData = useMemo(() => {
    const none = { value: COLOR_BY_NONE_VALUE, label: 'None' };
    const distinctDcs = new Set(colorByColumns.flatMap((c) => c.dcIds));
    // Label columns are not here: they are the grouping source, picked above.
    if (distinctDcs.size <= 1) {
      return [none, ...colorByColumns.map((c) => ({ value: c.name, label: c.name }))];
    }
    const dcLabel = (dcId: string): string => {
      const meta = components.find((m) => m.dc_id === dcId && m.data_collection_tag);
      return (meta?.data_collection_tag as string) || `dataset ${dcId.slice(-4)}`;
    };
    const shared = colorByColumns.filter((c) => c.dcIds.length > 1);
    const byDc = new Map<string, { value: string; label: string }[]>();
    for (const c of colorByColumns) {
      if (c.dcIds.length !== 1) continue;
      const items = byDc.get(c.dcIds[0]) ?? [];
      items.push({ value: c.name, label: c.name });
      byDc.set(c.dcIds[0], items);
    }
    const data: (
      | { value: string; label: string }
      | { group: string; items: { value: string; label: string }[] }
    )[] = [none];
    if (shared.length > 0) {
      data.push({
        group: 'Shared columns',
        items: shared.map((c) => ({ value: c.name, label: c.name })),
      });
    }
    for (const [dcId, items] of byDc) {
      data.push({ group: dcLabel(dcId), items });
    }
    return data;
  }, [colorByColumns, components]);

  const pickSource = (id: string | null) => {
    onPickLabelColumn?.(id);
    // Picking a source to compare by is asking to see it: colour by its groups.
    if (id && colorBy.kind === 'none') onColorByChange({ kind: 'groups' });
  };
  const source = summarizeSource(activeLabel, ephemeral);
  const previews = useMemo(() => groups.map((g) => groupPreview(g, components)), [groups, components]);
  const sizes = useMemo(() => {
    const keysInAll = previews.reduce((sum, p) => sum + p.values.distinct, 0);
    return groups.map((g, i) =>
      describeGroupSize({
        keys: previews[i].values.distinct,
        keyColumn: g.columnName,
        rows: groupRows?.[g.id]?.rows ?? null,
        totalRows: groupRows?.[g.id]?.totalRows ?? null,
        keysInAllGroups: keysInAll,
      }),
    );
  }, [groups, previews, groupRows]);
  const hasSource = labelColumns.length > 0;
  // Where a saved selection lands, said at the button: the active "My
  // selections" column, else a new one, and the switch of source it brings.
  const destination =
    activeLabel && activeIsMine
      ? `Added to ${activeLabel.name}. A value has one label per column: saving moves it from its old group.`
      : activeLabel
        ? `Saved in ${MY_SELECTIONS}, and grouping switches to it (one grouping source at a time).`
        : `Saved in ${MY_SELECTIONS}, a label column you can also edit and share in Metadata.`;


  const sharingIcon =
    source.sharing === 'shared'
      ? LABEL_SCOPE.shared.icon
      : source.sharing === 'page'
        ? 'mdi:timer-sand'
        : 'mdi:lock-outline';

  return (
    <Box className="dc-ap">
      {/* One compact, dismissible notice for the whole panel (a migration, keys
          moved by a save): a row, not a block of its own. */}
      {notice && (
        <Group
          gap={6}
          wrap="nowrap"
          align="flex-start"
          className="dc-ap-notice"
          role="status"
          data-testid="analysis-notice"
        >
          <Icon icon="mdi:information-outline" width={14} height={14} style={{ flexShrink: 0, marginTop: 2 }} />
          <Text size="xs" style={{ flex: 1, minWidth: 0 }}>
            {notice.text}
          </Text>
          {notice.undo && (
            <Button size="compact-xs" variant="subtle" color="gray" onClick={notice.undo}>
              Undo
            </Button>
          )}
          <ActionIcon
            className="dc-ap-act"
            variant="subtle"
            color="gray"
            size="sm"
            aria-label="Dismiss"
            onClick={onDismissNotice}
          >
            <Icon icon="mdi:close" width={13} height={13} />
          </ActionIcon>
        </Group>
      )}

      {/* ── Colour by: the one question the panel asks first ─────────── */}
      <Text size="sm" fw={600} className="dc-ap-label">
        Colour by
      </Text>
      <SegmentedControl
        className="dc-ap-seg"
        size="sm"
        mt={6}
        fullWidth
        data-testid="analysis-colour-by"
        value={view}
        onChange={pickColourBy}
        data={[
          {
            value: 'none',
            label: <SegOption icon="tabler:circle-off" text="None" tip="Figures keep their own colours" />,
          },
          {
            value: 'groups',
            label: (
              <SegOption
                icon="tabler:circles"
                text="Groups"
                tip="Colour by the groups of a grouping source: your selections, or a Metadata label column"
              />
            ),
          },
          {
            value: 'column',
            label: (
              <SegOption
                icon="tabler:columns-3"
                text="Column"
                tip={
                  colorByColumns.length === 0
                    ? 'No categorical column on this dashboard to colour by'
                    : 'Colour by a column of your data'
                }
              />
            ),
            // A disabled segment with no explanation reads as a bug: the tooltip
            // sits on the label, which still takes hover while the input
            // underneath is disabled.
            disabled: colorByColumns.length === 0,
          },
        ]}
      />

      {blocks.noneHint && (
        <Text size="xs" c="dimmed" mt={10} className="dc-ap-note" data-testid="analysis-none-hint">
          Figures keep their own colours. Pick Groups to colour by a selection or a label column, or Column to
          colour by a field of your data.
        </Text>
      )}

      {/* ── Column: which one, and the colours its values get ─────────── */}
      {blocks.columnPicker && (
        <div className="dc-ap-block" data-testid="analysis-column-block">
          <Tooltip
            label="Colour every figure whose dataset carries the column"
            withArrow
            openDelay={400}
          >
            <Select
              size="sm"
              data={columnSelectData}
              // Null (rather than the sentinel "None" value) when no column is
              // active, so `clearable`'s x only appears once there is something
              // to clear.
              value={colorBy.kind === 'column' ? colorBy.columnName : null}
              label="Column"
              description="Each value of the column gets its own colour"
              styles={CONTROL_LABEL_STYLES}
              placeholder="Pick a column…"
              aria-label="Column to colour by"
              data-testid="analysis-colour-column"
              onChange={(v) => {
                const cleared = !v || v === COLOR_BY_NONE_VALUE;
                setPending(cleared ? 'column' : null);
                onColorByChange(cleared ? COLOR_BY_NONE : { kind: 'column', columnName: v });
              }}
              clearable
              allowDeselect={false}
              searchable={colorByColumns.length > 8}
              // Portaled, with an explicit layer above the drawer that hosts the
              // panel: the drawer body scrolls, so an in-DOM dropdown would be
              // clipped by that overflow the moment the panel is taller than the
              // viewport.
              comboboxProps={{ withinPortal: true, zIndex: Z_LAYERS.tooltip }}
            />
          </Tooltip>
          {blocks.columnValues && <ColumnValueChips render={columnRender} />}
          <Text size="xs" c="dimmed" mt={8} className="dc-ap-note">
            Recolours every figure whose data carries this column.
          </Text>
        </div>
      )}

      {/* ── Groups: the source, the way to make groups, the groups ────── */}
      {blocks.groups && (
        <div className="dc-ap-block" data-testid="analysis-groups-block">
          <Select
            size="sm"
            data={labelItems}
            value={activeLabel ? LABEL_VALUE_PREFIX + activeLabel.id : null}
            placeholder={hasSource ? 'Pick a grouping source…' : 'None yet: save a selection to start one'}
            disabled={!hasSource}
            onChange={(v) =>
              pickSource(v && v.startsWith(LABEL_VALUE_PREFIX) ? v.slice(LABEL_VALUE_PREFIX.length) : null)
            }
            clearable
            allowDeselect={false}
            renderOption={({ option }) => {
              const choice = labelColumns.find((l) => LABEL_VALUE_PREFIX + l.id === option.value);
              return <LabelOption name={option.label} scope={choice?.scope} blocked={choice?.blocked ?? null} />;
            }}
            leftSection={activeLabel?.scope ? <ScopeIcon scope={activeLabel.scope} /> : undefined}
            comboboxProps={{
              withinPortal: true,
              zIndex: Z_LAYERS.tooltip,
              // Below the field: opening upward would cover the title and the
              // field above it.
              position: 'bottom-start',
              middlewares: { flip: false, shift: false },
            }}
            label="Grouping source"
            description="Each label of the column becomes a group"
            styles={CONTROL_LABEL_STYLES}
            aria-label="Grouping source"
            data-testid="analysis-label-column"
          />
          {/* What the source is, who sees it, and the way to change that. */}
          <Group gap={6} wrap="wrap" align="center" mt={8} className="dc-ap-source-line">
            {source.sharing && (
              <Badge
              tt="none"
                size="xs"
                variant="outline"
                color="gray"
                className="dc-ap-source-badge"
                leftSection={<Icon icon={sharingIcon} width={11} height={11} />}
                data-testid="analysis-source-sharing"
              >
                {source.sharingLabel}
              </Badge>
            )}
            {activeLabel && onOpenMetadata && (
              <Tooltip
                label="Opens Metadata, where this column is shared with, or hidden from, everyone who opens the dashboard"
                withArrow
                multiline
                w={240}
                openDelay={300}
                zIndex={Z_LAYERS.tooltip + 1}
              >
                <Button
                  size="compact-xs"
                  variant="subtle"
                  color="gray"
                  className="dc-ap-reset"
                  onClick={onOpenMetadata}
                  data-testid="analysis-source-share"
                >
                  {source.sharing === 'shared' ? 'Manage sharing' : 'Share…'}
                </Button>
              </Tooltip>
            )}
          </Group>
          {/* Said once, right under the source: nothing here changes the
              dashboard, and nothing is deleted by switching. */}
          <Group gap={4} wrap="nowrap" align="center" mt={6} className="dc-ap-note-row">
            <Text size="xs" c="dimmed" className="dc-ap-note" data-testid="analysis-temporary-note">
              {source.summary}
            </Text>
            <Tooltip
              label={`${source.explanation} ${source.persistence}`}
              withArrow
              multiline
              w={260}
              openDelay={200}
              zIndex={Z_LAYERS.tooltip + 1}
            >
              <ActionIcon
                variant="subtle"
                color="gray"
                size="xs"
                className="dc-ap-act"
                aria-label={`${source.explanation} ${source.persistence}`}
                data-testid="analysis-temporary-info"
              >
                <Icon icon="mdi:information-outline" width={13} height={13} />
              </ActionIcon>
            </Tooltip>
          </Group>
          {activeLabel?.blocked && (
            <Text size="xs" c="orange" mt={6} data-testid="analysis-source-blocked">
              {activeLabel.blocked}
            </Text>
          )}
          {/* Making groups: the guide until the first exists, then a hint. */}
          {/* The guide runs until the first group exists: after that the ritual
              is known and the panel gives the space back to the group list. Its
              third step stays on screen next to the pending form, which is what
              the step is describing. */}
          {groups.length === 0 && (
            <GroupingSteps selectableCount={selectableCount} hasSelection={candidates.length > 0} />
          )}

          {candidates.length > 0 ? (
            <PendingGroupForm
              candidates={candidates}
              components={components}
              groups={namingGroups ?? groups}
              onCreateGroup={onCreateGroup}
              failureReason={createFailure}
              destination={destination}
              onClearSelection={onClearSelection}
            />
          ) : null}
          {groups.length > 0 && (
            <Stack
              className="dc-ap-list"
              gap={6}
              mt={8}
              // Taller than the 160 the header popover could afford: the panel is
              // a full-height side panel now, so more of the list fits before the
              // scroll starts.
              mah={340}
              // `scrollbarGutter: stable` + right padding: on overlay-scrollbar
              // platforms (macOS) the bar otherwise paints OVER the row's
              // rightmost buttons the moment the list becomes scrollable, and
              // clicks meant for them land on the scrollbar instead.
              style={{ overflowY: 'auto', scrollbarGutter: 'stable', paddingRight: 6 }}
            >
              {groups.map((g, i) => {
                const preview = previews[i];
                const size = sizes[i];
                const share = size.share;
                const showDetail = detailToggled.has(g.id);
                const shareText = formatShare(share);
                return (
                  // A compact card: swatch, name, size and a bar for its share of
                  // the keys, with the one toggle that matters. Rename, recolour,
                  // delete and the member list appear on hover or focus.
                  <Paper
                    key={g.id}
                    withBorder
                    radius="sm"
                    p={8}
                    className="dc-ap-card dc-ap-group"
                    data-active={showDetail || editingId === g.id || g.filterActive || undefined}
                    style={{ minWidth: 0 }}
                  >
                    <Group gap={8} wrap="nowrap" align="center" style={{ minWidth: 0 }}>
                      <ColorSwatch color={g.color} size={14} style={{ flexShrink: 0 }} />
                      <Box style={{ flex: '1 1 auto', minWidth: 0 }}>
                        <Text size="sm" fw={600} truncate style={{ minWidth: 0, cursor: 'default' }}>
                          {g.name}
                        </Text>
                        <Tooltip
                          label={
                            size.basis === 'rows'
                              ? `${shareText} of the ${groupRows?.[g.id]?.totalRows.toLocaleString()} rows of its table`
                              : `${preview.values.distinct.toLocaleString()} values of ${preview.columnName}, ${shareText} of the grouped values (row counts not read)`
                          }
                          withArrow
                          openDelay={400}
                        >
                          <Text
                            size="xs"
                            c="dimmed"
                            truncate
                            className="dc-ap-group-count"
                            data-testid="analysis-group-count"
                          >
                            {size.text}
                          </Text>
                        </Tooltip>
                        <div
                          className="dc-ap-bar"
                          role="img"
                          aria-label={`${shareText} of the ${size.basis === 'rows' ? 'rows' : 'grouped values'}`}
                          style={
                            {
                              '--dc-ap-share': `${Math.max(share > 0 ? 2 : 0, share * 100)}%`,
                              '--dc-ap-group-color': g.color,
                            } as React.CSSProperties
                          }
                        >
                          <div className="dc-ap-bar-fill" />
                        </div>
                      </Box>
                      {/* sm, not xs: these are the panel's most-clicked controls
                          and an 18px box around a 12px glyph collects near-misses,
                          which read as "the funnel does nothing". */}
                      <Tooltip
                        label={g.filterActive ? 'Stop showing only this group' : 'Show only this group'}
                        withArrow
                        openDelay={400}
                      >
                        <ActionIcon
                          className="dc-ap-act"
                          variant={g.filterActive ? 'filled' : 'subtle'}
                          color={g.filterActive ? 'blue' : 'gray'}
                          size="sm"
                          aria-label={
                            g.filterActive
                              ? `Stop filtering by group ${g.name}`
                              : `Filter by group ${g.name}`
                          }
                          aria-pressed={g.filterActive}
                          onClick={() => onToggleGroupFilter(g.id)}
                          style={{ flexShrink: 0 }}
                        >
                          <Icon icon="mdi:filter-variant" width={14} height={14} />
                        </ActionIcon>
                      </Tooltip>
                      <Group gap={0} wrap="nowrap" className="dc-ap-group-secondary" style={{ flexShrink: 0 }}>
                        <Tooltip label={showDetail ? 'Hide members' : 'Show members'} withArrow openDelay={400}>
                          <ActionIcon
                            className="dc-ap-act"
                            variant="subtle"
                            color="gray"
                            size="sm"
                            aria-label={`${showDetail ? 'Hide' : 'Show'} the members of group ${g.name}`}
                            aria-expanded={showDetail}
                            onClick={() => toggleDetail(g.id)}
                          >
                            <Icon icon={showDetail ? 'mdi:chevron-up' : 'mdi:format-list-bulleted'} width={14} height={14} />
                          </ActionIcon>
                        </Tooltip>
                        <Popover
                          opened={editingId === g.id}
                          onChange={(open) => setEditingId(open ? g.id : null)}
                          width={220}
                          position="bottom-end"
                          withArrow
                          shadow="md"
                          trapFocus
                          // Portaled above the hosting drawer: the group list is
                          // itself a scroll container, which would clip an in-DOM
                          // dropdown for every row but the first.
                          zIndex={Z_LAYERS.tooltip}
                        >
                          <Popover.Target>
                            <Tooltip label="Rename or recolour" withArrow openDelay={400}>
                              <ActionIcon
                                className="dc-ap-act"
                                variant="subtle"
                                color="gray"
                                size="sm"
                                aria-label={`Edit group ${g.name}`}
                                onClick={() => {
                                  setEditName(g.name);
                                  setEditingId(editingId === g.id ? null : g.id);
                                }}
                              >
                                <Icon icon="mdi:pencil-outline" width={14} height={14} />
                              </ActionIcon>
                            </Tooltip>
                          </Popover.Target>
                          <Popover.Dropdown className="dc-ap-popover">
                            <Stack gap="xs">
                              <TextInput
                                size="xs"
                                label="Group name"
                                // A label of another column is named in Metadata;
                                // one of "My selections" is named here.
                                disabled={Boolean(g.annotationColumnId) && !activeIsMine}
                                description={
                                  g.annotationColumnId && !activeIsMine
                                    ? 'Rename the label in Metadata.'
                                    : undefined
                                }
                                value={editName}
                                onChange={(e) => setEditName(e.currentTarget.value)}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') {
                                    onUpdateGroup(g.id, { name: editName });
                                    setEditingId(null);
                                  }
                                  if (e.key === 'Escape') setEditingId(null);
                                }}
                                data-autofocus
                              />
                              {/* Color applies immediately: the figures recolor as
                                  feedback, no confirmation step needed. */}
                              <GroupColorSwatches
                                value={g.color}
                                onSelect={(c) => onUpdateGroup(g.id, { color: c })}
                              />
                              <Button
                                size="xs"
                                onClick={() => {
                                  onUpdateGroup(g.id, { name: editName });
                                  setEditingId(null);
                                }}
                              >
                                Done
                              </Button>
                            </Stack>
                          </Popover.Dropdown>
                        </Popover>
                        {/* Every group has its ×. A saved group is deleted; a label
                            group leaves the analysis and its label stays in
                            Metadata, back when the label column is picked again. */}
                        <Tooltip
                          label={
                            g.annotationColumnId
                              ? activeIsMine
                                ? 'Delete this group: its values lose this label.'
                                : 'Remove from the analysis. The label stays in Metadata; pick the grouping source again to bring it back.'
                              : 'Delete this group'
                          }
                          withArrow
                          multiline
                          w={220}
                          openDelay={400}
                        >
                          <ActionIcon
                            className="dc-ap-act dc-ap-act--danger"
                            variant="subtle"
                            color="gray"
                            size="sm"
                            aria-label={
                              g.annotationColumnId && !activeIsMine
                                ? `Remove group ${g.name} from the analysis`
                                : `Delete group ${g.name}`
                            }
                            onClick={() => onDeleteGroup(g.id)}
                          >
                            <Icon icon="mdi:close" width={14} height={14} />
                          </ActionIcon>
                        </Tooltip>
                      </Group>
                    </Group>
                    {showDetail && (
                      <>
                        <Text size="xs" c="dimmed" mt={6} truncate className="dc-ap-meta">
                          {g.annotationColumnId && (
                            <>
                              <Icon
                                icon="mdi:tag-outline"
                                width={11}
                                style={{ verticalAlign: 'middle', marginRight: 2 }}
                                aria-hidden
                              />
                              {'label, '}
                            </>
                          )}
                          on{' '}
                          <Text span size="xs" fw={600} c="dimmed">
                            {preview.columnName}
                          </Text>
                          {preview.datasetLabel && (
                            <>
                              {' in '}
                              <Text span size="xs" fw={600} c="dimmed">
                                {preview.datasetLabel}
                              </Text>
                            </>
                          )}
                          {` · ${shareText} of ${size.basis === 'rows' ? 'rows' : 'grouped values'}`}
                        </Text>
                        {/* The values themselves. Two groups on the same column are
                            only told apart by what is in them. Three rows here
                            rather than the pending form's five: several cards
                            share the panel. */}
                        <Box mt={4}>
                          <ValueListPreview values={preview.values} rows={3} withHeader={false} />
                        </Box>
                      </>
                    )}
                  </Paper>
                );
              })}
              {/* The way to add one, as the list's last row. While a selection
                  waits to be named the form above says it instead. */}
              {candidates.length === 0 && (
                <Group gap={6} wrap="nowrap" align="center" className="dc-ap-addrow" data-testid="analysis-add-group">
                  <Icon icon="mdi:plus" width={14} height={14} aria-hidden />
                  <Text size="sm" c="dimmed">
                    Lasso or box-select on a tile to add a group
                  </Text>
                </Group>
              )}
            </Stack>
          )}
        </div>
      )}

      {/* ── Figures: how they draw the groups or column ───────────────── */}
      {blocks.figures && (
        <PanelSection
          testId="analysis-figures"
          icon="tabler:chart-dots"
          title="Figures"
          hint="How plots draw the groups or column"
        >
          <SegmentedControl
            className="dc-ap-seg"
            size="sm"
            fullWidth
            data-testid="analysis-figures-display"
            value={figureDisplay}
            onChange={pickFigureDisplay}
            data={[
              {
                value: 'overlay',
                label: (
                  <SegOption
                    icon="tabler:stack-2"
                    text="Overlay"
                    tip="Draw the categories in one panel"
                  />
                ),
              },
              {
                value: 'split',
                label: (
                  <SegOption
                    icon="tabler:layout-columns"
                    text="Split"
                    tip="Give each category its own small panel (figures that can't split keep the overlay)"
                  />
                ),
              },
            ]}
          />
          {blocks.showOther && (
            <Tooltip
              label="Off: figures drop rows that belong to no group instead of drawing them gray"
              withArrow
              openDelay={400}
            >
              <span className="dc-ap-switch-row" style={{ display: 'flex', marginTop: 10 }}>
                <Switch
                  size="sm"
                  label="Show ungrouped (“Other”)"
                  checked={showOther}
                  onChange={(e) => onShowOtherChange(e.currentTarget.checked)}
                  styles={CONTROL_LABEL_STYLES}
                />
              </span>
            </Tooltip>
          )}
        </PanelSection>
      )}

      {/* ── Cards: whether summary cards break down by group, or by the values of the column ── */}
      {blocks.cards && (
        <PanelSection
          testId="analysis-cards"
          icon="tabler:layout-cards"
          title="Cards"
          hint={cards.hint}
        >
          <Switch
            size="sm"
            data-testid="analysis-cards-switch"
            label={cards.label}
            checked={compareInCards && !cardsRefused && !blocks.cardsNeedColumn}
            disabled={cardsRefused || blocks.cardsNeedColumn}
            onChange={(e) => onCompareInCardsChange(e.currentTarget.checked)}
            styles={CONTROL_LABEL_STYLES}
          />
          <Text
            size="xs"
            c={cardsHint ? 'orange' : 'dimmed'}
            className="dc-ap-note"
            mt={4}
            data-testid={cardsHint ? 'analysis-cards-refused' : blocks.cardsNeedColumn ? 'analysis-cards-need-column' : undefined}
          >
            {blocks.cardsNeedColumn ? CARDS_NEED_COLUMN_HINT : (cardsHint ?? cards.description)}
          </Text>
          {blocks.showOverall && !cardsRefused && (
            <Tooltip
              label="Add an “All rows” reference entry above the per-group rows"
              withArrow
              openDelay={400}
            >
              <span className="dc-ap-switch-row" style={{ display: 'flex', marginTop: 10 }}>
                <Switch
                  size="sm"
                  label="Show overall (All)"
                  checked={showOverall}
                  disabled={cardsRefused}
                  onChange={(e) => onShowOverallChange(e.currentTarget.checked)}
                  styles={CONTROL_LABEL_STYLES}
                />
              </span>
            </Tooltip>
          )}
        </PanelSection>
      )}

      {/* ── Reach: which figures took the groups ──────────────────────── */}
      {blocks.figures && (reach.line || reach.warning || reach.pending) && (
        <div className="dc-ap-block">
          {/* Which tiles took the groups. Names on hover, a click scrolls to the
              tile. The warning counts the same tiles as the line. */}
          {(reach.line || reach.warning || reach.pending) && (
            <div className="dc-ap-reach" data-testid="analysis-reach">
              {reach.pending && (
                <Text size="xs" c="dimmed" className="dc-ap-note" data-testid="analysis-reach-pending">
                  {colorBy.kind === 'column' ? 'Checking which tiles use this column…' : 'Checking which tiles use these groups…'}
                </Text>
              )}
              {reach.line && (
                <HoverCard
                  withinPortal
                  position="bottom-start"
                  width={260}
                  shadow="md"
                  openDelay={150}
                  closeDelay={150}
                  zIndex={Z_LAYERS.tooltip}
                >
                  <HoverCard.Target>
                    <UnstyledButton className="dc-ap-reach-line" data-testid="analysis-reach-line">
                      <Icon icon="mdi:check-circle-outline" width={14} height={14} aria-hidden />
                      <span>Reaches: {reach.line}</span>
                    </UnstyledButton>
                  </HoverCard.Target>
                  <HoverCard.Dropdown className="dc-ap-popover">
                    <ReachList reached={reach.reached} missed={reach.missed} onFocus={focusTile} />
                  </HoverCard.Dropdown>
                </HoverCard>
              )}
              {reach.warning && (
                <Text size="xs" c="dimmed" className="dc-ap-note" data-testid="analysis-reach-warning">
                  {reach.warning}
                </Text>
              )}
            </div>
          )}
        </div>
      )}
    </Box>
  );
};

/** The tiles the groups reached, then the ones that answered no: each name
 *  scrolls to its tile. */
const ReachList: React.FC<{
  reached: ReachTile[];
  missed: ReachTile[];
  onFocus: (componentId: string) => void;
}> = ({ reached, missed, onFocus }) => {
  const row = (t: ReachTile) => (
    <UnstyledButton
      key={t.id}
      className="dc-ap-reach-item"
      data-applied={t.applied || undefined}
      onClick={() => onFocus(t.id)}
      title="Scroll to this tile"
    >
      <Icon
        icon={t.applied ? 'mdi:check' : 'mdi:minus'}
        width={13}
        height={13}
        aria-hidden
        style={{ flexShrink: 0 }}
      />
      <span className="dc-ap-reach-name">{t.title || `Untitled ${t.noun}`}</span>
      <Text span size="xs" c="dimmed" style={{ flexShrink: 0 }}>
        {t.applied ? (t.mode === 'bands' ? 'bands' : t.mode === 'split' ? 'split' : 'colours') : 'not drawn'}
      </Text>
    </UnstyledButton>
  );
  return (
    <Stack gap={2}>
      {reached.map(row)}
      {missed.map(row)}
    </Stack>
  );
};

export default SelectionGroupsPanel;
