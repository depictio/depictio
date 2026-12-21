/**
 * Pure spec builder of the `spatial_cells` kind's GenomeSpy renderer: a section
 * "yearbook", after GenomeSpy's whole-brain MERFISH example.
 *
 * One WebGL canvas holds, side by side:
 *
 *  - an embedding (UMAP) of every cell, when the table has one;
 *  - a gallery, one tile per section (slide, replicate, tissue section), each
 *    tile the cells of that section at their own coordinates, so the sections
 *    can be compared at a glance;
 *  - linked bar charts, one per further category column: the top values of the
 *    first one inside the selection, a "selected vs all sections" share chart
 *    for each of the others.
 *
 * Brushing the embedding or the gallery, or hovering a bar, lights the same
 * cells everywhere and recounts the bars and the share written under each tile,
 * all inside GenomeSpy's dataflow (no round trip).
 *
 * Cells arrive as a named dataset (`cells`), filled after the embed from the
 * JSON sample or the Arrow stream; the spec holds no rows. Millions of cells
 * stay interactive through semantic zoom: each cell carries a rank, the first
 * `semanticZoomFraction` of the ranks draw at the overview and more appear as
 * the reader zooms or brushes.
 *
 * No DOM, no React and no colour literals: the renderer resolves the colours
 * from the Mantine theme.
 */

/** Name of the dataset the cells are loaded into. */
export const YEARBOOK_DATASET = 'cells';

/** Interval brush of the embedding view. */
export const EXPRESSION_BRUSH = 'expressionBrush';
/** Interval brush of the gallery view. */
export const TISSUE_BRUSH = 'tissueBrush';
/** Names of the two unit views a brush's cells are read back from. */
export const EXPRESSION_VIEW = 'expression';
export const TISSUE_VIEW = 'tissue';
/** The view that carries the legend, where the legend selection is declared. */
export const LEGEND_VIEW = 'cells';

/** Fields the flow derives next to the table's own. */
export const GALLERY_INDEX = 'galleryIndex';
export const GALLERY_X = 'galleryX';
export const GALLERY_Y = 'galleryY';

/** Cells drawn at the overview, per view (the rest appear on zoom). */
export const EMBEDDING_BUDGET = 300_000;
export const GALLERY_BUDGET = 800_000;
/** A fixed shuffled sample that estimates how many cells a brush holds. */
export const BRUSH_SAMPLE_SIZE = 16_384;
/** Rows of the "top values" bar chart, and of each share chart. */
export const TOP_BARS = 10;
export const SHARE_BARS = 16;

/** Name of the legend-bound selection: clicking a legend entry focuses that
 *  type on the canvas (others fade), shift-click adds more. It also narrows the
 *  tile's own bars and counts (the `brushedCells` branch), and the view
 *  publishes it as a dashboard filter on the colour column (the view follows
 *  the dashboard's filter back through the selection handle). Declared at the
 *  root and pushed out of the left view, like `hoveredCategory`, so the flow
 *  can read it. */
export const TYPE_FOCUS = 'typeFocus';

/** How the cells of a selection stand out from the ones left out. */
export interface YearbookEmphasis {
  /** Opacity of a cell inside the selection (the overview keeps its own). */
  focusOpacity: number;
  /** Opacity of the cells outside a selection (embedding, gallery). */
  dimOpacityEmbedding: number;
  dimOpacityGallery: number;
  /** Point size multiplier of the cells inside the selection. */
  focusScale: number;
}

export const DEFAULT_EMPHASIS: YearbookEmphasis = {
  focusOpacity: 0.95,
  dimOpacityEmbedding: 0.08,
  dimOpacityGallery: 0.14,
  focusScale: 1.6,
};

/** Opacity of the untouched overview, per view. */
export const EMBEDDING_OPACITY = 0.2;
export const GALLERY_OPACITY = 0.6;

export interface YearbookFields {
  x: string;
  y: string;
  section: string;
  embeddingX?: string | null;
  embeddingY?: string | null;
  /** First colours the cells, the others become bar charts. */
  categories: string[];
  /** Orders the cells for semantic zoom (a permutation of the rows). */
  rank: string;
}

/** Resolved CSS colours: the builder never names one. */
export interface YearbookColors {
  /** Labels and titles. */
  text: string;
  /** Grid lines and axis rules. */
  grid: string;
  /** Cells outside the selection. */
  muted: string;
  /** The "selected" cohort of the share charts. */
  accent: string;
  /** The "all sections" cohort of the share charts. */
  baseline: string;
}

export interface YearbookInput {
  fields: YearbookFields;
  /** Sections in gallery order (reading order, left to right then down). */
  sections: string[];
  /** Per section: smallest x and y, so each tile starts at its own corner. */
  origins: Array<readonly [number, number]>;
  /** Extent (data units) every tile is allowed. */
  tile: { width: number; height: number };
  galleryColumns: number;
  /** Cells in the table; sizes the semantic-zoom budget and the brush boost. */
  total: number;
  /** Colours of the first category. `domain` null: GenomeSpy infers it. */
  colour: { domain: string[] | null; range: string[] };
  /** The table has no section column: every cell gets this one label. */
  sectionConstant?: string | null;
  /** Extent of the embedding (data units, padded). Explicit because GenomeSpy
   *  infers a scale's domain once, from the rows present when the view is
   *  built, and the cells arrive after: an inferred domain stays empty. */
  embeddingDomain?: { x: [number, number]; y: [number, number] } | null;
  /** Pixel aspect (width / height) the gallery is expected to get: the shorter
   *  side of its extent is padded to it so a tile stays square. */
  galleryAspect?: number | null;
  colors: YearbookColors;
  /** How a selection stands out; omitted: the defaults. */
  emphasis?: Partial<YearbookEmphasis>;
}

/** A column name as a JSON-quoted datum accessor: `datum["a b"]`. */
export const datumRef = (field: string): string => `datum[${JSON.stringify(field)}]`;

/** Tiles on one side of a square-ish gallery: 59 sections come out as 10. */
export function defaultGalleryColumns(count: number): number {
  if (count <= 1) return 1;
  return Math.min(count, Math.max(1, Math.ceil(Math.sqrt(count * (5 / 3)))));
}

/** Share of the tile pitch reserved below a tile for its section label. The
 *  label sits in the upper third of the band, so it reads as its own tile's. */
export const LABEL_BAND = 0.24;
/** Where in the band the label's centre sits (0 = tile edge, 1 = next slot). */
export const LABEL_BAND_ANCHOR = 0.3;

/** Tiles per row that make a gallery of `count` tiles fill a box of `aspect`
 *  (width / height) with square tiles; fewest empty slots on a tie. */
export function fitGalleryColumns(count: number, aspect: number, slotRatio = 1 + LABEL_BAND): number {
  if (count <= 1) return 1;
  if (!(aspect > 0) || !Number.isFinite(aspect)) return defaultGalleryColumns(count);
  const target = Math.log(aspect * slotRatio);
  let best = 1;
  let bestScore = Infinity;
  for (let cols = 1; cols <= count; cols += 1) {
    const rows = Math.ceil(count / cols);
    const miss = Math.abs(Math.log(cols / rows) - target);
    const score = miss + 0.04 * ((cols * rows - count) / count);
    if (score < bestScore - 1e-9) {
      best = cols;
      bestScore = score;
    }
  }
  return best;
}

export interface GalleryGeometry {
  /** Width of one tile slot in gallery units. */
  pitch: number;
  /** Height of one slot: the tile plus the band its label sits in. */
  pitchY: number;
  /** Height of the tile (the content area above the label band). */
  tileHeight: number;
  /** Height of the label band above each tile. */
  band: number;
  columns: number;
  rows: number;
  /** Full gallery extent: the x and y scale domains. */
  width: number;
  height: number;
}

export function galleryGeometry(
  count: number,
  columns: number,
  tile: { width: number; height: number },
  aspect?: number | null,
): GalleryGeometry {
  const cols = Math.max(1, Math.min(columns, Math.max(1, count)));
  const rows = Math.max(1, Math.ceil(count / cols));
  const pitch = Math.max(tile.width, tile.height, Number.EPSILON);
  const band = pitch * LABEL_BAND;
  const tileHeight = Math.max(tile.height, Number.EPSILON);
  const pitchY = tileHeight + band;
  let width = cols * pitch;
  let height = rows * pitchY;
  if (aspect && aspect > 0 && Number.isFinite(aspect)) {
    // Pad the short side (content stays top left) so the box has the pixel
    // aspect the view will get, and a unit is as long on x as on y.
    if (width / height < aspect) width = height * aspect;
    else height = width / aspect;
  }
  return { pitch, pitchY, tileHeight, band, columns: cols, rows, width, height };
}

/** Where a section's tile sits: column and row of its slot. */
export function tileSlot(index: number, columns: number): { column: number; row: number } {
  return { column: index % columns, row: Math.floor(index / columns) };
}

/** Fraction of the cells a view draws at the overview. */
export function overviewFraction(total: number, budget: number): number {
  if (!(total > 0)) return 1;
  return Math.min(1, budget / total);
}

/** Few cells are drawn bigger: 1 from a million cells up, 8 at most. */
export function densityBoost(total: number): number {
  if (!(total > 0)) return 8;
  return Math.max(1, Math.min(8, Math.sqrt(1_000_000 / total)));
}

/** Few cells are drawn denser too: a sparse sample needs more opacity to read
 *  as a colour. `base` at a million cells and up, `cap` at most. */
export function densityOpacity(total: number, base: number, cap = 0.9): number {
  if (!(total > 0)) return cap;
  const boost = Math.max(1, Math.min(8, Math.sqrt(1_000_000 / total)));
  return Math.min(cap, Math.round(base * boost * 1000) / 1000);
}

const round = (n: number): number => Math.round(n * 1e6) / 1e6;

type Json = Record<string, unknown>;

export function buildYearbookSpec(input: YearbookInput): Json {
  const { fields, sections, colors } = input;
  const [colourField, topField, ...shareFields] = fields.categories;
  const hasEmbedding = Boolean(fields.embeddingX && fields.embeddingY);
  const geometry = galleryGeometry(sections.length, input.galleryColumns, input.tile, input.galleryAspect);
  const boost = densityBoost(input.total);
  const embeddingFraction = overviewFraction(input.total, EMBEDDING_BUDGET);
  const galleryFraction = overviewFraction(input.total, GALLERY_BUDGET);
  const brushActive = hasEmbedding
    ? `selectionActive(${EXPRESSION_BRUSH}) || selectionActive(${TISSUE_BRUSH})`
    : `selectionActive(${TISSUE_BRUSH})`;
  // The bars and counts follow the brushes and the legend pick alike.
  const active = colourField ? `${brushActive} || selectionActive(${TYPE_FOCUS})` : brushActive;
  const emphasis: YearbookEmphasis = { ...DEFAULT_EMPHASIS, ...input.emphasis };
  const embeddingOpacity = densityOpacity(input.total, EMBEDDING_OPACITY);
  const galleryOpacity = densityOpacity(input.total, GALLERY_OPACITY, 0.95);
  // Something is picked, on a canvas, a bar or the legend: the rest fades.
  const anyActive = [active, ...(topField ? ['selectionActive(hoveredCategory)'] : [])].join(' || ');

  const galleryProjection = {
    param: TISSUE_BRUSH,
    project: { x: { field: GALLERY_X }, y: { field: GALLERY_Y } },
  };
  const hoverProjection = topField ? { param: 'hoveredCategory', project: { y: { field: topField } } } : null;
  const embeddingProjection = hasEmbedding ? { param: EXPRESSION_BRUSH, project: 'source' } : null;
  const typeProjection = colourField ? { param: TYPE_FOCUS } : null;
  const highlightedTerms = [embeddingProjection, galleryProjection, hoverProjection, typeProjection].filter(
    (t): t is NonNullable<typeof t> => t !== null,
  );
  const highlighted = { and: highlightedTerms };
  // Inside the selection AND a selection exists (an empty one lets every cell through).
  const focused = {
    and: [...highlightedTerms, { or: highlightedTerms.map((t) => ({ ...t, empty: false })) }],
  };
  const predicates = { highlighted, focused };

  /** Opacity, size and draw order of a cell: the selection's cells stand out, the
   *  rest fade. Same encodings on both views, all evaluated on the GPU. */
  const emphasisEncoding = (sizeExpr: string, maxSize: number, base: number, dim: number): Json => {
    const focusTest = { ref: 'focused' };
    return {
      opacity: {
        condition: { test: focusTest, value: emphasis.focusOpacity },
        value: { expr: `${anyActive} ? ${dim} : ${base}` },
      },
      size: {
        condition: { test: focusTest, value: { expr: `min(${round(maxSize * emphasis.focusScale)}, ${emphasis.focusScale} * (${sizeExpr}))` } },
        value: { expr: sizeExpr },
      },
      order: { condition: { test: focusTest, value: 1 }, value: 0 },
    };
  };

  const brushFilters = (empty: boolean): Json[] => [
    ...(hasEmbedding
      ? [
          {
            type: 'filter',
            param: EXPRESSION_BRUSH,
            fields: { x: fields.embeddingX, y: fields.embeddingY },
            ...(empty ? { empty: true } : {}),
          },
        ]
      : []),
    {
      type: 'filter',
      param: TISSUE_BRUSH,
      fields: { x: GALLERY_X, y: GALLERY_Y },
      ...(empty ? { empty: true } : {}),
    },
  ];

  const brushParam = (name: string): Json => ({
    name,
    push: 'outer',
    select: { type: 'interval', encodings: ['x', 'y'] },
  });

  const tooltip = (): Json[] => [
    ...(input.sectionConstant != null ? [] : [{ field: fields.section, title: fields.section }]),
    ...fields.categories.map((c) => ({ field: c, title: c })),
  ];

  const embeddingScale = (domain?: [number, number]): Json =>
    domain ? { domain: [round(domain[0]), round(domain[1])], nice: false } : {};

  const embeddingSize = `min(${round(42 * boost)}, ${round(0.8 * boost)} * zoomLevel())`;
  const tissueSize = `min(${round(40 * boost)}, (width * height / 1000000) * ${round(0.7 * boost)} * zoomLevel())`;

  // ---- Views ----------------------------------------------------------------
  const embeddingView: Json | null = hasEmbedding
    ? {
        name: EXPRESSION_VIEW,
        title: 'Embedding',
        width: { grow: 1 },
        mark: {
          type: 'point',
          size: { expr: embeddingSize },
          opacity: embeddingOpacity,
          semanticZoomFraction: {
            base: round(embeddingFraction),
            selected: { expr: `min(1, ${round(embeddingFraction)} + brushDetailBoost)` },
          },
        },
        encoding: {
          x: {
            field: fields.embeddingX,
            type: 'quantitative',
            axis: null,
            scale: { ...embeddingScale(input.embeddingDomain?.x), zoom: true },
          },
          y: {
            field: fields.embeddingY,
            type: 'quantitative',
            axis: null,
            scale: { ...embeddingScale(input.embeddingDomain?.y), zoom: true },
          },
          ...emphasisEncoding(embeddingSize, 42 * boost, embeddingOpacity, emphasis.dimOpacityEmbedding),
          semanticScore: { field: fields.rank },
        },
        params: [brushParam(EXPRESSION_BRUSH)],
        predicates,
      }
    : null;

  const tissueLayer: Json = {
    name: TISSUE_VIEW,
    mark: {
      type: 'point',
      size: { expr: tissueSize },
      opacity: galleryOpacity,
      semanticZoomFraction: {
        base: round(galleryFraction),
        selected: { expr: `min(1, ${round(galleryFraction)} + brushDetailBoost)` },
      },
    },
    encoding: {
      x: {
        field: GALLERY_X,
        type: 'quantitative',
        axis: null,
        scale: { domain: [0, round(geometry.width)], nice: false, zoom: true },
      },
      y: {
        field: GALLERY_Y,
        type: 'quantitative',
        axis: null,
        scale: { domain: [0, round(geometry.height)], nice: false, reverse: true, zoom: true },
      },
      ...emphasisEncoding(tissueSize, 40 * boost, galleryOpacity, emphasis.dimOpacityGallery),
      semanticScore: { field: fields.rank },
    },
    predicates,
  };

  const labelLayer: Json = {
    name: 'sectionLabels',
    transform: [
      {
        type: 'aggregate',
        groupby: [fields.section, GALLERY_INDEX],
        ops: ['count'],
        as: ['sectionCount'],
        fields: [fields.section],
      },
      {
        type: 'lookup',
        from: { name: 'brushedSectionCounts' },
        key: fields.section,
        values: ['brushedCount'],
        default: 0,
      },
      {
        type: 'formula',
        expr: `(datum.${GALLERY_INDEX} % galleryColumns) * tilePitch + tilePitch / 2`,
        as: 'labelX',
      },
      {
        type: 'formula',
        expr: `floor(datum.${GALLERY_INDEX} / galleryColumns) * tilePitchY + tileHeight + labelBand * ${LABEL_BAND_ANCHOR}`,
        as: 'labelY',
      },
      { type: 'formula', expr: 'datum.brushedCount / datum.sectionCount', as: 'share' },
    ],
    mark: { type: 'text', align: 'center', baseline: 'middle', size: 10 },
    encoding: {
      x: { field: 'labelX', type: 'quantitative', axis: null },
      y: { field: 'labelY', type: 'quantitative', axis: null },
      text: {
        expr: `'' + datum[${JSON.stringify(fields.section)}] + (${active} ? ' (' + round(datum.share * 1000) / 10 + '%)' : '')`,
      },
      tooltip: [
        { field: fields.section, title: fields.section },
        { field: 'sectionCount', title: 'Cells in section', format: ',d' },
        { field: 'brushedCount', title: 'Brushed cells', format: ',d' },
        { field: 'share', title: 'Share brushed', format: '.1%' },
      ],
      color: { value: colors.text },
    },
  };

  const galleryView: Json = {
    name: 'yearbook',
    title: 'Section yearbook',
    width: { grow: 2.1 },
    layer: [tissueLayer, labelLayer],
    params: [brushParam(TISSUE_BRUSH)],
  };

  const colourScale: Json = {
    ...(input.colour.domain ? { domain: input.colour.domain } : {}),
    range: input.colour.range,
  };

  const leftView: Json = {
    name: LEGEND_VIEW,
    spacing: 10,
    ...(colourField
      ? {
          params: [
            {
              name: TYPE_FOCUS,
              push: 'outer',
              bind: 'legend',
              select: { type: 'point', encodings: ['color'] },
            },
          ],
        }
      : {}),
    resolve: {
      scale: { x: 'independent', y: 'independent', color: 'shared' },
      legend: { color: 'shared' },
    },
    ...(colourField
      ? {
          legends: {
            color: {
              title: colourField,
              orient: 'top',
              direction: 'horizontal',
              columns: 4,
              labelLimit: 160,
              symbolOpacity: 1,
              offset: 8,
            },
          },
        }
      : {}),
    transform: [
      { type: 'identifier' },
      { type: 'collect', sort: { field: fields.rank, order: 'ascending' } },
    ],
    hconcat: embeddingView ? [embeddingView, galleryView] : [galleryView],
    encoding: {
      color: {
        condition: colourField
          ? { test: { ref: 'highlighted' }, field: colourField, type: 'nominal', scale: colourScale }
          : { test: { ref: 'highlighted' }, value: colors.accent },
        value: colors.muted,
      },
      tooltip: tooltip(),
    },
  };

  // ---- Bars -----------------------------------------------------------------
  const topBars: Json | null = topField
    ? {
        name: 'topCounts',
        title: {
          text: { expr: `${active} ? 'Top ${topField} in selection' : 'Top ${topField} in yearbook'` },
          anchor: 'start',
        },
        width: 175,
        height: { grow: 1 },
        params: [
          {
            name: 'hoveredCategory',
            push: 'outer',
            select: { type: 'point', encodings: ['y'], on: 'mouseover' },
          },
        ],
        transform: [
          { type: 'aggregate', groupby: [topField] },
          {
            type: 'lookup',
            from: { name: 'topColours' },
            key: topField,
            values: [colourField],
          },
          { type: 'joinaggregate', ops: ['sum'], fields: ['count'], as: ['total'] },
          { type: 'formula', expr: 'datum.count / datum.total', as: 'fraction' },
          {
            type: 'window',
            sort: { field: ['count', topField], order: ['descending', 'ascending'] },
            ops: ['row_number'],
            as: ['rank'],
          },
          { type: 'filter', expr: `datum.rank <= ${TOP_BARS}` },
          { type: 'collect', sort: { field: 'rank' } },
          { type: 'values', field: topField, param: 'topOrder' },
          { type: 'values', field: 'count', param: 'topShown' },
        ],
        mark: 'rect',
        encoding: {
          x: {
            field: 'count',
            type: 'quantitative',
            axis: { title: 'Cells', format: '~s', grid: true, tickMinStep: 1 },
            scale: { domain: { expr: '[0, length(topShown) ? topShown[0] : 1]' }, nice: false },
          },
          x2: { datum: 0 },
          y: {
            field: topField,
            type: 'nominal',
            axis: { title: null, grid: false, labelLimit: 110 },
            scale: { type: 'band', domain: { expr: 'topOrder' }, padding: 0.2 },
          },
          color: { field: colourField, type: 'nominal', legend: null },
          opacity: { condition: { param: 'hoveredCategory', value: 1 }, value: 0.3 },
          tooltip: [
            { field: topField, title: topField },
            { field: colourField, title: colourField },
            { field: 'count', title: 'Cells', format: ',d' },
            { field: 'fraction', title: 'Share of shown cells', format: '.1%' },
          ],
        },
        data: { name: 'brushedCells' },
      }
    : null;

  const shareBars = (field: string, i: number): Json => {
    const brushed = `brushedCounts${i}`;
    const order = `shareOrder${i}`;
    const brushedTotal = `shareBrushTotal${i}`;
    // Nothing selected: only the "All sections" bar, as thick as the pair.
    const cohorts = `${active} ? ['Brushed', 'All sections'] : ['All sections']`;
    return {
      name: `shareComparison${i}`,
      title: {
        text: { expr: `length(${brushedTotal}) && ${brushedTotal}[0] === 0 ? '${field} (empty brush)' : '${field}'` },
        anchor: 'start',
      },
      width: 175,
      height: { grow: 1.4 },
      scales: {
        yOffset: {
          type: 'band',
          domain: { expr: cohorts },
          range: [{ expr: "-bandwidth('y') * height" }, 0],
          paddingInner: 0.16,
        },
      },
      transform: [
        { type: 'aggregate', groupby: [field], fields: [field], ops: ['count'], as: ['sectionCount'] },
        {
          type: 'lookup',
          from: { name: brushed },
          key: field,
          values: ['brushedCount'],
          default: 0,
        },
        {
          type: 'joinaggregate',
          ops: ['sum', 'sum'],
          fields: ['brushedCount', 'sectionCount'],
          as: ['brushedTotal', 'sectionTotal'],
        },
        {
          type: 'window',
          sort: { field: ['sectionCount', field], order: ['descending', 'ascending'] },
          ops: ['row_number'],
          as: ['rank'],
        },
        { type: 'filter', expr: `datum.rank <= ${SHARE_BARS}` },
        { type: 'collect', sort: { field: 'rank' } },
        { type: 'values', field, param: order },
        { type: 'values', field: 'brushedTotal', param: brushedTotal },
        { type: 'formula', expr: "['Brushed', 'All sections']", as: 'cohort' },
        {
          type: 'formula',
          expr: '[datum.brushedTotal ? datum.brushedCount / datum.brushedTotal : 0, datum.sectionCount / datum.sectionTotal]',
          as: 'share',
        },
        { type: 'flatten', fields: ['cohort', 'share'] },
        { type: 'filter', expr: "datum.brushedTotal > 0 || datum.cohort === 'All sections'" },
      ],
      mark: 'rect',
      encoding: {
        x: {
          field: 'share',
          type: 'quantitative',
          axis: {
            title: 'Share of cells',
            format: '.0%',
            grid: true,
            values: [0, 0.25, 0.5, 0.75, 1],
            labelFlush: true,
          },
          scale: { domain: [0, 1], nice: false },
        },
        x2: { datum: 0 },
        y: {
          field,
          type: 'nominal',
          axis: { title: null, grid: false, labelLimit: 142 },
          scale: { type: 'band', domain: { expr: order }, padding: 0.19 },
        },
        yOffset: { field: 'cohort', type: 'nominal' },
        fill: {
          field: 'cohort',
          type: 'nominal',
          scale: {
            domain: { expr: cohorts },
            range: { expr: `${active} ? ${JSON.stringify([colors.accent, colors.baseline])} : ${JSON.stringify([colors.baseline])}` },
          },
          legend: { title: null, orient: 'top', direction: 'horizontal', columns: 2, offset: 5 },
        },
        tooltip: [
          { field, title: field },
          { field: 'cohort', title: 'Group' },
          { field: 'share', title: 'Share of cells', format: '.1%' },
          { field: 'brushedCount', title: 'Brushed cells in group', format: ',d' },
          { field: 'brushedTotal', title: 'All brushed cells', format: ',d' },
          { field: 'sectionCount', title: 'Yearbook cells in group', format: ',d' },
          { field: 'sectionTotal', title: 'All yearbook cells', format: ',d' },
        ],
      },
    };
  };

  const rightViews: Json[] = [
    ...(topBars ? [topBars] : []),
    ...shareFields.map((f, i) => shareBars(f, i + 2)),
  ];
  const rightView: Json | null = rightViews.length
    ? {
        spacing: 16,
        resolve: { scale: { x: 'independent', y: 'independent', color: 'shared' } },
        vconcat: rightViews,
      }
    : null;

  // ---- Root flow --------------------------------------------------------------
  const sectionIndex = `max(0, indexof(sectionOrder, '' + ${datumRef(fields.section)}))`;
  const transform: Json[] = [
    ...(input.sectionConstant != null
      ? [{ type: 'formula', expr: JSON.stringify(input.sectionConstant), as: fields.section }]
      : []),
    ...(topField
      ? [
          {
            type: 'branch',
            transform: [
              { type: 'aggregate', groupby: [topField, colourField] },
              { type: 'publish', dataset: 'topColours' },
            ],
          },
        ]
      : []),
    { type: 'formula', expr: sectionIndex, as: GALLERY_INDEX },
    {
      type: 'formula',
      expr: `${datumRef(fields.x)} - sectionOriginX[datum.${GALLERY_INDEX}] + (datum.${GALLERY_INDEX} % galleryColumns) * tilePitch + tilePitch / 2`,
      as: GALLERY_X,
    },
    {
      type: 'formula',
      expr: `${datumRef(fields.y)} - sectionOriginY[datum.${GALLERY_INDEX}] + floor(datum.${GALLERY_INDEX} / galleryColumns) * tilePitchY + tileHeight / 2`,
      as: GALLERY_Y,
    },
    {
      type: 'branch',
      transform: [
        {
          type: 'filter',
          expr: `datum[${JSON.stringify(fields.rank)}] <= brushSampleSize`,
          description: 'A fixed sample of the shuffled ranks, taken before either brush.',
        },
        ...brushFilters(false),
        { type: 'aggregate' },
        { type: 'values', field: 'count', param: 'brushSampleHits' },
      ],
    },
    {
      type: 'branch',
      transform: [
        ...brushFilters(true),
        // The legend pick narrows the bars and counts like a brush does (empty:
        // no pick lets every cell through). Not on the sample branch above,
        // which measures the brush alone.
        ...(colourField
          ? [{ type: 'filter', param: TYPE_FOCUS, fields: { color: colourField }, empty: true }]
          : []),
        {
          type: 'branch',
          transform: [
            {
              type: 'aggregate',
              groupby: [fields.section],
              ops: ['count'],
              as: ['brushedCount'],
              fields: [fields.section],
            },
            { type: 'publish', dataset: 'brushedSectionCounts' },
          ],
        },
        ...shareFields.map((f, i) => ({
          type: 'branch',
          transform: [
            { type: 'aggregate', groupby: [f], fields: [f], ops: ['count'], as: ['brushedCount'] },
            { type: 'publish', dataset: `brushedCounts${i + 2}` },
          ],
        })),
        { type: 'publish', dataset: 'brushedCells' },
      ],
    },
  ];

  // The spec carries a bucketed total (so it is not rebuilt per filter); the
  // headline reads the exact one from a string param the view sets on load.
  const headline = {
    expr: `cellTotalLabel + ' linked cells${sections.length > 1 ? ` across ${sections.length} sections` : ''}'`,
  };
  const subtitle =
    sections.length > 1
      ? 'Scroll to reveal more cells. Shift-drag to select. Tile labels show the share brushed in each section.'
      : 'Scroll to reveal more cells. Shift-drag to select.';

  const params: Json[] = [
    ...(hasEmbedding ? [{ name: EXPRESSION_BRUSH }] : []),
    { name: TISSUE_BRUSH },
    ...(colourField ? [{ name: TYPE_FOCUS, persist: false }] : []),
    ...(topField ? [{ name: 'hoveredCategory', persist: false }] : []),
    { name: 'brushSampleSize', value: BRUSH_SAMPLE_SIZE },
    { name: 'cellTotal', value: Math.max(1, input.total) },
    { name: 'cellTotalLabel', value: Math.max(1, input.total).toLocaleString('en-US') },
    {
      name: 'brushDetailBoost',
      expr: '10000 / max(1, (length(brushSampleHits) ? brushSampleHits[0] : 0) * cellTotal / brushSampleSize)',
    },
    { name: 'galleryColumns', value: geometry.columns },
    { name: 'tilePitch', value: round(geometry.pitch) },
    { name: 'tilePitchY', value: round(geometry.pitchY) },
    { name: 'tileHeight', value: round(geometry.tileHeight) },
    { name: 'labelBand', value: round(geometry.band) },
    { name: 'sectionOrder', value: sections },
    { name: 'sectionOriginX', value: input.origins.map((o) => round(o[0])) },
    { name: 'sectionOriginY', value: input.origins.map((o) => round(o[1])) },
  ];

  return {
    description: [
      'A section yearbook: an embedding and one tile per section on a single canvas.',
      'Brush the embedding or the sections, or hover a bar, to light the same cells everywhere.',
      'Zoom to draw more cells.',
    ],
    title: {
      text: headline,
      anchor: 'start',
      frame: 'bounds',
      fontSize: 20,
      color: colors.text,
      subtitle: subtitle,
      subtitleColor: colors.text,
    },
    datasets: { [YEARBOOK_DATASET]: [] },
    data: { name: YEARBOOK_DATASET },
    params,
    padding: 12,
    spacing: 22,
    resolve: {
      scale: { x: 'independent', y: 'independent', color: 'shared' },
      legend: { color: 'independent' },
    },
    config: {
      axis: {
        labelColor: colors.text,
        titleColor: colors.text,
        tickColor: colors.grid,
        domainColor: colors.grid,
        gridColor: colors.grid,
        tickCount: 5,
      },
      point: {
        filled: true,
        clip: true,
        opacity: 0.6,
        semanticZoomFraction: round(galleryFraction),
        buildIndex: false,
      },
    },
    hconcat: rightView ? [leftView, rightView] : [leftView],
    transform,
  };
}
