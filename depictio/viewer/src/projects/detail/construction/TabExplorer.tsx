import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Stack } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';

import { usePreviewStore, useTabStyles } from './ComponentPreview';
import { FigureDrawer } from './FigureDrawer';
import type { DrawerTarget } from './FigureDrawer';
import { TabMirror } from './TabMirror';
import { TabRail } from './TabRail';
import { defaultTab } from './traceModel';
import type { TabStory, TraceIndex } from './traceModel';

/** At least this wide, the side panel docks beside the mirror; under it, a drawer over the page. */
const DOCK_FROM = 1100;
/** Under this width the tab rail becomes a row above the mirror. */
const RAIL_ROW_BELOW = 620;

/**
 * The dashboard, mirrored: the tabs in a rail on the left (with their
 * dashboard icon and colour), the selected tab's figures in the middle (by section, framed by
 * origin) and, on a click, the figure's story in a side panel on the right.
 * `onOpen` opens the full-detail modal; `modalOpen` tells the panel it is up,
 * so Escape belongs to the modal.
 */
export const TabExplorer: React.FC<{
  stories: TabStory[];
  index: TraceIndex;
  onOpen: (tag: string) => void;
  modalOpen: boolean;
}> = ({ stories, index, onOpen, modalOpen }) => {
  const { ref, width } = useElementSize<HTMLDivElement>();
  const [tab, setTab] = useState<string | null>(() => defaultTab(stories));
  const [target, setTarget] = useState<DrawerTarget | null>(null);
  const store = usePreviewStore();
  const tabNames = useMemo(() => stories.map((s) => s.tab), [stories]);
  const styles = useTabStyles(store, tabNames);

  // The run can change under the page: fall back when the tab is gone.
  const story = stories.find((s) => s.tab === tab) ?? stories.find((s) => s.tab === defaultTab(stories));
  useEffect(() => {
    if (story && story.tab !== tab) setTab(story.tab);
  }, [story, tab]);

  const selectTab = useCallback((next: string) => {
    setTab(next);
    setTarget(null);
  }, []);
  const select = useCallback(
    (tag: string) =>
      setTarget((cur) => (cur?.kind === 'figure' && cur.tag === tag ? null : { kind: 'figure', tag })),
    [],
  );
  const openJev = useCallback(
    () => setTarget((cur) => (cur?.kind === 'jev' ? null : { kind: 'jev' })),
    [],
  );
  const close = useCallback(() => setTarget(null), []);

  // Unmeasured (first paint) counts as wide: nothing is open yet.
  const docked = width === 0 || width >= DOCK_FROM;
  const rowRail = width > 0 && width < RAIL_ROW_BELOW;
  if (!story) return null;

  return (
    <Stack gap="sm" data-testid="construction-tabs">
      <div
        ref={ref as React.RefObject<HTMLDivElement>}
        className="cn-explorer"
        data-docked={(docked && target !== null) || undefined}
        data-stacked={rowRail || undefined}
      >
        <TabRail
          stories={stories}
          selected={story.tab}
          onSelect={selectTab}
          horizontal={rowRail}
          styles={styles}
        />
        <TabMirror
          key={story.tab}
          story={story}
          index={index}
          tabStyle={styles.get(story.tab)}
          selectedTag={target?.kind === 'figure' ? target.tag : null}
          jevOpen={target?.kind === 'jev'}
          onSelect={select}
          onOpenJev={openJev}
        />
        <FigureDrawer
          open={target !== null}
          docked={docked}
          suspended={modalOpen}
          target={target ?? { kind: 'jev' }}
          story={story}
          index={index}
          onSelect={select}
          onOpenDetail={onOpen}
          onClose={close}
        />
      </div>
    </Stack>
  );
};
