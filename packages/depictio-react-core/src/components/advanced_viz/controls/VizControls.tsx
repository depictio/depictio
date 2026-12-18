import React, { createContext, useContext } from 'react';
import {
  Box,
  Divider,
  MultiSelect,
  NumberInput,
  SegmentedControl,
  Select,
  Slider,
  Stack,
  Switch,
  Text,
  type MultiSelectProps,
  type NumberInputProps,
  type SegmentedControlProps,
  type SelectProps,
  type SliderProps,
  type SwitchProps,
} from '@mantine/core';
import { useFullscreenPortalTarget } from '../../chrome/useFullscreenPortalTarget';
import { planGroup } from '../controlsDock';
import {
  ChangedDot,
  ChoiceChip,
  SwitchChip,
  ValueChip,
  useChipModified,
} from './VizChips';

/**
 * One layout for every advanced-viz control, wherever it is drawn: the chips
 * and settings panel of a tile, the settings popovers of the map and the
 * genome browser, and the inspector.
 *
 * The rules, so a tile reads as one grid rather than a pile of widgets:
 *
 *  - every control is `size="xs"` and sits in a cell at least one xs input
 *    tall, its content centred in that band, so a Switch, a slider and a
 *    number box line up on one row;
 *  - only dropdowns (`VizSelect`, `VizMultiSelect`) carry a title above the
 *    input. Everything else is labelled on its own row: a Switch by its own
 *    label, the rest by a compact label to the left (`VizInlineField`), which
 *    is also the control's aria-label;
 *  - width belongs to the container, not the renderer, so the wrappers take
 *    no `w`: cells fill the full width of the column.
 *
 * Renderers hand the frame a *fragment* of these, never a pre-arranged Stack,
 * so the container decides the arrangement (`VizControlsGrid`).
 */

/**
 * Mantine's xs input height (its `--input-height-xs`, which Mantine only
 * defines on input elements), the band every control cell is centred in.
 */
export const VIZ_CONTROL_HEIGHT = 'calc(1.875rem * var(--mantine-scale))';


function ariaFrom(label: React.ReactNode, explicit?: string): string | undefined {
  if (explicit) return explicit;
  return typeof label === 'string' || typeof label === 'number' ? String(label) : undefined;
}

/** A control box one input tall with its content vertically centred. */
export const VizControlCell: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Box style={{ display: 'flex', alignItems: 'center', minHeight: VIZ_CONTROL_HEIGHT, minWidth: 0 }}>
    {children}
  </Box>
);

/**
 * Which container the controls are drawn in, published by `VizControlsGrid`.
 * `column` is one row per control (the settings panel, the popovers, the
 * inspector); `chips` is the tile's chip bar, where every control becomes a
 * chip that opens its own editor.
 */
export type VizControlsLayout = 'column' | 'chips';

export const VizControlsLayoutContext = createContext<VizControlsLayout>('column');

/** A label with the changed dot after it, when the setting differs. */
function useMarkedLabel(label: React.ReactNode): React.ReactNode {
  const modified = useChipModified(label);
  if (!modified || label === undefined || label === null || label === '') return label;
  return (
    <>
      {label}
      <ChangedDot />
    </>
  );
}

/** Draws `children` as a column control (the inside of a chip's popover). */
const AsColumn: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <VizControlsLayoutContext.Provider value="column">{children}</VizControlsLayoutContext.Provider>
);

export function useVizControlsLayout(): VizControlsLayout {
  return useContext(VizControlsLayoutContext);
}

/** Width of a compact inline control (number box, text or colour input). */
export const VIZ_COMPACT_CONTROL_PX = 110;
/** Width of an inline slider: long enough to drag with some precision. */
export const VIZ_SLIDER_CONTROL_PX = 140;

/**
 * One control row: the label takes the space left on the left, wrapping onto
 * a second line rather than truncating (the full text is also its tooltip),
 * and the control sits at a fixed width on the right, so every control in a
 * column shares one right edge. The row is at least one input tall and its
 * content vertically centred.
 *
 * `controlWidth` is a pixel width, `'auto'` for a control that sizes to its
 * own content (a labelled SegmentedControl), or `'fill'` for one that takes
 * the whole row (an unlabelled SegmentedControl).
 */
export const VizInlineField: React.FC<{
  label?: React.ReactNode;
  controlWidth?: number | 'auto' | 'fill';
  children: React.ReactNode;
}> = ({ label, controlWidth = VIZ_COMPACT_CONTROL_PX, children }) => {
  const layout = useVizControlsLayout();
  const marked = useMarkedLabel(label);
  const hasLabel = label !== undefined && label !== null && label !== '';
  if (layout === 'chips') {
    return (
      <ValueChip label={label} raw={null} shown="Edit">
        <AsColumn>{children}</AsColumn>
      </ValueChip>
    );
  }
  return (
    <StackedInlineField label={hasLabel ? marked : null} controlWidth={controlWidth}>
      {children}
    </StackedInlineField>
  );
};

/** `VizInlineField` in a column. */
const StackedInlineField: React.FC<{
  label: React.ReactNode;
  controlWidth: number | 'auto' | 'fill';
  children: React.ReactNode;
}> = ({ label, controlWidth, children }) => (
  <Box
    style={{
      display: 'flex',
      flexWrap: 'wrap',
      alignItems: 'center',
      gap: 'var(--mantine-spacing-xs)',
      minHeight: VIZ_CONTROL_HEIGHT,
      minWidth: 0,
    }}
  >
    {label !== undefined && label !== null && label !== '' ? (
      <Text
        size="xs"
        fw={500}
        lineClamp={2}
        title={typeof label === 'string' ? label : undefined}
        // Wraps between words only: a label squeezed by a wide control
        // must not break "Highlight" into "Highligh / t". A zero basis lets it
        // take whatever the control leaves; when even its longest word does
        // not fit (a segmented control in the 220 px rail), the row wraps and
        // the control drops onto its own line instead of overflowing.
        style={{
          flex: '1 1 0',
          minWidth: 'min-content',
          wordBreak: 'normal',
          overflowWrap: 'normal',
        }}
      >
        {label}
      </Text>
    ) : null}
    <Box
      style={{
        flex:
          controlWidth === 'fill'
            ? '1 1 0'
            : controlWidth === 'auto'
              ? '0 1 auto'
              : `0 1 ${controlWidth}px`,
        width: typeof controlWidth === 'number' ? controlWidth : undefined,
        minWidth: 0,
        marginLeft: 'auto',
      }}
    >
      {children}
    </Box>
  </Box>
);

/** A row that spans the whole grid: section headings, hints, dividers. */
export const VizFullRow: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <Box style={{ gridColumn: '1 / -1', minWidth: 0 }}>{children}</Box>
);

export type VizSwitchProps = Omit<SwitchProps, 'size'>;

/**
 * A Switch carrying its own label on the left and its track on the right, so
 * the tracks share the right edge the other controls line up on.
 */
const SWITCH_STYLES = {
  root: { width: '100%' },
  body: { justifyContent: 'space-between', alignItems: 'center' },
  labelWrapper: { minWidth: 0 },
} as const;

export const VizSwitch: React.FC<VizSwitchProps> = (props) => {
  const layout = useVizControlsLayout();
  const label = useMarkedLabel(props.label);
  if (layout === 'chips') {
    return (
      <SwitchChip
        label={props.label}
        checked={props.checked}
        onChange={props.onChange}
        aria-label={props['aria-label']}
      />
    );
  }
  return (
    <VizControlCell>
      <Switch
        labelPosition="left"
        styles={SWITCH_STYLES}
        {...props}
        label={label}
        aria-label={props['aria-label'] ?? ariaFrom(props.label)}
        size="xs"
      />
    </VizControlCell>
  );
};

export type VizNumberInputProps = Omit<NumberInputProps, 'size' | 'w'>;

/** A NumberInput with its label inline on the left. */
export const VizNumberInput: React.FC<VizNumberInputProps> = ({
  label,
  'aria-label': ariaLabel,
  ...rest
}) => {
  const layout = useVizControlsLayout();
  if (layout === 'chips') {
    const v = rest.value;
    return (
      <ValueChip
        label={label}
        aria-label={ariaLabel}
        raw={v ?? null}
        shown={v === undefined || v === '' ? '—' : String(v)}
        resetTo={rest.onChange ? (init) => rest.onChange?.(init as number | string) : undefined}
      >
        <AsColumn>
          <VizNumberInput label={label} aria-label={ariaLabel} {...rest} />
        </AsColumn>
      </ValueChip>
    );
  }
  return (
    <VizInlineField label={label}>
      <NumberInput {...rest} size="xs" aria-label={ariaFrom(label, ariaLabel)} />
    </VizInlineField>
  );
};

export type VizSliderProps = Omit<SliderProps, 'size' | 'w' | 'label' | 'thumbLabel'> & {
  /** Inline label on the left (not Mantine's thumb label). */
  label?: React.ReactNode;
  /**
   * Mantine's thumb tooltip, forwarded as Slider `label`. (Mantine's own
   * `thumbLabel`, the thumb's aria-label, is set from `label` instead.)
   */
  thumbLabel?: React.ReactNode | ((value: number) => React.ReactNode);
};

/** A Slider with its label inline on the left. */
export const VizSlider: React.FC<VizSliderProps> = ({
  label,
  thumbLabel,
  'aria-label': ariaLabel,
  ...rest
}) => {
  const layout = useVizControlsLayout();
  if (layout === 'chips') {
    const v = rest.value;
    const shown =
      typeof thumbLabel === 'function' && v !== undefined
        ? thumbLabel(v)
        : v !== undefined
          ? Number.isInteger(v)
            ? String(v)
            : String(Math.round(v * 100) / 100)
          : '—';
    return (
      <ValueChip
        label={label}
        aria-label={ariaLabel}
        raw={v ?? null}
        shown={typeof shown === 'string' || typeof shown === 'number' ? String(shown) : String(v)}
        resetTo={
          rest.onChange
            ? (init) => {
                rest.onChange?.(init as number);
                rest.onChangeEnd?.(init as number);
              }
            : undefined
        }
      >
        <AsColumn>
          <VizSlider label={label} thumbLabel={thumbLabel} aria-label={ariaLabel} {...rest} />
        </AsColumn>
      </ValueChip>
    );
  }
  return (
  <VizInlineField label={label} controlWidth={VIZ_SLIDER_CONTROL_PX}>
    <Slider
      {...rest}
      {...(thumbLabel !== undefined ? { label: thumbLabel } : {})}
      size="xs"
      aria-label={ariaFrom(label, ariaLabel)}
      thumbLabel={ariaFrom(label, ariaLabel)}
    />
  </VizInlineField>
  );
};

export type VizSegmentedProps = Omit<SegmentedControlProps, 'size' | 'w'> & {
  /** Inline label on the left; also the control's aria-label. */
  label?: React.ReactNode;
  'aria-label'?: string;
};

/**
 * Mantine's xs SegmentedControl is a couple of pixels taller than an xs input
 * (its label padding plus the track padding). Pinned to the input height so a
 * segmented row and a number box beside it share top and bottom edges.
 */
export const VIZ_SEGMENTED_STYLES = {
  root: { height: VIZ_CONTROL_HEIGHT, padding: 3 },
  label: {
    height: '100%',
    paddingBlock: 0,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
  },
} as const;

/** A SegmentedControl, full width of its cell, labelled inline. */
export const VizSegmented: React.FC<VizSegmentedProps> = ({
  label,
  'aria-label': ariaLabel,
  fullWidth = true,
  ...rest
}) => {
  const layout = useVizControlsLayout();
  if (layout === 'chips') {
    return (
      <ChoiceChip
        label={label}
        aria-label={ariaLabel}
        value={rest.value}
        data={rest.data}
        onPick={rest.onChange ? (v) => rest.onChange?.(v) : undefined}
        fallback={null}
      />
    );
  }
  return (
  <VizInlineField label={label} controlWidth={label ? 'auto' : 'fill'}>
    <SegmentedControl
      {...rest}
      size="xs"
      fullWidth={fullWidth}
      aria-label={ariaFrom(label, ariaLabel)}
      styles={VIZ_SEGMENTED_STYLES}
    />
  </VizInlineField>
  );
};

export type VizSelectProps = Omit<SelectProps, 'size' | 'w'>;

/**
 * A dropdown's title sits tight on its own input (a few px), while rows are
 * spaced wider (`ROW_GAP`), so a title never reads as belonging to the
 * control above it. A renderer's own `styles` still win.
 */
const DROPDOWN_STYLES = { label: { marginBottom: 4 } } as const;

/** A Select: the one kind of control that keeps its title above the input. */
export const VizSelect: React.FC<VizSelectProps> = ({ comboboxProps, ...rest }) => {
  // Portaled into the fullscreen element when there is one, or the options
  // would land on document.body and never paint over a fullscreen figure.
  const fsPortalTarget = useFullscreenPortalTarget();
  const layout = useVizControlsLayout();
  const marked = useMarkedLabel(rest.label);
  const combobox = {
    withinPortal: true,
    ...comboboxProps,
    portalProps: { target: fsPortalTarget, ...comboboxProps?.portalProps },
  };
  if (layout === 'chips') {
    return (
      <ChoiceChip
        label={rest.label}
        aria-label={rest['aria-label']}
        value={rest.value}
        data={rest.data}
        onPick={
          rest.onChange
            ? (v) => rest.onChange?.(v, { value: v, label: v } as never)
            : undefined
        }
        fallback={
          <AsColumn>
            <VizSelect comboboxProps={comboboxProps} {...rest} />
          </AsColumn>
        }
      />
    );
  }
  return (
    <Select styles={DROPDOWN_STYLES} {...rest} label={marked} size="xs" comboboxProps={combobox} />
  );
};

export type VizMultiSelectProps = Omit<MultiSelectProps, 'size' | 'w'>;

/** A MultiSelect, titled above like `VizSelect`. */
export const VizMultiSelect: React.FC<VizMultiSelectProps> = ({ comboboxProps, ...rest }) => {
  // Portaled into the fullscreen element when there is one, or the options
  // would land on document.body and never paint over a fullscreen figure.
  const fsPortalTarget = useFullscreenPortalTarget();
  const layout = useVizControlsLayout();
  const marked = useMarkedLabel(rest.label);
  const combobox = {
    withinPortal: true,
    ...comboboxProps,
    portalProps: { target: fsPortalTarget, ...comboboxProps?.portalProps },
  };
  if (layout === 'chips') {
    const v = rest.value ?? [];
    return (
      <ValueChip
        label={rest.label}
        aria-label={rest['aria-label']}
        raw={v}
        shown={v.length === 0 ? 'None' : v.length <= 2 ? v.join(', ') : `${v.length} selected`}
        resetTo={rest.onChange ? (init) => rest.onChange?.((init as string[]) ?? []) : undefined}
      >
        <AsColumn>
          <VizMultiSelect comboboxProps={comboboxProps} {...rest} />
        </AsColumn>
      </ValueChip>
    );
  }
  return (
    <MultiSelect
      styles={DROPDOWN_STYLES}
      {...rest}
      label={marked}
      size="xs"
      comboboxProps={combobox}
    />
  );
};

/** Space between two control rows: wider than a title-to-input gap. */
const ROW_GAP = 'var(--mantine-spacing-sm)';

/**
 * The renderer's controls as a flat list: fragments (and the conditional
 * nulls inside them) unwrapped, whatever nesting the renderer used.
 */
function flattenControls(children: React.ReactNode): React.ReactElement[] {
  const out: React.ReactElement[] = [];
  React.Children.forEach(children, (child) => {
    if (!React.isValidElement(child)) return;
    if (child.type === React.Fragment) {
      out.push(...flattenControls((child.props as { children?: React.ReactNode }).children));
    } else {
      out.push(child);
    }
  });
  return out;
}

/**
 * The container every surface lays controls out in.
 *
 * `column` is a stack for the settings panel, the popovers and the inspector:
 * one row per control, rows spaced wider than a title is from its input.
 * `chips` draws no container: each control turns itself into a chip.
 */
export const VizControlsGrid: React.FC<{
  layout: VizControlsLayout;
  children: React.ReactNode;
}> = ({ layout, children }) => (
  <VizControlsLayoutContext.Provider value={layout}>
    {layout === 'chips' ? (
      children
    ) : (
      <Stack gap={ROW_GAP} className="dpx-viz-grid">
        {children}
      </Stack>
    )}
  </VizControlsLayoutContext.Provider>
);

/** A control's own text label, or null (no label, or not plain text). */
function textLabelOf(el: React.ReactElement): string | null {
  const label = (el.props as { label?: unknown }).label;
  return typeof label === 'string' || typeof label === 'number' ? String(label) : null;
}

/** The wrappers that take a `label` prop: the only controls a group's title
 *  can be handed to. */
const LABELLED_CONTROLS = new Set<unknown>([
  VizSwitch,
  VizNumberInput,
  VizSlider,
  VizSegmented,
  VizSelect,
  VizMultiSelect,
  VizInlineField,
]);

/**
 * A named group of related controls ("Labels", "Markers", "Colour"...): a
 * captioned divider over its own rows, spanning the full width of a column.
 * Used where a renderer has more than a handful of controls, so a reader can
 * tell the groups apart.
 *
 * Among the chips the group dissolves: its controls become chips with no
 * caption (see `planGroup`). In a column a caption that would only repeat the
 * label of the group's one control is dropped.
 */
export function VizControlGroup({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}): React.ReactElement {
  const layout = useVizControlsLayout();
  const items = flattenControls(children);
  const plan = planGroup(title, items.map(textLabelOf), layout === 'chips' ? 'row' : 'stack');
  if (layout === 'chips') {
    // A group of one control lends it the group's title.
    const only = items[0];
    return plan.adoptTitle && only && LABELLED_CONTROLS.has(only.type)
      ? React.cloneElement(only as React.ReactElement<{ label?: React.ReactNode }>, {
          label: title,
        })
      : React.createElement(React.Fragment, null, children);
  }
  return (
    <Box style={{ gridColumn: '1 / -1', minWidth: 0, height: '100%' }}>
      <Stack gap="xs" justify="space-between" h="100%">
        {plan.caption != null ? <Divider label={plan.caption} labelPosition="left" /> : null}
        <VizControlsGrid layout={layout}>
          {children}
        </VizControlsGrid>
      </Stack>
    </Box>
  );
}
