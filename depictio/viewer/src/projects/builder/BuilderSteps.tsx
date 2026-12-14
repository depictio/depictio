/**
 * The builder's four steps, shared by both modes: "Source & project",
 * "Workflow", "Data collections" (the last two are the workspace, seen two
 * ways) and "Review & create". One stepper bar and one footer move between
 * them. The mode hands in its source step and its create panel; the draft,
 * its rules and the template live here.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Box, Button, Group, Modal, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';

import {
  allBuilderDcs,
  blockingIssues,
  isS3Location,
  toProjectDraft,
  baseKept,
  toBaseEdits,
  useBrandAccents,
  validateBuilderState,
} from 'depictio-react-core';
import type {
  BuilderAction,
  BuilderRootSpec,
  BuilderState,
  BuilderTemplateResult,
} from 'depictio-react-core';

import { DisabledReason, GatedButton } from '../../components/settings/SettingsSections';
import { useBuilderCapabilities } from './BuilderCapabilitiesContext';
import { useBuilderMode } from './BuilderModeContext';
import { isRealtime, ReviewStep } from './review/ReviewStep';
import { useBuilderTemplate } from './review/useBuilderTemplate';
import { BuilderStepper } from './BuilderStepper';
import type { BuilderStepInfo } from './BuilderStepper';
import { Workspace } from './Workspace';
import { BORDER } from './styles';

/** The steps, as the stepper and the footer's buttons name them. */
const STEPS: readonly BuilderStepInfo[] = [
  { name: 'Source & project', hint: 'Where the files are' },
  { name: 'Workflow', hint: 'What produced them' },
  { name: 'Data collections', hint: 'Group the files' },
  { name: 'Review & create', hint: 'Check, then create' },
];
const STEP_NAMES = STEPS.map((s) => s.name);
const SOURCE = 0;
const WORKFLOW = 1;
const COLLECTIONS = 2;
const REVIEW = 3;

/** Why the workflows cannot be left yet; null when each is named and has an
 *  engine. A template's workflow is named by the template. */
function workflowProblem(state: BuilderState): string | null {
  for (const w of state.workflows) {
    if (w.fromTemplate) continue;
    if (!w.name.trim()) return 'Name the workflow first.';
    if (!w.engine?.trim()) return 'Pick the workflow’s engine first.';
  }
  return null;
}

export interface CreatePanelArgs {
  template: BuilderTemplateResult | null;
  /** Why there is no template to act on; null when there is one. */
  templateBlocker: string | null;
  /** The first workflow's engine, for the plan's checks. */
  engine: string | null;
  /** The project is realtime (and the server can honour it). */
  realtime: boolean;
}

interface BuilderStepsProps {
  rootSpec: BuilderRootSpec | null;
  /** Why the source step cannot be left yet; null when it can. */
  notReadyReason: string | null;
  state: BuilderState;
  dispatch: React.Dispatch<BuilderAction>;
  onReset: () => void;
  /** The root could not be listed in the workspace. */
  onRootError?: (code: string | null) => void;
  /** Leaving the source step for the workflow. */
  onLeaveSource?: () => void;
  source: (remote: boolean) => React.ReactNode;
  create: (args: CreatePanelArgs) => React.ReactNode;
  /** Where the builder was started, to show the data root short (standalone). */
  shownRoot?: { launchDir?: string | null; home?: string | null };
}

export const BuilderSteps: React.FC<BuilderStepsProps> = ({
  rootSpec,
  notReadyReason,
  state,
  dispatch,
  onReset,
  onRootError,
  onLeaveSource,
  source,
  create,
  shownRoot,
}) => {
  const accent = useBrandAccents();
  const mode = useBuilderMode();
  const { capabilities } = useBuilderCapabilities();
  const [step, setStep] = useState(0);
  const [editRequest, setEditRequest] = useState<{ tag: string; nonce: number } | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  /** The workspace stays mounted once opened, hidden on the other steps, so
   *  a collection being edited and the open folders survive a look at the
   *  review or the source. */
  const [workspaceOpened, setWorkspaceOpened] = useState(false);
  const remote = rootSpec ? isS3Location(rootSpec.data_root) : false;
  // The template's collections that stay count too: an edit of a template
  // may add nothing.
  const dcCount = allBuilderDcs(state).length + baseKept(state.base).length;

  // The root changed under the later steps (edited, or no longer readable).
  useEffect(() => {
    if (!rootSpec && step > SOURCE) setStep(SOURCE);
  }, [rootSpec, step]);

  const inWorkspace = step === WORKFLOW || step === COLLECTIONS;
  useEffect(() => {
    if (inWorkspace) setWorkspaceOpened(true);
  }, [inWorkspace]);

  const issues = useMemo(
    () => validateBuilderState(state, { remote, capabilities, mode }),
    [state, remote, capabilities, mode],
  );
  const blocking = blockingIssues(issues);
  // The template is only asked for on the review step, and only for a draft
  // with no error the page already knows about.
  const draftForTemplate = useMemo(
    () => (step === REVIEW && blocking.length === 0 ? toProjectDraft(state, { remote, capabilities }) : null),
    [step, blocking.length, state, remote, capabilities],
  );
  const baseEdits = useMemo(() => toBaseEdits(state), [state]);
  // The review shows the project file, its locations on this root (the one the
  // standalone builder writes too); the template stays one click away.
  const projectRoot = rootSpec?.data_root ?? null;
  const template = useBuilderTemplate(draftForTemplate, remote, baseEdits, projectRoot);
  const templateResult = template.status === 'ready' ? template.result : null;
  let templateBlocker: string | null = null;
  if (blocking.length) {
    templateBlocker = `Fix the ${blocking.length === 1 ? 'issue' : `${blocking.length} issues`} listed above first.`;
  } else if (template.status === 'error') {
    templateBlocker = 'The template could not be built.';
  } else if (template.status !== 'ready') {
    templateBlocker = 'Building the template.';
  }

  const workflowReason = workflowProblem(state);

  // Why a step cannot be opened yet, the first rule in the way: back is
  // always open, forward goes through the source (and the project's
  // name), the workflow and the collections. The stepper, its arrows and the footer all ask this.
  const reasonFor = (target: number): string | null => {
    if (target <= step) return null;
    if (notReadyReason) return notReadyReason;
    if (!state.project.name.trim()) return 'Name the project first.';
    if (target > WORKFLOW && workflowReason) return workflowReason;
    if (target > COLLECTIONS && dcCount === 0) return 'Add a data collection first.';
    return null;
  };
  const nextReason = step < REVIEW ? reasonFor(step + 1) : null;

  const goTo = (target: number) => {
    if (target === step || reasonFor(target)) return;
    if (target > SOURCE && step === SOURCE) onLeaveSource?.();
    setStep(target);
  };

  const editDc = (tag: string) => {
    setEditRequest((prev) => ({ tag, nonce: (prev?.nonce ?? 0) + 1 }));
    setStep(COLLECTIONS);
  };

  return (
    <Box style={{ display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 }} data-testid="project-builder">
      <Box px="md" py="sm" style={{ borderBottom: BORDER }}>
        <BuilderStepper steps={STEPS} active={step} reasonFor={reasonFor} onSelect={goTo} />
      </Box>

      {rootSpec && (workspaceOpened || inWorkspace) && (
        <Box style={{ flex: 1, minHeight: 0, overflow: 'hidden', display: inWorkspace ? undefined : 'none' }}>
          <Workspace
            // Another root is another workspace: nothing picked carries over.
            key={rootSpec.data_root}
            root={rootSpec}
            remote={remote}
            state={state}
            dispatch={dispatch}
            view={step === WORKFLOW ? 'workflow' : 'collections'}
            onRootError={onRootError}
            onOpenCollections={() => setStep(COLLECTIONS)}
            editRequest={editRequest}
          />
        </Box>
      )}
      <Box style={{ flex: 1, minHeight: 0, overflow: 'auto', display: inWorkspace ? 'none' : undefined }}>
        {step === SOURCE && source(remote)}
        {step === REVIEW && rootSpec && (
          <ReviewStep
            state={state}
            dispatch={dispatch}
            root={rootSpec}
            remote={remote}
            issues={issues}
            template={template}
            onEditProject={() => setStep(SOURCE)}
            onEditDc={editDc}
            shownRoot={shownRoot}
            createPanel={create({
              template: templateResult,
              templateBlocker,
              engine: state.workflows[0]?.engine ?? null,
              realtime: isRealtime(state, capabilities.realtime.events_enabled),
            })}
          />
        )}
      </Box>

      {/* Where each button goes is named; "Start over" sits by the step
          indicator, away from the buttons that move between steps. */}
      <Box
        px="md"
        py="xs"
        style={{ borderTop: BORDER, display: 'grid', gridTemplateColumns: '1fr auto 1fr', alignItems: 'center', gap: 12 }}
      >
        <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
          {step > SOURCE && (
            <Button
              size="md"
              variant="default"
              leftSection={<Icon icon="mdi:arrow-left" width={18} />}
              onClick={() => setStep((s) => Math.max(SOURCE, s - 1))}
              data-testid="builder-previous"
            >
              {STEP_NAMES[step - 1]}
            </Button>
          )}
        </Group>
        <Group gap="sm" wrap="nowrap" justify="center">
          <Text size="sm" c="dimmed" data-testid="builder-step-indicator">
            Step {step + 1} of {STEP_NAMES.length} · {STEP_NAMES[step]}
          </Text>
          <Button
            size="compact-xs"
            variant="subtle"
            color="gray"
            leftSection={<Icon icon="mdi:restore" width={14} />}
            onClick={() => setConfirmReset(true)}
            disabled={!rootSpec}
            data-testid="builder-start-over"
          >
            Start over
          </Button>
        </Group>
        <Group gap="sm" wrap="nowrap" justify="flex-end" style={{ minWidth: 0 }}>
          {step < REVIEW && (
            <>
              <DisabledReason reason={nextReason} icon="mdi:information-outline" testId="builder-next-reason" />
              <GatedButton
                size="md"
                color={accent.secondary}
                rightSection={<Icon icon="mdi:arrow-right" width={18} />}
                onClick={() => goTo(step + 1)}
                reason={nextReason}
                data-testid="builder-next"
              >
                {/* One way forward per step: the review is the last one. */}
                {STEP_NAMES[step + 1]}
              </GatedButton>
            </>
          )}
        </Group>
      </Box>

      <Modal opened={confirmReset} onClose={() => setConfirmReset(false)} title="Start over?" centered>
        <Stack gap="md">
          <Text size="sm">
            Every workflow and data collection of this draft is dropped. The files are not touched.
          </Text>
          <Group justify="flex-end" gap="xs">
            <Button variant="default" onClick={() => setConfirmReset(false)}>
              Keep the draft
            </Button>
            <Button
              color="red"
              onClick={() => {
                onReset();
                setConfirmReset(false);
                // The draft is empty again: back to the first step.
                setStep(SOURCE);
              }}
              data-testid="builder-start-over-confirm"
            >
              Start over
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Box>
  );
};
