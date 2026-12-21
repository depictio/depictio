import React from 'react';

import {
  baseColor,
  barLayout,
  binColor,
  cellKinds,
  histogramBin,
  numberList,
  pillColor,
  sparklinePoints,
  type ColumnFormatSpec,
  type ColumnStat,
} from './tableFormat';

/**
 * The small drawings of a formatted table: the header histogram (numeric) or
 * top-values bars (category), a cell's sparkline and a category pill. Plain
 * SVG / CSS, every colour a theme variable, shared by the grid, its header and
 * the builder's live previews so all of them draw the same thing.
 */

const ACCENT = 'var(--depictio-table-accent-resolved, var(--mantine-primary-color-filled))';

/** Header histogram: one bar per bin, the hovered row's bin drawn solid. */
export const MiniHistogram: React.FC<{
  stat: ColumnStat;
  /** Bin of the hovered row's value (see `histogramBin`), or null. */
  marker?: number | null;
  /** The column's formatting: the bins take the colour of its cells. */
  format?: ColumnFormatSpec;
  height?: number;
}> = ({ stat, marker = null, format, height = 22 }) => {
  const hist = stat.hist ?? [];
  const peak = Math.max(1, ...hist);
  const w = 100;
  const bw = w / hist.length;
  return (
    <svg
      viewBox={`0 0 ${w} ${height}`}
      preserveAspectRatio="none"
      width="100%"
      height={height}
      role="img"
      aria-label="distribution"
      data-testid="table-mini-histogram"
      style={{ display: 'block' }}
    >
      {hist.map((n, i) => {
        const h = n === 0 ? 0 : Math.max(1, (n / peak) * (height - 2));
        return (
          <rect
            key={i}
            x={i * bw + 0.3}
            y={height - h}
            width={Math.max(0.5, bw - 0.6)}
            height={h}
            rx={0.8}
            style={{
              fill: binColor(i, hist.length, stat, format),
              opacity: marker === null ? 1 : i === marker ? 1 : 0.35,
            }}
          >
            <title>{String(n)}</title>
          </rect>
        );
      })}
    </svg>
  );
};

/** Header bars of a category column: its most frequent values, tallest first. */
export const MiniCategoryBars: React.FC<{
  stat: ColumnStat;
  /** The hovered row's value, or null. */
  marker?: string | null;
  /** The column's formatting: pills colour each bar like its pill. */
  format?: ColumnFormatSpec;
  height?: number;
}> = ({ stat, marker = null, format, height = 22 }) => {
  const top = stat.top ?? [];
  const pills = cellKinds(format).pills;
  const peak = Math.max(1, ...top.map(([, n]) => n), stat.other ?? 0);
  const slots = top.length + (stat.other ? 1 : 0);
  const w = 100;
  const bw = w / Math.max(1, slots);
  return (
    <svg
      viewBox={`0 0 ${w} ${height}`}
      preserveAspectRatio="none"
      width="100%"
      height={height}
      role="img"
      aria-label="top values"
      data-testid="table-mini-categories"
      style={{ display: 'block' }}
    >
      {top.map(([value, n], i) => {
        const h = Math.max(1, (n / peak) * (height - 2));
        return (
          <rect
            key={value}
            x={i * bw + 0.5}
            y={height - h}
            width={Math.max(0.5, bw - 1)}
            height={h}
            rx={0.8}
            style={{
              fill: pills
                ? `color-mix(in srgb, var(--mantine-color-${pillColor(value)}-6) 80%, transparent)`
                : `color-mix(in srgb, ${baseColor(format)} 75%, transparent)`,
              opacity: marker === null ? 1 : value === marker ? 1 : 0.35,
            }}
          >
            <title>{`${value}: ${n}`}</title>
          </rect>
        );
      })}
      {stat.other ? (
        <rect
          x={top.length * bw + 0.5}
          y={height - Math.max(1, ((stat.other ?? 0) / peak) * (height - 2))}
          width={Math.max(0.5, bw - 1)}
          height={Math.max(1, ((stat.other ?? 0) / peak) * (height - 2))}
          rx={0.8}
          style={{ fill: 'color-mix(in srgb, var(--mantine-color-gray-6) 40%, transparent)' }}
        >
          <title>{`other: ${stat.other}`}</title>
        </rect>
      ) : null}
    </svg>
  );
};

/** A cell's sparkline: the numbers of a list-valued cell as a line. */
export const Sparkline: React.FC<{
  value: unknown;
  format?: ColumnFormatSpec;
  width?: number;
  height?: number;
}> = ({ value, format, width = 64, height = 16 }) => {
  const values = numberList(value);
  const points = sparklinePoints(values, width, height);
  if (!points) return null;
  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="trend"
      data-testid="table-sparkline"
      style={{ display: 'block' }}
    >
      <polyline
        points={points}
        fill="none"
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
        style={{ stroke: baseColor(format) }}
      />
    </svg>
  );
};

/**
 * A data bar inside its cell: a slim rounded track inset from the cell's
 * edges, the fill drawn in the column's colour, the value set beside it in
 * tabular figures. A diverging bar grows from a midpoint axis.
 */
export const DataBar: React.FC<{
  kind: 'bar' | 'gradient_bar' | 'diverging_bar';
  value: unknown;
  display: React.ReactNode;
  stat: ColumnStat | undefined;
  format?: ColumnFormatSpec;
}> = ({ kind, value, display, stat, format }) => {
  const layout = barLayout(kind, value, stat, format);
  return (
    <span className="depictio-databar" data-testid="table-databar">
      {layout && (
        <span
          className="depictio-databar-fill"
          style={{
            left: `${layout.left}%`,
            width: `${layout.width}%`,
            background: layout.fill,
            backgroundSize: layout.fillSize ? `${layout.fillSize}% 100%` : undefined,
            backgroundRepeat: 'no-repeat',
          }}
        />
      )}
      {layout?.axis != null && (
        <span className="depictio-databar-axis" style={{ left: `${layout.axis}%` }} />
      )}
      <span className="depictio-databar-value">{display}</span>
    </span>
  );
};

/** A category as a soft pill; its colour is stable per value. */
export const Pill: React.FC<{ value: unknown }> = ({ value }) => {
  if (value === null || value === undefined || value === '') return null;
  const name = pillColor(value);
  return (
    <span
      data-testid="table-pill"
      style={{
        display: 'inline-block',
        maxWidth: '100%',
        padding: '0 8px',
        borderRadius: 999,
        lineHeight: 1.55,
        fontSize: '0.92em',
        fontWeight: 500,
        letterSpacing: '0.01em',
        overflow: 'hidden',
        textOverflow: 'ellipsis',
        whiteSpace: 'nowrap',
        background: `color-mix(in srgb, var(--mantine-color-${name}-6) 14%, transparent)`,
        color: `var(--mantine-color-${name}-light-color)`,
      }}
    >
      {String(value)}
    </span>
  );
};

/** The header drawing of a column for a stat: a histogram, or category bars. */
export const MiniDistribution: React.FC<{
  stat: ColumnStat | undefined;
  /** The hovered row's raw value in this column. */
  hovered?: unknown;
  format?: ColumnFormatSpec;
  height?: number;
}> = ({ stat, hovered, format, height }) => {
  if (!stat) return null;
  if ((stat.hist?.length ?? 0) > 0) {
    return <MiniHistogram stat={stat} marker={histogramBin(hovered, stat)} format={format} height={height} />;
  }
  if ((stat.top?.length ?? 0) > 0) {
    return (
      <MiniCategoryBars
        stat={stat}
        marker={hovered === null || hovered === undefined ? null : String(hovered)}
        format={format}
        height={height}
      />
    );
  }
  return null;
};
