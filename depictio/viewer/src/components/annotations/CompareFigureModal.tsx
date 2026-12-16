import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Group,
  Loader,
  Modal,
  SegmentedControl,
  Select,
  Stack,
  Text,
  useComputedColorScheme,
  useMantineTheme,
} from '@mantine/core';
import Plot from 'react-plotly.js';
import {
  COMPARE_TYPES,
  compareGroups,
  fetchCompareFigure,
  fetchSpecs,
  numericMeasures,
  Z_LAYERS,
} from 'depictio-react-core';
import type {
  AnnotationColumn,
  CompareFigureResponse,
  CompareType,
  DataPinFields,
} from 'depictio-react-core';

/** A collection a measure can come from. */
export interface MeasureCollection {
  dc_id: string;
  label: string;
}

interface Props {
  dashboardId: string;
  /** The label column being compared; null closes the modal. */
  column: AnnotationColumn | null;
  collections: MeasureCollection[];
  pins: DataPinFields | null;
  onClose: () => void;
}

/** Mantine colours the groups take, in order: the theme's own, never a literal. */
const GROUP_COLORS = ['blue', 'orange', 'teal', 'grape', 'red', 'cyan', 'yellow', 'pink', 'lime', 'indigo'];

/**
 * "Compare by this label": a temporary figure of one measure grouped by the
 * label. It lives in this modal only, like the labels themselves: nothing is
 * saved and the dashboard definition never changes. The server draws the
 * figure from a closed list of types, so the request names a type, a table, a
 * numeric column and the label's groups, never a figure.
 */
const CompareFigureModal: React.FC<Props> = ({ dashboardId, column, collections, pins, onClose }) => {
  const theme = useMantineTheme();
  const scheme = useComputedColorScheme('light');
  const [type, setType] = useState<CompareType>('box');
  const [dcId, setDcId] = useState<string | null>(null);
  const [measures, setMeasures] = useState<string[]>([]);
  const [measure, setMeasure] = useState<string | null>(null);
  const [result, setResult] = useState<CompareFigureResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const needsMeasure = COMPARE_TYPES.find((t) => t.value === type)?.needsMeasure ?? true;
  const palette = useMemo(
    () => GROUP_COLORS.map((c) => theme.colors[c]?.[6] ?? theme.colors.blue[6]),
    [theme],
  );
  const groups = useMemo(() => (column ? compareGroups(column, palette) : []), [column, palette]);

  // A label table is a samplesheet: its measures sit in the collections it links
  // to, so a new column starts from the first other collection.
  useEffect(() => {
    if (!column) return;
    setResult(null);
    setError(null);
    setDcId((collections.find((c) => c.dc_id !== column.dcId) ?? collections[0])?.dc_id ?? null);
  }, [column?.id]);

  useEffect(() => {
    setMeasures([]);
    setMeasure(null);
    if (!dcId) return;
    let cancelled = false;
    fetchSpecs(dcId)
      .then((specs) => {
        if (cancelled) return;
        const names = numericMeasures(specs);
        setMeasures(names);
        setMeasure(names[0] ?? null);
      })
      .catch(() => {
        if (!cancelled) setMeasures([]);
      });
    return () => {
      cancelled = true;
    };
  }, [dcId]);

  const ready = Boolean(column && dcId && groups.length > 0 && (!needsMeasure || measure));
  useEffect(() => {
    if (!ready || !dcId) {
      setResult(null);
      return;
    }
    const ctl = new AbortController();
    setLoading(true);
    setError(null);
    fetchCompareFigure(
      dashboardId,
      {
        type,
        dc_id: dcId,
        y_column: needsMeasure ? measure : null,
        groups,
        theme: scheme === 'dark' ? 'dark' : 'light',
      },
      pins ? { ...pins } : undefined,
      ctl.signal,
    )
      .then(setResult)
      .catch((e: unknown) => {
        if (ctl.signal.aborted) return;
        setResult(null);
        setError(e instanceof Error ? e.message : 'The comparison could not be drawn.');
      })
      .finally(() => {
        if (!ctl.signal.aborted) setLoading(false);
      });
    return () => ctl.abort();
  }, [ready, dashboardId, type, dcId, measure, needsMeasure, groups, scheme, pins]);

  const unreached =
    result !== null && (result.metadata.rows === 0 || !hasApplied(result.metadata.group_status));

  return (
    <Modal
      opened={column !== null}
      onClose={onClose}
      zIndex={Z_LAYERS.nestedOverlay}
      size="lg"
      title={column ? `Compare by "${column.name}"` : 'Compare'}
      data-testid="compare-figure-modal"
    >
      <Stack gap="sm">
        <Text size="xs" c="dimmed">
          A temporary figure, only for you: the dashboard is not changed and nothing is saved.
        </Text>
        <SegmentedControl
          fullWidth
          size="xs"
          value={type}
          onChange={(v) => setType(v as CompareType)}
          data={COMPARE_TYPES.map((t) => ({ value: t.value, label: t.label }))}
          data-testid="compare-type"
        />
        <Group grow align="flex-start">
          <Select
            label="Table"
            size="xs"
            data={collections.map((c) => ({ value: c.dc_id, label: c.label }))}
            value={dcId}
            onChange={setDcId}
            allowDeselect={false}
            comboboxProps={{ withinPortal: true, zIndex: Z_LAYERS.nestedOverlay + 1 }}
          />
          {needsMeasure ? (
            <Select
              label="Measure"
              size="xs"
              description="Numeric columns only"
              data={measures}
              value={measure}
              onChange={setMeasure}
              allowDeselect={false}
              searchable
              nothingFoundMessage="No numeric column"
              data-testid="compare-measure"
              comboboxProps={{ withinPortal: true, zIndex: Z_LAYERS.nestedOverlay + 1 }}
            />
          ) : null}
        </Group>
        <div style={{ minHeight: 320, position: 'relative' }}>
          {loading ? <Loader size="sm" style={{ position: 'absolute', top: 8, right: 8 }} /> : null}
          {error ? (
            <Alert color="red" variant="light">
              {error}
            </Alert>
          ) : unreached ? (
            <Alert color="yellow" variant="light">
              This label does not reach that table: pick one the label's table links to.
            </Alert>
          ) : result ? (
            <Plot
              data={(result.figure.data ?? []) as Plotly.Data[]}
              layout={{ ...(result.figure.layout ?? {}), autosize: true }}
              config={{ displaylogo: false, responsive: true }}
              useResizeHandler
              style={{ width: '100%', height: 320 }}
            />
          ) : (
            <Text size="sm" c="dimmed">
              {needsMeasure && measures.length === 0
                ? 'This table has no numeric column to compare.'
                : 'Pick a table and a measure.'}
            </Text>
          )}
        </div>
      </Stack>
    </Modal>
  );
};

function hasApplied(status: unknown[]): boolean {
  return status.some((s) => (s as { applied?: boolean })?.applied !== false);
}

export default CompareFigureModal;
