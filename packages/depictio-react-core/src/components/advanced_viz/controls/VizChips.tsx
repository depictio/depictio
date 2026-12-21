import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from 'react';
import { createPortal } from 'react-dom';
import { ActionIcon, Menu, Popover, ScrollArea, Text, Tooltip, UnstyledButton } from '@mantine/core';
import { Icon } from '@iconify/react';

import { useFullscreenPortalTarget } from '../../chrome/useFullscreenPortalTarget';
import './vizChips.css';

/**
 * Settings as chips (#1614).
 *
 * The renderers keep handing the frame the same fragments of `Viz*` controls.
 * Under the `chips` layout each of those controls draws itself as a chip
 * ("Scale  Log") portaled into the tile's chip bar, and registers what it
 * shows, so the frame knows which settings differ from what the tile opened
 * with and can reset them. Anything that is not a `Viz*` control stays in the
 * hidden host the chips are mounted from, so a hint or a divider never lands
 * in the bar.
 *
 * What the tile shows depends on its own width, not the page's, so a figure
 * reads the same in a dashboard, a chat answer or an embed:
 *
 *  - `wide` / `medium`: the first settings as chips, then "More"; the panel
 *    can be pinned beside (wide) or under (medium) the plot;
 *  - `compact`: only the changed settings stay chips, "Settings" opens a sheet
 *    over the bottom of the tile, no pin;
 *  - `tiny`: no chips, one line naming what changed.
 */

export type VizSizeMode = 'wide' | 'medium' | 'compact' | 'tiny';

export function sizeModeFor(width: number): VizSizeMode {
  if (width <= 0 || width >= 720) return 'wide';
  if (width >= 440) return 'medium';
  if (width >= 300) return 'compact';
  return 'tiny';
}

/** How many settings stay chips before "More", by mode. */
const LEAD_CHIPS: Record<VizSizeMode, number> = { wide: 3, medium: 2, compact: 0, tiny: 0 };
/** Most changed settings a compact tile keeps as chips. */
const COMPACT_CHANGED_MAX = 2;

export interface ChipEntry {
  label: string;
  value: string;
  modified: boolean;
  reset?: () => void;
  order: number;
}

/** The settings a tile's chips registered, in declaration order. */
export class ChipRegistry {
  private entries = new Map<string, ChipEntry>();
  private seq = 0;
  private version = 0;
  private listeners = new Set<() => void>();
  private snapshot: ChipEntry[] = [];
  /**
   * Set on the reader's first click or key press in the tile. Until then a
   * setting's baseline follows its value: renderers settle some defaults once
   * the data has loaded (a layout picked from the sample count), and that is
   * not a change the reader made.
   */
  touched = false;

  set(id: string, entry: Omit<ChipEntry, 'order'>): void {
    const prev = this.entries.get(id);
    if (
      prev &&
      prev.label === entry.label &&
      prev.value === entry.value &&
      prev.modified === entry.modified &&
      prev.reset === entry.reset
    ) {
      return;
    }
    this.entries.set(id, { ...entry, order: prev?.order ?? this.seq++ });
    this.emit();
  }

  delete(id: string): void {
    if (this.entries.delete(id)) this.emit();
  }

  subscribe = (fn: () => void): (() => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };

  getVersion = (): number => this.version;

  list(): ChipEntry[] {
    return this.snapshot;
  }

  /** Position of a setting among all of them, in declaration order. */
  rank(id: string): number {
    const order = this.entries.get(id)?.order;
    return order === undefined ? -1 : this.snapshot.filter((e) => e.order < order).length;
  }

  /** Position of a changed setting among the changed ones (-1 if unchanged). */
  changedRank(id: string): number {
    const entry = this.entries.get(id);
    if (!entry?.modified) return -1;
    return this.snapshot.filter((e) => e.modified && e.order < entry.order).length;
  }

  private emit(): void {
    this.snapshot = [...this.entries.values()].sort((a, b) => a.order - b.order);
    this.version += 1;
    this.listeners.forEach((fn) => fn());
  }
}

interface ChipsContextValue {
  registry: ChipRegistry;
  mode: VizSizeMode;
  /** The panel is pinned: the bar keeps no chips, the dock shows them all. */
  pinned: boolean;
  barEl: HTMLElement | null;
}

const ChipsContext = createContext<ChipsContextValue | null>(null);

export const VizChipsProvider = ChipsContext.Provider;

function useRegistryVersion(registry: ChipRegistry | undefined): number {
  return useSyncExternalStore(
    registry?.subscribe ?? noopSubscribe,
    registry?.getVersion ?? zero,
    registry?.getVersion ?? zero,
  );
}
const noopSubscribe = () => () => undefined;
const zero = () => 0;

/** The registered settings, re-read whenever one changes. */
export function useChipEntries(registry: ChipRegistry): ChipEntry[] {
  useRegistryVersion(registry);
  return registry.list();
}

/** Whether the setting labelled `label` differs from what the tile opened with. */
export function useChipModified(label: React.ReactNode): boolean {
  const ctx = useContext(ChipsContext);
  useRegistryVersion(ctx?.registry);
  if (!ctx || typeof label !== 'string') return false;
  return ctx.registry.list().some((e) => e.label === label && e.modified);
}

function sameValue(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

function isBlank(v: unknown): boolean {
  return v === undefined || v === null || v === '' || (Array.isArray(v) && v.length === 0);
}

/**
 * Registers one chip and says whether the bar draws it. The value the control
 * first shows is its baseline; a control that starts blank (a column picked
 * once the data has loaded) takes its first real value instead.
 */
function useChip(
  label: string,
  raw: unknown,
  value: string,
  resetTo: ((initial: unknown) => void) | undefined,
): { visible: boolean; modified: boolean; reset?: () => void; ctx: ChipsContextValue | null } {
  const ctx = useContext(ChipsContext);
  const id = useId();
  const initial = useRef<{ v: unknown } | null>(null);
  if (
    initial.current === null ||
    !ctx?.registry.touched ||
    (isBlank(initial.current.v) && !isBlank(raw))
  ) {
    initial.current = { v: raw };
  }
  const modified = !sameValue(raw, initial.current.v);
  const resetRef = useRef(resetTo);
  resetRef.current = resetTo;
  const reset = useMemo(
    () => (resetTo ? () => resetRef.current?.(initial.current?.v) : undefined),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [Boolean(resetTo)],
  );
  const registry = ctx?.registry;
  useLayoutEffect(() => {
    registry?.set(id, { label, value, modified, reset });
  }, [registry, id, label, value, modified, reset]);
  useLayoutEffect(() => () => registry?.delete(id), [registry, id]);
  useRegistryVersion(registry);
  if (!ctx || ctx.pinned) return { visible: false, modified, reset, ctx };
  let visible = false;
  if (ctx.mode === 'wide' || ctx.mode === 'medium') {
    const rank = ctx.registry.rank(id);
    visible = modified || (rank >= 0 && rank < LEAD_CHIPS[ctx.mode]);
  } else if (ctx.mode === 'compact') {
    const rank = ctx.registry.changedRank(id);
    visible = rank >= 0 && rank < COMPACT_CHANGED_MAX;
  }
  return { visible, modified, reset, ctx };
}

/** The chip itself: a dim label, the value, and a × once it is changed. */
const ChipFace = React.forwardRef<
  HTMLButtonElement,
  {
    label: string;
    value: string;
    modified: boolean;
    reset?: () => void;
    onClick?: (event?: React.MouseEvent<HTMLButtonElement>) => void;
    className?: string;
    'aria-expanded'?: boolean;
    /** A menu chip ends with a chevron; a toggle starts with a small switch. */
    kind?: 'menu' | 'toggle';
    on?: boolean;
  }
>(({ label, value, modified, reset, onClick, className, kind = 'menu', on, ...rest }, ref) => (
  <UnstyledButton
    ref={ref}
    {...rest}
    className={className ? `dpx-chip ${className}` : 'dpx-chip'}
    data-modified={modified || undefined}
    data-kind={kind}
    onClick={onClick}
    aria-label={`${label}: ${value}`}
    aria-haspopup={kind === 'menu' ? 'menu' : undefined}
    aria-pressed={kind === 'toggle' ? Boolean(on) : undefined}
    data-testid="viz-chip"
  >
    {kind === 'toggle' ? <span className="dpx-chip__switch" data-on={on || undefined} /> : null}
    <span className="dpx-chip__label">{label}</span>
    <span className="dpx-chip__value">{value}</span>
    {kind === 'menu' ? (
      <Icon icon="tabler:chevron-down" width={12} height={12} className="dpx-chip__chevron" />
    ) : null}
    {modified && reset ? (
      <span
        role="button"
        tabIndex={0}
        aria-label={`Reset ${label}`}
        className="dpx-chip__x"
        onClick={(e) => {
          e.stopPropagation();
          reset();
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            reset();
          }
        }}
      >
        <Icon icon="tabler:x" width={11} height={11} />
      </span>
    ) : null}
  </UnstyledButton>
));
ChipFace.displayName = 'ChipFace';

export function textOf(label: React.ReactNode, fallback = 'Setting'): string {
  return typeof label === 'string' || typeof label === 'number' ? String(label) : fallback;
}

/** A switch: the chip flips it, no menu. */
export const SwitchChip: React.FC<{
  label: React.ReactNode;
  checked?: boolean;
  onChange?: (event: React.ChangeEvent<HTMLInputElement>) => void;
  'aria-label'?: string;
}> = ({ label, checked, onChange, 'aria-label': aria }) => {
  const name = textOf(label, aria);
  const fire = useCallback(
    (next: boolean) =>
      onChange?.({
        currentTarget: { checked: next },
        target: { checked: next },
      } as unknown as React.ChangeEvent<HTMLInputElement>),
    [onChange],
  );
  const { visible, modified, reset, ctx } = useChip(
    name,
    Boolean(checked),
    checked ? 'On' : 'Off',
    onChange ? (v) => fire(Boolean(v)) : undefined,
  );
  if (!visible || !ctx?.barEl) return null;
  return createPortal(
    <ChipFace
      label={name}
      value={checked ? 'On' : 'Off'}
      kind="toggle"
      on={Boolean(checked)}
      modified={modified}
      reset={reset}
      onClick={() => fire(!checked)}
    />,
    ctx.barEl,
  );
};

type Option = { value: string; label: string };

/** Mantine `data` (strings, items or groups) as a flat option list. */
export function optionsOf(data: unknown): Option[] {
  if (!Array.isArray(data)) return [];
  const out: Option[] = [];
  for (const item of data) {
    if (typeof item === 'string' || typeof item === 'number') {
      out.push({ value: String(item), label: String(item) });
    } else if (item && typeof item === 'object') {
      const o = item as { value?: unknown; label?: unknown; items?: unknown };
      if (Array.isArray(o.items)) out.push(...optionsOf(o.items));
      else if (o.value !== undefined) {
        out.push({
          value: String(o.value),
          label: typeof o.label === 'string' ? o.label : String(o.value),
        });
      }
    }
  }
  return out;
}

/** Past this many options a menu is too long: the chip opens the real input. */
const MENU_MAX_OPTIONS = 12;

/** A one-of choice (Select, SegmentedControl): the chip opens a menu. */
export const ChoiceChip: React.FC<{
  label: React.ReactNode;
  value?: string | null;
  data: unknown;
  onPick?: (value: string) => void;
  /** The real control, drawn in a popover when the list is too long. */
  fallback: React.ReactNode;
  'aria-label'?: string;
}> = ({ label, value, data, onPick, fallback, 'aria-label': aria }) => {
  const name = textOf(label, aria);
  const options = optionsOf(data);
  const shown = options.find((o) => o.value === value)?.label ?? (value ? String(value) : '—');
  const { visible, modified, reset, ctx } = useChip(
    name,
    value ?? null,
    shown,
    onPick ? (v) => onPick(String(v ?? '')) : undefined,
  );
  const portalTarget = useFullscreenPortalTarget();
  if (!visible || !ctx?.barEl) return null;
  if (options.length > MENU_MAX_OPTIONS || !onPick) {
    return createPortal(
      <PopoverChip name={name} shown={shown} modified={modified} reset={reset}>
        {fallback}
      </PopoverChip>,
      ctx.barEl,
    );
  }
  return createPortal(
    <Menu
      position="bottom-start"
      shadow="md"
      withinPortal
      portalProps={{ target: portalTarget }}
    >
      <Menu.Target>
        <ChipFace label={name} value={shown} modified={modified} reset={reset} />
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>{name}</Menu.Label>
        {options.map((o) => (
          <Menu.Item
            key={o.value}
            onClick={() => onPick(o.value)}
            rightSection={
              o.value === value ? <Icon icon="tabler:check" width={14} height={14} /> : null
            }
          >
            {o.label}
          </Menu.Item>
        ))}
      </Menu.Dropdown>
    </Menu>,
    ctx.barEl,
  );
};

/** Any other control: the chip opens a small popover holding the real one. */
export const ValueChip: React.FC<{
  label: React.ReactNode;
  raw: unknown;
  shown: string;
  resetTo?: (initial: unknown) => void;
  children: React.ReactNode;
  'aria-label'?: string;
}> = ({ label, raw, shown, resetTo, children, 'aria-label': aria }) => {
  const name = textOf(label, aria);
  const { visible, modified, reset, ctx } = useChip(name, raw, shown, resetTo);
  if (!visible || !ctx?.barEl) return null;
  return createPortal(
    <PopoverChip name={name} shown={shown} modified={modified} reset={reset}>
      {children}
    </PopoverChip>,
    ctx.barEl,
  );
};

const PopoverChip: React.FC<{
  name: string;
  shown: string;
  modified: boolean;
  reset?: () => void;
  children: React.ReactNode;
}> = ({ name, shown, modified, reset, children }) => {
  const portalTarget = useFullscreenPortalTarget();
  return (
    <Popover
      position="bottom-start"
      shadow="md"
      width={260}
      withinPortal
      portalProps={{ target: portalTarget }}
      trapFocus
    >
      <Popover.Target>
        <ChipFace label={name} value={shown} modified={modified} reset={reset} />
      </Popover.Target>
      <Popover.Dropdown p="sm" className="dpx-chip-pop">
        {children}
      </Popover.Dropdown>
    </Popover>
  );
};

/** The small dot that marks a changed setting in the panel. */
export const ChangedDot: React.FC = () => (
  <span className="dpx-changed-dot" aria-label="changed" data-testid="viz-changed-dot" />
);

/**
 * The bar under the title: the chips (portaled in by the controls, mounted
 * from a hidden host), then "More" or "Settings". In `tiny` it is one line
 * naming what changed, with a settings button.
 */
export const VizChipBar: React.FC<{
  registry: ChipRegistry;
  mode: VizSizeMode;
  pinned: boolean;
  /** The controls, mounted hidden so they register and portal their chips. */
  host: React.ReactNode;
  panelOpen: boolean;
  onTogglePanel: () => void;
  /** The panel, anchored under "More" in wide and medium tiles. */
  panel: React.ReactNode;
  /** The reader hid the settings: the controls stay mounted, the bar is not drawn. */
  hidden?: boolean;
  onHide?: () => void;
}> = ({ registry, mode, pinned, host, panelOpen, onTogglePanel, panel, hidden, onHide }) => {
  const [barEl, setBarEl] = useState<HTMLElement | null>(null);
  const entries = useChipEntries(registry);
  const portalTarget = useFullscreenPortalTarget();
  const changed = entries.filter((e) => e.modified);
  const ctx = useMemo<ChipsContextValue>(
    () => ({ registry, mode, pinned, barEl }),
    [registry, mode, pinned, barEl],
  );
  const shownCount =
    mode === 'wide' || mode === 'medium'
      ? entries.filter((e, i) => e.modified || i < LEAD_CHIPS[mode]).length
      : mode === 'compact'
        ? Math.min(changed.length, COMPACT_CHANGED_MAX)
        : 0;
  const rest = entries.length - shownCount;
  const anchored = mode === 'wide' || mode === 'medium';

  // A click outside closes the panel, except one inside a select's option list:
  // that list is portaled out of the panel, so Mantine's own check counts a
  // pick as an outside click, which closed the panel on every pick and threw
  // away a half-filled form (Add track).
  useEffect(() => {
    if (!panelOpen || !anchored) return undefined;
    const onDown = (e: MouseEvent) => {
      const el = e.target as Element | null;
      if (el?.closest?.('.mantine-Popover-dropdown, .mantine-Combobox-dropdown, .dpx-chipbar__end')) return;
      onTogglePanel();
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [panelOpen, anchored, onTogglePanel]);

  const trigger =
    mode === 'tiny' ? (
      <Tooltip label="Settings" withinPortal portalProps={{ target: portalTarget }}>
        <ActionIcon
          variant={panelOpen ? 'light' : 'subtle'}
          color={panelOpen ? 'teal' : 'gray'}
          size="sm"
          aria-label="Settings"
          aria-expanded={panelOpen}
          onClick={onTogglePanel}
          data-testid="viz-settings-button"
        >
          <Icon icon="tabler:adjustments-horizontal" width={15} height={15} />
        </ActionIcon>
      </Tooltip>
    ) : (
      <UnstyledButton
        className="dpx-chip dpx-chip--more"
        aria-expanded={panelOpen}
        onClick={onTogglePanel}
        data-testid="viz-settings-button"
      >
        <Icon icon="tabler:adjustments-horizontal" width={13} height={13} />
        <span>
          {mode === 'compact' ? 'Settings' : 'All settings'}
          {mode === 'compact'
            ? changed.length > 0
              ? ` · ${changed.length} changed`
              : ''
            : rest > 0
              ? ` · ${rest}`
              : ''}
        </span>
      </UnstyledButton>
    );

  return (
    <ChipsContext.Provider value={ctx}>
      <div style={{ display: 'none' }} aria-hidden>
        {host}
      </div>
      {hidden || (pinned && anchored) ? null : (
        <div
          className="dpx-chipbar"
          data-mode={mode}
          data-testid="viz-chip-bar"
        >
          {anchored ? (
            <span className="dpx-chipbar__title">
              <Icon icon="tabler:adjustments-horizontal" width={13} height={13} />
              Plot settings
            </span>
          ) : null}
          {mode === 'tiny' ? (
            <Text
              size="xs"
              className="dpx-chipbar__summary"
              truncate
              title={changed.map((e) => `${e.label} ${e.value}`).join(' · ')}
            >
              {changed.map((e) => `${e.label} ${e.value}`).join(' · ')}
            </Text>
          ) : null}
          <div ref={setBarEl} className="dpx-chipbar__chips" />
          <div className="dpx-chipbar__end">
          {entries.length > 0 ? (
            anchored ? (
              <Popover
                opened={panelOpen}
                onChange={(o) => {
                  if (!o && panelOpen) onTogglePanel();
                }}
                position="bottom-end"
                shadow="md"
                width={300}
                withinPortal
                portalProps={{ target: portalTarget }}
                closeOnClickOutside={false}
              >
                <Popover.Target>{trigger}</Popover.Target>
                <Popover.Dropdown p={0}>{panel}</Popover.Dropdown>
              </Popover>
            ) : (
              trigger
            )
          ) : null}
          {onHide && mode !== 'tiny' ? (
            <Tooltip label="Hide plot settings (back from the ⋮ menu)">
              <ActionIcon
                variant="subtle"
                color="gray"
                size="sm"
                className="dpx-chipbar__hide"
                aria-label="Hide plot settings"
                data-testid="viz-settings-hide"
                onClick={onHide}
              >
                <Icon icon="tabler:eye-off" width={14} height={14} />
              </ActionIcon>
            </Tooltip>
          ) : null}
          </div>
        </div>
      )}
    </ChipsContext.Provider>
  );
};

/**
 * The panel: every setting, a header naming how many changed, Reset, pin and
 * close. The same body is the popover, the pinned dock and the sheet.
 */
export const VizSettingsPanel: React.FC<{
  registry: ChipRegistry;
  children: React.ReactNode;
  pinned: boolean;
  canPin: boolean;
  onPin: () => void;
  onClose: () => void;
  /** Pinned beside the plot: fold the column down to a thin rail. */
  onFold?: () => void;
  /** Scroll inside a bounded height (popover); the dock and sheet size themselves. */
  maxHeight?: number | string;
}> = ({ registry, children, pinned, canPin, onPin, onClose, onFold, maxHeight }) => {
  const entries = useChipEntries(registry);
  const changed = entries.filter((e) => e.modified);
  const resetAll = () => changed.forEach((e) => e.reset?.());
  return (
    <div className="dpx-vizpanel" data-testid="viz-settings-panel">
      <div className="dpx-vizpanel__head">
        <Text size="sm" fw={600}>
          Settings
        </Text>
        {changed.length > 0 ? (
          <Text size="xs" c="dimmed">
            {changed.length} changed
          </Text>
        ) : null}
        <span style={{ flex: 1 }} />
        {changed.some((e) => e.reset) ? (
          <UnstyledButton className="dpx-vizpanel__reset" onClick={resetAll}>
            Reset
          </UnstyledButton>
        ) : null}
        {onFold ? (
          <Tooltip label="Fold to the side">
            <ActionIcon
              variant="subtle"
              color="gray"
              size="sm"
              aria-label="Fold settings"
              onClick={onFold}
              data-testid="viz-settings-fold"
            >
              <Icon icon="tabler:layout-sidebar-right-collapse" width={14} height={14} />
            </ActionIcon>
          </Tooltip>
        ) : null}
        {canPin ? (
          <Tooltip label={pinned ? 'Unpin' : 'Keep open beside the plot'}>
            <ActionIcon
              variant={pinned ? 'light' : 'subtle'}
              color={pinned ? 'teal' : 'gray'}
              size="sm"
              aria-label={pinned ? 'Unpin settings' : 'Pin settings'}
              aria-pressed={pinned}
              onClick={onPin}
              data-testid="viz-settings-pin"
            >
              <Icon icon={pinned ? 'tabler:pinned-filled' : 'tabler:pin'} width={14} height={14} />
            </ActionIcon>
          </Tooltip>
        ) : null}
        {pinned ? null : (
          <ActionIcon
            variant="subtle"
            color="gray"
            size="sm"
            aria-label="Close settings"
            onClick={onClose}
          >
            <Icon icon="tabler:x" width={14} height={14} />
          </ActionIcon>
        )}
      </div>
      {maxHeight !== undefined ? (
        <ScrollArea.Autosize mah={maxHeight} type="auto">
          <div className="dpx-vizpanel__body">{children}</div>
        </ScrollArea.Autosize>
      ) : (
        <div className="dpx-vizpanel__body dpx-vizpanel__body--scroll">{children}</div>
      )}
    </div>
  );
};

/** The pinned column, folded: one button to unfold it and the changed count. */
/** A folded pinned column: a thin strip naming the settings, the whole strip
 *  unfolds them. */
export const VizSettingsRail: React.FC<{ registry: ChipRegistry; onUnfold: () => void }> = ({
  registry,
  onUnfold,
}) => {
  const changed = useChipEntries(registry).filter((e) => e.modified).length;
  return (
    <Tooltip label="Show plot settings" position="left">
      <UnstyledButton
        className="dpx-vizrail"
        onClick={onUnfold}
        aria-label="Show plot settings"
        data-testid="viz-settings-unfold"
      >
        <Icon icon="tabler:adjustments-horizontal" width={14} height={14} />
        <span className="dpx-vizrail__label">Plot settings</span>
        {changed > 0 ? (
          <span className="dpx-vizrail__count" title={`${changed} changed`}>
            {changed}
          </span>
        ) : null}
      </UnstyledButton>
    </Tooltip>
  );
};

const HIDDEN_KEY = 'depictio.vizControls.hidden';
const HIDDEN_EVENT = 'depictio:viz-settings-hidden';

function readHidden(tileKey: string | null): boolean {
  if (!tileKey || typeof window === 'undefined') return false;
  try {
    const all = JSON.parse(window.localStorage.getItem(HIDDEN_KEY) ?? '{}') as Record<string, boolean>;
    return Boolean(all[tileKey]);
  } catch {
    return false;
  }
}

/** Plot settings hidden or not, per tile, kept for this reader. The tile and
 *  its ⋮ menu entry share it, so either one flips both. */
export function useHiddenPlotSettings(tileKey: string | null): [boolean, () => void] {
  const [hidden, setHidden] = useState(() => readHidden(tileKey));
  useEffect(() => {
    const sync = () => setHidden(readHidden(tileKey));
    window.addEventListener(HIDDEN_EVENT, sync);
    return () => window.removeEventListener(HIDDEN_EVENT, sync);
  }, [tileKey]);
  const toggle = useCallback(() => {
    if (!tileKey) return;
    try {
      const all = JSON.parse(window.localStorage.getItem(HIDDEN_KEY) ?? '{}') as Record<string, boolean>;
      if (all[tileKey]) delete all[tileKey];
      else all[tileKey] = true;
      window.localStorage.setItem(HIDDEN_KEY, JSON.stringify(all));
    } catch {
      // A full or blocked storage only loses the preference.
    }
    window.dispatchEvent(new Event(HIDDEN_EVENT));
  }, [tileKey]);
  return [hidden, toggle];
}

/** The ⋮ menu entry that hides or shows a tile's plot settings. */
export const PlotSettingsVisibilityToggle: React.FC<{ index: string }> = ({ index }) => {
  const [hidden, toggle] = useHiddenPlotSettings(index);
  const label = hidden ? 'Show plot settings' : 'Hide plot settings';
  return (
    <ActionIcon variant="subtle" color="teal" size="sm" aria-label={label} title={label} onClick={toggle}>
      <Icon icon={hidden ? 'tabler:adjustments-horizontal' : 'tabler:eye-off'} width={16} height={16} />
    </ActionIcon>
  );
};

const PIN_KEY = 'depictio.vizControls.pinned';

/** Pinned or not, per tile, kept for this reader. */
export function usePinnedPanel(tileKey: string | null): [boolean, () => void] {
  const read = () => {
    if (!tileKey || typeof window === 'undefined') return false;
    try {
      const all = JSON.parse(window.localStorage.getItem(PIN_KEY) ?? '{}') as Record<string, boolean>;
      return Boolean(all[tileKey]);
    } catch {
      return false;
    }
  };
  const [pinned, setPinned] = useState(read);
  const toggle = useCallback(() => {
    setPinned((p) => {
      const next = !p;
      if (tileKey && typeof window !== 'undefined') {
        try {
          const all = JSON.parse(window.localStorage.getItem(PIN_KEY) ?? '{}') as Record<
            string,
            boolean
          >;
          if (next) all[tileKey] = true;
          else delete all[tileKey];
          window.localStorage.setItem(PIN_KEY, JSON.stringify(all));
        } catch {
          // A full or blocked storage only loses the preference.
        }
      }
      return next;
    });
  }, [tileKey]);
  return [pinned, toggle];
}
