/**
 * Step 1: pick a data collection (and a workflow when the project has more than
 * one real workflow). Mirrors
 * depictio/dash/layouts/stepper_parts/part_one.py.
 *
 * Layout:
 *  - section title "Select Data Source" + description
 *  - "Selected Component:" badge with the type chosen in step 0
 *  - 2-col SimpleGrid: Workflow Select + Data Collection Select
 *  - Data Collection Information card (9-row definition table)
 *  - Data preview table (paginated) for table DCs, alert for multiqc/non-tabular
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Divider,
  Group,
  Loader,
  Select,
  SimpleGrid,
  Stack,
  Text,
  Title,
} from '@mantine/core';
import { Icon } from '@iconify/react';
import {
  fetchProjectFromDashboard,
  fetchDeltaShape,
  fetchSpecs,
  fetchDataCollectionConfig,
  appUrl,
} from 'depictio-react-core';
import type { WorkflowEntry } from 'depictio-react-core';
import { useGlassPages } from '../../chrome/variants/glass/pages';
import { useBuilderStore } from '../store/useBuilderStore';
import MultiQCLogo from '../shared/MultiQCLogo';
import type { ColumnSpec } from '../store/useBuilderStore';
import { isRealWorkflow } from '../../projects/layout';
import { getComponentTypeMeta } from '../componentTypes';
import DataCollectionInfoCard from '../data/DataCollectionInfoCard';
import DataPreviewTable from '../data/DataPreviewTable';
import type { DataCollectionInfo, JoinDetails } from '../data/DataCollectionInfoCard';

/** Subset of the project-level `joins[]` entry we care about for the
 *  builder UI. The endpoint returns extra plumbing (workflow_name,
 *  persist, granularity, etc.) but only these four fields are surfaced. */
interface ProjectJoin {
  result_dc_id?: string;
  left_dc: string;
  right_dc: string;
  on_columns: string[];
  how: string;
}

const StepData: React.FC = () => {
  const dashboardId = useBuilderStore((s) => s.dashboardId);
  const wfId = useBuilderStore((s) => s.wfId);
  const dcId = useBuilderStore((s) => s.dcId);
  const dcConfigType = useBuilderStore((s) => s.dcConfigType);
  const componentType = useBuilderStore((s) => s.componentType);
  const setWorkflow = useBuilderStore((s) => s.setWorkflow);
  const setDataCollection = useBuilderStore((s) => s.setDataCollection);
  const setCols = useBuilderStore((s) => s.setCols);
  const glass = useGlassPages();

  const [workflows, setWorkflows] = useState<WorkflowEntry[]>([]);
  const [projectJoins, setProjectJoins] = useState<ProjectJoin[]>([]);
  const [loadingWorkflows, setLoadingWorkflows] = useState(true);
  const [workflowsError, setWorkflowsError] = useState<string | null>(null);
  // Hand-added collections are each wrapped in a synthetic workflow
  // (`{tag}_workflow_{ts}`); asking for that is noise. The two-step workflow
  // picker appears as soon as a project has a real workflow (a pipeline engine
  // or catalog), even a single one: the workflow is the level that owns the
  // collections, and hiding it leaves nothing to say where they come from.
  // Without one, a flat DC select is shown and the workflow id is stamped
  // under the hood.
  const realWorkflowCount = useMemo(
    () => workflows.filter(isRealWorkflow).length,
    [workflows],
  );
  const twoStep = realWorkflowCount > 0;

  const [shape, setShape] = useState<{
    num_rows?: number;
    num_columns?: number;
  } | null>(null);
  const [shapeLoading, setShapeLoading] = useState(false);
  const [dcInfo, setDcInfo] = useState<DataCollectionInfo | null>(null);

  // Mirror depictio/models/components/validation.py:COMPONENT_DC_TYPE_MAPPING.
  // Picking a component type narrows the DC dropdown to compatible DC types.
  const allowedDcTypes = useMemo<string[] | null>(() => {
    if (!componentType) return null;
    switch (componentType) {
      case 'figure':
      case 'card':
        return ['table'];
      case 'interactive':
      case 'table':
        // A genomic_tracks manifest is a Delta table too, so it can be listed
        // and filtered next to the genome browser.
        return ['table', 'genomic_tracks'];
      case 'map':
        // Map binds to a table DC. A point or density map also wants lat/lon,
        // which `dcHasCoordinates` below only *prefers*: a country map reads a
        // column of country codes or names and needs no coordinates, so any
        // table has to stay pickable.
        return ['table'];
      case 'multiqc':
        return ['multiqc'];
      case 'image':
        return ['image'];
      case 'jbrowse':
        // The track manifest; `jbrowse2` is the legacy session-backed DC.
        return ['genomic_tracks', 'jbrowse2'];
      case 'advanced_viz':
        // Advanced viz consumes tabular DCs whose schema matches one of the
        // canonical viz schemas (volcano / embedding / manhattan / stacked
        // taxonomy). Compatibility is enforced column-by-column inside
        // AdvancedVizBuilder, not at the DC-type level.
        //
        // Plus phylogeny DCs: the phylogenetic kind is bound to its Newick
        // tree, which has no table, and with tables only a tree could not be
        // built here at all, only written in YAML.
        return ['table', 'phylogeny'];
      default:
        return null;
    }
  }, [componentType]);

  // Whether a table DC carries lat/lon hints (mirrors validation.py:dc_has_coordinates).
  // dc_type='table' alone doesn't say so, since regular and geographic tables share it.
  const dcHasCoordinates = (dc: { config?: Record<string, unknown> }): boolean => {
    const props = dc.config?.dc_specific_properties as
      | Record<string, unknown>
      | undefined;
    return Boolean(props?.lat_column) && Boolean(props?.lon_column);
  };

  // Filter DCs by component compatibility.
  const isDcCompatible = (dc: { config?: Record<string, unknown> }): boolean => {
    if (!allowedDcTypes) return true;
    const t = (dc.config?.type as string | undefined)?.toLowerCase();
    return Boolean(t) && allowedDcTypes.includes(t as string);
  };

  // What the stepper lands on without being asked: for a Map, a table with
  // coordinates when there is one (the common map), else any compatible table.
  const isPreferredDc = (dc: { config?: Record<string, unknown> }): boolean =>
    isDcCompatible(dc) && (componentType !== 'map' || dcHasCoordinates(dc));

  useEffect(() => {
    if (!dashboardId) {
      setLoadingWorkflows(false);
      return;
    }
    setLoadingWorkflows(true);
    fetchProjectFromDashboard(dashboardId)
      .then(({ project }) => {
        const wfs = project.workflows || [];
        setWorkflows(wfs);
        const joinsRaw = (project as { joins?: unknown }).joins;
        setProjectJoins(Array.isArray(joinsRaw) ? (joinsRaw as ProjectJoin[]) : []);
        setWorkflowsError(null);
        if (!wfId && wfs.length > 0) {
          // Pick the first workflow that has at least one DC compatible with
          // the chosen componentType, then auto-select that compatible DC.
          // This avoids landing the user on a multiqc DC after picking Card,
          // and (for Map) avoids landing on a table without lat/lon.
          const wfWithDc =
            wfs.find((w) => (w.data_collections || []).some((dc) => isPreferredDc(dc))) ||
            wfs.find((w) => (w.data_collections || []).some((dc) => isDcCompatible(dc))) ||
            wfs[0];
          setWorkflow(
            wfWithDc._id,
            (wfWithDc.project_id as string) || (project._id as string) || null,
          );
          const compatDc =
            (wfWithDc.data_collections || []).find((dc) => isPreferredDc(dc)) ||
            (wfWithDc.data_collections || []).find((dc) => isDcCompatible(dc)) ||
            wfWithDc.data_collections?.[0];
          if (compatDc) {
            setDataCollection(
              compatDc._id,
              (compatDc.config?.type as string) || null,
            );
          }
        }
      })
      .catch((err) => {
        setWorkflows([]);
        setWorkflowsError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => setLoadingWorkflows(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId]);

  const wfOptions = useMemo(
    () =>
      // Real workflows first; the synthetic ones stay reachable so tables
      // added by hand are still pickable next to a pipeline's.
      [...workflows]
        .sort((a, b) => Number(isRealWorkflow(b)) - Number(isRealWorkflow(a)))
        .map((w) => ({
          value: w._id,
          label: w.workflow_tag || w.name || w._id,
        })),
    [workflows],
  );

  const dcOptions = useMemo(() => {
    const wf = workflows.find((w) => w._id === wfId);
    if (!wf) return [];
    return (wf.data_collections || [])
      .filter((dc) => isDcCompatible(dc))
      .map((dc) => ({
        value: dc._id,
        label: dc.data_collection_tag || dc._id,
      }));
    // isDcCompatible captures componentType/allowedDcTypes; deps cover both.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workflows, wfId, allowedDcTypes, componentType]);

  /** Flat DC list across all (synthetic) workflows. Used for basic projects
   *  where the per-workflow grouping is meaningless — every DC sits in its
   *  own `{tag}_workflow_{ts}` wrapper. Each entry carries its parent's
   *  workflow id so handleDcChange can still set wfId under the hood. */
  const allFlatDcs = useMemo(() => {
    type Dc = NonNullable<WorkflowEntry['data_collections']>[number];
    type Entry = Dc & { __wfId: string; __projectId: string | null };
    const entries: Entry[] = [];
    for (const w of workflows) {
      for (const dc of w.data_collections || []) {
        if (!isDcCompatible(dc)) continue;
        entries.push({
          ...dc,
          __wfId: w._id,
          __projectId: (w.project_id as string) || null,
        });
      }
    }
    return entries;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workflows, allowedDcTypes, componentType]);

  const flatDcOptions = useMemo(
    () =>
      allFlatDcs.map((dc) => ({
        value: dc._id,
        label: dc.data_collection_tag || dc._id,
      })),
    [allFlatDcs],
  );

  /** dc_id → JoinDetails lookup, used by the dropdown ``renderOption`` and
   *  the Data-Collection-Information card to mark joined DCs distinctly.
   *  Keyed by ``result_dc_id`` which equals the joined DC's own ``_id``. */
  const joinByDcId = useMemo(() => {
    const map: Record<string, JoinDetails> = {};
    for (const j of projectJoins) {
      if (!j.result_dc_id) continue;
      map[j.result_dc_id] = {
        leftDc: j.left_dc,
        rightDc: j.right_dc,
        onColumns: Array.isArray(j.on_columns) ? j.on_columns : [],
        how: j.how || 'inner',
      };
    }
    return map;
  }, [projectJoins]);

  /** Mantine ``Select`` renderOption — wraps a DC dropdown row with an icon
   *  reflecting source (joined vs native) and, for joined DCs, a small
   *  caption naming the input DCs and join column(s). */
  const renderDcOption = ({ option }: { option: { value: string; label: string } }) => {
    const join = joinByDcId[option.value];
    const isJoined = Boolean(join);
    return (
      <Group gap={8} wrap="nowrap" align="flex-start">
        <Icon
          icon={isJoined ? 'mdi:link-variant' : 'mdi:database'}
          width={16}
          color={
            isJoined
              ? 'var(--mantine-color-grape-6)'
              : 'var(--mantine-color-gray-6)'
          }
          style={{ marginTop: 2, flexShrink: 0 }}
        />
        <Stack gap={2} style={{ minWidth: 0 }}>
          <Text size="sm" fw={isJoined ? 600 : 400} truncate>
            {option.label}
          </Text>
          {isJoined && (
            <Text size="xs" c="dimmed" truncate>
              {join.leftDc} ⋈ {join.rightDc}
              {join.onColumns.length > 0 ? ` · on ${join.onColumns.join(', ')}` : ''}
            </Text>
          )}
        </Stack>
      </Group>
    );
  };

  /** True when no workflow in the project has a DC compatible with the
   *  selected component type. Surfaces a friendly empty-state instead of an
   *  empty Data Collection dropdown. */
  const noCompatibleDc =
    !!allowedDcTypes && workflows.length > 0 && allFlatDcs.length === 0;

  // If the currently selected DC is no longer compatible with the component
  // type (e.g. user backed out and changed the type), reset the picker.
  useEffect(() => {
    if (!dcId || !allowedDcTypes) return;
    const wf = workflows.find((w) => w._id === wfId);
    const dc = wf?.data_collections?.find((d) => d._id === dcId);
    if (!dc || !isDcCompatible(dc)) {
      setDataCollection(null, null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allowedDcTypes, dcId, wfId, workflows, componentType]);

  // After workflows are loaded and the user has chosen a component type, if no
  // DC is selected (either fresh load or just-reset by the effect above), pick
  // the first compatible DC across all workflows.
  useEffect(() => {
    if (dcId || !workflows.length || !allowedDcTypes) return;
    const entry = allFlatDcs[0];
    if (!entry) return;
    if (entry.__wfId !== wfId) {
      setWorkflow(entry.__wfId, entry.__projectId);
    }
    setDataCollection(entry._id, (entry.config?.type as string) || null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allowedDcTypes, dcId, workflows, allFlatDcs]);

  // Re-fetch shape + columns + DC config when DC changes.
  useEffect(() => {
    if (!dcId) {
      setShape(null);
      setCols([]);
      setDcInfo(null);
      return;
    }
    setShapeLoading(true);
    Promise.allSettled([
      fetchDeltaShape(dcId),
      fetchSpecs(dcId),
      fetchDataCollectionConfig(dcId),
    ])
      .then(([shapeR, specsR, cfgR]) => {
        if (shapeR.status === 'fulfilled') setShape(shapeR.value);
        else setShape(null);

        if (specsR.status === 'fulfilled') {
          const specs = specsR.value;
          if (Array.isArray(specs)) {
            setCols(specs as ColumnSpec[]);
          } else if (specs && typeof specs === 'object') {
            const colsList: ColumnSpec[] = Object.entries(
              specs as Record<string, Record<string, unknown>>,
            ).map(([name, info]) => ({
              name,
              type: String(info?.type ?? ''),
              specs: info,
            }));
            setCols(colsList);
          } else {
            setCols([]);
          }
        } else {
          setCols([]);
        }

        if (cfgR.status === 'fulfilled') {
          const cfg = cfgR.value as Record<string, unknown> | null;
          const wf = workflows.find((w) => w._id === wfId);
          const dc = wf?.data_collections?.find((d) => d._id === dcId);
          // ``source`` and ``join`` make the joined DCs visually distinct in
          // the info card — see DataCollectionInfoCard's Source / Join Inputs
          // / On Columns / Join Type rows.
          const source = (cfg?.source as string) || 'native';
          const join = joinByDcId[dcId];
          setDcInfo({
            workflowId: wfId || '',
            dataCollectionId: dcId,
            type: (cfg?.type as string) || dcConfigType || 'unknown',
            metaType: (cfg?.metatype as string) || 'Regular',
            name: (dc?.data_collection_tag as string) || dcId,
            description:
              (cfg?.description as string) ||
              ((dc?.description as string) || ''),
            deltaVersion:
              cfg && typeof cfg === 'object' && 'delta_version' in cfg
                ? String((cfg as Record<string, unknown>).delta_version || 'v1')
                : 'v1',
            numRows:
              shapeR.status === 'fulfilled' ? shapeR.value?.num_rows : null,
            numColumns:
              shapeR.status === 'fulfilled'
                ? shapeR.value?.num_columns
                : null,
            source,
            join,
          });
        } else {
          // Even if config fetch fails (e.g. multiqc), still display what we know.
          const wf = workflows.find((w) => w._id === wfId);
          const dc = wf?.data_collections?.find((d) => d._id === dcId);
          // Config fetch failed but we may still know this DC is a join
          // result from the project's join definitions — surface that even
          // without the per-DC config row.
          const join = joinByDcId[dcId];
          setDcInfo({
            workflowId: wfId || '',
            dataCollectionId: dcId,
            type: dcConfigType || 'unknown',
            metaType: 'Regular',
            name: (dc?.data_collection_tag as string) || dcId,
            description: (dc?.description as string) || '',
            deltaVersion: 'v1',
            numRows:
              shapeR.status === 'fulfilled' ? shapeR.value?.num_rows : null,
            numColumns:
              shapeR.status === 'fulfilled'
                ? shapeR.value?.num_columns
                : null,
            source: join ? 'joined' : undefined,
            join,
          });
        }
      })
      .finally(() => setShapeLoading(false));
  }, [dcId, wfId, workflows, dcConfigType, setCols]);

  const handleWfChange = (val: string | null) => {
    const wf = workflows.find((w) => w._id === val);
    setWorkflow(val, (wf?.project_id as string) || null);
  };

  const handleDcChange = (val: string | null) => {
    if (val === null) {
      setDataCollection(null, null);
      return;
    }
    // Find the DC via the flat list first — for basic projects this is the
    // only path that carries the parent workflow id. Falls back to the
    // currently-picked workflow for advanced flows.
    const flat = allFlatDcs.find((d) => d._id === val);
    if (flat) {
      if (flat.__wfId !== wfId) {
        setWorkflow(flat.__wfId, flat.__projectId);
      }
      setDataCollection(val, (flat.config?.type as string) || null);
      return;
    }
    const wf = workflows.find((w) => w._id === wfId);
    const dc = wf?.data_collections?.find((d) => d._id === val);
    setDataCollection(val, (dc?.config?.type as string) || null);
  };

  const componentMeta = componentType ? getComponentTypeMeta(componentType) : null;

  return (
    <Stack gap="md" pt="md">
      <Stack gap="xs" align="center">
        <Title order={3} ta="center" fw={700}>
          Select Data Source
        </Title>
        <Text size="sm" c="gray" ta="center">
          {twoStep
            ? 'Choose the workflow and data collection for your component'
            : 'Choose the data collection for your component'}
        </Text>
      </Stack>

      {componentMeta && glass && (
        // A tinted pill in the type's own hue, like the tile it was picked from.
        <div className="bgl-selected" data-testid="builder-selected-component">
          <Text component="span" fw={650} size="sm">
            Selected component
          </Text>
          <span
            className="bgl-selected-pill"
            style={{
              ['--bgl-tint' as string]: componentMeta.badgeBg ?? componentMeta.iconBg,
            } as React.CSSProperties}
          >
            {componentMeta.type === 'multiqc' ? (
              <MultiQCLogo size={16} alt="" />
            ) : (
              <Icon icon={componentMeta.icon} width={16} color="currentColor" />
            )}
            {componentMeta.label}
          </span>
        </div>
      )}
      {componentMeta && !glass && (
        <Group gap="sm" align="center" mt="xs" mb="xs">
          <Text fw={700} size="md">
            Selected Component:
          </Text>
          <Badge
            size="lg"
            variant="filled"
            color="blue"
            style={{ background: componentMeta.badgeBg ?? componentMeta.iconBg }}
            leftSection={
              componentMeta.type === 'multiqc' ? (
                <img
                  src={appUrl('/dashboard/logos/multiqc_icon_white.svg')}
                  alt=""
                  style={{ width: 14, height: 14, objectFit: 'contain' }}
                />
              ) : (
                <Icon icon={componentMeta.icon} width={14} color="white" />
              )
            }
          >
            {componentMeta.label}
          </Badge>
        </Group>
      )}

      <Divider />

      {workflowsError && (
        <Alert
          color="red"
          title={twoStep ? 'Failed to load workflows' : 'Failed to load data collections'}
        >
          <Text size="xs">{workflowsError}</Text>
        </Alert>
      )}
      {!loadingWorkflows && !workflowsError && workflows.length === 0 && (
        <Alert color="yellow" title="No data collections available">
          <Text size="sm">
            This dashboard's project has no data collections yet, or you don't
            have access to them.
          </Text>
        </Alert>
      )}
      {!loadingWorkflows && !workflowsError && noCompatibleDc && componentMeta && (
        <Alert
          color="yellow"
          icon={<Icon icon="mdi:database-off-outline" width={20} />}
          title={`No data collection registered for ${componentMeta.label} components`}
        >
          <Text size="sm">
            This component type needs a data collection of type{' '}
            <strong>{(allowedDcTypes ?? []).join(' or ')}</strong>, but none have
            been registered for this project yet. Open the Project Data Manager
            to add one, then come back here.
          </Text>
        </Alert>
      )}

      {twoStep ? (
        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="lg">
          <Select
            label="Workflow"
            placeholder={loadingWorkflows ? 'Loading…' : 'Select workflow...'}
            data={wfOptions}
            value={wfId}
            onChange={handleWfChange}
            searchable
            disabled={loadingWorkflows}
            leftSection={<Icon icon="mdi:source-branch" width={16} />}
          />
          <Select
            label="Data Collection"
            placeholder={
              !wfId ? 'Pick a workflow first' : 'Select data collection...'
            }
            data={dcOptions}
            value={dcId}
            onChange={handleDcChange}
            searchable
            disabled={!wfId}
            leftSection={<Icon icon="mdi:database" width={16} />}
            renderOption={renderDcOption}
          />
        </SimpleGrid>
      ) : (() => {
        let dcPlaceholder: string;
        if (loadingWorkflows) dcPlaceholder = 'Loading…';
        else if (flatDcOptions.length === 0) dcPlaceholder = 'No compatible data collection';
        else dcPlaceholder = 'Select data collection...';
        return (
          <Select
            label="Data Collection"
            placeholder={dcPlaceholder}
            data={flatDcOptions}
            value={dcId}
            onChange={handleDcChange}
            searchable
            disabled={loadingWorkflows || flatDcOptions.length === 0}
            leftSection={<Icon icon="mdi:database" width={16} />}
            renderOption={renderDcOption}
          />
        );
      })()}

      {dcId && (
        <Stack gap="sm" mt="md">
          <Title order={4} fw={700} size="md">
            Data Collection Information
          </Title>
          <Divider />
          {shapeLoading ? (
            <Group p="md">
              <Loader size="sm" />
              <Text size="sm" c="dimmed">
                Loading data collection details…
              </Text>
            </Group>
          ) : (
            dcInfo && <DataCollectionInfoCard info={dcInfo} />
          )}

          <DataPreviewTable
            dcId={dcId}
            dcType={dcConfigType}
            shape={shape}
          />
        </Stack>
      )}
    </Stack>
  );
};

export default StepData;
