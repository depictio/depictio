import React, {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Box, Code, Group, Skeleton, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  bulkComputeCards,
  componentTypeVisual,
  ComponentRenderer,
  fetchDashboard,
  GRID_COLS,
  gridBoxHeight,
  listDashboards,
} from 'depictio-react-core';
import { resolveTabColor, resolveTabIcon } from '../../../chrome/Sidebar';
import type {
  FilterSectionSpec,
  BulkComputeResponse,
  ComponentFiche,
  DashboardData,
  DashboardSummary,
  InteractiveFilter,
  StoredMetadata,
} from 'depictio-react-core';

// ---------------------------------------------------------------------------
// Finding the real component behind a fiche, and drawing it.
//
// A fiche is keyed by the component's authoring tag. The stored component keeps
// it under `ai_source.fiche.tag` (set by the automatic flow), and `tag` /
// `ai_source.tag` for hand-authored or planned tiles. The component lives on
// the dashboard (or child tab) whose title is the fiche's `tab`, and is drawn
// by the same `ComponentRenderer` the dashboard viewer uses, against that tab's
// id, so figures and tables fetch exactly what the dashboard shows.
// ---------------------------------------------------------------------------

/** A component's box on its dashboard's grid, in grid units. */
export interface GridBox {
  w: number;
  h: number;
  /** Filters live in the one-column left panel, everything else in the 8-column right one. */
  panel: 'left' | 'right';
  /** Column and row in its section's grid (rows count from the section's top). */
  x?: number;
  y?: number;
}

export interface LiveComponent {
  metadata: StoredMetadata;
  /** The tab that owns the component: what its renderer fetches against. */
  dashboardId: string;
  /** Its size on the dashboard, when the layout holds it. */
  layout?: GridBox;
}

const NO_FILTERS: InteractiveFilter[] = [];

interface TabComponents {
  live: Map<string, LiveComponent>;
  setAside: Map<string, LiveComponent>;
  /** A revised tile as the catalog placed it, before the AI's revision, by the live tile's tag. */
  before: Map<string, LiveComponent>;
  /** The tab document's declared grid sections (name, icon, colour), in order. */
  sections: FilterSectionSpec[];
  /** The tab's icon and colour, resolved as the dashboard's own tab bar does. */
  style: TabStyle | null;
}

/** How the dashboard draws a tab: its Iconify icon and its Mantine colour. */
export interface TabStyle {
  icon: string;
  color: string;
}

/** The tags a stored component answers to. */
function tagsOf(m: StoredMetadata): string[] {
  const ai = m.ai_source;
  return [ai?.fiche?.tag, ai?.tag, m.tag].filter((t): t is string => typeof t === 'string' && !!t);
}

/** Each box of a dashboard's layout, by component index (items are `box-<index>` or the bare index). */
function layoutBoxes(d: DashboardData | null): Map<string, GridBox> {
  const out = new Map<string, GridBox>();
  if (!d) return out;
  (['left', 'right'] as const).forEach((panel) => {
    const items = d[`${panel}_panel_layout_data`];
    if (!Array.isArray(items)) return;
    for (const raw of items) {
      const it = raw as { i?: unknown; w?: unknown; h?: unknown; x?: unknown; y?: unknown };
      const w = Number(it.w);
      const h = Number(it.h);
      if (typeof it.i !== 'string' || !(w > 0) || !(h > 0)) continue;
      out.set(it.i.startsWith('box-') ? it.i.slice(4) : it.i, {
        w,
        h,
        panel,
        x: typeof it.x === 'number' ? it.x : undefined,
        y: typeof it.y === 'number' ? it.y : undefined,
      });
    }
  });
  return out;
}

/** One panel's reads of the project's dashboards, cached for its lifetime. */
export class PreviewStore {
  private dashboards = new Map<string, Promise<DashboardData | null>>();
  private cards = new Map<string, Promise<BulkComputeResponse | null>>();
  private entries: Promise<{ id: string; title: string; saved: string }[]> | null = null;
  private tabs = new Map<string, Promise<TabComponents>>();

  constructor(private readonly projectId: string) {}

  private list() {
    if (!this.entries) {
      this.entries = listDashboards(true)
        .then((all) =>
          all
            .filter((d) => String(d.project_id ?? '') === this.projectId)
            .map((d) => ({
              id: String(d.dashboard_id),
              title: String(d.title ?? ''),
              saved: typeof d.last_saved_ts === 'string' ? d.last_saved_ts : '',
            }))
            // The newest save first, so a re-imported duplicate title resolves to it.
            .sort((a, b) => b.saved.localeCompare(a.saved)),
        )
        .catch(() => []);
    }
    return this.entries;
  }

  private dashboard(id: string): Promise<DashboardData | null> {
    let p = this.dashboards.get(id);
    if (!p) {
      p = fetchDashboard(id).catch(() => null);
      this.dashboards.set(id, p);
    }
    return p;
  }

  /**
   * Every component of the tab titled `tab`, by tag (falls back to all the
   * project's tabs), and, apart, the figures its composition set aside
   * (`set_aside_metadata`, shaped like `stored_metadata`).
   */
  private load(tab: string): Promise<TabComponents> {
    let p = this.tabs.get(tab);
    if (!p) {
      p = this.list().then(async (entries) => {
        const named = entries.filter((e) => e.title === tab);
        const candidates = named.length > 0 ? named : entries;
        const live = new Map<string, LiveComponent>();
        const setAside = new Map<string, LiveComponent>();
        const before = new Map<string, LiveComponent>();
        const sections: FilterSectionSpec[] = [];
        let style: TabStyle | null = null;
        const loaded = await Promise.all(candidates.map((e) => this.dashboard(e.id)));
        loaded.forEach((d, i) => {
          const boxes = layoutBoxes(d);
          if (named.length > 0 && d && !style) {
            const summary = d as unknown as DashboardSummary;
            const parent = !d.parent_dashboard_id;
            style = {
              icon: resolveTabIcon(summary, parent),
              color: resolveTabColor(summary, parent, null),
            };
          }
          if (named.length > 0) {
            for (const spec of d?.grid_sections ?? []) {
              if (spec?.name && !sections.some((x) => x.name === spec.name)) sections.push(spec);
            }
          }
          const add = (into: Map<string, LiveComponent>, rows: StoredMetadata[] | undefined) => {
            for (const m of rows ?? []) {
              const layout = boxes.get(String(m.index));
              for (const t of tagsOf(m)) {
                if (!into.has(t)) {
                  into.set(t, { metadata: m, dashboardId: candidates[i].id, layout });
                }
              }
            }
          };
          add(live, d?.stored_metadata);
          add(setAside, (d as { set_aside_metadata?: StoredMetadata[] } | null)?.set_aside_metadata);
          add(
            before,
            (d as { before_revision_metadata?: StoredMetadata[] } | null)?.before_revision_metadata,
          );
        });
        // The original holds no box of its own: it is drawn at its revised twin's size.
        for (const [tag, b] of before) {
          if (!b.layout) before.set(tag, { ...b, layout: live.get(tag)?.layout });
        }
        return { live, setAside, before, sections, style };
      });
      this.tabs.set(tab, p);
    }
    return p;
  }

  tab(tab: string): Promise<Map<string, LiveComponent>> {
    return this.load(tab).then((t) => t.live);
  }

  /** The figures the tab titled `tab` set aside, by tag. */
  setAside(tab: string): Promise<Map<string, LiveComponent>> {
    return this.load(tab).then((t) => t.setAside);
  }

  /** The revised tiles of the tab titled `tab` as they were before the revision, by tag. */
  before(tab: string): Promise<Map<string, LiveComponent>> {
    return this.load(tab).then((t) => t.before);
  }

  /** The icon and colour of the tab titled `tab`, as its dashboard draws them. */
  tabStyle(tab: string): Promise<TabStyle | null> {
    return this.load(tab).then((t) => t.style);
  }

  /** The grid sections the tab titled `tab` declares, in dashboard order. */
  sections(tab: string): Promise<FilterSectionSpec[]> {
    return this.load(tab).then((t) => t.sections);
  }

  /** Every card's value on one tab, in one request. */
  cardValues(dashboardId: string): Promise<BulkComputeResponse | null> {
    let p = this.cards.get(dashboardId);
    if (!p) {
      p = this.dashboard(dashboardId).then((d) => {
        const ids = (d?.stored_metadata ?? [])
          .filter((m) => m.component_type === 'card')
          .map((m) => String(m.index));
        return ids.length === 0
          ? null
          : bulkComputeCards(dashboardId, NO_FILTERS, ids).catch(() => null);
      });
      this.cards.set(dashboardId, p);
    }
    return p;
  }
}

const StoreContext = createContext<PreviewStore | null>(null);
export const PreviewStoreProvider = StoreContext.Provider;
export const usePreviewStore = (): PreviewStore | null => useContext(StoreContext);

/** One of a store's per-tab maps, once it is read (`null` while loading). */
function useTabMap(
  store: PreviewStore | null,
  tab: string | null,
  read: (store: PreviewStore, tab: string) => Promise<Map<string, LiveComponent>>,
): Map<string, LiveComponent> | null {
  const [state, setState] = useState<{ tab: string | null; map: Map<string, LiveComponent> } | null>(
    null,
  );
  useEffect(() => {
    if (!store || tab == null) return;
    let live = true;
    read(store, tab)
      .then((map) => live && setState({ tab, map }))
      .catch(() => live && setState({ tab, map: new Map() }));
    return () => {
      live = false;
    };
  }, [store, tab, read]);
  return state && state.tab === tab ? state.map : null;
}

const readLive = (store: PreviewStore, tab: string) => store.tab(tab);
const readSetAside = (store: PreviewStore, tab: string) => store.setAside(tab);
const readBefore = (store: PreviewStore, tab: string) => store.before(tab);

/** The live components of a tab, once they are read (`null` while loading). */
export const useTabComponents = (
  store: PreviewStore | null,
  tab: string | null,
): Map<string, LiveComponent> | null => useTabMap(store, tab, readLive);

/**
 * The component a fiche stands for: on its tab, or, for a set-aside figure,
 * among the figures the tab kept aside. `undefined` while loading, `null` when
 * the tab holds no definition of it.
 */
export function useFicheLive(
  store: PreviewStore | null,
  fiche: ComponentFiche | undefined,
): LiveComponent | null | undefined {
  const map = useTabMap(
    store,
    fiche?.tab ?? null,
    fiche?.status === 'dropped' ? readSetAside : readLive,
  );
  return map && fiche ? (map.get(fiche.tag) ?? null) : undefined;
}

/**
 * A revised tile's definition from before the AI revised it: `null` when the
 * composition kept none (older runs), `undefined` while loading.
 */
export function useFicheBefore(
  store: PreviewStore | null,
  fiche: ComponentFiche | undefined,
): LiveComponent | null | undefined {
  const map = useTabMap(store, fiche?.tab ?? null, readBefore);
  return map && fiche ? (map.get(fiche.tag) ?? null) : undefined;
}

/** The grid sections a tab declares, in order (`null` while loading, empty when it declares none). */
export function useTabSections(
  store: PreviewStore | null,
  tab: string | null,
): FilterSectionSpec[] | null {
  const [state, setState] = useState<{ tab: string; names: FilterSectionSpec[] } | null>(null);
  useEffect(() => {
    if (!store || tab == null) return;
    let alive = true;
    store
      .sections(tab)
      .then((names) => alive && setState({ tab, names }))
      .catch(() => alive && setState({ tab, names: [] }));
    return () => {
      alive = false;
    };
  }, [store, tab]);
  return state && state.tab === tab ? state.names : null;
}

/** Each tab's icon and colour, over `tabs` (empty while loading). */
export function useTabStyles(store: PreviewStore | null, tabs: string[]): Map<string, TabStyle> {
  const key = tabs.join('\u0000');
  const [styles, setStyles] = useState<Map<string, TabStyle>>(() => new Map());
  useEffect(() => {
    if (!store) return;
    let alive = true;
    Promise.all(tabs.map((t) => store.tabStyle(t).then((s) => [t, s] as const)))
      .then((pairs) => {
        if (!alive) return;
        const out = new Map<string, TabStyle>();
        for (const [t, s] of pairs) if (s) out.set(t, s);
        setStyles(out);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, key]);
  return styles;
}

/** The tags of every set-aside figure whose definition the dashboards kept, over `tabs`. */
export function useRecoverableTags(
  store: PreviewStore | null,
  tabs: string[],
): ReadonlySet<string> {
  const [tags, setTags] = useState<ReadonlySet<string>>(() => new Set());
  const key = tabs.join('\u0000');
  useEffect(() => {
    if (!store) return;
    let alive = true;
    Promise.all(tabs.map((t) => store.setAside(t).catch(() => new Map<string, LiveComponent>())))
      .then((maps) => alive && setTags(new Set(maps.flatMap((m) => [...m.keys()]))))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
    // `key` stands for `tabs`, which is a new array at each render.
  }, [store, key]);
  return tags;
}

// ---------------------------------------------------------------------------
// Placeholder: what stands in when there is nothing to draw
// ---------------------------------------------------------------------------

export const PreviewPlaceholder: React.FC<{
  fiche: ComponentFiche;
  /** One line under the kind, e.g. "Open to preview". */
  note?: string;
  detail?: string;
  tone?: 'default' | 'muted';
}> = ({ fiche, note, detail, tone = 'default' }) => {
  const visual = componentTypeVisual(fiche.component_type);
  const columns = (fiche.columns ?? []).slice(0, 4);
  const quiet = tone === 'muted';
  return (
    <Stack
      gap={4}
      align="center"
      justify="center"
      h="100%"
      p="xs"
      style={{
        background: 'var(--mantine-color-default-hover)',
        opacity: quiet ? 0.75 : 1,
        textAlign: 'center',
        overflow: 'hidden',
      }}
      data-testid="preview-placeholder"
    >
      <Group gap={6} wrap="nowrap">
        <Icon icon={visual.icon} width={quiet ? 14 : 18} color={visual.color} aria-hidden />
        <Text size={quiet ? 'xs' : 'sm'} fw={600}>
          {[visual.label, fiche.kind].filter(Boolean).join(' · ')}
        </Text>
      </Group>
      {note && (
        <Text size={quiet ? '10px' : 'xs'} fw={quiet ? 500 : 600} c={quiet ? 'dimmed' : undefined}>
          {note}
        </Text>
      )}
      {detail && (
        <Text size="xs" c="dimmed" lineClamp={2} px="xs">
          {detail}
        </Text>
      )}
      {columns.length > 0 && !detail && (
        <Group gap={4} justify="center">
          {columns.map((c) => (
            <Code key={c}>{c}</Code>
          ))}
        </Group>
      )}
    </Stack>
  );
};

class PreviewBoundary extends React.Component<
  { fallback: React.ReactNode; children: React.ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch(error: unknown) {
    console.warn('[construction] component preview failed', error);
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

// ---------------------------------------------------------------------------
// The live render
// ---------------------------------------------------------------------------

/** Width a type is laid out at before it is shrunk into a tile: the width it
 *  would have on a dashboard, so the thumbnail reads like the real thing. */
const VIRTUAL_WIDTH: Record<string, number> = {
  card: 300,
  interactive: 320,
  text: 560,
  highlight: 560,
  figure: 680,
  advanced_viz: 680,
  map: 680,
  table: 800,
  image: 600,
  multiqc: 800,
};

/** A tile's preview height. */
export const TILE_HEIGHT = 170;

/** The big preview's height, by type. */
const LARGE_HEIGHT: Record<string, number> = {
  card: 200,
  interactive: 160,
  text: 320,
  highlight: 320,
  table: 460,
};

/** The big preview's height when nothing says how tall the component is on its dashboard. */
export const largeHeight = (type: string): number => LARGE_HEIGHT[type] ?? 440;

const GRID_MARGIN_X = 12;
/** Below this a column is too narrow to read: every component takes the full width. */
const FULL_WIDTH_BELOW = 560;
const MIN_WIDTH = 220;
/** The width of a card or a filter when the layout is not known. */
const FALLBACK_NARROW: Record<string, number> = { card: 300, interactive: 320 };

/**
 * The pixel box a component has on its dashboard, for a container `containerWidth`
 * wide: the width of `w` columns of the 8-column grid (the arithmetic of the
 * catalog preview), the height of `h` rows. Without a layout, the container's
 * width and the type's default height. Never wider than the container.
 */
export function previewSize(
  type: string,
  layout: GridBox | undefined,
  containerWidth: number,
): { width: number; height: number } {
  const cap = Math.max(containerWidth, 0);
  if (!layout) {
    return { width: Math.min(cap, FALLBACK_NARROW[type] ?? cap), height: largeHeight(type) };
  }
  const height = gridBoxHeight(layout.h);
  if (layout.panel === 'left') return { width: Math.min(cap, 320), height };
  if (cap < FULL_WIDTH_BELOW) return { width: cap, height };
  const column = (cap - GRID_MARGIN_X * (GRID_COLS - 1)) / GRID_COLS;
  const raw = column * layout.w + (layout.w - 1) * GRID_MARGIN_X;
  return { width: Math.min(cap, Math.max(raw, MIN_WIDTH)), height };
}

/** A highlight shows another tab's figure and needs that tab's family to resolve it: no standalone render. */
const NEVER_STANDALONE = new Set(['highlight']);

/**
 * Drawn by GenomeSpy on a canvas sized from its container's on-screen box. A
 * CSS `scale()` is already in that box, so the canvas would be shrunk twice
 * (it fills the top-left corner of the tile). These are laid out at the
 * preview's own size instead: GenomeSpy re-lays itself out for any box.
 */
const CANVAS_VIZ_KINDS = new Set(['genome_view', 'sashimi', 'cnv_profile']);

const drawsOwnCanvas = (metadata: LiveComponent['metadata']): boolean =>
  metadata.component_type === 'advanced_viz' &&
  CANVAS_VIZ_KINDS.has(String((metadata as { viz_kind?: unknown }).viz_kind ?? ''));

/** Too heavy to start for every tile: the large preview draws them. */
const TILE_PLACEHOLDER_TYPES = new Set(['jbrowse']);

function useVisibleOnce<T extends Element>(rootMargin = '160px'): [React.RefObject<T>, boolean] {
  const ref = useRef<T>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (seen) return;
    const node = ref.current;
    if (!node) return;
    if (typeof IntersectionObserver === 'undefined') {
      setSeen(true);
      return;
    }
    const obs = new IntersectionObserver(
      ([entry]) => {
        if (entry?.isIntersecting) {
          setSeen(true);
          obs.disconnect();
        }
      },
      { rootMargin },
    );
    obs.observe(node);
    return () => obs.disconnect();
  }, [seen, rootMargin]);
  return [ref, seen];
}

/** The component as the dashboard draws it; a card's value comes from the tab's bulk compute. */
const LiveRender: React.FC<{ live: LiveComponent; store: PreviewStore | null }> = ({
  live,
  store,
}) => {
  const { metadata, dashboardId } = live;
  const index = String(metadata.index);
  const isCard = metadata.component_type === 'card';
  const [cards, setCards] = useState<{ value?: unknown; secondary?: Record<string, unknown> } | null>(
    null,
  );
  const [cardLoading, setCardLoading] = useState(isCard);
  useEffect(() => {
    if (!isCard || !store) return;
    let alive = true;
    setCardLoading(true);
    store
      .cardValues(dashboardId)
      .then((res) => {
        if (!alive) return;
        setCards(
          res
            ? { value: res.values?.[index], secondary: res.secondary_values?.[index] }
            : null,
        );
      })
      .finally(() => alive && setCardLoading(false));
    return () => {
      alive = false;
    };
  }, [isCard, store, dashboardId, index]);

  return (
    <ComponentRenderer
      metadata={metadata}
      filters={NO_FILTERS}
      dashboardId={dashboardId}
      cardValue={cards?.value}
      cardSecondaryValues={cards?.secondary}
      cardLoading={cardLoading}
    />
  );
};

interface ComponentPreviewProps {
  fiche: ComponentFiche;
  /** `null` once the tab is read and the fiche has no component; `undefined` while loading. */
  live: LiveComponent | null | undefined;
  store: PreviewStore | null;
  /** `tile`: shrunk into a fixed-height thumbnail, not interactive. `large`: full size. */
  mode: 'tile' | 'large';
  height?: number;
  /**
   * `large` only: draw the component at its dashboard size, then shrink it by
   * this factor (`height` is the shrunk box). A strip of thumbnails, not a wall.
   */
  scale?: number;
}

/**
 * A fiche's component, drawn live. In a tile the real renderer is laid out at
 * the width it has on a dashboard and scaled down to the tile's width, so a
 * figure keeps its legibility cues; it mounts only once the tile scrolls near
 * the viewport. A set-aside fiche is drawn greyed when the tab kept its
 * definition, else shows a quiet placeholder; a missing component, a type too
 * heavy for a tile and a failed render show a placeholder with the kind and
 * columns.
 */
export const ComponentPreview: React.FC<ComponentPreviewProps> = ({
  fiche,
  live,
  store,
  mode,
  height,
  scale: largeScale = 1,
}) => {
  const [visibleRef, visible] = useVisibleOnce<HTMLDivElement>();
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const node = visibleRef.current;
    if (!node || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(([e]) => setWidth(e.contentRect.width));
    ro.observe(node);
    setWidth(node.getBoundingClientRect().width);
    return () => ro.disconnect();
  }, [visibleRef]);

  const type = fiche.component_type;
  const placeholder = (note?: string, detail?: string) => (
    <PreviewPlaceholder fiche={fiche} note={note} detail={detail} />
  );

  let body: React.ReactNode;
  const boxHeight =
    height ?? (mode === 'large' ? largeHeight(type) : TILE_HEIGHT);

  const aside = fiche.status === 'dropped';
  if (aside && live === null) {
    body = <PreviewPlaceholder fiche={fiche} note="Not kept, no definition" tone="muted" />;
  } else if (live === undefined || !visible) {
    body = <Skeleton h="100%" radius={0} />;
  } else if (live === null) {
    body = placeholder('Not found on the dashboard');
  } else if (NEVER_STANDALONE.has(type)) {
    body = placeholder("Another tab's figure, shown again", fiche.interest);
  } else if (mode === 'tile' && TILE_PLACEHOLDER_TYPES.has(type)) {
    body = placeholder('Open to preview');
  } else if (width > 0) {
    const vw = mode === 'large' ? width / largeScale : VIRTUAL_WIDTH[type] ?? 640;
    const scale = drawsOwnCanvas(live.metadata)
      ? 1
      : mode === 'large'
        ? largeScale
        : Math.min(1, width / vw);
    const innerW = width / scale;
    body = (
      <PreviewBoundary fallback={placeholder()}>
        <Box
          style={{
            width: innerW,
            height: boxHeight / scale,
            transform: scale === 1 ? undefined : `scale(${scale})`,
            transformOrigin: 'top left',
            pointerEvents: mode === 'tile' || scale < 1 ? 'none' : undefined,
            display: 'flex',
            flexDirection: 'column',
          }}
        >
          <LiveRender live={live} store={store} />
        </Box>
      </PreviewBoundary>
    );
  } else {
    body = <Skeleton h="100%" radius={0} />;
  }

  return (
    <Box
      ref={visibleRef}
      h={boxHeight}
      className={aside ? 'cn-aside-thumb' : undefined}
      data-testid={mode === 'tile' ? 'tile-preview' : 'large-preview'}
      style={{
        overflow: 'hidden',
        position: 'relative',
        background: 'var(--mantine-color-body)',
        borderRadius: mode === 'large' ? 'var(--mantine-radius-md)' : undefined,
        border: mode === 'large' ? '1px solid var(--mantine-color-default-border)' : undefined,
      }}
    >
      {body}
    </Box>
  );
};

/** Hook for the panel: one store per project. */
export function useStoreFor(projectId: string | undefined): PreviewStore | null {
  return useMemo(() => (projectId ? new PreviewStore(projectId) : null), [projectId]);
}
