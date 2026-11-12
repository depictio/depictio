import React, { createContext, useContext, useMemo, useState } from 'react';

import type { FilterKey } from './tracePure';

interface FigureFilter {
  filter: FilterKey;
  /** Picking the filter that is already on switches it off. */
  toggle: (next: FilterKey) => void;
}

const FigureFilterContext = createContext<FigureFilter>({ filter: 'all', toggle: () => undefined });

/** The filter every tab's figure grid reads; the "how it works" strip sets it. */
export const FigureFilterProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [filter, setFilter] = useState<FilterKey>('all');
  const value = useMemo<FigureFilter>(
    () => ({ filter, toggle: (next) => setFilter((cur) => (cur === next ? 'all' : next)) }),
    [filter],
  );
  return <FigureFilterContext.Provider value={value}>{children}</FigureFilterContext.Provider>;
};

export const useFigureFilter = (): FigureFilter => useContext(FigureFilterContext);
