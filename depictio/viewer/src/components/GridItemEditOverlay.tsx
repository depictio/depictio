import React, { useState } from 'react';
import { ActionIcon, Group, Menu, ScrollArea, Text, useComputedColorScheme } from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  EDIT_MENU_STYLE,
  Glyph,
  canDuplicate,
  effectiveFit,
  SectionIcon,
  TILE_ACTION_STYLE,
  tabDisplayName,
  useBranding,
  appUrl,
} from 'depictio-react-core';
import type { DashboardSummary, FilterSectionSpec } from 'depictio-react-core';
import { resolveTabColor, resolveTabIcon, tabImageSrc } from '../chrome/Sidebar';

/**
 * Edit menu rendered as a chrome action icon (passed via the
 * `extraActions` slot on `ComponentChrome`). Sits inside the same hover
 * cluster as metadata/fullscreen/download/reset — single z-index, single
 * hover state, no overlap with the input widget. Provides a Mantine Menu
 * with Edit / Duplicate / Delete actions:
 *
 *   - Edit:      navigates to the React edit page at
 *                /dashboard-edit/{id}/component/edit/{componentId}
 *   - History:   fires `onOpenHistory` — opens this component across versions
 *   - Duplicate: fires `onDuplicate` — parent clones metadata + layout, POSTs /save
 *   - Copy to tab…: fires `onCopyToTab` — parent adds a copy to the picked
 *                sibling tab's document and saves that tab
 *   - Highlight on…: fires `onHighlightOnTab` — parent adds a highlight of
 *                this figure (a reference, not a copy) to the picked tab
 *   - Delete:    fires `onDelete` — parent is responsible for the actual API call
 *
 * "Move to section" is a second page inside the same dropdown rather than a
 * fourth action: the list is as long as the dashboard has sections, and it
 * would otherwise be the thing that pushes Delete off the bottom of a viewport.
 * "Copy to tab…" and "Highlight on…" open a page of sibling tabs the same way.
 *
 * History lives in this menu rather than as its own hover icon because it is
 * an editing affordance: it can restore the component, and it is offered only
 * where the caller can write. A second always-visible icon would also compete
 * with the chrome cluster this one deliberately joins.
 *
 * Hidden via the `editMode` prop so the same renderer tree can be reused for
 * read-only mode.
 */

/** The types that publish a height of their own, the ones `fitLayoutHeights`
 *  has a policy for. Mirrors `FIT_POLICIES` in depictio-react-core's autofit. */
const AUTOFITTABLE_COMPONENT_TYPES = new Set([
  'text',
  'card',
  'table',
  'figure',
  'advanced_viz',
]);

/** Steps for the per-figure font-size multiplier. Wider than the
 *  dashboard-wide preference on purpose: axis labels on a dense figure are
 *  the case that motivates going up to 2×. */
const FONT_SCALE_STEPS = [0.7, 0.85, 1, 1.15, 1.3, 1.5, 1.75, 2];

function nearestStepIndex(scale: number): number {
  let best = FONT_SCALE_STEPS.indexOf(1);
  let bestDist = Infinity;
  FONT_SCALE_STEPS.forEach((step, idx) => {
    const dist = Math.abs(step - scale);
    if (dist < bestDist) {
      best = idx;
      bestDist = dist;
    }
  });
  return best;
}

interface GridItemEditOverlayProps {
  dashboardId: string;
  componentId: string;
  editMode: boolean;
  onDelete: (componentId: string) => void;
  /**
   * Optional duplicate handler. When omitted, the menu item is hidden so the
   * overlay degrades cleanly in callers that haven't wired the action yet.
   */
  onDuplicate?: (componentId: string) => void;
  /**
   * Component type from `stored_metadata`. Duplicate is only meaningful for
   * card/interactive/figure — other types (table/multiqc/text) hide the item.
   */
  componentType?: string;
  /**
   * Sections this component could join — the grid's list for a normal
   * component, the filter panel's for an interactive one. Omitted (with the
   * move actions hidden) by callers that don't manage sections. Full specs
   * rather than names so each entry can carry the section's own icon and
   * colour, which is how a section is recognised everywhere else.
   */
  sections?: FilterSectionSpec[];
  /** The section this component is currently in, if any. */
  currentSection?: string | null;
  /** `null` clears the section. Moving an interactive component moves its whole
   *  group; the caller is responsible for that. */
  onMoveToSection?: (componentId: string, section: string | null) => void;
  /** Size of the group that would move with this component, when > 1. Shown so
   *  the user isn't surprised that three controls moved rather than one. */
  groupSize?: number;
  /** Current per-component font-size multiplier (`font_scale` on the
   *  component's stored_metadata). Defaults to 1. */
  fontScale?: number;
  /** Fires with the new multiplier when the user steps the font-size control.
   *  Only rendered for figure components; omit to hide the control. */
  onFontScale?: (componentId: string, scale: number) => void;
  /** Sibling tabs this component can be copied to, the current one left out.
   *  The caller omits it for a type that cannot be copied (see
   *  `canCopyToTab`); omitted or empty hides "Copy to tab…". */
  copyTargets?: DashboardSummary[];
  onCopyToTab?: (componentId: string, targetDashboardId: string) => void;
  /** Tabs this figure can be highlighted on, the current one left out. The
   *  caller omits it for a component a highlight cannot show (see
   *  `canHighlight`); omitted or empty hides "Highlight on…". */
  highlightTargets?: DashboardSummary[];
  onHighlightOnTab?: (componentId: string, targetDashboardId: string) => void;
  /** Replaces the default "Edit" (a navigation to the builder). The Guide
   *  shows the real menu and says what each item does instead of doing it. */
  onEdit?: (componentId: string) => void;
  /** The component's `fit` (`stored_metadata.fit`). Undefined means the
   *  per-type default. */
  fit?: 'auto' | 'fixed' | null;
  /** Puts a tile back under autofit after a manual resize (or opts a figure
   *  in). Omit to hide the item. */
  onResetFit?: (componentId: string) => void;
  /**
   * Optional component-history handler. Hidden when absent, or when the
   * dashboard has no recorded versions — an action that can only ever open an
   * empty pane is worse than no action.
   */
  onOpenHistory?: (componentId: string) => void;
}

const GridItemEditOverlay: React.FC<GridItemEditOverlayProps> = ({
  dashboardId,
  componentId,
  editMode,
  onDelete,
  onDuplicate,
  componentType,
  sections,
  currentSection,
  onMoveToSection,
  groupSize = 1,
  fontScale,
  onFontScale,
  copyTargets,
  onCopyToTab,
  highlightTargets,
  onHighlightOnTab,
  onEdit,
  fit,
  onResetFit,
  onOpenHistory,
}) => {
  // Tabs are listed with the icon and colour their sidebar pill wears.
  const brand = useBranding();
  const isDark = useComputedColorScheme('light') === 'dark';

  if (!editMode) return null;

  const handleEdit = () => {
    if (onEdit) {
      onEdit(componentId);
      return;
    }
    window.location.assign(
      appUrl(`/dashboard-edit/${dashboardId}/component/edit/${componentId}`),
    );
  };

  const handleDuplicate = () => {
    onDuplicate?.(componentId);
  };

  const handleDelete = () => {
    onDelete(componentId);
  };

  const showDuplicate = !!onDuplicate && !!componentType && canDuplicate(componentType);

  // No sections declared yet means nothing to move into — the Sections manager
  // is where that starts, so offering only "No section" here would be a dead
  // end.
  const showMoveToSection = !!onMoveToSection && !!sections?.length;

  const showCopyToTab = !!onCopyToTab && !!copyTargets?.length;
  const showHighlightOn = !!onHighlightOnTab && !!highlightTargets?.length;
  // "Size to content" is offered on the types that can answer with a height of
  // their own, and only when the tile is not already following its content  -
  // after a manual resize, or on a figure, which holds its authored aspect
  // ratio until someone asks for this.
  const showResetFit =
    !!onResetFit &&
    !!componentType &&
    AUTOFITTABLE_COMPONENT_TYPES.has(componentType) &&
    effectiveFit(componentType, fit) !== 'auto';

  // Per-figure font-size multiplier (#854 follow-up). Figures only: their
  // whole Plotly layout font (axis labels, ticks, legend) follows it.
  const showFontScale = !!onFontScale && componentType === 'figure';
  const currentScale = fontScale && fontScale > 0 ? fontScale : 1;
  const scaleIdx = nearestStepIndex(currentScale);
  const canScaleDown = scaleIdx > 0;
  const canScaleUp = scaleIdx < FONT_SCALE_STEPS.length - 1;

  // The tick goes on the right, so the section icons keep the left column and
  // every label starts at the same x — the icon is what identifies a section
  // at a glance, and it should read as the same mark as in the section header.
  const tick = (selected: boolean) =>
    selected ? <Icon icon="mdi:check" width={14} /> : undefined;

  // Every edit action is its own entry, so the tile's "More" list shows them
  // flat under "Manage" instead of a second menu behind one icon. Actions with
  // a list (tabs, sections, font size) open that list next to their entry.
  const entry = (
    key: string,
    style: { icon: string; label: string; color?: string },
    onClick: () => void,
    testId?: string,
  ) => (
    <ActionIcon
      key={key}
      variant="subtle"
      size="sm"
      color={style.color}
      aria-label={style.label}
      data-testid={testId}
      onClick={onClick}
    >
      <Icon icon={style.icon} width={16} />
    </ActionIcon>
  );
  const listEntry = (
    key: string,
    style: { icon: string; label: string },
    items: React.ReactNode,
  ) => (
    <Menu key={key} position="left-start" withinPortal shadow="md" width={220}>
      <Menu.Target>
        <ActionIcon variant="subtle" size="sm" aria-label={style.label}>
          <Icon icon={style.icon} width={16} />
        </ActionIcon>
      </Menu.Target>
      <Menu.Dropdown>
        <ScrollArea.Autosize mah={240} type="auto">
          {items}
        </ScrollArea.Autosize>
      </Menu.Dropdown>
    </Menu>
  );
  const tabItems = (targets: DashboardSummary[] | undefined, pick: (id: string) => void) =>
    targets?.map((tab) => {
      const isParent = !tab.parent_dashboard_id;
      const image = tabImageSrc(tab, isParent, isDark);
      return (
        <Menu.Item
          key={tab.dashboard_id}
          leftSection={
            image ? (
              <img src={appUrl(image)} alt="" width={14} height={14} style={{ objectFit: 'contain' }} />
            ) : (
              <Glyph
                icon={resolveTabIcon(tab, isParent)}
                color={resolveTabColor(tab, isParent, brand)}
                size={14}
              />
            )
          }
          onClick={() => pick(tab.dashboard_id)}
        >
          {tabDisplayName(tab)}
        </Menu.Item>
      );
    });
  return (
    <>
      {entry('edit', EDIT_MENU_STYLE.edit, handleEdit)}
      {onOpenHistory &&
        entry('history', EDIT_MENU_STYLE.history, () => onOpenHistory(componentId), 'component-history-action')}
      {showDuplicate && entry('duplicate', EDIT_MENU_STYLE.duplicate, handleDuplicate)}
      {showHighlightOn &&
        listEntry(
          'highlight',
          EDIT_MENU_STYLE.highlight,
          tabItems(highlightTargets, (id) => onHighlightOnTab?.(componentId, id)),
        )}
      {showCopyToTab &&
        listEntry(
          'copy',
          EDIT_MENU_STYLE['copy-tab'],
          tabItems(copyTargets, (id) => onCopyToTab?.(componentId, id)),
        )}
      {showMoveToSection &&
        listEntry(
          'move',
          EDIT_MENU_STYLE['move-section'],
          <>
            {sections?.map((spec) => (
              <Menu.Item
                key={spec.name}
                disabled={spec.name === currentSection}
                leftSection={<SectionIcon spec={spec} size={14} fallbackIcon="mdi:shape-outline" />}
                rightSection={tick(spec.name === currentSection)}
                onClick={() => onMoveToSection?.(componentId, spec.name)}
              >
                {spec.name}
              </Menu.Item>
            ))}
            <Menu.Item
              disabled={!currentSection}
              leftSection={<SectionIcon size={14} fallbackIcon="mdi:circle-off-outline" />}
              onClick={() => onMoveToSection?.(componentId, null)}
            >
              No section
            </Menu.Item>
          </>,
        )}
      {showResetFit &&
        entry(
          'fit',
          { icon: 'tabler:arrow-autofit-height', label: 'Reset to auto height' },
          () => onResetFit!(componentId),
        )}
      {showFontScale &&
        listEntry(
          'font',
          EDIT_MENU_STYLE['font-size'],
          FONT_SCALE_STEPS.map((step) => (
            <Menu.Item
              key={step}
              rightSection={tick(step === FONT_SCALE_STEPS[scaleIdx])}
              onClick={() => onFontScale!(componentId, step)}
            >
              {Math.round(step * 100)}%
            </Menu.Item>
          )),
        )}
      {entry('delete', EDIT_MENU_STYLE.delete, handleDelete)}
    </>
  );
};

export default GridItemEditOverlay;
