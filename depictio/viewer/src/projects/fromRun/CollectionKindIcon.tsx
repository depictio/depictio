/**
 * What kind of data collection a plan row is, as one icon with a tooltip:
 * read from the plan's `kind` (a scan of files, or a table a recipe builds)
 * and the scan `mode`, with MultiQC recognised by name so it gets its logo.
 *
 * Where the file is decides "Linked file", not how it is read: under an S3 run
 * folder a single file is read by its URL (`mode: url`) like a link to
 * anywhere, but a samplesheet in `input/` is still one file of the run.
 */
import React from 'react';
import { ThemeIcon, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { relativeToRunFolder, Z_LAYERS } from 'depictio-react-core';
import type { FromRunDCPreview } from 'depictio-react-core';

import { DC_TYPE_ICON, DcTypeIcon } from '../dcTypeIcon';

interface KindMeta {
  /** Null for MultiQC, which renders its logo. */
  icon: string | null;
  color: string;
  label: string;
  description: string;
  /** What `matched` counts for this kind. */
  unit: 'file' | 'input';
}

/** `data-kind` kept as it was when the labels were reworded. */
const LEGACY_KIND: Record<string, string> = { 'Computed table': 'Table', 'Linked file': 'Remote file' };

export function collectionKindMeta(
  dc: Pick<FromRunDCPreview, 'kind' | 'mode' | 'data_collection_tag'> & { location?: string },
  /** The run folder: a "url" under it is one file of the run, not a link. */
  runFolder?: string | null,
): KindMeta {
  if (dc.kind === 'recipe') {
    return {
      icon: 'mdi:table-cog',
      color: 'teal',
      label: 'Computed table',
      description:
        "Depictio computes this table with a recipe, from files of the run or from other collections' tables. It has no file of its own to match.",
      unit: 'input',
    };
  }
  if (/multiqc/i.test(dc.data_collection_tag)) {
    return {
      icon: null,
      color: 'violet',
      label: 'MultiQC',
      description: 'The MultiQC report data of the run.',
      unit: 'file',
    };
  }
  let mode = (dc.mode ?? '').toLowerCase();
  if (mode === 'url' && runFolder && dc.location && relativeToRunFolder(runFolder, dc.location) !== null) {
    mode = 'single';
  }
  switch (mode) {
    case 'recursive':
    case 's3_prefix':
      return {
        icon: 'mdi:file-tree-outline',
        color: 'blue',
        label: 'File index',
        description: 'Every file of the run folder that matches a pattern, gathered into one collection.',
        unit: 'file',
      };
    case 'single':
      return {
        icon: 'mdi:file-outline',
        color: 'blue',
        label: 'Single file',
        description: 'One file of the run folder, read as it is.',
        unit: 'file',
      };
    case 'url':
      return {
        icon: 'mdi:link-variant',
        color: 'grape',
        label: 'Linked file',
        description: 'One file Depictio downloads from a web or S3 link (https:// or s3://) at ingestion. It is not in the run folder.',
        unit: 'file',
      };
    case 'manifest':
      return {
        icon: 'mdi:format-list-bulleted',
        color: 'grape',
        label: 'Manifest',
        description: 'Several files listed in a manifest file. Depictio fetches each one from its link at ingestion.',
        unit: 'file',
      };
    default:
      return {
        icon: 'mdi:database-outline',
        color: 'gray',
        label: 'Data collection',
        description: 'Data read from the run folder.',
        unit: 'file',
      };
  }
}

export const CollectionKindIcon: React.FC<{
  dc: Pick<FromRunDCPreview, 'kind' | 'mode' | 'data_collection_tag'> & {
    location?: string;
    dc_type?: string | null;
  };
  /** `sm` in a one-line row. */
  size?: 'sm' | 'lg';
  /** The run folder, so a file read by URL from inside it is not a "Linked file". */
  runFolder?: string | null;
}> = ({ dc, size = 'lg', runFolder = null }) => {
  const meta = collectionKindMeta(dc, runFolder);
  const glyph = size === 'lg' ? 18 : 14;
  // A collection of its own kind (a tree, images, tracks) shows that kind:
  // how its file is found is the tooltip's second half. A table keeps the
  // icon of how it is read, which is what tells tables apart.
  const typed = dc.dc_type && dc.dc_type !== 'table' ? DC_TYPE_ICON[dc.dc_type] : undefined;
  const icon = typed?.icon ?? meta.icon;
  const color = typed?.color ?? meta.color;
  return (
    <Tooltip
      label={typed ? `${typed.label}, ${meta.label.toLowerCase()}: ${meta.description}` : `${meta.label}: ${meta.description}`}
      withArrow
      multiline
      maw={260}
      zIndex={Z_LAYERS.tooltip}
    >
      <ThemeIcon
        variant="light"
        color={color}
        size={size === 'lg' ? 'lg' : 'md'}
        radius="md"
        aria-label={meta.label}
        data-kind={LEGACY_KIND[meta.label] ?? meta.label}
      >
        {icon ? (
          <Icon icon={icon} width={glyph} />
        ) : (
          <DcTypeIcon type="multiqc" size={glyph} withTooltip={false} />
        )}
      </ThemeIcon>
    </Tooltip>
  );
};
