/**
 * Interactive component builder. Mirrors design_interactive() at
 * depictio/dash/modules/interactive_component/design_ui.py:22-317 verbatim:
 *
 *   1. Title (TextInput)
 *   2. Column (Select)
 *   3. Variant (Select — interactive component type)
 *   4. Color (ColorInput, with theme-auto placeholder)
 *   5. Icon (Select with searchable icon list)
 *   6. Title Size (Select)
 *
 * No min/max/marks/default-range fields — those are computed at render time
 * from the column's precomputed specs, mirroring Dash's stepper. Variant
 * subforms intentionally not rendered here.
 *
 * The right pane shows the live preview (`InteractivePreview`) of the chosen
 * control, identical to the Dash "Resulting interactive component" panel.
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  Autocomplete,
  Center,
  ColorInput,
  SegmentedControl,
  Select,
  Stack,
  Text,
  TextInput,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  CheckboxSwitchRenderer,
  DatePickerRenderer,
  fetchDashboard,
  interactiveAccentRaw,
  MultiSelectRenderer,
  RangeSliderRenderer,
  SegmentedControlRenderer,
  SliderRenderer,
  TextInputRenderer,
} from 'depictio-react-core';
import type { StoredMetadata } from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import type { BuilderState } from '../store/useBuilderStore';
import { buildInteractive } from '../buildMetadata';
import { useBuilderPreviewFilters } from '../useBuilderPreviewFilters';
import ColumnSelect from '../shared/ColumnSelect';
import DesignShell from '../shared/DesignShell';
import { BuilderSection, BuilderSections, Field, SwitchField } from '../shared/BuilderSections';
import DescriptionSection from '../shared/DescriptionSection';
import PlacementSection from '../shared/PlacementSection';
import PreviewPanel from '../shared/PreviewPanel';
import { inputMethodsForType } from '../aggFunctions';

const VARIANT_ICONS: Record<string, string> = {
  Select: 'mdi:menu-down',
  MultiSelect: 'mdi:filter-variant',
  SegmentedControl: 'mdi:button-cursor',
  TextInput: 'mdi:magnify',
  Slider: 'bx:slider',
  RangeSlider: 'bx:slider-alt',
  DateRangePicker: 'mdi:calendar',
  Switch: 'mdi:toggle-switch',
  Checkbox: 'mdi:checkbox-marked-outline',
};

// Started as a verbatim copy of the Dash builder's list (design_ui.py), which
// no longer exists — this is the list now.
const ICON_OPTIONS: { value: string; label: string }[] = [
  { value: 'bx:slider-alt', label: 'Slider Alt' },
  { value: 'mdi:chart-line', label: 'Chart Line' },
  { value: 'mdi:counter', label: 'Counter' },
  { value: 'mdi:thermometer', label: 'Thermometer' },
  { value: 'mdi:water', label: 'Water' },
  { value: 'mdi:flask', label: 'Flask' },
  { value: 'mdi:air-filter', label: 'Air Filter' },
  { value: 'mdi:flash', label: 'Flash' },
  { value: 'mdi:gauge', label: 'Gauge' },
  { value: 'mdi:water-percent', label: 'Water Percent' },
  { value: 'mdi:ruler', label: 'Ruler' },
  { value: 'mdi:blur', label: 'Blur' },
  { value: 'mdi:leaf', label: 'Leaf' },
  { value: 'mdi:check-circle', label: 'Check Circle' },
  { value: 'mdi:target', label: 'Target' },
  { value: 'mdi:bullseye-arrow', label: 'Bullseye Arrow' },
  { value: 'mdi:flask-empty', label: 'Flask Empty' },
  { value: 'mdi:shield-check', label: 'Shield Check' },
  { value: 'mdi:chart-bell-curve', label: 'Chart Bell Curve' },
  { value: 'mdi:scatter-plot', label: 'Scatter Plot' },
  { value: 'mdi:alert-circle', label: 'Alert Circle' },
  { value: 'mdi:sine-wave', label: 'Sine Wave' },
  { value: 'mdi:beaker', label: 'Beaker' },
  { value: 'mdi:speedometer', label: 'Speedometer' },
  { value: 'mdi:flash-outline', label: 'Flash Outline' },
  { value: 'mdi:trending-up', label: 'Trending Up' },
  { value: 'mdi:dna', label: 'DNA' },
  { value: 'mdi:map-marker-path', label: 'Map Marker Path' },
  { value: 'mdi:content-copy', label: 'Content Copy' },
  { value: 'mdi:form-select', label: 'Select' },
  { value: 'mdi:radiobox-marked', label: 'Radio' },
  { value: 'mdi:checkbox-marked', label: 'Checkbox' },
  { value: 'mdi:toggle-switch', label: 'Switch' },
  { value: 'mdi:calendar-range', label: 'Calendar' },
  // Domain icons the shipped reference dashboards use, for the same reason as
  // the card builder's list: a filter authored in YAML must stay editable.
  { value: 'mdi:bacteria', label: 'Bacteria' },
  { value: 'mdi:virus', label: 'Virus' },
  { value: 'mdi:family-tree', label: 'Phylogeny' },
  { value: 'mdi:city', label: 'City' },
  { value: 'mdi:waves', label: 'Waves' },
  { value: 'mdi:image-filter', label: 'Image Filter' },
];

interface InteractiveConfig {
  interactive_component_type?: string;
  column_name?: string;
  column_type?: string;
  title?: string;
  color?: string;
  icon_name?: string;
  // Left-panel placement — consumed by FilterPanel in depictio-react-core.
  section?: string;
  group?: string;
  placement?: string;
  show_marks?: boolean;
  /** Slider / RangeSlider: ticks keep their labels unless this is false. */
  show_mark_labels?: boolean;
  // The other two names a stored colour has carried (see `interactiveAccentRaw`):
  // only read, to seed `color` when an existing component is opened.
  icon_color?: string;
  custom_color?: string;
  // Only read when the control sits in a filter bar (a grid section shown as
  // a strip): a shorter name than the title, and whether the icon badge shows.
  strip_label?: string;
  strip_icon?: boolean;
  /** RangeSlider only: draw the column's histogram above the slider. */
  show_histogram?: boolean;
  /** Select only: the filter always holds one value, the first option of its
   *  list until another is picked (see `alwaysSelected.ts` in
   *  depictio-react-core). */
  always_selected?: boolean;
  /** TextInput only: hint in the empty box, letter case, and how the text is
   *  matched (a regular expression, or literally). */
  placeholder?: string;
  case_sensitive?: boolean;
  match_mode?: 'regex' | 'contains';
}

/** Variants whose renderers read `show_marks`. */
const MARKS_VARIANTS = ['Slider', 'RangeSlider', 'Timeline'];
/** Variants whose renderers read `show_mark_labels`. */
const MARK_LABEL_VARIANTS = ['Slider', 'RangeSlider'];
/** Variants whose renderers read `show_histogram`. */
const HISTOGRAM_VARIANTS = ['RangeSlider'];
/** Mirrors TOP_PANEL_INTERACTIVE_TYPES in depictio/models/components/constants.py. */
const TOP_PLACEMENT_VARIANTS = ['Timeline', 'SegmentedControl'];

/**
 * Live preview that mounts the SAME renderer the dashboard grid uses
 * (SliderRenderer, RangeSliderRenderer, MultiSelectRenderer, …) with a
 * synthetic metadata pointing at the user's chosen column. So the preview is
 * pixel-identical to the final rendered component, including slider mark
 * values, icon coloring, and the dimmed current-value readout.
 *
 * Sized to ~320px (a typical interactive cell in the dashboard), so it
 * doesn't dominate the right pane.
 */
const InteractivePreview: React.FC = () => {
  const config = useBuilderStore((s) => s.config) as InteractiveConfig;
  const dcId = useBuilderStore((s) => s.dcId);
  const wfId = useBuilderStore((s) => s.wfId);
  const existing = useBuilderStore((s) => s.existing);
  const previewFilters = useBuilderPreviewFilters();

  const { interactive_component_type, column_name } = config;

  if (!column_name || !interactive_component_type || !dcId) {
    return (
      <PreviewPanel
        empty
        emptyMessage="Pick a column and control type to see a live preview."
        minHeight={180}
      />
    );
  }

  // The metadata the save would write, from the same function: colour, marks,
  // icon and title therefore come from one place for the preview and the
  // dashboard, and an existing component keeps the stored keys the form does
  // not edit (`default_state`'s scale and mark count, `title_color`, ...).
  // Only `index` is a stable preview key, so renderer-internal caches dedupe
  // correctly across rerenders.
  const metadata = buildInteractive(
    { config } as BuilderState,
    {
      index: `__preview__:${dcId}:${column_name}:${interactive_component_type}`,
      component_type: 'interactive',
      wf_id: wfId || undefined,
      dc_id: dcId,
    },
    existing ? { ...existing } : {},
  );

  // A grouped control renders compact inside its group's card, so preview it so.
  const grouped = Boolean(config.group?.trim());
  // The dashboard's active filters (minus this component's own) so the
  // control previews the option sets / ranges viewers will actually see.
  let renderer: React.ReactNode;
  switch (interactive_component_type) {
    case 'MultiSelect':
    case 'Select':
      renderer = <MultiSelectRenderer metadata={metadata} filters={previewFilters} />;
      break;
    case 'RangeSlider':
      renderer = (
        <RangeSliderRenderer metadata={metadata} filters={previewFilters} compact={grouped} />
      );
      break;
    case 'Slider':
      renderer = (
        <SliderRenderer metadata={metadata} filters={previewFilters} compact={grouped} />
      );
      break;
    case 'DateRangePicker':
    case 'DatePicker':
      renderer = <DatePickerRenderer metadata={metadata} filters={previewFilters} />;
      break;
    case 'SegmentedControl':
      renderer = <SegmentedControlRenderer metadata={metadata} filters={previewFilters} />;
      break;
    case 'TextInput':
      renderer = <TextInputRenderer metadata={metadata} filters={previewFilters} compact={grouped} />;
      break;
    case 'Switch':
    case 'Checkbox':
      renderer = <CheckboxSwitchRenderer metadata={metadata} filters={previewFilters} />;
      break;
    default:
      renderer = null;
  }

  return (
    <PreviewPanel minHeight={180}>
      <Center style={{ width: '100%', padding: '0.5rem' }}>
        <div style={{ width: 320, maxWidth: '100%' }}>{renderer}</div>
      </Center>
    </PreviewPanel>
  );
};

const InteractiveBuilder: React.FC = () => {
  const config = useBuilderStore((s) => s.config) as InteractiveConfig;
  const patchConfig = useBuilderStore((s) => s.patchConfig);
  const cols = useBuilderStore((s) => s.cols);
  const dashboardId = useBuilderStore((s) => s.dashboardId);
  const componentId = useBuilderStore((s) => s.componentId);

  // The dashboard's other interactive components, used only to suggest the
  // group names already in use. Group stays free text, so a failed fetch
  // degrades to "no suggestions" rather than blocking authoring. (Section is
  // picked from the dashboard's declared list by `PlacementSection` instead.)
  const [siblings, setSiblings] = useState<StoredMetadata[]>([]);
  useEffect(() => {
    if (!dashboardId) return;
    let cancelled = false;
    fetchDashboard(dashboardId)
      .then((dash) => {
        if (cancelled) return;
        setSiblings(
          (dash.stored_metadata || []).filter(
            (m) =>
              m.component_type === 'interactive' &&
              String(m.index) !== String(componentId),
          ),
        );
      })
      .catch((err) => {
        console.warn('[InteractiveBuilder] section/group suggestions unavailable:', err);
      });
    return () => {
      cancelled = true;
    };
  }, [dashboardId, componentId]);

  // Groups are scoped to the chosen section: a group may not span two sections
  // (validate_interactive_groups in depictio/models/models/dashboards.py), so
  // offering another section's groups here would only produce invalid YAML.
  const groupOptions = useMemo(() => {
    const scope = config.section
      ? siblings.filter((m) => m.section === config.section)
      : siblings.filter((m) => !m.section);
    return [
      ...new Set(scope.map((m) => m.group).filter((g): g is string => Boolean(g))),
    ].sort();
  }, [siblings, config.section]);

  const nunique = useMemo<number | undefined>(() => {
    if (!config.column_name) return undefined;
    const c = cols.find((c) => c.name === config.column_name);
    const v = c?.specs?.nunique;
    return typeof v === 'number' ? v : undefined;
  }, [cols, config.column_name]);

  const variants = useMemo(
    () => inputMethodsForType(config.column_type, nunique),
    [config.column_type, nunique],
  );

  // Auto-pick a sensible default variant when the column type changes and
  // the current selection is no longer valid.
  useEffect(() => {
    if (!config.interactive_component_type && variants.length) {
      patchConfig({ interactive_component_type: variants[0].value });
    } else if (
      config.interactive_component_type &&
      !variants.some((v) => v.value === config.interactive_component_type)
    ) {
      patchConfig({ interactive_component_type: variants[0]?.value ?? null });
    }
  }, [config.column_type, variants, config.interactive_component_type, patchConfig]);

  // Defaults applied once on first mount, mirroring Dash design_ui defaults
  // (Icon='bx:slider-alt'). No title size: interactive titles render at one
  // fixed size so the Filters panel stays uniform — see
  // `components/interactive/frame.tsx` in depictio-react-core.
  useEffect(() => {
    patchConfig({
      icon_name: config.icon_name ?? 'bx:slider-alt',
      // An existing component may carry its colour under `icon_color` or
      // `custom_color` (YAML-authored); the renderers read those too, so the
      // field has to show what the dashboard draws.
      color: config.color || interactiveAccentRaw(config as StoredMetadata) || '',
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const selected = config.interactive_component_type;
  const supportsTop = TOP_PLACEMENT_VARIANTS.includes(selected ?? '');
  const supportsMarks = MARKS_VARIANTS.includes(selected ?? '');
  const supportsHistogram = HISTOGRAM_VARIANTS.includes(selected ?? '');
  const supportsAlwaysSelected = selected === 'Select';
  const isTextInput = selected === 'TextInput';
  const supportsMarkLabels = MARK_LABEL_VARIANTS.includes(selected ?? '');
  // What the renderer does with `show_marks` unset: ticks for a control on its
  // own, none inside a group's compact card.
  const ticksShown = config.show_marks ?? !config.group?.trim();

  // Switching an existing top-placed Timeline to another variant would leave
  // `placement: 'top'` on a type the model rejects, so drop it here as well as
  // in buildInteractive — the user sees the control revert instead of hitting
  // a save error.
  useEffect(() => {
    if (config.placement === 'top' && !supportsTop) {
      patchConfig({ placement: 'left' });
    }
  }, [config.placement, supportsTop, patchConfig]);

  const form = (
    <BuilderSections builder="interactive" required={['control']}>
      <BuilderSection
        value="control"
        icon="mdi:tune-variant"
        title="Control"
        subtitle="The column it filters and the kind of control"
      >
        <Stack gap="md">
          <TextInput
            label="Interactive component title"
            value={config.title ?? ''}
            onChange={(e) => patchConfig({ title: e.currentTarget.value })}
            leftSection={<Icon icon="mdi:format-title" width={14} />}
          />

          <ColumnSelect
            label="Select your column"
            value={config.column_name}
            onChange={(name, type) =>
              patchConfig({ column_name: name, column_type: type })
            }
            required
          />

          <Select
            label="Select your interactive component"
            placeholder={
              !config.column_type
                ? 'Pick a column first'
                : variants.length === 0
                  ? 'No interactive controls for this column type'
                  : 'Pick a control type'
            }
            data={variants.map((v) => ({ value: v.value, label: v.label }))}
            value={selected ?? null}
            onChange={(val) => patchConfig({ interactive_component_type: val })}
            leftSection={
              <Icon
                icon={VARIANT_ICONS[selected ?? ''] || 'bx:slider-alt'}
                width={14}
              />
            }
            disabled={!config.column_type || variants.length === 0}
            allowDeselect={false}
          />

          {isTextInput && (
            <>
              <TextInput
                label="Placeholder"
                description="Hint shown in the empty box, “e.g. ^CCA|GG$”"
                value={config.placeholder ?? ''}
                onChange={(e) => patchConfig({ placeholder: e.currentTarget.value })}
              />
              <Field
                label="Match as"
                description="A regular expression keeps GGG$ (ends with GGG), ^ACG (starts with ACG), A{5,} (a run of five A). Literal text matches the characters as typed."
              >
                <SegmentedControl
                  fullWidth
                  size="xs"
                  value={config.match_mode === 'contains' ? 'contains' : 'regex'}
                  onChange={(val) => patchConfig({ match_mode: val as 'regex' | 'contains' })}
                  data={[
                    { value: 'regex', label: 'Regular expression' },
                    { value: 'contains', label: 'Literal text' },
                  ]}
                />
              </Field>
              <SwitchField
                label="Match letter case"
                description="Off by default: ACG also finds acg."
                checked={config.case_sensitive === true}
                onChange={(checked) => patchConfig({ case_sensitive: checked })}
              />
            </>
          )}

          {supportsAlwaysSelected && (
            <SwitchField
              label="Always hold a value"
              description="Opens on the first value of the list and cannot be cleared; a pick replaces it. For tabs that show one unit at a time."
              checked={config.always_selected === true}
              onChange={(checked) => patchConfig({ always_selected: checked })}
            />
          )}
        </Stack>
      </BuilderSection>

      <BuilderSection
        value="appearance"
        icon="mdi:palette-outline"
        title="Colour & icon"
        subtitle="How the control is tinted and the icon beside its title"
      >
        <Stack gap="md">
          <ColorInput
            label="Color"
            description="Component color (leave empty for auto theme)"
            value={config.color ?? ''}
            onChange={(val) => patchConfig({ color: val })}
            format="hex"
            placeholder="Auto (follows theme)"
            swatches={[
              '#9966cc', // purple
              '#228be6', // blue
              '#15aabf', // teal
              '#40c057', // green
              '#fab005', // yellow
              '#fd7e14', // orange
              '#e6779f', // pink
              '#fa5252', // red
              '#7950f2', // violet
              '#000000', // black
            ]}
          />

          <Select
            label="Icon"
            description="Select an icon for your component"
            data={ICON_OPTIONS}
            value={config.icon_name ?? 'bx:slider-alt'}
            onChange={(val) =>
              patchConfig({ icon_name: val ?? 'bx:slider-alt' })
            }
            searchable
            clearable={false}
            leftSection={
              <Icon
                icon={config.icon_name || 'bx:slider-alt'}
                width={14}
              />
            }
          />
        </Stack>
      </BuilderSection>

      {/* Its own section rather than a sub-heading of the colours: these two
          fields only exist for the bar, and say so in their title. */}
      <BuilderSection
        value="filter-bar"
        icon="mdi:tune-variant"
        title="In a filter bar"
        subtitle="How the control reads when it sits in a bar on the dashboard"
      >
        <Stack gap="md">
          <Text size="xs" c="dimmed">
            Used when this control’s section is a filter bar, or a section’s own bar (see
            Placement). In the filter panel it shows its title and icon as usual.
          </Text>

          <TextInput
            label="Short label in the bar"
            description="Replaces the title in the bar, where room is short (“City” for “Sampling city”). The title stays one hover away."
            placeholder={config.title?.trim() || 'Same as the title'}
            value={config.strip_label ?? ''}
            onChange={(e) => patchConfig({ strip_label: e.currentTarget.value })}
            maxLength={40}
          />

          <SwitchField
            label="Show icon badge"
            description="The control’s icon in a small coloured square before the label. Off, the label keeps its place in line with the others."
            checked={config.strip_icon !== false}
            onChange={(checked) => patchConfig({ strip_icon: checked })}
          />
        </Stack>
      </BuilderSection>

      <DescriptionSection />
      <PlacementSection />

      <BuilderSection
        value="panel"
        icon="mdi:card-multiple-outline"
        title="Panel layout"
        subtitle="Grouping with other controls, panel position, tick marks, histogram"
      >
        <Stack gap="md">
          <Text size="xs" c="dimmed">
            Groups stack a few related controls inside one compact card, within
            whichever section this control belongs to. Leave it empty to render
            the control on its own.
          </Text>

          <Autocomplete
            label="Group"
            description="Controls sharing a group render together in one collapsible card"
            placeholder="No group"
            data={groupOptions}
            value={config.group ?? ''}
            onChange={(val) => patchConfig({ group: val })}
            leftSection={<Icon icon="mdi:card-multiple-outline" width={14} />}
            clearable
          />

          <Field
            label="Position"
            description={
              supportsTop
                ? 'In the left filter panel, or the full-width strip under the dashboard.'
                : 'In the left filter panel. The full-width strip is reserved for the Timeline control.'
            }
          >
            <SegmentedControl
              fullWidth
              size="xs"
              value={config.placement === 'top' ? 'top' : 'left'}
              onChange={(val) => patchConfig({ placement: val })}
              data={[
                { value: 'left', label: 'Left panel' },
                { value: 'top', label: 'Bottom strip', disabled: !supportsTop },
              ]}
            />
          </Field>

          {supportsMarks && (
            <SwitchField
              label="Show tick marks"
              description="On by default; off by default inside a group for a denser panel"
              checked={ticksShown}
              onChange={(checked) => patchConfig({ show_marks: checked })}
            />
          )}

          {supportsMarkLabels && (
            <SwitchField
              label="Show tick labels"
              description="The values written under the ticks. Off keeps the ticks alone."
              checked={ticksShown && config.show_mark_labels !== false}
              disabled={!ticksShown}
              onChange={(checked) => patchConfig({ show_mark_labels: checked })}
            />
          )}

          {supportsHistogram && (
            <SwitchField
              label="Show histogram"
              description="Draw the column's distribution above the slider handles"
              checked={config.show_histogram === true}
              onChange={(checked) => patchConfig({ show_histogram: checked })}
            />
          )}
        </Stack>
      </BuilderSection>
    </BuilderSections>
  );

  return <DesignShell formSlot={form} previewSlot={<InteractivePreview />} />;
};

export default InteractiveBuilder;
