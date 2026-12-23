/** What follows the first dot of a file name: `.txt.raw.gz`, `.info_raw`. */
export function fileKind(path: string): string {
  const name = path.slice(path.lastIndexOf('/') + 1);
  const dot = name.indexOf('.', 1);
  return dot < 0 ? 'no extension' : name.slice(dot);
}
