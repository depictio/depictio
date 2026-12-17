/**
 * The "A folder or bucket" flow of the create-project dialog: Source, What
 * Depictio found, Create.
 *
 * Source takes the run folder (typed, or picked in the folder browser) and
 * reads it as soon as it is known: the detection card says which pipeline
 * and version made the run and which template Depictio would use. Detection
 * also fills the Pipeline and Template version fields, marked "Detected",
 * which the reader may change. Leaving them empty lets the server recognise
 * the pipeline itself when the plan is previewed.
 *
 * The tab holds the state and the requests; the Preview and Create steps
 * render in `RunFolderSteps`, and the private bucket's rules live in
 * `privateBucket.ts`.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Anchor,
  Box,
  Button,
  Group,
  Paper,
  ThemeIcon,
  Stack,
  Stepper,
  Text,
  TextInput,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import {
  addTablesFromFolder,
  apiErrorCode,
  bareVersion,
  createProjectFromRun,
  defaultVersionFor,
  EMPTY_RUN_STORAGE_FIELDS,
  fetchLinkSuggestions,
  findRunPipeline,
  groupRunTemplates,
  inspectFolder,
  isLocalFolderPath,
  isPrivateBucketRefusal,
  isS3Location,
  runFoundNothing,
  runStorageFieldsBlank,
  runStorageFieldErrors,
  runStorageFromFields,
  runTemplateMatch,
  s3BucketOf,
  storageForLocation,
  useBrandAccents,
  writeBuilderHandoff,
  appUrl,
} from 'depictio-react-core';
import type {
  CreateProjectInput,
  CreateProjectResult,
  FromRunReport,
  FromRunRequest,
  RunStorageBinding,
  TemplateInfo,
} from 'depictio-react-core';

import { GatedButton } from '../../components/settings/SettingsSections';
import { useStepSettling } from '../hooks/useStepSettling';
import { FolderTablesFound } from '../create/FolderTablesFound';
import { TableChip } from './browser/FolderDetailPane';
import { TableResults } from '../create/TableResults';
import { LinkSuggestions } from '../create/LinkSuggestions';
import type { TableResultRow } from '../create/TableResults';
import { baseName, classifyTableName, stemOf } from '../create/tableFiles';
import { plural } from './plural';
import { SourceSection } from '../create/SourceSection';
import { fileLabel } from '../create/excelSheets';
import { DataSourceFields, FilesFoundCard, uploadFiles, useDataDropzone } from '../create/FilesDropArea';
import type { LocationMode, TableUploadOutcome } from '../create/FilesDropArea';
import { useUrlTable } from '../detail/addData/useUrlTable';
import FolderBrowserModal from './browser/FolderBrowserModal';
import { DetectionCard } from './DetectionCard';
import { useRunPlan } from './runPlan';
import { templateScope } from './collectionCounts';
import type { DetectionState } from './DetectionCard';
import {
  closeSection,
  followBucket,
  NO_PRIVATE_BUCKET,
  offerSection,
  openSection,
} from './privateBucket';
import type { OpenPrivateBucketOptions, PrivateBucketState } from './privateBucket';
import { pipelineLabel } from './pipelineLabel';
import { PrivateBucketSection } from './PrivateBucketSection';
import { rememberRunFolder } from './recentFolders';
import type { RunCreatedContext } from './RunCreatedModal';
import { RunCreateStep, RunPreviewStep } from './RunFolderSteps';
import { TemplatePicker } from './TemplatePicker';
import { TemplateSettingsSection } from './TemplateSettings';
import { ReadLevelChoice } from './ReadLevelChoice';
import type { ReadLevel } from './ReadLevelChoice';
import { useTemplateDraft } from './useTemplateDraft';
import { PROJECT_BUILDER_ROUTE } from '../builder/mode';

/** Read failures that say nothing about the folder itself, only that the
 *  storage did not answer: they do not stop Next. */
const TRANSIENT_READ_CODES = new Set(['s3_unreachable']);

/** Stack id of the folder browser, which opens above the create dialog. */
const BROWSE_STACK_ID = 'run-folder-browser';

/** How long typing pauses before the folder is read. */
const INSPECT_DELAY_MS = 450;

/** A location the server can read: an s3:// location, plus, when it allows
 *  local folders, a path on its own disk. */
function isReadableRoot(location: string, localEnabled: boolean): boolean {
  return isS3Location(location) || (localEnabled && isLocalFolderPath(location));
}

/** The server has the bucket in its settings but no credentials for it: only
 *  its administrator can fix that, so the reader is never asked for keys. */
const SERVER_CREDENTIALS_MISSING = 's3_server_credentials_missing';

/** True when a read was refused for want of the reader's own connection
 *  details for the bucket. */
function needsOwnCredentials(code: string | null | undefined): boolean {
  return code !== SERVER_CREDENTIALS_MISSING && isPrivateBucketRefusal(code);
}

/** `base`, or `base 2`, `base 3`, ... the first not among `taken`. */
function uniqueName(base: string, taken: string[]): string {
  const used = new Set(taken.map((n) => n.toLowerCase()));
  if (!used.has(base.toLowerCase())) return base;
  for (let n = 2; ; n += 1) {
    const candidate = `${base} ${n}`;
    if (!used.has(candidate.toLowerCase())) return candidate;
  }
}

/** The template choice, and where it came from: detection may replace its
 *  own choice when the folder changes, never one the reader made. */
interface Choice {
  templateId: string | null;
  from: 'detected' | 'user' | null;
}

const NO_CHOICE: Choice = { templateId: null, from: null };

/** What the dialog's first screen asked; trimmed, empty when not given. */
export interface NewProjectInfo {
  name: string;
  description: string;
  isPublic: boolean;
}

interface RunFolderTabProps {
  /** Creates the project only; the dialog stays open (plain tables). */
  onCreateProject?: (
    input: CreateProjectInput,
    options?: { keepOpen?: boolean },
  ) => Promise<CreateProjectResult>;
  /** The project is complete: leave for its page. */
  onProjectReady?: (projectId: string, name: string, tableId?: string | null) => void;
  /** The create dialog is open: every opening starts afresh. */
  opened: boolean;
  existingNames: string[];
  templates: TemplateInfo[];
  templatesError: string | null;
  /** The server reads run folders from its own disk (`depictio local`). */
  localDataRootsEnabled: boolean;
  /** The server may browse allowed S3 locations. */
  remoteBrowseEnabled: boolean;
  /** Why the caller may not give a private bucket's connection details
   *  (public mode, non-admin); null when they may. */
  privateBucketDisabledReason?: string | null;
  onCreateFromRun: (input: FromRunRequest, context: RunCreatedContext) => void;
  submitting: boolean;
  setSubmitting: (submitting: boolean) => void;
  /** Under the source fields: the rarer ways to start a project. */
  /** What the first screen of the dialog asked about the project. */
  projectInfo: NewProjectInfo;
}

const RunFolderTab: React.FC<RunFolderTabProps> = ({
  onCreateProject,
  onProjectReady,
  opened,
  existingNames,
  templates,
  templatesError,
  localDataRootsEnabled,
  remoteBrowseEnabled,
  privateBucketDisabledReason = null,
  onCreateFromRun,
  submitting,
  setSubmitting,
  projectInfo,
}) => {
  const accent = useBrandAccents();
  const drop = useDataDropzone();
  const { dropzone, files: localFiles } = drop;
  const { clear: clearLocalFiles } = dropzone;
  const [step, setStep] = useState(0);
  const [dataRoot, setDataRoot] = useState('');
  /** The folder last read, `INSPECT_DELAY_MS` after typing stops (at once
   *  for a folder picked in the browser). */
  const [inspectTarget, setInspectTarget] = useState('');
  const [detection, setDetection] = useState<DetectionState>({ status: 'idle' });
  const [choice, setChoice] = useState<Choice>(NO_CHOICE);
  const projectName = projectInfo.name;
  const isPublic = projectInfo.isPublic;
  const [variables, setVariables] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<FromRunReport | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  /** The server's explanation when detection found no template (422
   *  `template_not_detected`): a "pick a template" state, not a failure. */
  const [notDetected, setNotDetected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The pipeline and version pickers are shown under the folder field. */
  const [pipelinePickerOpen, setPipelinePickerOpen] = useState(false);
  const [browseOpened, setBrowseOpened] = useState(false);
  const [privateBucket, setPrivateBucket] = useState<PrivateBucketState>(NO_PRIVATE_BUCKET);
  /** The preview was refused for want of the bucket's connection details. */
  const [previewNeedsBucket, setPreviewNeedsBucket] = useState(false);
  /** Bumped when the folder should be read again with other connection
   *  details (a successful test, the section closed). */
  const [storageEpoch, setStorageEpoch] = useState(0);
  /** The details the folder browser reads its private bucket with: set when
   *  it opens and when a test in it connects, not on every keystroke, since
   *  new details start a fresh tree. */
  const [browseBinding, setBrowseBinding] = useState<RunStorageBinding | null>(null);
  /** Bumped by a test in the browser that connected. */
  const [browseEpoch, setBrowseEpoch] = useState(0);
  /** Plain tables: the files ticked, and what became of them. */
  const [tickedTables, setTickedTables] = useState<Set<string>>(new Set());
  const [tableRows, setTableRows] = useState<TableResultRow[]>([]);
  const [createdProjectId, setCreatedProjectId] = useState<string | null>(null);
  const [createdTableId, setCreatedTableId] = useState<string | null>(null);
  /** Tables made that share values: "Link your tables" shows before the project opens. */
  const [linkStep, setLinkStep] = useState<{
    uploads: TableUploadOutcome[];
    extraTableIds: string[];
  } | null>(null);
  const [tableError, setTableError] = useState<string | null>(null);
  /** How the reader chose to read the folder (see `ReadLevelChoice`); null:
   *  the best fit. A level that no longer fits falls back to it. */
  const [levelPick, setLevelPick] = useState<ReadLevel | null>(null);
  /** The template taken whole, its collections without files here included
   *  (filled at a later refresh). Off: only the ones found are kept. */
  const [keepAll, setKeepAll] = useState(false);
  /** The request the Preview step showed: what Create sends. */
  const previewedRequest = useRef<FromRunRequest | null>(null);

  useEffect(() => {
    if (!opened) return;
    setStep(0);
    clearLocalFiles();
    setDataRoot('');
    setInspectTarget('');
    setPipelinePickerOpen(false);
    setTickedTables(new Set());
    setTableRows([]);
    setCreatedProjectId(null);
    setTableError(null);
    setDetection({ status: 'idle' });
    setChoice(NO_CHOICE);
    setVariables({});
    setPreview(null);
    setPreviewError(null);
    setNotDetected(null);
    setError(null);
    setBrowseOpened(false);
    setPrivateBucket(NO_PRIVATE_BUCKET);
    setPreviewNeedsBucket(false);
    setBrowseBinding(null);
    // `clearLocalFiles` is stable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened]);

  const trimmedRoot = dataRoot.trim();
  // A location the server cannot read is refused here with the reason
  // spelled out rather than sent for a 422.
  const prefixInvalid =
    trimmedRoot.length > 0 && !isReadableRoot(trimmedRoot, localDataRootsEnabled);

  useEffect(() => {
    const timer = window.setTimeout(() => setInspectTarget(trimmedRoot), INSPECT_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [trimmedRoot]);

  // The private bucket's connection details, once they can be sent: bound to
  // their bucket, so a read of anything else never carries them.
  const rootBucket = s3BucketOf(trimmedRoot);
  const storageFieldErrors = useMemo(
    () => runStorageFieldErrors(privateBucket.fields),
    [privateBucket.fields],
  );
  const storageProblem = Object.values(storageFieldErrors)[0] ?? null;
  const storageBinding = useMemo<RunStorageBinding | null>(() => {
    if (privateBucketDisabledReason || !privateBucket.open || !privateBucket.bucket) return null;
    if (storageProblem) return null;
    const storage = runStorageFromFields(privateBucket.fields);
    return storage ? { bucket: privateBucket.bucket, storage } : null;
  }, [privateBucketDisabledReason, privateBucket, storageProblem]);
  /** Read by the detection effect, which re-runs on a new folder or a
   *  successful test, not on every keystroke in the connection details. */
  const storageBindingRef = useRef(storageBinding);
  storageBindingRef.current = storageBinding;
  const rootStorage = storageForLocation(trimmedRoot, storageBinding);
  // With a private bucket's details, its folders can be browsed even where
  // the server lists no S3 location of its own.
  const browseEnabled = localDataRootsEnabled || remoteBrowseEnabled || Boolean(rootStorage);

  /** Open the section for the bucket `location` names, if any. */
  const openPrivateBucket = useCallback(
    (location: string, options: OpenPrivateBucketOptions) => {
      const bucket = s3BucketOf(location);
      if (!bucket) return;
      setPrivateBucket((prev) => openSection(prev, bucket, options));
    },
    [],
  );

  const handlePrivateBucketToggle = (open: boolean, location: string) => {
    if (open) {
      openPrivateBucket(location, { byReader: true });
      return;
    }
    // Closing forgets the details; the folder in the field, read with them,
    // is read again without them.
    if (rootStorage) setStorageEpoch((n) => n + 1);
    setPrivateBucket(closeSection);
  };

  // The browser's details go with the section's: another bucket, or the
  // section closed, and the browser forgets them.
  useEffect(() => {
    setBrowseBinding((prev) =>
      prev && (!privateBucket.open || prev.bucket !== privateBucket.bucket) ? null : prev,
    );
  }, [privateBucket.open, privateBucket.bucket]);

  // A test in the browser connected: from now on it reads the bucket with
  // these details, the region the test found included.
  useEffect(() => {
    if (browseEpoch > 0) setBrowseBinding(storageBindingRef.current);
  }, [browseEpoch]);

  const openBrowser = () => {
    // The details of the field's bucket, or of the bucket last opened in the
    // browser while the field names none; never another bucket's.
    const own = storageBinding && (!rootBucket || storageBinding.bucket === rootBucket);
    setBrowseBinding(own ? storageBinding : null);
    setBrowseOpened(true);
  };

  const closeBrowser = () => {
    setBrowseOpened(false);
    // A bucket opened in the browser and left there: the section follows
    // the field again.
    if (rootBucket) setPrivateBucket((prev) => followBucket(prev, rootBucket));
  };

  /** The section for the bucket of `location`: under the field, or in the
   *  folder browser for a folder refused there. Both show the same details. */
  const renderPrivateBucket = (location: string, inBrowser: boolean) => {
    const bucket = s3BucketOf(location);
    if (!bucket) return null;
    // Under the field, the section shows its bucket until it follows the
    // field; in the browser, details typed for another bucket never show
    // under this one (its switch opens a section of its own).
    const mine = !inBrowser || privateBucket.bucket === bucket;
    // Under the field the section is for buckets the server cannot read on
    // its own: shown once a read was refused for want of the reader's
    // credentials, they asked for it, or details are already filled in.
    // Otherwise a small link offers it.
    if (
      !inBrowser &&
      !privateBucket.open &&
      !privateBucket.refused &&
      runStorageFieldsBlank(privateBucket.fields)
    ) {
      if (privateBucketDisabledReason) return null;
      return (
        <Anchor
          component="button"
          type="button"
          size="xs"
          c="dimmed"
          style={{ alignSelf: 'flex-start' }}
          onClick={() => handlePrivateBucketToggle(true, location)}
          data-testid="run-private-bucket-link"
        >
          Use my own credentials
        </Anchor>
      );
    }
    return (
      <PrivateBucketSection
        location={location}
        bucket={inBrowser ? bucket : privateBucket.bucket ?? bucket}
        open={mine && privateBucket.open}
        refused={mine ? privateBucket.refused : true}
        onOpenChange={(open) => handlePrivateBucketToggle(open, location)}
        fields={mine ? privateBucket.fields : EMPTY_RUN_STORAGE_FIELDS}
        onFieldsChange={(fields) => setPrivateBucket((prev) => ({ ...prev, fields }))}
        fieldErrors={mine ? storageFieldErrors : {}}
        onRegionDetected={(region) =>
          setPrivateBucket((prev) => ({ ...prev, fields: { ...prev.fields, region } }))
        }
        onConnected={() => {
          if (bucket === rootBucket) setStorageEpoch((n) => n + 1);
          if (inBrowser) setBrowseEpoch((n) => n + 1);
        }}
        disabledReason={privateBucketDisabledReason}
      />
    );
  };

  // Another bucket in the field: the section follows it (`followBucket`).
  const targetBucket = s3BucketOf(inspectTarget);
  useEffect(() => {
    if (!targetBucket) return;
    setPrivateBucket((prev) => followBucket(prev, targetBucket));
  }, [targetBucket]);

  // Read the folder: what it holds, which pipeline made it, which template
  // fits. A newer folder cancels the request still in flight. A folder in a
  // private bucket is read with its connection details; a refusal opens the
  // section that asks for them.
  useEffect(() => {
    if (!opened) return undefined;
    const location = inspectTarget;
    if (!location || !isReadableRoot(location, localDataRootsEnabled)) {
      setDetection({ status: 'idle' });
      return undefined;
    }
    const controller = new AbortController();
    setDetection({ status: 'loading', location });
    const storage = storageForLocation(location, storageBindingRef.current);
    inspectFolder(location, { signal: controller.signal, storage })
      .then((result) => {
        if (controller.signal.aborted) return;
        setDetection({ status: 'ready', location, result });
        const detectedId = result.detected?.template_id ?? null;
        setChoice((prev) => {
          if (prev.from === 'user') return prev;
          if (detectedId) return { templateId: detectedId, from: 'detected' };
          return prev.from === 'detected' ? NO_CHOICE : prev;
        });
      })
      .catch((err: Error) => {
        if (controller.signal.aborted) return;
        const code = apiErrorCode(err);
        setDetection({
          status: 'error',
          location,
          error: err.message || 'This folder could not be read.',
          code,
        });
        if (needsOwnCredentials(code)) openPrivateBucket(location, { refused: true });
      });
    return () => controller.abort();
    // The connection details are read through a ref (see `storageEpoch`).
  }, [opened, inspectTarget, localDataRootsEnabled, storageEpoch, openPrivateBucket]);

  // What the card shows: the current folder's reading, "loading" while the
  // reader is still typing, nothing for an empty or unreadable field.
  const detectionView: DetectionState = useMemo(() => {
    if (!trimmedRoot || prefixInvalid) return { status: 'idle' };
    if (detection.status !== 'idle' && detection.location === trimmedRoot) return detection;
    return { status: 'loading', location: trimmedRoot };
  }, [detection, trimmedRoot, prefixInvalid]);

  // An unreadable folder in a private bucket: the way forward is the
  // section above the card, not the pipeline picker.
  let detectionErrorHint: string | null = null;
  let detectionErrorMessage: string | null = null;
  const readFailed = detectionView.status === 'error';
  const readCode = detectionView.status === 'error' ? detectionView.code : null;
  if (readFailed && readCode === SERVER_CREDENTIALS_MISSING) {
    // The server's own message says what is missing; the reader has no keys
    // to type for this bucket.
    detectionErrorHint = 'Ask the administrator of this server.';
  } else if (readFailed && needsOwnCredentials(readCode)) {
    // Read without connection details, the server's reason is written for
    // every caller; this one is the run tab's.
    if (!rootStorage) {
      detectionErrorMessage =
        'The server cannot read this bucket on its own: it is not public, and not one this server is set up to read.';
    }
    if (privateBucketDisabledReason) {
      detectionErrorHint =
        'This bucket is not public, and reading a private bucket is not available to you here.';
    } else if (privateBucket.open) {
      detectionErrorHint =
        'This bucket is not public: give its connection details above, then test the connection.';
    } else {
      detectionErrorHint =
        'This bucket is not public: turn on \u201cThis bucket needs credentials\u201d above to give its connection details.';
    }
  }

  // A folder that cannot be read and that no connection details would open
  // (outside the allowed roots, missing, a server without keys): Next waits.
  // A storage that did not answer in time is not a refusal: Next goes on and
  // the server tries again when it previews the plan.
  const folderUnreadable =
    readFailed && !needsOwnCredentials(readCode) && !TRANSIENT_READ_CODES.has(readCode ?? '');

  const inspection = detectionView.status === 'ready' ? detectionView.result : null;
  const detected = inspection?.detected ?? null;
  const detectedId = detected?.template_id ?? null;

  // A folder of plain tables: nothing in it names a pipeline, nothing was
  // picked. Listed from the inspection (direct children), classified by
  // extension; the project is created with the ticked ones.
  // The right-hand box reads a folder, or one table from its URL; switching
  // clears the other, so only one location is ever in play.
  const [locationMode, setLocationMode] = useState<LocationMode>('folder');
  const urlTable = useUrlTable({ opened });
  const urlFile = locationMode === 'url' && urlTable.hasUrl;
  const switchLocation = (mode: LocationMode) => {
    setLocationMode(mode);
    if (mode === 'url') changeDataRoot('');
    else urlTable.setUrl('');
  };
  const filesOnly = (localFiles.length > 0 || urlFile) && !trimmedRoot;
  const folderFileNames = useMemo(() => inspection?.files.names ?? [], [inspection]);
  const tableNames = useMemo(
    () => folderFileNames.filter((n) => classifyTableName(n).table),
    [folderFileNames],
  );
  // How the folder is read (`ReadLevelChoice`): flat tables, custom workflows
  // in the Project Builder, or a pipeline template. The most structured level
  // that fits is the default; custom always fits.
  // A folder holding several runs of one pipeline: one project reads them
  // all, created from the first and the others added as runs.
  const childRuns = useMemo(
    () => (inspection && !inspection.looks_like_run ? (inspection.child_runs ?? []) : []),
    [inspection],
  );
  // The template that would be used: the one chosen, else the one detection
  // picked.
  const usedTemplateId = choice.templateId ?? detectedId;
  // The template's dry run (shared with the checks below, cached): which of
  // its collections this folder has files for.
  const fitPlan = useRunPlan(
    inspection && usedTemplateId && !filesOnly && trimmedRoot ? inspection.location : null,
    usedTemplateId,
    rootStorage,
    childRuns.length > 1 ? childRuns : null,
  );
  // The template as the builder opens it: what its collections are built
  // from, so "Only the found" keeps what a found one needs.
  const templateDraft = useTemplateDraft(usedTemplateId);
  const fitScope = useMemo(
    () =>
      fitPlan?.status === 'ready' && templateDraft.status === 'ready'
        ? templateScope(templateDraft.result, fitPlan.report.data_collections)
        : null,
    [fitPlan, templateDraft],
  );
  // The plan and the template are both read (or failed): the scope is final.
  const scopeSettled =
    !usedTemplateId ||
    (fitPlan !== null &&
      fitPlan.status !== 'loading' &&
      templateDraft.status !== 'loading' &&
      templateDraft.status !== 'idle');
  // The choice between the whole template and what is found: offered only
  // when some of its collections have files here and some would come out.
  const scopeOffered = fitScope !== null && fitScope.found > 0 && fitScope.remove.length > 0;
  const levelFits = (level: ReadLevel) =>
    level === 'custom' || (level === 'flat' ? tableNames.length > 0 : Boolean(usedTemplateId));
  let recommendedLevel: ReadLevel = 'custom';
  if (usedTemplateId) recommendedLevel = 'template';
  else if (tableNames.length > 0) recommendedLevel = 'flat';
  const level: ReadLevel = levelPick && levelFits(levelPick) ? levelPick : recommendedLevel;
  const keepFound = scopeOffered && !keepAll && level === 'template';
  const levelShown = inspection !== null && !filesOnly && Boolean(trimmedRoot);
  const plainFolder = inspection !== null && level === 'flat';
  const tablesMode = filesOnly || plainFolder;
  const customLevel = levelShown && level === 'custom';
  const inspectedLocation = inspection?.location ?? null;
  const severalRuns = level === 'template' && childRuns.length > 1;
  // Every table starts ticked, again for each folder read.
  useEffect(() => {
    setTickedTables(new Set(tableNames));
    // The folder decides, not the identity of the array.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inspectedLocation, tableNames.join('\n')]);
  const tickedList = tableNames.filter((n) => tickedTables.has(n));
  const folderBase = baseName(trimmedRoot.replace(/\/+$/, '')) || 'tables';
  const singleFileStem = localFiles.length === 1 ? stemOf(localFiles[0].name) : '';
  /** What a project of tables is called by default. */
  const tablesBase = trimmedRoot
    ? folderBase
    : singleFileStem || (urlFile && localFiles.length === 0 ? urlTable.name : '') || 'uploads';
  const tableCount = (plainFolder ? tickedList.length : 0) + localFiles.length + (urlFile ? 1 : 0);

  const groups = useMemo(
    () =>
      groupRunTemplates(
        templates,
        [choice.templateId, detectedId].filter((id): id is string => Boolean(id)),
      ),
    [templates, choice.templateId, detectedId],
  );
  const pipeline = findRunPipeline(groups, choice.templateId);
  const detectedPipeline = findRunPipeline(groups, detectedId);
  const titleOf = (id: string | null | undefined): string | null =>
    (id && templates.find((t) => t.template_id === id)?.name) || null;
  const engineOf = (id: string | null | undefined): string | null =>
    (id ? templates.find((t) => t.template_id === id)?.engine : null) ?? null;
  const selectedTemplate = templates.find((t) => t.template_id === choice.templateId) ?? null;
  // DATA_ROOT is injected server-side from the run folder field, so it never
  // gets a form input of its own.
  const extraVariables = (selectedTemplate?.variables ?? []).filter((v) => v.name !== 'DATA_ROOT');

  const match = runTemplateMatch({
    runPipeline: detected?.pipeline,
    runVersion: detected?.version,
    templateId: usedTemplateId,
    detectedTemplateId: detectedId,
    detectedMatch: detected?.match ?? null,
  });

  const changeDataRoot = (value: string) => {
    setDataRoot(value);
    // A template detection picked belongs to the folder it was detected in.
    setChoice((prev) => (prev.from === 'detected' ? NO_CHOICE : prev));
    setLevelPick(null);
    setKeepAll(false);
  };

  /** Back to what detection found, or to plain tables when it found nothing. */
  const clearPipelineChoice = () =>
    setChoice(detectedId ? { templateId: detectedId, from: 'detected' } : NO_CHOICE);

  const handlePipelineChange = (key: string | null) => {
    if (!key) {
      clearPipelineChoice();
      return;
    }
    const picked = groups.flatMap((g) => g.pipelines).find((p) => p.key === key);
    if (!picked) return;
    const templateId = defaultVersionFor(picked, {
      detectedTemplateId: detectedId,
      runVersion: detected?.version ?? null,
    });
    setChoice({ templateId, from: 'user' });
    setLevelPick('template');
  };

  const trimmedName = projectName.trim();
  // What the project is called when the field stays empty: the run folder's
  // name, made unique among the projects that exist.
  const defaultBase = usedTemplateId ? folderBase : null;
  const defaultName = defaultBase ? uniqueName(defaultBase, existingNames) : null;
  const effectiveName = trimmedName || defaultName || '';
  const nameUsed =
    effectiveName.length > 0 &&
    existingNames.some((n) => n.toLowerCase() === effectiveName.toLowerCase());

  /** The template variables the reader set (blank ones keep their default). */
  const variableValues = (): Record<string, string> => {
    const values: Record<string, string> = {};
    for (const v of extraVariables) {
      const value = (variables[v.name] ?? '').trim();
      if (value) values[v.name] = value;
    }
    return values;
  };

  const buildRequest = (dryRun: boolean): FromRunRequest => {
    const values = variableValues();
    // "Only the found": the template with the others taken out, as the
    // Project Builder would send it (edits need the template named).
    const scopeEdits =
      keepFound && fitScope && usedTemplateId
        ? {
            templateId: usedTemplateId,
            edits: { remove: fitScope.remove, scans: {}, sources: {}, workflows: {}, additions: null },
          }
        : null;
    return {
      dataRoot: trimmedRoot,
      templateId: choice.templateId,
      ...(scopeEdits ?? {}),
      projectName: effectiveName || null,
      isPublic,
      description: projectInfo.description || null,
      ...(Object.keys(values).length > 0 ? { variables: values } : {}),
      dryRun,
      ...(rootStorage ? { storage: rootStorage } : {}),
      ...(severalRuns ? { runs: childRuns } : {}),
    };
  };

  // Dry-run plan, re-fetched every time the Preview step is entered so a
  // Previous then Next round-trip picks up edited inputs.
  useEffect(() => {
    if (!opened || step !== 1 || !trimmedRoot || tablesMode) return undefined;
    let cancelled = false;
    const detecting = choice.templateId === null;
    setPreview(null);
    setPreviewError(null);
    setNotDetected(null);
    setPreviewNeedsBucket(false);
    setPreviewLoading(true);
    const request = buildRequest(true);
    previewedRequest.current = null;
    createProjectFromRun(request)
      .then((report) => {
        if (cancelled) return;
        setPreview(report);
        // Create sends this, not a request rebuilt later from state that may
        // have moved on (a plan or template answering after the preview).
        previewedRequest.current = { ...request, templateId: request.templateId ?? report.template_id ?? null };
        // Show the recognised template as the choice, still editable: going
        // back lists its variables, and Create uses exactly what was previewed.
        if (detecting && report.template_id) {
          setChoice({ templateId: report.template_id, from: 'detected' });
        }
      })
      .catch((err: Error) => {
        if (cancelled) return;
        const code = apiErrorCode(err);
        if (detecting && code === 'template_not_detected') {
          setNotDetected(err.message || 'The pipeline that produced this folder was not recognised.');
        } else {
          setPreviewError(err.message || 'Failed to preview the run folder.');
          if (needsOwnCredentials(code) && s3BucketOf(trimmedRoot)) {
            setPreviewNeedsBucket(true);
            openPrivateBucket(trimmedRoot, { refused: true });
          }
        }
      })
      .finally(() => {
        if (!cancelled) setPreviewLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // Inputs are frozen while on the Preview step, so entering it is the only
    // dependency that matters.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, step]);

  const foundNothing = step > 0 && !!preview && runFoundNothing(preview.data_collections);

  // The Project Builder takes the folder (and the private bucket's details,
  // read once there and removed), and what the reader chose to do with it:
  // define the collections by hand, or start from the template that fits.
  const openBuilder = (intent: 'edit-template' | 'scratch') => {
    if (!trimmedRoot || prefixInvalid) return;
    rememberRunFolder(trimmedRoot);
    const values = variableValues();
    writeBuilderHandoff({
      dataRoot: trimmedRoot,
      storage: rootStorage,
      intent,
      templateId: intent === 'edit-template' ? usedTemplateId : null,
      // The builder opens on what this tile says: the same removals Create
      // would send, the same variables.
      ...(intent === 'edit-template' && keepFound && fitScope ? { remove: fitScope.remove } : {}),
      ...(intent === 'edit-template' && Object.keys(values).length > 0 ? { variables: values } : {}),
      detected: detected?.pipeline
        ? {
            pipeline: detected.pipeline ?? null,
            version: detected.version ?? null,
            engine: detected.engine ?? null,
            templateId: usedTemplateId,
            templateTitle: titleOf(usedTemplateId),
          }
        : null,
      project: trimmedName
        ? { name: trimmedName, description: projectInfo.description || null, isPublic }
        : null,
    });
    window.location.assign(appUrl(PROJECT_BUILDER_ROUTE));
  };
  // Custom workflows are defined in the builder: Next goes there at once.
  const leavesForBuilder = step === 0 && customLevel;
  // Down from a template to custom workflows, with the template as the start.
  let editTemplateReason: string | null = null;
  if (templateDraft.status === 'loading' || templateDraft.status === 'idle') {
    editTemplateReason = 'Reading the template.';
  } else if (templateDraft.status === 'error') {
    editTemplateReason = `The builder cannot open this template: ${templateDraft.error}`;
  }
  let templateLockedReason: string | null = null;
  if (!usedTemplateId) {
    templateLockedReason = detected?.pipeline
      ? `No Depictio template for ${detected.pipeline}.`
      : 'No pipeline recognised.';
  }

  // Disabled with a visible reason rather than hidden (project convention).
  let disabledReason: string | null = null;
  /** No file and no location yet: the reason is the boxes' own text. */
  let nothingGiven = false;
  const tablesName = trimmedName || uniqueName(tablesBase, existingNames);
  if (leavesForBuilder) {
    // The folder is read; the builder takes it from here.
  } else if (drop.workbooks.reading) {
    // Its tables are the sheets picked, not known until the sheets are read.
    disabledReason = 'Reading the sheets of the workbook.';
  } else if (tablesMode && step === 1) {
    if (existingNames.some((n) => n.toLowerCase() === tablesName.toLowerCase())) {
      disabledReason = 'A project with this name already exists.';
    } else if (tableCount === 0) {
      disabledReason = 'Tick at least one table.';
    }
  } else if (urlFile && urlTable.reason) {
    disabledReason = urlTable.reason;
  } else if (filesOnly) {
    // Files (or a file URL) are all it takes.
  } else if (step === 0 && !prefixInvalid && trimmedRoot && detectionView.status === 'loading') {
    disabledReason = 'Reading the folder.';
  } else if (step === 0 && trimmedRoot && level === 'template' && !scopeSettled) {
    // What "Only the found" removes is known only now: the preview must show
    // what Create will send.
    disabledReason = 'Checking which collections this folder has.';
  } else if (
    step === 0 &&
    level === 'template' &&
    fitPlan?.status === 'ready' &&
    (fitPlan.report.shared_samples?.length ?? 0) > 0
  ) {
    // The rule an upload of several MultiQC reports applies too.
    disabledReason = 'The runs name the same samples (see Samples above): read them as separate projects, or rename the samples in one.';
  } else if (trimmedRoot.length === 0) {
    nothingGiven = true;
    disabledReason = locationMode === 'url'
      ? 'Drop files, or enter the URL of one table file.'
      : browseEnabled
      ? 'Drop files, or enter or browse to a folder.'
      : 'Drop files, or enter the location of a folder.';
  } else if (prefixInvalid) {
    disabledReason = localDataRootsEnabled
      ? 'The run folder must be a folder path or an s3:// location.'
      : 'The run folder must be an s3:// location.';
  } else if (step === 0 && folderUnreadable) {
    disabledReason =
      (detectionView.status === 'error' && detectionView.error) || 'The run folder could not be read.';
  } else if (step >= 1 && nameUsed) {
    disabledReason = 'A project with this name already exists.';
  } else if (
    step === 0 &&
    !privateBucketDisabledReason &&
    privateBucket.open &&
    privateBucket.bucket === rootBucket &&
    storageProblem
  ) {
    disabledReason = `Private bucket: ${storageProblem}`;
  } else if (
    step === 1 &&
    (previewLoading || (!preview && !previewError && !notDetected))
  ) {
    // Between entering the step and the effect firing there is no preview
    // and no error yet: that is still "loading", not a failure.
    disabledReason = 'Reading the run folder.';
  } else if (step === 1 && notDetected) {
    disabledReason = 'The pipeline was not recognised: pick one first.';
  } else if (step === 1 && previewError) {
    disabledReason = 'The run folder could not be read.';
  } else if (foundNothing) {
    disabledReason = 'No data collection matched anything in this folder.';
  }

  // One button reads Next, then Create Project on the last step: it ignores
  // clicks for a moment after each step change, so a double click on Next
  // stops on the Create step instead of creating straight away.
  const stepSettling = useStepSettling(step);

  /** Create the project, then its tables: the folder's ticked ones and the
   *  dropped files. One that fails is reported on its row and the project stays. */
  const createTables = async () => {
    if (!onCreateProject) return;
    const folderTables = plainFolder && inspection ? tickedList : [];
    const location = inspection?.location ?? null;
    setStep(2);
    setSubmitting(true);
    setError(null);
    setTableError(null);
    setCreatedProjectId(null);
    setLinkStep(null);
    const pending: TableResultRow[] = [
      ...folderTables.map((n) => ({ key: n, label: n, status: 'pending' as const })),
      ...localFiles.map((f, i) => ({
        key: `file-${i}`,
        label: fileLabel(f),
        status: 'pending' as const,
      })),
      ...(urlFile ? [{ key: 'url', label: urlTable.name, status: 'pending' as const }] : []),
    ];
    setTableRows(pending);
    try {
      const result = await onCreateProject(
        {
          name: tablesName,
          // Legacy field: the type no longer changes what a project can do.
          project_type: 'basic',
          is_public: isPublic,
          description: projectInfo.description || null,
        } as CreateProjectInput,
        { keepOpen: true },
      );
      const projectId = result.project_id ?? null;
      if (!projectId) throw new Error(result.message || 'The project could not be created.');
      setCreatedProjectId(projectId);

      let folderRows: TableResultRow[] = [];
      let firstTableId: string | null = null;
      const extraTableIds: string[] = [];
      if (location && folderTables.length > 0) {
        const report = await addTablesFromFolder(projectId, {
          location,
          files: folderTables,
          dryRun: false,
          ...(rootStorage ? { storage: rootStorage } : {}),
        });
        folderRows = folderTables.map((n) => {
          const made = report.created.find((c) => c.path === n);
          if (made && made.status === 'ingested') {
            firstTableId = firstTableId ?? made.data_collection_id ?? null;
            if (made.data_collection_id) extraTableIds.push(made.data_collection_id);
            return { key: n, label: n, status: 'created' };
          }
          return {
            key: n,
            label: n,
            status: 'failed',
            error: made?.error ?? 'This file was not turned into a table.',
          };
        });
        setTableRows([...folderRows, ...pending.slice(folderRows.length)]);
      }

      const toRow = (o: TableUploadOutcome, i: number): TableResultRow => ({
        key: `file-${i}`,
        label: fileLabel(o.file),
        status: o.error ? 'failed' : 'created',
        error: o.error,
      });
      const uploads = await uploadFiles(
        projectId,
        localFiles,
        folderTables.map(stemOf),
        (outcomes) =>
          setTableRows([
            ...folderRows,
            ...outcomes.map(toRow),
            ...pending.slice(folderRows.length + outcomes.length),
          ]),
        drop.skipCoordinates,
      );
      firstTableId = firstTableId ?? uploads.find((u) => u.dataCollectionId)?.dataCollectionId ?? null;
      let urlOk = true;
      if (urlFile) {
        const made = await urlTable.submit(projectId);
        urlOk = Boolean(made && !made.error);
        firstTableId = firstTableId ?? made?.dataCollectionId ?? null;
        if (made?.dataCollectionId && !made.error) extraTableIds.push(made.dataCollectionId);
        setTableRows((prev) =>
          prev.map((r) =>
            r.key === 'url'
              ? { ...r, status: urlOk ? 'created' : 'failed', error: made?.error ?? undefined }
              : r,
          ),
        );
      }
      setCreatedTableId(firstTableId);
      const allCreated =
        folderRows.every((r) => r.status === 'created') && uploads.every((u) => !u.error) && urlOk;
      if (!allCreated) return;
      // Two tables or more that share values: offer to link them, as Add data
      // does, before opening the project (a join later starts from the link).
      const madeIds = [
        ...extraTableIds,
        ...uploads.filter((u) => u.dataCollectionId).map((u) => u.dataCollectionId as string),
      ];
      if (madeIds.length >= 2) {
        const found = await fetchLinkSuggestions(projectId, madeIds).catch(() => []);
        if (found.length > 0) {
          setLinkStep({ uploads, extraTableIds });
          return;
        }
      }
      onProjectReady?.(projectId, tablesName, firstTableId);
    } catch (err) {
      setTableError((err as Error).message || 'Failed to create the project.');
      setTableRows((prev) =>
        prev.map((r) => (r.status === 'pending' ? { ...r, status: 'failed' } : r)),
      );
    } finally {
      setSubmitting(false);
    }
  };

  let submitLabel = 'Next';
  if (tablesMode && step === 1) {
    const noun = localFiles.every((f) => drop.guesses.get(f)?.kind === 'table') ? 'table' : 'file';
    submitLabel = `Create project with ${plural(tableCount, noun)}`;
  } else if (leavesForBuilder) {
    submitLabel = 'Open the Project Builder';
  } else if (step === 2) {
    submitLabel = 'Create Project';
  }

  const handleSubmit = async () => {
    if (disabledReason || stepSettling) return;
    if (leavesForBuilder) {
      openBuilder('scratch');
      return;
    }
    if (tablesMode && step === 1) {
      await createTables();
      return;
    }
    if (step === 0 && trimmedRoot) rememberRunFolder(trimmedRoot);
    if (step < 2) {
      setStep(step + 1);
      return;
    }
    // Hands over at once: the next screen waits for the project and says how it went.
    // What the preview showed, with the name and visibility as now set.
    const previewed = previewedRequest.current;
    const current = buildRequest(false);
    const toCreate: FromRunRequest = previewed
      ? {
          ...previewed,
          projectName: current.projectName,
          isPublic: current.isPublic,
          description: current.description,
          dryRun: false,
        }
      : current;
    onCreateFromRun(toCreate, {
      projectName: effectiveName,
      templateTitle: titleOf(choice.templateId ?? preview?.template_id),
      detection: detected,
      extraFiles: localFiles,
      skipCoordinates: drop.skipCoordinates,
      takenTableNames: (preview?.data_collections ?? []).map((dc) => dc.data_collection_tag),
    });
  };

  const displayName = effectiveName || preview?.project_name || 'project';
  const previewTitle = preview ? titleOf(preview.template_id) : null;
  // A preview refused for want of the bucket's details: back to the Source
  // step, with the section open.
  const giveBucketDetails =
    previewNeedsBucket && !privateBucketDisabledReason
      ? () => {
          openPrivateBucket(trimmedRoot, { refused: true, byReader: true });
          setStep(0);
        }
      : null;

  // A folder with no pipeline is a valid source, not a failed detection: say
  // what it holds and what happens next, with the tables in view.
  const plainTablesNote = plainFolder ? (
    <Paper withBorder radius="md" p="sm" data-testid="folder-no-pipeline" data-tables={tableNames.length}>
      <Stack gap="xs">
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <ThemeIcon
            variant="light"
            color={tableNames.length > 0 ? 'teal' : 'orange'}
            size="lg"
            radius="md"
          >
            <Icon icon={tableNames.length > 0 ? 'mdi:table-multiple' : 'mdi:table-off'} width={18} />
          </ThemeIcon>
          <Stack gap={2} style={{ minWidth: 0 }}>
            <Text size="sm" fw={600}>
              {tableNames.length > 0
                ? `${plural(tableNames.length, 'table')} found, no pipeline needed`
                : 'No table in this folder'}
            </Text>
            <Text size="xs" c="dimmed">
              {tableNames.length > 0
                ? 'Each table becomes a data collection of the project. Next lets you choose which ones.'
                : (inspection?.folders.count ?? 0) > 0
                  ? `No pipeline run was recognised and the tables, if any, are in its ${plural(inspection?.folders.count ?? 0, 'subfolder')}. Browse to pick one, or name the pipeline below.`
                  : 'No pipeline run was recognised and there is no CSV, TSV, Parquet or Excel file here.'}
            </Text>
          </Stack>
        </Group>
        {tableNames.length > 0 && (
          <Group gap={6}>
            {tableNames.slice(0, 8).map((name) => (
              <TableChip key={name} name={name} />
            ))}
            {tableNames.length > 8 && (
              <Text size="xs" c="dimmed">
                +{tableNames.length - 8} more
              </Text>
            )}
          </Group>
        )}
      </Stack>
    </Paper>
  ) : null;

  const pickerBlock = (
    <TemplatePicker
      groups={groups}
      pipeline={pipeline}
      templateId={choice.templateId}
      runVersion={detected?.version ?? null}
      closestTemplateId={detected?.match === 'closest' ? detectedId : null}
      pipelineDetected={Boolean(pipeline && detectedPipeline && pipeline.key === detectedPipeline.key)}
      versionDetected={Boolean(choice.templateId && choice.templateId === detectedId)}
      onPipelineChange={handlePipelineChange}
      onVersionChange={(templateId) => {
        setChoice({ templateId, from: 'user' });
        setLevelPick('template');
      }}
      error={templatesError}
    />
  );

  // The pipeline is optional: shown once the folder was read (or a pipeline
  // was picked), as a line with a way to correct it.
  const chosenVersion = pipeline?.versions.find((v) => v.templateId === choice.templateId)?.version;
  let pipelineText: string | null = null;
  if (choice.from === 'user' && choice.templateId) {
    const name = pipeline?.pipeline ?? titleOf(choice.templateId);
    pipelineText = [name, chosenVersion ? bareVersion(chosenVersion) : null]
      .filter(Boolean)
      .join(' ');
  } else if (detected?.pipeline) {
    pipelineText = [detected.pipeline, detected.version ? bareVersion(detected.version) : null]
      .filter(Boolean)
      .join(' ');
  }
  const showPipelineLine = inspection !== null || choice.from === 'user';
  const pipelineLine = !showPipelineLine ? null : usedTemplateId ? (
    <Group gap="xs" wrap="wrap" data-testid="folder-pipeline-line">
      <Text size="sm" c="dimmed">
        Pipeline:
      </Text>
      <Text size="sm" fw={500}>
        {pipelineText ?? pipelineLabel(usedTemplateId) ?? usedTemplateId}
      </Text>
      <Text size="sm" c="dimmed">
        {'\u00b7'} {choice.from === 'user' ? 'Chosen' : 'Detected'}
      </Text>
      <Anchor
        component="button"
        type="button"
        size="sm"
        onClick={() => setPipelinePickerOpen((open) => !open)}
        data-testid="folder-change-pipeline"
      >
        {pipelinePickerOpen ? 'Hide' : 'Change'}
      </Anchor>
      {choice.from === 'user' && (
        <Anchor
          component="button"
          type="button"
          size="sm"
          onClick={() => {
            clearPipelineChoice();
            setPipelinePickerOpen(false);
          }}
          data-testid="folder-clear-pipeline"
        >
          Clear
        </Anchor>
      )}
    </Group>
  ) : levelShown ? null : ( // Naming the pipeline is the "Pipeline template" tile's own button.
    <Group gap="xs" wrap="wrap">
      <Anchor
        component="button"
        type="button"
        size="sm"
        onClick={() => setPipelinePickerOpen((open) => !open)}
        data-testid="folder-know-pipeline"
      >
        {pipelinePickerOpen ? 'Hide the pipeline picker' : 'I know the pipeline'}
      </Anchor>
    </Group>
  );

  let rootError: string | undefined;
  if (prefixInvalid) {
    rootError = localDataRootsEnabled
      ? 'Enter a full folder path, a path starting with ~/, or an s3:// location.'
      : 'The run folder must be an s3:// location.';
  }

  return (
    <Stack gap="md">
      <Stepper
        active={step}
        onStepClick={setStep}
        color={accent.secondary}
        size="sm"
        allowNextStepsSelect={false}
      >
        <Stepper.Step
          label="Your data"
          description="Files, a folder, or both"
        >
          <Stack gap="md" pt="md">
          <DataSourceFields
            drop={drop}
            submitting={submitting}
            folderField={
            <TextInput
              aria-label="Folder or bucket"
              placeholder={localDataRootsEnabled ? '~/results/run42' : 's3://bucket/results/run42/'}
              value={dataRoot}
              onChange={(e) => changeDataRoot(e.currentTarget.value)}
              leftSection={<Icon icon="mdi:folder-search-outline" width={16} />}
              error={rootError}
              spellCheck={false}
              // The Browse button sits beside the input itself, under the
              // label and above any error.
              inputContainer={(input) =>
                browseEnabled ? (
                  <Group gap="xs" wrap="nowrap" align="flex-start">
                    <Box style={{ flex: 1, minWidth: 0 }}>{input}</Box>
                    <Button
                      variant="default"
                      leftSection={<Icon icon="mdi:folder-open-outline" width={16} />}
                      onClick={openBrowser}
                      data-testid="run-browse-local"
                    >
                      Browse
                    </Button>
                  </Group>
                ) : (
                  input
                )
              }
              data-testid="run-data-root-input"
            />
            }
            locationMode={locationMode}
            onLocationModeChange={switchLocation}
            urlField={urlTable.field}
            folderHint={
              localDataRootsEnabled
                ? 'A folder on this computer (a full path, or one starting with ~/) or an s3:// location.'
                : 'The s3:// location of a folder of results or tables.'
            }
            below={
              <Stack gap="md">
                {levelShown && (
                  <ReadLevelChoice
                    value={level}
                    onChange={setLevelPick}
                    recommended={recommendedLevel}
                    flat={{
                      tables: tableNames.length,
                      lockedReason: tableNames.length > 0 ? null : 'No table file at the top of this folder.',
                    }}
                    template={{
                      title: usedTemplateId ? pipelineLabel(usedTemplateId) ?? titleOf(usedTemplateId) : null,
                      lockedReason: templateLockedReason,
                      onEdit: () => openBuilder('edit-template'),
                      editReason: editTemplateReason,
                      onPick: () => setPipelinePickerOpen((open) => !open),
                      pickOpen: pipelinePickerOpen,
                      scope:
                        scopeOffered && fitScope
                          ? {
                              found: fitScope.found,
                              empty: fitScope.empty,
                              absent: fitScope.absent,
                              keepAll,
                              onChange: (all: boolean) => {
                                setKeepAll(all);
                                // Choosing what the template keeps chooses the template.
                                setLevelPick('template');
                              },
                            }
                          : null,
                    }}
                  />
                )}

                {/* The pipeline list right under the tile that opened it. */}
                {pipelineLine}
                {pipelinePickerOpen && pickerBlock}

                {plainTablesNote}

                {trimmedRoot && (!inspection || level === 'template') && (
                  <DetectionCard
                    state={detectionView}
                    templateId={usedTemplateId}
                    templateTitle={pipelineLabel(usedTemplateId)}
                    templateEngine={engineOf(usedTemplateId)}
                    match={match}
                    storage={rootStorage}
                    onUseDetected={
                      detectedId ? () => setChoice({ templateId: detectedId, from: 'detected' }) : undefined
                    }
                    errorHint={detectionErrorHint}
                    errorMessage={detectionErrorMessage}
                  />
                )}

                {extraVariables.length > 0 && (
                  <TemplateSettingsSection
                    variables={extraVariables}
                    values={variables}
                    onChange={(name, value) => setVariables((prev) => ({ ...prev, [name]: value }))}
                  />
                )}
              </Stack>
            }
          >
            {locationMode === 'url' && urlTable.preview}
            {renderPrivateBucket(trimmedRoot, false)}

          </DataSourceFields>
          </Stack>
        </Stepper.Step>

        <Stepper.Step label="What Depictio found" description="Facts and checks">
          {tablesMode ? (
            <Stack gap="md" pt="md">
              {plainFolder && (
              <SourceSection
                icon="mdi:folder-outline"
                title="Folder"
                summary={`${plural(tableCount - localFiles.length, 'table')} ticked · ${inspection?.location ?? trimmedRoot}`}
                defaultOpen={localFiles.length === 0}
                testId="found-section-folder"
              >
              <FolderTablesFound
                location={inspection?.location ?? trimmedRoot}
                names={folderFileNames}
                moreCount={Math.max(0, (inspection?.files.count ?? 0) - folderFileNames.length)}
                ticked={tickedTables}
                onToggle={(name, checked) =>
                  setTickedTables((prev) => {
                    const next = new Set(prev);
                    if (checked) next.add(name);
                    else next.delete(name);
                    return next;
                  })
                }
              />
              </SourceSection>
              )}
              {urlFile && (
                <SourceSection
                  icon="mdi:link-variant"
                  title="File URL"
                  summary={urlTable.url}
                  defaultOpen
                  testId="found-section-url"
                >
                  {urlTable.preview}
                </SourceSection>
              )}
              {localFiles.length > 0 && <FilesFoundCard drop={drop} defaultOpen={!plainFolder} />}
            </Stack>
          ) : (
          <Stack gap="md">
          <RunPreviewStep
            loading={previewLoading}
            detecting={!choice.templateId}
            notDetected={notDetected}
            onPickTemplate={() => {
              setPipelinePickerOpen(true);
              setStep(0);
            }}
            error={previewError}
            onGiveBucketDetails={giveBucketDetails}
            foundNothing={foundNothing}
            report={preview}
            templateTitle={previewTitle}
            templateEngine={engineOf(preview?.template_id)}
            detection={detected}
            storage={rootStorage}
            chosenFrom={choice.from}
            sectionsOpen={localFiles.length === 0}
          />
          {localFiles.length > 0 && <FilesFoundCard drop={drop} defaultOpen={false} />}
          {(notDetected || foundNothing) && !previewLoading && (
            <Group gap="sm" wrap="wrap" justify="space-between" data-testid="run-template-to-custom">
              <Text size="xs" c="dimmed" style={{ flex: '1 1 260px' }}>
                No template reads this folder: define your own workflows and their collections instead.
              </Text>
              <Button
                size="xs"
                variant="light"
                color={accent.secondary}
                leftSection={<Icon icon="mdi:folder-cog-outline" width={16} />}
                onClick={() => openBuilder('scratch')}
                data-testid="run-open-builder"
              >
                Custom workflows in the Project Builder
              </Button>
            </Group>
          )}
          </Stack>
          )}
        </Stepper.Step>

        <Stepper.Step label="Create" description="Confirm & ingest">
          {tablesMode ? (
            <TableResults
              projectName={tablesName}
              rows={tableRows}
              error={tableError}
              working={submitting}
              onOpen={
                createdProjectId && onProjectReady
                  ? () => onProjectReady(createdProjectId, tablesName, createdTableId)
                  : null
              }
            >
              {linkStep && createdProjectId && (
                <LinkSuggestions
                  projectId={createdProjectId}
                  uploads={linkStep.uploads}
                  extraTableIds={linkStep.extraTableIds}
                  ready
                  testId="create-section-links"
                />
              )}
            </TableResults>
          ) : (
          <RunCreateStep
            report={preview}
            templateTitle={previewTitle}
            templateEngine={engineOf(preview?.template_id)}
            detection={detected}
            storage={rootStorage}
            projectName={displayName}
            savesStorage={Boolean(rootStorage)}
            dropped={localFiles.length > 0 ? <FilesFoundCard drop={drop} defaultOpen={false} /> : null}
          />
          )}
        </Stepper.Step>
      </Stepper>

      {error && (
        <Alert
          color="red"
          variant="light"
          icon={<Icon icon="mdi:alert-circle-outline" width={16} />}
          data-testid="run-create-error"
        >
          {error}
        </Alert>
      )}

      {!(tablesMode && step === 2) && (
      <Group
        justify="space-between"
        align="flex-start"
        wrap="nowrap"
        py="sm"
        // Stays in view while the steps above scroll inside the dialog.
        style={{
          position: 'sticky',
          bottom: 0,
          zIndex: 3,
          background: 'var(--mantine-color-body)',
          borderTop: '1px solid var(--mantine-color-default-border)',
        }}
        data-testid="run-footer"
      >
        {step > 0 ? (
          <Button
            variant="default"
            onClick={() => setStep((s) => Math.max(0, s - 1))}
            disabled={submitting}
            data-testid="run-previous"
          >
            Previous
          </Button>
        ) : (
          <span />
        )}
        <Group
          gap="sm"
          wrap="nowrap"
          justify="flex-end"
          align="center"
          style={{ minWidth: 0, flex: '1 1 auto' }}
          ml="md"
        >
          {/* Why Next waits, beside it. Not before anything is given: the two
              boxes above already say what to do (the tooltip still does). */}
          {disabledReason && !nothingGiven && (
            <Group gap={6} wrap="nowrap" align="center" c="dimmed" data-testid="run-submit-disabled-reason">
              <Icon icon="mdi:information-outline" width={16} style={{ flexShrink: 0 }} />
              <Text size="sm" c="dimmed" ta="right" style={{ wordBreak: 'break-word' }}>
                {disabledReason}
              </Text>
            </Group>
          )}
          <GatedButton
            style={{ flexShrink: 0 }}
            aria-disabled={stepSettling || undefined}
            color={accent.secondary}
            onClick={handleSubmit}
            loading={submitting}
            reason={disabledReason}
            data-testid="create-from-run-submit"
          >
            {submitLabel}
          </GatedButton>
        </Group>
      </Group>
      )}

      {browseEnabled && (
        <FolderBrowserModal
          stackId={BROWSE_STACK_ID}
          opened={opened && browseOpened}
          onClose={closeBrowser}
          onSelect={(path) => {
            // The section follows the folder picked, as it does the field.
            const bucket = s3BucketOf(path);
            if (bucket) setPrivateBucket((prev) => followBucket(prev, bucket));
            changeDataRoot(path);
            setInspectTarget(path);
            // The browser read it with the bucket's details: read it again
            // with them here, even when it is the folder already typed.
            if (storageForLocation(path, storageBinding)) setStorageEpoch((n) => n + 1);
            setBrowseOpened(false);
          }}
          initialLocation={trimmedRoot}
          localEnabled={localDataRootsEnabled}
          s3Enabled={remoteBrowseEnabled}
          privateBucket={browseBinding}
          credentialsForm={(location) => renderPrivateBucket(location, true)}
          onCredentialsNeeded={(location) => {
            const bucket = s3BucketOf(location);
            if (bucket) setPrivateBucket((prev) => offerSection(prev, bucket));
          }}
          templates={templates}
        />
      )}
    </Stack>
  );
};

export default RunFolderTab;
