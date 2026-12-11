import React from 'react';
import {
  Accordion,
  Alert,
  Badge,
  Group,
  Loader,
  ScrollArea,
  Stack,
  Switch,
  Table,
  Text,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  staticTierExplanation,
  STATIC_TIER_BADGE_COLOR,
  STATIC_TIER_BADGE_LABEL,
} from 'depictio-react-core';
import type {
  StaticExportPreflight,
  StaticExportPythonRuntime,
  StaticExportSizeEstimate,
} from 'depictio-react-core';
import CollectionInventory from './CollectionInventory';
import TileSummary, { type TileStatus } from './TileSummary';
import {
  approxMB,
  effectiveRows,
  pythonRuntimeMB,
  staticCounts,
  staticSummaryLine,
  staticTileGroups,
} from './staticExportView';
import type { StaticExportState } from './useStaticExport';

/** 'live' is deliberately absent from the shared maps (the in-bundle badge only
 *  renders non-live tiers); the tile list shows every tile, so it supplies the
 *  live entry itself. */
const TILE_STATUSES: Record<string, TileStatus> = {
  live: { label: 'Live', color: 'green' },
  partial: {
    label: STATIC_TIER_BADGE_LABEL.partial ?? 'Partial',
    color: STATIC_TIER_BADGE_COLOR.partial ?? 'yellow',
  },
  frozen: {
    label: STATIC_TIER_BADGE_LABEL.frozen ?? 'Frozen',
    color: STATIC_TIER_BADGE_COLOR.frozen ?? 'blue',
  },
  omitted: {
    label: STATIC_TIER_BADGE_LABEL.omitted ?? 'Omitted',
    color: STATIC_TIER_BADGE_COLOR.omitted ?? 'gray',
  },
  undecided: { label: 'Undecided', color: 'gray' },
};
const TILE_ORDER = ['live', 'partial', 'frozen', 'omitted', 'undecided'];
const UNDECIDED_NOTE =
  'Depictio tries to redraw this chart in your browser while it builds the bundle. ' +
  'If it succeeds the chart stays interactive; if not, it ships as a snapshot of the whole dataset.';

/** Link tiers (A = fully resolved, B = partially resolved, inert = shipped
 *  disabled): a different axis from the component tiers. */
const LINK_TIER_COLOR: Record<string, string> = { A: 'green', B: 'yellow', inert: 'gray' };

/** Why every size is prefixed "up to". Said once, next to the number: a reader
 *  who takes the estimate for a measurement will think the export lied when a
 *  40 MB prediction downloads as 18 MB. */
const SIZE_UPPER_BOUND_NOTE =
  'That is an upper bound: the data is sized before it is compressed, so the file you get is usually smaller.';

/**
 * What the size estimate means for the reader, before they commit to a build.
 * `would_be_refused` is a warning rather than a block: the ceiling is enforced
 * against the REAL bytes mid-build, and this prediction overshoots, so a bundle
 * the preflight calls too large can still squeeze under.
 */
const SizeEstimate: React.FC<{
  size: StaticExportSizeEstimate;
  /** The Python runtime, when embedded: the data estimate leaves it out. */
  extraBytes?: number;
}> = ({ size, extraBytes = 0 }) => {
  const data = size.estimated_total_bytes;
  if (typeof data !== 'number') return null;
  const upTo =
    `up to about ${approxMB(data + extraBytes)}` +
    (extraBytes > 0 ? ', the Python runtime included' : '');

  if (size.verdict === 'would_be_refused') {
    return (
      <Alert
        color="red"
        variant="light"
        icon={<Icon icon="mdi:alert-circle" />}
        title="Probably too large to export"
        data-testid="export-size-estimate"
        data-size-verdict={size.verdict}
      >
        <Text size="sm">
          This dashboard would build a file of {upTo}, past the{' '}
          {size.hard_limit_mb ? `${size.hard_limit_mb} MB ` : ''}
          limit this server allows, so the build is likely to be refused. Fewer or narrower
          components would bundle less data, or an administrator can raise the limit.{' '}
          {SIZE_UPPER_BOUND_NOTE}
        </Text>
      </Alert>
    );
  }
  if (size.verdict === 'over_soft_limit') {
    return (
      <Alert
        color="yellow"
        variant="light"
        icon={<Icon icon="mdi:alert-outline" />}
        title="Large file"
        data-testid="export-size-estimate"
        data-size-verdict={size.verdict}
      >
        <Text size="sm">
          This dashboard builds a file of {upTo}. It works, but a file that size is awkward to
          send by mail, and nothing appears on screen until the whole of it has loaded.{' '}
          {SIZE_UPPER_BOUND_NOTE}
        </Text>
      </Alert>
    );
  }
  return (
    <Text
      size="xs"
      c="dimmed"
      data-testid="export-size-estimate"
      data-size-verdict={size.verdict ?? 'unknown'}
    >
      Expect a file of {upTo}. {SIZE_UPPER_BOUND_NOTE}
    </Text>
  );
};

/**
 * The optional Python runtime (Pyodide), said in the reader's terms: which
 * tiles it keeps interactive and what that costs. Off by default: it is the
 * largest thing a file can carry, and most readers never filter those tiles.
 */
const PythonRuntimeOption: React.FC<{
  info: StaticExportPythonRuntime;
  checked: boolean;
  onChange: (value: boolean) => void;
  disabled: boolean;
}> = ({ info, checked, onChange, disabled }) => {
  const n = info.candidates.length;
  return (
    <Switch
      checked={checked}
      onChange={(e) => onChange(e.currentTarget.checked)}
      disabled={disabled}
      data-testid="export-static-python-runtime"
      label={`Keep ${n} analysis tile${n === 1 ? '' : 's'} interactive (+${pythonRuntimeMB(info)} MB)`}
      description={
        `${n === 1 ? 'This tile needs' : 'These tiles need'} Python to redraw when a reader ` +
        'changes a filter (code figures, group comparisons, PCA / PCoA / t-SNE). Without it ' +
        `${n === 1 ? 'it ships' : 'they ship'} as a picture of the view you export. With it, ` +
        'the file embeds Python and takes about 8 s more to open; ' +
        'it still needs no network.'
      }
    />
  );
};

/**
 * The dashboard-only export's body in the export modal, laid out like the
 * report's: "What the file holds" (the tiles by tab, with what the export makes
 * of each), the verdict on the size, then the details folded below (the data it
 * carries, the links between collections, the optional Python runtime).
 */
const StaticExportPanel: React.FC<{
  state: StaticExportState;
  /** Locks the options while a build runs. */
  busy: boolean;
}> = ({ state, busy }) => {
  const { preflight, loading, visitor } = state;

  if (!preflight) {
    // Seconds, not milliseconds: the preflight loads each data collection and
    // tries to redraw every figure to answer with a verdict rather than a
    // guess. Say so, or the wait reads as the modal being stuck.
    return loading ? (
      <Group justify="center" gap="xs" py="md" data-testid="export-static-loading">
        <Loader size="sm" />
        <Text size="sm" c="dimmed">
          Redrawing every chart to see which ones stay interactive…
        </Text>
      </Group>
    ) : null;
  }
  return <StaticExportDetails state={state} preflight={preflight} busy={busy} visitor={visitor} />;
};

const StaticExportDetails: React.FC<{
  state: StaticExportState;
  preflight: StaticExportPreflight;
  busy: boolean;
  visitor: boolean;
}> = ({ state, preflight, busy, visitor }) => {
  const { pythonChoice, setPythonChoice } = state;
  const rows = effectiveRows(preflight, pythonChoice);
  const counts = staticCounts(rows);
  const groups = staticTileGroups(preflight, rows, staticTierExplanation, UNDECIDED_NOTE);
  const collections = preflight.collections ?? [];
  const pythonInfo = preflight.python_runtime;
  const pythonOffered = Boolean(pythonInfo && pythonInfo.candidates.length > 0);

  return (
    <Stack gap="xs" data-testid="export-static-summary">
      <Group justify="space-between" align="baseline" wrap="nowrap">
        <Text size="sm" fw={600}>
          What the file holds
        </Text>
        <Text size="xs" c="dimmed" data-testid="export-static-counts">
          {staticSummaryLine(counts)}
        </Text>
      </Group>
      <ScrollArea.Autosize mah={260} type="auto">
        <TileSummary
          groups={groups}
          statuses={TILE_STATUSES}
          order={TILE_ORDER}
          testId="export-static-tiles"
        />
      </ScrollArea.Autosize>
      {counts.undecided > 0 && (
        // The counts are only the settled rows, so say what the rest are:
        // promising "24 frozen" and shipping 9 is the failure mode this replaces.
        <Text size="xs" c="dimmed" data-testid="undecided-count-badge">
          {counts.undecided} chart{counts.undecided > 1 ? 's are' : ' is'} not decided yet: the
          build redraws each one in your browser where it can and falls back to a snapshot where it
          cannot.
        </Text>
      )}
      {preflight.size_estimate && (
        <SizeEstimate
          size={preflight.size_estimate}
          extraBytes={pythonChoice && pythonInfo?.embedded ? pythonInfo.bytes || 0 : 0}
        />
      )}
      <Text size="xs" c="dimmed">
        Anyone you send it to can read this data, with no sign-in.
      </Text>
      {visitor && (
        <Text size="xs" c="dimmed" data-testid="export-static-visitor-note">
          It is drawn from this project's public data at the filters you have set, without the
          figures' source code.
        </Text>
      )}

      <Accordion
        variant="contained"
        radius="md"
        multiple
        data-testid="export-static-details"
        mt={4}
      >
        <Accordion.Item value="data">
          <Accordion.Control icon={<Icon icon="mdi:database-outline" width={18} />}>
            <Text size="sm" fw={500}>
              Data it carries
            </Text>
            <Text size="xs" c="dimmed">
              {preflight.bound === false
                ? 'Read when the file is built'
                : `${collections.length} collection${collections.length === 1 ? '' : 's'}`}
            </Text>
          </Accordion.Control>
          <Accordion.Panel>
            {preflight.bound === false ? (
              <Text size="xs" c="dimmed" data-testid="collection-inventory-unbound">
                The data the tiles show, read when the file is built.
              </Text>
            ) : (
              <CollectionInventory collections={collections} />
            )}
          </Accordion.Panel>
        </Accordion.Item>

        {preflight.links.length > 0 && (
          <Accordion.Item value="links">
            <Accordion.Control icon={<Icon icon="mdi:link-variant" width={18} />}>
              <Text size="sm" fw={500}>
                Links between collections
              </Text>
              <Text size="xs" c="dimmed">
                {preflight.links.length} link{preflight.links.length === 1 ? '' : 's'}
              </Text>
            </Accordion.Control>
            <Accordion.Panel>
              <Table.ScrollContainer minWidth={420}>
                <Table verticalSpacing="xs" striped fz="xs">
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th>Link</Table.Th>
                      <Table.Th>Resolver</Table.Th>
                      <Table.Th>Tier</Table.Th>
                      <Table.Th>Entries</Table.Th>
                      <Table.Th>Note</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {preflight.links.map((link) => (
                      <Table.Tr key={link.link_id}>
                        <Table.Td>
                          {link.source} → {link.target}
                        </Table.Td>
                        <Table.Td>{link.resolver}</Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            variant="light"
                            color={LINK_TIER_COLOR[link.tier] ?? 'gray'}
                            style={{ textTransform: 'none' }}
                          >
                            {link.enabled ? link.tier : `${link.tier} (disabled)`}
                          </Badge>
                        </Table.Td>
                        <Table.Td>{link.entries}</Table.Td>
                        <Table.Td>
                          <Text size="xs" c="dimmed">
                            {link.note || ''}
                          </Text>
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            </Accordion.Panel>
          </Accordion.Item>
        )}

        {pythonOffered && pythonInfo && (
          <Accordion.Item value="advanced">
            <Accordion.Control icon={<Icon icon="mdi:tune-variant" width={18} />}>
              <Text size="sm" fw={500}>
                Advanced options
              </Text>
              <Text size="xs" c="dimmed">
                {pythonChoice ? 'Python on' : 'Python off'}
              </Text>
            </Accordion.Control>
            <Accordion.Panel>
              <PythonRuntimeOption
                info={pythonInfo}
                checked={pythonChoice}
                onChange={setPythonChoice}
                disabled={busy}
              />
            </Accordion.Panel>
          </Accordion.Item>
        )}
      </Accordion>
      <Text size="xs" c="dimmed" data-testid="export-static-state-note">
        The file opens on the filters shown now. Tiles shipped as pictures keep that view when a
        reader changes the filters.
      </Text>
    </Stack>
  );
};

export default StaticExportPanel;
