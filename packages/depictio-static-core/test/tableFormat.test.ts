/**
 * Parity of the offline column-formatting numbers with the server's
 * (`depictio/api/v1/services/table_format.py`, what `render_table_endpoint`
 * answers as `column_stats` / `summary`). The expected values were produced by
 * calling the Python functions on the same frame, specs and masks
 * (scripts/generate_table_format_fixture.py → fixtures/table-format-expected.json):
 * ranges and aggregates over the filtered rows, nulls and non-finite floats
 * left out, `count` on any column, non-numeric and unknown columns skipped,
 * an overflowing sum as null, and the keys present only when asked.
 * Numbers compare within 1e-9 (float sums differ in the last bits).
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import {
  distributionSample,
  isNumericDtype,
  tableFormatNumbers,
  type TableFormatSpec,
} from '../src/tableFormat';

interface Fixture {
  dtypes: Record<string, string>;
  columns: Record<string, unknown[]>;
  masks: Record<string, number[]>;
  cases: {
    name: string;
    spec: TableFormatSpec;
    mask: string | null;
    expected: Record<string, unknown>;
  }[];
  distributions: {
    name: string;
    wanted: { columns: string[]; extra: string[] };
    mask: string | null;
    cap: number;
    expected: { rows: Record<string, unknown>[]; total: number; sampled: number };
  }[];
}

const FIXTURE = JSON.parse(
  readFileSync(join(__dirname, '..', 'fixtures', 'table-format-expected.json'), 'utf-8'),
) as Fixture;

/** JSON cannot carry NaN / inf: the fixture writes them as strings. */
const DECODE: Record<string, number> = {
  NaN: Number.NaN,
  Infinity: Number.POSITIVE_INFINITY,
  '-Infinity': Number.NEGATIVE_INFINITY,
};
const COLUMNS = Object.fromEntries(
  Object.entries(FIXTURE.columns).map(([name, values]) => [
    name,
    values.map((v) => (typeof v === 'string' && v in DECODE ? DECODE[v] : v)),
  ]),
);

function expectClose(actual: unknown, expected: unknown, path: string): void {
  if (typeof expected === 'number' && typeof actual === 'number') {
    expect(Math.abs(actual - expected), path).toBeLessThanOrEqual(
      1e-9 * Math.max(1, Math.abs(expected)),
    );
  } else if (expected !== null && typeof expected === 'object') {
    expect(actual, path).toBeTypeOf('object');
    expect(Object.keys(actual as object).sort(), path).toEqual(Object.keys(expected).sort());
    for (const [key, value] of Object.entries(expected)) {
      expectClose((actual as Record<string, unknown>)[key], value, `${path}.${key}`);
    }
  } else {
    expect(actual, path).toEqual(expected);
  }
}

describe('tableFormatNumbers parity with the server', () => {
  for (const c of FIXTURE.cases) {
    it(c.name, () => {
      const mask = c.mask === null ? null : Uint8Array.from(FIXTURE.masks[c.mask]);
      const actual = tableFormatNumbers(COLUMNS, mask, FIXTURE.dtypes, c.spec);
      expectClose(actual, c.expected, c.name);
    });
  }

  for (const d of FIXTURE.distributions) {
    it(`distribution sample: ${d.name}`, () => {
      const mask = d.mask === null ? null : Uint8Array.from(FIXTURE.masks[d.mask]);
      const actual = distributionSample(COLUMNS, mask, FIXTURE.dtypes, d.wanted, d.cap);
      const decode = (row: Record<string, unknown>) =>
        Object.fromEntries(
          Object.entries(row).map(([k, v]) => [k, typeof v === 'string' && v in DECODE ? DECODE[v] : v]),
        );
      expect(actual.total).toBe(d.expected.total);
      expect(actual.sampled).toBe(d.expected.sampled);
      // JSON turns NaN into null on the wire; both sides drop non-finite floats.
      expect(actual.rows).toEqual(
        d.expected.rows.map((r) =>
          Object.fromEntries(
            Object.entries(decode(r)).map(([k, v]) => [k, typeof v === 'number' && !Number.isFinite(v) ? null : v]),
          ),
        ),
      );
    });
  }

  it('answers nothing for a tile that asks for nothing', () => {
    expect(tableFormatNumbers(COLUMNS, null, FIXTURE.dtypes, {})).toEqual({});
    expect(
      tableFormatNumbers(COLUMNS, null, FIXTURE.dtypes, { columns_format: {}, summary_row: {} }),
    ).toEqual({});
  });
});

describe('isNumericDtype', () => {
  it('takes scalar ints and floats, never a nested column or text', () => {
    expect(['Int64', 'UInt32', 'Float64', 'Float32'].map(isNumericDtype)).toEqual([true, true, true, true]);
    expect(['String', 'List(Int64)', 'Array(Float64, 2)', 'Struct({"a": Int64})'].map(isNumericDtype)).toEqual([
      false,
      false,
      false,
      false,
    ]);
  });
});
