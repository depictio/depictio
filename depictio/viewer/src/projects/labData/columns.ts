import type { LabDataset, LabFile } from 'depictio-react-core';

/** A column of the file table besides the file itself. */
export interface FileColumn {
  name: string;
  /** What is searched and shown; sorted on too, unless `rank` says otherwise. */
  text: (file: LabFile) => string;
  rank?: (file: LabFile) => number;
  right?: boolean;
  date?: boolean;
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
    ...[...names].map((name) => ({
      name: OWN.has(name) ? `${name} (dataset)` : name,
      date: name === 'Created',
      text: (file: LabFile) => {
        const values = file.dataset_ids.map((id) => said.get(id)?.get(name) ?? '');
        return [...new Set(values.filter(Boolean))].join(', ');
      },
    })),
    { name: 'Format', text: (file) => file.format },
    { name: 'Modified', text: (file) => file.modified, date: true },
    { name: 'Size', text: () => '', rank: (file) => file.size ?? -1, right: true },
  ];
  return own.filter((column) => column.rank || files.some((file) => column.text(file)));
}

/** Names an annotation cannot take over. */
const OWN = new Set(['File', 'Dataset', 'Format', 'Modified', 'Size']);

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
