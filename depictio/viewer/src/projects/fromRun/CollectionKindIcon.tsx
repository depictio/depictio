/**
 * What kind of data collection a plan row is, as one icon with a tooltip:
 * read from the plan's `kind` (a scan of files, or a table a recipe builds)
 * and the scan `mode`, with MultiQC recognised by name so it gets its logo.
 */
import React from 'react';
import { ThemeIcon, Tooltip } from '@mantine/core';
import { Icon } from '@iconify/react';

import { Z_LAYERS } from 'depictio-react-core';
import type { FromRunDCPreview } from 'depictio-react-core';

import { DcTypeIcon } from '../dcTypeIcon';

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

export function collectionKindMeta(dc: Pick<FromRunDCPreview, 'kind' | 'mode' | 'data_collection_tag'>): KindMeta {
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
  switch ((dc.mode ?? '').toLowerCase()) {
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
  dc: Pick<FromRunDCPreview, 'kind' | 'mode' | 'data_collection_tag'>;
  /** `sm` in a one-line row. */
  size?: 'sm' | 'lg';
}> = ({ dc, size = 'lg' }) => {
  const meta = collectionKindMeta(dc);
  const glyph = size === 'lg' ? 18 : 14;
  return (
    <Tooltip
      label={`${meta.label}: ${meta.description}`}
      withArrow
      multiline
      maw={260}
      zIndex={Z_LAYERS.tooltip}
    >
      <ThemeIcon
        variant="light"
        color={meta.color}
        size={size === 'lg' ? 'lg' : 'md'}
        radius="md"
        aria-label={meta.label}
        data-kind={LEGACY_KIND[meta.label] ?? meta.label}
      >
        {meta.icon ? (
          <Icon icon={meta.icon} width={glyph} />
        ) : (
          <DcTypeIcon type="multiqc" size={glyph} withTooltip={false} />
        )}
      </ThemeIcon>
    </Tooltip>
  );
};
