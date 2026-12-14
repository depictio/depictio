/** The properties form of a collection's type. */
import React from 'react';

import type { BuilderCapabilities, BuilderDcProps, BuilderStoreSummary } from 'depictio-react-core';

import type { BuilderMode } from '../../mode';
import { BioimageForm } from './BioimageForm';
import { GenomicTracksForm } from './GenomicTracksForm';
import type { ManifestTools } from './GenomicTracksForm';
import { GeoJSONForm } from './GeoJSONForm';
import { ImageForm } from './ImageForm';
import { IndexedFileForm } from './IndexedFileForm';
import { MultiQCForm } from './MultiQCForm';
import { PhylogenyForm } from './PhylogenyForm';
import { TableForm } from './TableForm';

export type { ManifestTools } from './GenomicTracksForm';

/** What the forms read beyond the properties themselves. */
export interface PropsFormContext {
  /** The previewed file's columns (a genomic manifest's, when matched). */
  columns: string[];
  remote: boolean;
  /** Tags of the project's table collections (phylogeny metadata). */
  tables: string[];
  capabilities: BuilderCapabilities;
  mode: BuilderMode;
  /** What `/suggest` read of a picked store. */
  store: BuilderStoreSummary | null;
  /** Columns of numbers written as text, from the suggestion. */
  hints?: { column: string; kind: 'thousands' | 'percent' }[];
  /** A genomic tracks collection's manifest helpers. */
  manifest: ManifestTools;
}

export const PropsForm: React.FC<{
  props: BuilderDcProps;
  onChange: (props: BuilderDcProps) => void;
  context: PropsFormContext;
}> = ({ props, onChange, context }) => {
  const { columns, remote, tables, capabilities, mode, store, hints } = context;
  switch (props.kind) {
    case 'table':
      return (
        <TableForm
          props={props}
          onChange={onChange}
          columns={columns}
          capabilities={capabilities}
          remote={remote}
          store={store}
          hints={hints}
        />
      );
    case 'multiqc':
      return <MultiQCForm />;
    case 'image':
      return <ImageForm props={props} onChange={onChange} columns={columns} capabilities={capabilities} mode={mode} />;
    case 'indexed_file':
      return <IndexedFileForm props={props} onChange={onChange} />;
    case 'geojson':
      return <GeoJSONForm props={props} onChange={onChange} />;
    case 'phylogeny':
      return <PhylogenyForm props={props} onChange={onChange} tables={tables} />;
    case 'genomic_tracks':
      return (
        <GenomicTracksForm
          props={props}
          onChange={onChange}
          columns={columns}
          capabilities={capabilities}
          tools={context.manifest}
        />
      );
    case 'bioimage':
      return <BioimageForm props={props} onChange={onChange} capabilities={capabilities} store={store} />;
    default:
      return null;
  }
};
