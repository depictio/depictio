import type { LabDataset, LabFile } from 'depictio-react-core';

/** A column of the file table besides the file itself. */
export interface FileColumn {
  name: string;
  /** What is searched and shown; sorted on too, unless `rank` says otherwise. */
  text: (file: LabFile) => string;
  rank?: (file: LabFile) => number;
  right?: boolean;
  date?: boolean;
  /** Identifiers of the platform, to copy. */
  ids?: (file: LabFile) => string[];
}

export interface FileSort {
  name: string;
  down: boolean;
}

/** The columns that hold something for these files: the file's own, then what
 *  is said of its datasets, in the order the platform says it. */
export function fileColumns(files: LabFile[], datasets: LabDataset[]): FileColumn[] {
  const said = new Map(
    datasets.map((set) => [set.id, new Map(set.details.map(({ name, value }) => [name, value]))]),
  );
  const used = new Set(files.flatMap((file) => file.dataset_ids));
  const names = new Set<string>();
  for (const id of used) for (const name of said.get(id)?.keys() ?? []) names.add(name);

  const own: FileColumn[] = [
    { name: 'Dataset', text: (file) => file.datasets.join(', ') },
    idColumn('Dataset ID', (file) => file.dataset_ids),
    ...[...names].map((name) => {
      const values = (file: LabFile) => {
        const found = file.dataset_ids.map((id) => said.get(id)?.get(name) ?? '');
        return [...new Set(found.filter(Boolean))];
      };
      if (LINKED_IDS.has(name)) return idColumn(name, (file) => values(file).flatMap((text) => text.split(', ')));
      return {
        name: OWN.has(name) ? `${name} (dataset)` : name,
        date: name === 'Created',
        text: (file: LabFile) => values(file).join(', '),
      };
    }),
    idColumn('File ID', (file) => [file.id]),
    { name: 'Format', text: (file) => file.format },
    { name: 'Modified', text: (file) => file.modified, date: true },
    { name: 'Size', text: () => '', rank: (file) => file.size ?? -1, right: true },
  ];
  return own.filter((column) => column.rank || files.some((file) => column.text(file)));
}

function idColumn(name: string, ids: (file: LabFile) => string[]): FileColumn {
  return { name, ids, text: (file) => ids(file).join(', ') };
}

/** What a dataset says of the ids of its sample and its assay. */
const LINKED_IDS = new Set(['Sample ID', 'Assay ID']);

/** Names an annotation cannot take over. */
const OWN = new Set(['File', 'Dataset', 'Dataset ID', 'File ID', 'Format', 'Modified', 'Size']);

export function sortFiles(files: LabFile[], columns: FileColumn[], sort: FileSort | null): LabFile[] {
  if (!sort) return files;
  const column = columns.find((entry) => entry.name === sort.name);
  const text = column?.text ?? ((file: LabFile) => file.path);
  const compare = (a: LabFile, b: LabFile) =>
    column?.rank
      ? column.rank(a) - column.rank(b)
      : text(a).localeCompare(text(b), undefined, { numeric: true });
  return [...files].sort((a, b) => (sort.down ? -compare(a, b) : compare(a, b)));
}
