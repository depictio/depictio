/**
 * The workspace behind two steps of the builder, over one state so nothing is
 * lost going from one to the other:
 *
 * - "Workflow" (`view='workflow'`): the selected workflow's settings in the
 *   middle (name, engine, structure, the runs taken in), the workflows on the
 *   right; no file tree.
 * - "Data collections" (`view='collections'`): the root's files on the left,
 *   in the middle what every run contains (Add / Add all) or the picked file
 *   and the collection being edited, the workflows and their collections on
 *   the right.
 *
 * Picking a file previews it and starts a collection from the server's
 * suggestion; ticking sibling files generalises the suggested pattern. A
 * store (`*.zarr`) is picked the same way but never previewed. The
 * collection's matches are asked for live and tinted in the tree.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ActionIcon, Alert, Badge, Box, Button, Group, ScrollArea, Stack, Switch, Text, Tooltip } from '@mantine/core';
import { useMediaQuery } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { Icon } from '@iconify/react';

import {
  builderSuggest,
  builderWildcardValues,
  findBuilderDc,
  isStorePath,
  isTrackFilePath,
  normalizeReaderOptions,
  shortenFolder,
  useBrandAccents,
} from 'depictio-react-core';
import type { BuilderAction, BuilderRootSpec, BuilderState, BuilderSuggestion } from 'depictio-react-core';

import { ALL_COLUMNS, RunFileScope, useRunFilePreview } from '../fromRun/FilePreview';
import type { PreviewLeadingColumn } from '../fromRun/FilePreview';

import { useBuilderCapabilities } from './BuilderCapabilitiesContext';
import { CollectionEditor } from './collections/CollectionEditor';
import { collectionsFromShapes } from './collections/addFromRuns';
import type { RunsShapeToAdd } from './collections/addFromRuns';
import { applySuggestion, dcFormFromExisting, newDcForm, withManifest, withPathWildcard } from './collections/dcForm';
import { dcTypeUnavailableReason } from './collections/dcTypes';
import type { DcFormState } from './collections/dcForm';
import { matchResultOf, useBuilderMatch } from './collections/useBuilderMatch';
import { FilePane } from './files/FilePane';
import { useColumnProfile } from './files/useColumnProfile';
import { FileTree } from './files/FileTree';
import type { TreePickKind } from './files/FileTree';
import { clampPanel, ResizeHandle } from './layout/ResizeHandle';
import { joinRoot } from './paths';
import { RunsPanel } from './workflows/RunsPanel';
import { TemplateBasePanel } from './workflows/TemplateBasePanel';
import { WorkflowEditor } from './workflows/WorkflowEditor';
import { WorkflowTree } from './workflows/WorkflowTree';
import { BORDER } from './styles';

export type WorkspaceView = 'workflow' | 'collections';

interface WorkspaceProps {
  root: BuilderRootSpec;
  remote: boolean;
  state: BuilderState;
  dispatch: React.Dispatch<BuilderAction>;
  /** The root could not be listed (e.g. a private bucket's details). */
  onRootError?: (code: string | null) => void;
  /** Which of the two steps is on show. */
  view: WorkspaceView;
  /** Something of the workflows panel was opened that lives in the
   *  collections step: go there. */
  onOpenCollections: () => void;
  /** Open this saved collection in the editor (from the review step). */
  editRequest?: { tag: string; nonce: number } | null;
}

const PanelHeader: React.FC<{ icon: string; title: string; children?: React.ReactNode }> = ({
  icon,
  title,
  children,
}) => (
  <Group gap={6} px="sm" py={8} justify="space-between" wrap="nowrap" style={{ borderBottom: BORDER }}>
    <Group gap={6} wrap="nowrap" style={{ minWidth: 0 }}>
      <Icon icon={icon} width={15} color="var(--mantine-color-dimmed)" style={{ flexShrink: 0 }} />
      <Text size="xs" fw={700} tt="uppercase" c="dimmed">
        {title}
      </Text>
    </Group>
    {children}
  </Group>
);

export const Workspace: React.FC<WorkspaceProps> = (props) => (
  <RunFileScope dataRoot={props.root.data_root} storage={props.root.storage ?? null} inferTypes>
    <WorkspaceInner {...props} />
  </RunFileScope>
);

const WorkspaceInner: React.FC<WorkspaceProps> = ({
  root,
  remote,
  state,
  dispatch,
  onRootError,
  view,
  onOpenCollections,
  editRequest = null,
}) => {
  const accent = useBrandAccents();
  const { capabilities } = useBuilderCapabilities();
  const capabilitiesRef = useRef(capabilities);
  capabilitiesRef.current = capabilities;
  const narrow = useMediaQuery('(max-width: 62em)') ?? false;
  const [treeWidth, setTreeWidth] = useState(320);
  const [asideWidth, setAsideWidth] = useState(340);
  const growTree = useCallback((dx: number) => setTreeWidth((w) => clampPanel(w + dx)), []);
  const growAside = useCallback((dx: number) => setAsideWidth((w) => clampPanel(w - dx)), []);

  const [activeFile, setActiveFile] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [form, setForm] = useState<DcFormState | null>(null);
  const [suggestion, setSuggestion] = useState<BuilderSuggestion | null>(null);
  const [suggesting, setSuggesting] = useState(false);
  /** The file the reader asked to read as a table although no collection reads it. */
  const [forceTable, setForceTable] = useState<string | null>(null);
  const [treeRefresh, setTreeRefresh] = useState(0);
  /** "Collapse all" / "Expand matched" of the tree header. */
  const [treeCommand, setTreeCommand] = useState<{ kind: 'collapse' | 'expand-matched'; nonce: number } | null>(null);
  /** The default ignore list (pipeline_info, logs, reports...) folded away in the tree. */
  const [showIgnored, setShowIgnored] = useState(false);
  /** The file whose collection takes the suggestion's `{sample}` wildcard as
   *  soon as it arrives (an "Add" of the runs panel); and a bump that asks
   *  for the suggestion again when that file is the one already open. */
  const wildcardFor = useRef<string | null>(null);
  const [suggestNonce, setSuggestNonce] = useState(0);
  const [matchRefresh, setMatchRefresh] = useState(0);
  /** "Add a collection" of the template panel was pressed: show how to start one. */
  const [pickRequested, setPickRequested] = useState(false);
  /** A template collection to open in the template panel. */
  const [baseFocus, setBaseFocus] = useState<{ tag: string; nonce: number } | null>(null);
  const treePanelRef = useRef<HTMLDivElement>(null);
  /** The reader's choice for "Show matched files"; null: on once a collection reads a file. */
  const [showMatchesChoice, setShowMatchesChoice] = useState<boolean | null>(null);
  /** A collection of the sidebar was clicked: the tree goes to its first file. */
  const [revealRequest, setRevealRequest] = useState<{ path: string; nonce: number } | null>(null);

  const stateRef = useRef(state);
  stateRef.current = state;
  /** Entries the tree said are stores (`*.zarr` folders). */
  const storePaths = useRef<Set<string>>(new Set());
  const isStore = useCallback((path: string) => storePaths.current.has(path) || isStorePath(path), []);
  const activeWorkflow = state.workflows.find((w) => w.id === state.activeWorkflowId) ?? state.workflows[0];

  // The form follows the selected workflow while it is a new collection, and
  // never points at a workflow that is gone.
  useEffect(() => {
    setForm((f) => {
      if (!f) return f;
      const isNew = f.originalTag === null;
      const gone = !state.workflows.some((w) => w.id === f.workflowId);
      if ((isNew || gone) && f.workflowId !== state.activeWorkflowId) {
        return { ...f, workflowId: state.activeWorkflowId };
      }
      return f;
    });
  }, [state.activeWorkflowId, state.workflows]);

  // The collection being edited was removed (from the workflows panel).
  useEffect(() => {
    if (form?.originalTag && !findBuilderDc(state, form.originalTag)) setForm(null);
  }, [state, form?.originalTag]);

  // What the server suggests for the picked file, generalised over the
  // ticked examples; filled into what the reader has not set by hand.
  const structure = activeWorkflow?.structure ?? 'flat';
  const runsRegex = activeWorkflow?.runs_regex ?? '';
  const pickedKey = [...picked].sort().join('\n');
  const rootKey = `${root.data_root}\n${JSON.stringify(root.storage ?? null)}`;
  useEffect(() => {
    if (!activeFile) {
      setSuggestion(null);
      setSuggesting(false);
      return undefined;
    }
    const examples = [...picked].filter((p) => p !== activeFile);
    const controller = new AbortController();
    setSuggesting(true);
    builderSuggest(root, activeFile, examples, { signal: controller.signal }, { structure, runs_regex: runsRegex })
      .then((s) => {
        if (controller.signal.aborted) return;
        setSuggestion(s);
        const wildcard = wildcardFor.current === activeFile ? s.path_wildcard ?? null : null;
        if (wildcardFor.current === activeFile) wildcardFor.current = null;
        setForm((f) => {
          if (!f) return f;
          const filled = applySuggestion(stateRef.current, f, s, capabilitiesRef.current);
          return wildcard ? withPathWildcard(filled, wildcard) : filled;
        });
      })
      .catch(() => {
        if (!controller.signal.aborted) setSuggestion(null);
      })
      .finally(() => {
        if (!controller.signal.aborted) setSuggesting(false);
      });
    return () => controller.abort();
    // `picked` is read through its key; `root` through its key.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeFile, pickedKey, rootKey, structure, runsRegex, suggestNonce]);

  // A store is never previewed: `/suggest` describes it instead.
  const activeIsStore = activeFile ? isStore(activeFile) : false;
  // The separator the form reads the file with: the preview follows it, so the
  // columns shown (and offered to links) are the ones that separator makes.
  const formProps = form?.dc.props;
  const formSeparator = formProps && 'separator' in formProps ? formProps.separator ?? null : null;
  // A wide table shows its first 30 columns; the reader can ask for them all.
  const [allColumns, setAllColumns] = useState(false);
  // The preview reads the file as the collection will be ingested: its reader
  // options, nothing dropped on the side. A new collection waits for the
  // suggestion, which proposes them.
  const formReader = useMemo(() => {
    if (!form || !formProps || !('reader' in formProps)) return null;
    const format = 'format' in formProps ? formProps.format : 'csv';
    return (normalizeReaderOptions(formProps.reader, format ?? 'csv') ?? {}) as Record<string, unknown>;
  }, [form, formProps]);
  const waitingForSuggestion = Boolean(form && form.originalTag === null && suggesting);
  const preview = useRunFilePreview(
    activeFile && !activeIsStore && !waitingForSuggestion ? joinRoot(root.data_root, activeFile) : null,
    formSeparator,
    allColumns ? ALL_COLUMNS : null,
    formReader,
  );
  const columns =
    preview.status === 'ready' && preview.preview.format === 'table' ? preview.preview.columns : [];
  // The scan's wildcards are columns of the table that ingestion adds from
  // each file's name: shown first, with what this file gives them.
  const formDc = form?.dc;
  const leadingColumns = useMemo<PreviewLeadingColumn[]>(() => {
    if (!activeFile || !formDc || formDc.mode !== 'recursive') return [];
    const declared = (formDc.wildcards ?? []).filter((w) => w.name.trim() && w.regex.trim());
    const values = builderWildcardValues(formDc.regex ?? '', declared, activeFile);
    return declared
      .filter((w) => !columns.includes(w.name.trim()))
      .map((w) => ({
        name: w.name.trim(),
        value: values[w.name.trim()] ?? null,
        // Ingestion writes a wildcard as text.
        dtype: 'String',
        badge: 'from file name',
      }));
  }, [activeFile, formDc, columns]);

  const formWorkflow = form
    ? state.workflows.find((w) => w.id === form.workflowId) ?? activeWorkflow
    : null;
  // A type the server does not build, or this root cannot hold, is never
  // sent, not even to be matched.
  const matchable = form && !dcTypeUnavailableReason(form.dc.type, remote, capabilities) ? form.dc : null;
  const match = useBuilderMatch(
    root,
    formWorkflow ? { structure: formWorkflow.structure, runs_regex: formWorkflow.runs_regex } : null,
    matchable,
    { remote, refresh: matchRefresh, capabilities },
  );
  const matchResult = matchResultOf(match);
  // The Columns view of the preview: what every matched file holds, per column.
  const [previewView, setPreviewView] = useState<'table' | 'columns'>('table');
  const editedFiles = matchResult?.files;
  const edited = useMemo(
    () =>
      formDc && editedFiles && editedFiles.length > 0
        ? { dc: formDc, originalTag: form?.originalTag ?? null, files: editedFiles }
        : null,
    [formDc, editedFiles, form?.originalTag],
  );
  const profile = useColumnProfile(root, remote, state, capabilities, edited, previewView === 'columns' && Boolean(form));
  // A template's collections, from its plan: their files carry their tag in
  // the tree, and the files of the one opened in the template panel are
  // highlighted, as an edited collection's are.
  const [templateTree, setTemplateTree] = useState<{ claims: Map<string, string>; open: string[] }>(
    () => ({ claims: new Map(), open: [] }),
  );
  const onTemplateTreeFiles = useCallback(
    (claims: Map<string, string>, open: string[]) => setTemplateTree({ claims, open }),
    [],
  );
  const matched = useMemo(
    () => new Set(form ? matchResult?.files ?? [] : templateTree.open),
    [form, matchResult, templateTree.open],
  );
  const claimed = useMemo(() => {
    const m = new Map<string, string>();
    for (const [tag, files] of Object.entries(state.claimed)) {
      for (const f of files) if (!m.has(f)) m.set(f, tag);
    }
    for (const [f, tag] of templateTree.claims) if (!m.has(f)) m.set(f, tag);
    return m;
  }, [state.claimed, templateTree.claims]);

  const showMatches = showMatchesChoice ?? claimed.size > 0;

  /** The tree scrolls to the first file `tag` reads. */
  const showDcFiles = useCallback((tag: string) => {
    const located = findBuilderDc(stateRef.current, tag);
    const file = stateRef.current.claimed[tag]?.[0] ?? (located?.dc.mode === 'single' ? located.dc.path : '');
    if (!file) return;
    setRevealRequest((prev) => ({ path: file, nonce: (prev?.nonce ?? 0) + 1 }));
  }, []);

  const clearForm = useCallback(() => {
    setForm(null);
    setActiveFile(null);
    setPicked(new Set());
    setSuggestion(null);
  }, []);

  const activeFileRef = useRef<string | null>(null);
  activeFileRef.current = activeFile;

  const activate = useCallback(
    (path: string, kind: TreePickKind = 'file') => {
      if (kind === 'store') storePaths.current.add(path);
      // Clicking the file already open keeps the collection being edited.
      if (path === activeFileRef.current) return;
      wildcardFor.current = null;
      setActiveFile(path);
      setPicked(new Set([path]));
      setSuggestion(null);
      // A genomic tracks collection waiting for its downloaded manifest
      // takes the picked file as it. Editing a saved collection: the file is
      // only previewed (its path field offers to use it). Otherwise it starts
      // a new collection.
      setForm((f) => {
        if (f?.awaitingManifest) return withManifest(f, path);
        if (f && f.originalTag !== null) return f;
        return newDcForm(stateRef.current, path, stateRef.current.activeWorkflowId, capabilitiesRef.current);
      });
    },
    [],
  );

  /** "Add" on a shape of the runs panel: what a click on its file does (a new
   *  collection, the suggestion filled in), and the suggestion's `{sample}`
   *  wildcard applied on top. */
  const addShape = useCallback((example: string) => {
    wildcardFor.current = example;
    setActiveFile(example);
    setPicked(new Set([example]));
    setSuggestion(null);
    setForm(newDcForm(stateRef.current, example, stateRef.current.activeWorkflowId, capabilitiesRef.current));
    setSuggestNonce((n) => n + 1);
  }, []);

  /** "Add all as collections": every shape saved from its suggestion, no form. */
  const addAllShapes = useCallback(
    async (shapes: RunsShapeToAdd[]) => {
      const current = stateRef.current;
      const target = current.workflows.find((w) => w.id === current.activeWorkflowId);
      if (!target || shapes.length === 0) return;
      try {
        const added = await collectionsFromShapes(root, current, target, shapes, {
          remote,
          capabilities: capabilitiesRef.current,
        });
        for (const action of added.actions) dispatch(action);
        if (added.tags.length > 0) {
          notifications.show({
            color: accent.secondary,
            title: `${added.tags.length} data collection${added.tags.length === 1 ? '' : 's'} added`,
            message: `${added.tags.join(', ')} → ${target.name || 'workflow'}`,
            autoClose: 3000,
          });
        }
        if (added.skipped.length > 0) {
          notifications.show({
            color: 'yellow',
            title: `${added.skipped.length} left out`,
            message: added.skipped.map((s) => `${s.shape} (${s.reason})`).join('; '),
            autoClose: 8000,
          });
        }
      } catch (err) {
        notifications.show({ color: 'red', title: 'Could not add the collections', message: (err as Error).message });
      }
    },
    [root, remote, dispatch, accent.secondary],
  );

  const togglePick = useCallback(
    (path: string, kind: TreePickKind = 'file') => {
      if (kind === 'store') storePaths.current.add(path);
      if (!activeFile) {
        activate(path, kind);
        return;
      }
      setPicked((prev) => {
        const next = new Set(prev);
        // The picked file is the collection's first example: it stays.
        if (next.has(path)) {
          if (path !== activeFile) next.delete(path);
        } else {
          next.add(path);
        }
        return next;
      });
    },
    [activeFile, activate],
  );

  const editDc = useCallback(
    (tag: string) => {
      const located = findBuilderDc(stateRef.current, tag);
      if (!located) return;
      const file = located.dc.path || stateRef.current.claimed[tag]?.[0] || null;
      dispatch({ type: 'workflow/select', id: located.workflowId });
      wildcardFor.current = null;
      setForceTable(null);
      setForm(dcFormFromExisting(located));
      setActiveFile(file);
      setPicked(new Set(file ? [file] : []));
      setSuggestion(null);
    },
    [dispatch],
  );

  const editNonce = editRequest?.nonce ?? null;
  useEffect(() => {
    if (editRequest) editDc(editRequest.tag);
    // A new request is a new nonce.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editNonce]);

  const save = useCallback(() => {
    if (!form) return;
    const result = match.status === 'ready' ? match.result : null;
    const files =
      result?.files ?? (form.dc.mode === 'single' && form.dc.path ? [form.dc.path] : undefined);
    const target = state.workflows.find((w) => w.id === form.workflowId);
    // The columns the link editor offers: the first file's schema, or a
    // genomic manifest's columns.
    const schema =
      result?.schema ??
      (result?.tracks?.columns.length ? Object.fromEntries(result.tracks.columns.map((c) => [c, ''])) : null);
    dispatch({
      type: 'dc/save',
      workflowId: form.workflowId,
      dc: form.dc,
      originalTag: form.originalTag,
      files,
      schema,
    });
    notifications.show({
      color: accent.secondary,
      title: form.originalTag ? 'Data collection updated' : 'Data collection added',
      message: `${form.dc.tag.trim()} → ${target?.name ?? 'workflow'}`,
      autoClose: 1800,
    });
    clearForm();
  }, [form, match, state.workflows, dispatch, accent.secondary, clearForm]);

  const removeDc = useCallback(
    (tag: string) => dispatch({ type: 'dc/remove', tag }),
    [dispatch],
  );

  const tree = (
    <div ref={treePanelRef} tabIndex={-1} style={{ outline: 'none' }} data-testid="builder-tree-panel">
      <FileTree
        root={root}
        refreshKey={treeRefresh}
        activeFile={activeFile}
        picked={picked}
        matched={matched}
        claimed={claimed}
        onActivate={activate}
        onTogglePick={togglePick}
        onError={onRootError}
        showMatches={showMatches}
        revealRequest={revealRequest}
        showIgnored={showIgnored}
        command={treeCommand}
      />
    </div>
  );

  const treeHeader = (
    <>
    <PanelHeader icon="mdi:file-tree" title="Files">
      <Group gap={4} wrap="nowrap" style={{ minWidth: 0 }}>
        <Tooltip label={root.data_root} withArrow>
          <Text size="xs" c="dimmed" ff="monospace" truncate maw={110}>
            {shortenFolder(root.data_root, { maxLength: 20 })}
          </Text>
        </Tooltip>
        <Tooltip label="Collapse all folders (and stop showing matched files)" withArrow>
          <ActionIcon
            variant="subtle"
            color="gray"
            size="sm"
            onClick={() => {
              setShowMatchesChoice(false);
              setTreeCommand((c) => ({ kind: 'collapse', nonce: (c?.nonce ?? 0) + 1 }));
            }}
            aria-label="Collapse all"
            data-testid="builder-tree-collapse-all"
          >
            <Icon icon="mdi:unfold-less-horizontal" width={15} />
          </ActionIcon>
        </Tooltip>
        <Tooltip
          label={claimed.size === 0 ? 'Add a data collection first: nothing is matched yet' : 'Open the folders holding the files collections read'}
          withArrow
        >
          <ActionIcon
            variant="subtle"
            color="gray"
            size="sm"
            disabled={claimed.size === 0}
            onClick={() => {
              setShowMatchesChoice(true);
              setTreeCommand((c) => ({ kind: 'expand-matched', nonce: (c?.nonce ?? 0) + 1 }));
            }}
            aria-label="Expand matched"
            data-testid="builder-tree-expand-matched"
          >
            <Icon icon="mdi:unfold-more-horizontal" width={15} />
          </ActionIcon>
        </Tooltip>
        <Tooltip label="Read the folders again" withArrow>
          <ActionIcon
            variant="subtle"
            color="gray"
            size="sm"
            onClick={() => setTreeRefresh((n) => n + 1)}
            aria-label="Read the folders again"
            data-testid="builder-tree-refresh"
          >
            <Icon icon="mdi:refresh" width={15} />
          </ActionIcon>
        </Tooltip>
      </Group>
    </PanelHeader>
    <Box px="sm" py={6} style={{ borderBottom: BORDER }}>
      <Tooltip
        label={
          claimed.size === 0
            ? 'Add a data collection to see the files it reads'
            : 'Open every folder holding a file a collection reads, and name the collection on it'
        }
        withArrow
        multiline
        maw={260}
        openDelay={400}
      >
        <Switch
          size="xs"
          label="Show matched files"
          color={accent.secondary}
          checked={showMatches}
          onChange={(e) => setShowMatchesChoice(e.currentTarget.checked)}
          data-testid="builder-tree-show-matches"
        />
      </Tooltip>
      <Tooltip
        label="pipeline_info, work, logs, HTML and PDF reports, BAMs, databases: folded away by default"
        withArrow
        multiline
        maw={260}
        openDelay={400}
      >
        <Switch
          size="xs"
          mt={6}
          label="Show ignored"
          color={accent.secondary}
          checked={showIgnored}
          onChange={(e) => setShowIgnored(e.currentTarget.checked)}
          data-testid="builder-tree-show-ignored"
        />
      </Tooltip>
    </Box>
    </>
  );

  // A file picked (or a collection open) takes the whole centre: the form is
  // a step of its own, not one more block under the list to scroll to.
  const focused = Boolean(activeFile || form);
  const pickFile = () => {
    setPickRequested(true);
    treePanelRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    treePanelRef.current?.focus({ preventScroll: true });
  };

  // Only the suggestion made for the file now open is shown: one still on its
  // way from a file left a moment ago (an edit that switches collections) is not.
  const shownSuggestion = suggestion && suggestion.path === activeFile ? suggestion : null;

  // A file no collection reads: the form says so and offers no Add.
  const notATable = Boolean(
    form &&
      form.originalTag === null &&
      activeFile &&
      suggestion &&
      suggestion.path === activeFile &&
      suggestion.type === null &&
      forceTable !== activeFile,
  );
  const editor = form && (notATable ? (
    <Alert
      color="gray"
      variant="light"
      icon={<Icon icon="mdi:file-hidden" width={18} />}
      title={suggestion?.reason ?? 'Not a table'}
      data-testid="builder-not-a-table"
    >
      <Stack gap={6}>
        <Text size="sm">
          No data collection reads this file, so there is nothing to add from it. Pick another file in the tree.
        </Text>
        <Group gap="xs">
          <Button size="compact-xs" variant="subtle" color="gray" onClick={() => setForceTable(activeFile)} data-testid="builder-read-as-table">
            Read it as a table anyway
          </Button>
        </Group>
      </Stack>
    </Alert>
  ) : (
    <CollectionEditor
      key={form.originalTag ?? 'new'}
      state={state}
      form={form}
      onChange={setForm}
      onSave={save}
      onCancel={clearForm}
      activeFile={activeFile}
      suggestion={shownSuggestion}
      suggesting={suggesting}
      match={match}
      onRefreshMatch={remote ? () => setMatchRefresh((n) => n + 1) : undefined}
      remote={remote}
      columns={columns}
      manifest={{
        root,
        trackFiles: [...picked].filter(isTrackFilePath).sort(),
        onUseManifest: (path) => {
          setForm((f) => (f ? withManifest(f, path) : f));
          setActiveFile(path);
          setPicked(new Set([path]));
          setSuggestion(null);
        },
        onAwaitManifest: () => setForm((f) => (f ? { ...f, awaitingManifest: true } : f)),
        onFilesChanged: () => setTreeRefresh((n) => n + 1),
      }}
    />
  ));

  const filePane = (
    <FilePane
      activeFile={activeFile}
      store={activeIsStore}
      preview={preview}
      view={form ? previewView : 'table'}
      onViewChange={form ? setPreviewView : undefined}
      profile={profile}
      leading={leadingColumns}
      allColumns={allColumns}
      onToggleAllColumns={() => setAllColumns((on) => !on)}
      suggestion={shownSuggestion}
      suggesting={suggesting}
      examples={picked.size}
      workflowName={activeWorkflow?.name || 'the workflow'}
    />
  );

  // The workflow step: the selected workflow's settings, nothing else.
  const workflowCenter = (
    <Stack gap="md" p="md" maw={960} mx="auto" data-testid="builder-workflow-step">
      {activeWorkflow?.fromTemplate ? (
        <TemplateBasePanel
          part="workflow"
          state={state}
          workflow={activeWorkflow}
          dispatch={dispatch}
          onEditDc={editDc}
          onRemoveDc={removeDc}
          onPickFile={pickFile}
          root={root}
        />
      ) : (
        activeWorkflow && (
          <WorkflowEditor
            key={activeWorkflow.id}
            state={state}
            workflow={activeWorkflow}
            root={root}
            onChange={(patch) => dispatch({ type: 'workflow/patch', id: activeWorkflow.id, patch })}
          />
        )
      )}
    </Stack>
  );

  // The collections step: a file picked or a collection open takes the
  // centre; otherwise what every run contains, or the template's collections.
  const collectionsCenter = focused ? (
    <Stack gap="md" p="md" maw={960} mx="auto" data-testid="builder-collection-step">
      <Group gap="sm" wrap="nowrap">
        <Button
          variant="default"
          size="sm"
          leftSection={<Icon icon="mdi:arrow-left" width={16} />}
          onClick={clearForm}
          data-testid="builder-collection-back"
        >
          Back to the collections
        </Button>
        <div style={{ minWidth: 0 }}>
          <Text size="sm" fw={600} truncate>
            {form?.originalTag ? `Edit ${form.originalTag}` : 'New data collection'}
          </Text>
          <Text size="xs" c="dimmed" truncate>
            in {activeWorkflow?.name || 'the workflow'}: check the file, then define the collection
          </Text>
        </div>
      </Group>
      {filePane}
      {editor}
    </Stack>
  ) : (
    <Stack gap="md" p="md" maw={960} mx="auto" data-testid="builder-collections-list">
      {activeWorkflow?.fromTemplate ? (
        <TemplateBasePanel
          part="collections"
          state={state}
          workflow={activeWorkflow}
          dispatch={dispatch}
          focus={baseFocus}
          onEditDc={editDc}
          onRemoveDc={removeDc}
          onPickFile={pickFile}
          filePane={pickRequested ? filePane : null}
          root={root}
          onTreeFiles={onTemplateTreeFiles}
        />
      ) : (
        <>
          {activeWorkflow?.structure === 'sequencing-runs' && (
            <RunsPanel
              root={root}
              regex={activeWorkflow.runs_regex ?? ''}
              part="contents"
              claimed={claimed}
              onAddShape={addShape}
              onAddAll={addAllShapes}
            />
          )}
          {filePane}
        </>
      )}
    </Stack>
  );
  const center = view === 'workflow' ? workflowCenter : collectionsCenter;
  const showTree = view === 'collections';

  const aside = (
    <>
      <PanelHeader icon="mdi:sitemap-outline" title="Workflows">
        <Badge size="sm" variant="light" color={accent.secondary}>
          {state.workflows.length}
        </Badge>
      </PanelHeader>
      <ScrollArea style={{ flex: 1 }} type="auto">
        <Box p="sm">
          <WorkflowTree
            state={state}
            editingTag={form?.originalTag ?? null}
            onSelect={(id) => dispatch({ type: 'workflow/select', id })}
            onRemove={(id) => dispatch({ type: 'workflow/remove', id })}
            onEditDc={(tag) => {
              editDc(tag);
              onOpenCollections();
            }}
            onShowDc={(tag) => {
              showDcFiles(tag);
              onOpenCollections();
            }}
            onRemoveDc={removeDc}
            onMoveDc={(tag, workflowId) => dispatch({ type: 'dc/move', tag, workflowId })}
            onFocusBase={(workflowId, tag) => {
              clearForm();
              dispatch({ type: 'workflow/select', id: workflowId });
              setBaseFocus((f) => ({ tag, nonce: (f?.nonce ?? 0) + 1 }));
              onOpenCollections();
            }}
          />
        </Box>
      </ScrollArea>
      <Stack gap={8} p="sm" style={{ borderTop: BORDER }}>
        <Button
          fullWidth
          variant="default"
          leftSection={<Icon icon="mdi:plus" width={16} />}
          onClick={() => dispatch({ type: 'workflow/add' })}
          data-testid="builder-add-workflow"
        >
          Add workflow
        </Button>
      </Stack>
    </>
  );

  if (narrow) {
    return (
      <ScrollArea h="100%" type="auto">
        <Stack gap={0}>
          {showTree && (
            <Box style={{ borderBottom: BORDER }}>
              {treeHeader}
              <ScrollArea h={280} scrollbars="y" type="auto" offsetScrollbars>
                {tree}
              </ScrollArea>
            </Box>
          )}
          {center}
          <Box style={{ borderTop: BORDER, display: 'flex', flexDirection: 'column', minHeight: 320 }}>
            {aside}
          </Box>
        </Stack>
      </ScrollArea>
    );
  }

  return (
    <Box style={{ display: 'flex', height: '100%', minHeight: 0 }} data-testid="builder-workspace">
      <Box
        style={{
          width: treeWidth,
          flexShrink: 0,
          position: 'relative',
          borderRight: BORDER,
          display: showTree ? 'flex' : 'none',
          flexDirection: 'column',
          minHeight: 0,
        }}
      >
        {treeHeader}
        <ScrollArea style={{ flex: 1 }} scrollbars="y" type="auto" offsetScrollbars>
          {tree}
        </ScrollArea>
        <ResizeHandle side="right" onResize={growTree} label="Resize the files panel" />
      </Box>
      <ScrollArea style={{ flex: 1, minWidth: 0 }} type="auto">
        {center}
      </ScrollArea>
      <Box
        style={{
          width: asideWidth,
          flexShrink: 0,
          position: 'relative',
          borderLeft: BORDER,
          display: 'flex',
          flexDirection: 'column',
          minHeight: 0,
        }}
      >
        <ResizeHandle side="left" onResize={growAside} label="Resize the workflows panel" />
        {aside}
      </Box>
    </Box>
  );
};
