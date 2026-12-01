/**
 * What a collection of the shipped template reads under the data folder: the
 * rule it looks for and the first files it found, or, for a table built by a
 * recipe, what each of its inputs found (a table built only from other
 * collections says so). It is the plan's own answer (`POST /projects/from_run`
 * dry run), the same one the New project dialog lists, so the template's
 * collections show their files like the reader's own do.
 *
 * A file or scan the reader repointed is asked of `POST /builder/match`
 * instead: the plan reads the template as shipped, which would list the files
 * of the location that was just replaced.
 */
import React, { useState } from 'react';
import { Collapse, Group, Loader, Text, UnstyledButton } from '@mantine/core';
import { Icon } from '@iconify/react';

import { baseCollectionDraft, collectionMatchSummary } from 'depictio-react-core';
import type {
  BuilderBaseCollection,
  BuilderRootSpec,
  BuilderWorkflowStructure,
  FromRunDCPreview,
  RunStorageIn,
} from 'depictio-react-core';

import { CollectionMatchDetails } from '../../fromRun/CollectionPlan';
import { useBuilderCapabilities } from '../BuilderCapabilitiesContext';
import { MatchesPanel } from '../collections/MatchesPanel';
import { useBuilderMatch } from '../collections/useBuilderMatch';

interface Props {
  collection: BuilderBaseCollection;
  /** The plan's row for it; null while the plan is read, or when it names none. */
  preview: FromRunDCPreview | null;
  /** The plan is still being read. */
  loading: boolean;
  /** The folder the plan was read from. */
  dataRoot: string | null;
  storage: RunStorageIn | null;
  /** The location the reader typed in place of the template's, if any. */
  editedLocation: string | null;
  /** The reader repointed one of its recipe inputs: the plan no longer says what it reads. */
  sourcesEdited?: boolean;
  root: BuilderRootSpec | null;
  workflow: { structure: BuilderWorkflowStructure; runs_regex?: string | null };
}

/** The reader's repointed file or scan, listed by the same match as their own. */
const EditedMatches: React.FC<{
  collection: BuilderBaseCollection;
  location: string;
  root: BuilderRootSpec;
  workflow: Props['workflow'];
}> = ({ collection, location, root, workflow }) => {
  const { capabilities } = useBuilderCapabilities();
  const draft = baseCollectionDraft(collection, location);
  const state = useBuilderMatch(root, draft ? workflow : null, draft, {
    remote: root.data_root.startsWith('s3://'),
    refresh: 0,
    capabilities,
  });
  if (!draft) {
    return (
      <Text size="xs" c="dimmed">
        Its location names a template variable: the files are listed once the project is created.
      </Text>
    );
  }
  return <MatchesPanel state={state} />;
};

/** The one-line summary of a collection, and under it, when opened, its files. */
export const CollectionMatches: React.FC<Props> = ({
  collection,
  preview,
  loading,
  dataRoot,
  storage,
  editedLocation,
  sourcesEdited = false,
  root,
  workflow,
}) => {
  const [open, setOpen] = useState(false);
  const edited = editedLocation !== null && editedLocation !== (collection.location ?? '');
  const summary = edited
    ? 'Your location: the files it matches'
    : sourcesEdited
      ? 'Your inputs: their files are listed once the project is created'
      : collectionMatchSummary(collection, preview);
  const wait = loading && !edited && !preview;
  if (!summary && !wait) return null;
  const canShow = edited ? Boolean(root) : !sourcesEdited && Boolean(preview && dataRoot);

  return (
    <div data-testid="builder-base-matches" data-open={open || undefined}>
      <UnstyledButton
        onClick={() => canShow && setOpen((o) => !o)}
        disabled={!canShow}
        aria-expanded={open}
        aria-label={`Files matched by ${collection.tag}`}
        data-testid="builder-base-matches-toggle"
        style={{ cursor: canShow ? 'pointer' : 'default' }}
      >
        <Group gap={4} wrap="nowrap">
          {wait ? (
            <Loader size={10} />
          ) : (
            canShow && <Icon icon={open ? 'mdi:chevron-down' : 'mdi:chevron-right'} width={14} />
          )}
          <Text size="xs" c="dimmed" data-testid="builder-base-matches-summary">
            {wait ? 'Reading the data folder' : summary}
          </Text>
        </Group>
      </UnstyledButton>
      <Collapse in={open && canShow}>
        <div style={{ paddingTop: 4, paddingLeft: 18 }}>
          {open && edited && root && editedLocation !== null && (
            <EditedMatches collection={collection} location={editedLocation} root={root} workflow={workflow} />
          )}
          {open && !edited && preview && dataRoot && (
            <CollectionMatchDetails dc={preview} dataRoot={dataRoot} storage={storage} />
          )}
        </div>
      </Collapse>
    </div>
  );
};
