import React, { createContext, useContext } from 'react';

/**
 * Contexts the dispatch publishes for the frame: the region echo shown under
 * the tile's title. The echo rules themselves (the strings) live in
 * `controlsPlacement.ts` so the node-environment vitest can cover them without
 * React or Mantine. Re-exported here so a caller only needs one import.
 */
export * from './controlsPlacement';

/**
 * Kept so the apps that still wrap the dashboard in it keep compiling. The
 * tile's settings are always the chips and panel of the frame now, so the
 * dashboard-level placement it used to carry is read by nothing.
 */
export const AdvancedVizPlacementDefaultProvider: React.FC<{
  /** Ignored: the dashboard-level controls placement no longer applies. */
  value?: unknown;
  children: React.ReactNode;
}> = ({ children }) => <>{children}</>;

/** Region echo published by the dispatch, which is the only place that sees
 *  the dashboard's filters. Null when no region filter reached the tile. */
export const AdvancedVizRegionEchoContext = createContext<string | null>(null);

export function useRegionEcho(): string | null {
  return useContext(AdvancedVizRegionEchoContext);
}
