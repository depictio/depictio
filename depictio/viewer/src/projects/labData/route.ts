export const LAB_IMPORT_ROUTE = '/projects/import-lab-data';

export function isLabImportPath(pathname: string): boolean {
  return pathname.replace(/\/$/, '') === LAB_IMPORT_ROUTE;
}
