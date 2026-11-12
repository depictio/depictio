import './panelAccents.css';
import './panelsPhone.css';
import React from 'react';
import { Drawer } from '@mantine/core';
import {
  ANALYSIS_PANEL_TOGGLE_EVENT,
  ChromeButton,
  dispatchPanelToggle,
  getChromeStyle,
  Z_LAYERS,
} from 'depictio-react-core';
import { AI_ICON } from 'depictio-react-ai';
import PanelTitle from './PanelTitle';
import { ANALYSIS_PANEL_WIDTH_PX } from './GroupingHeaderControl';

/** Capped in vw like the Analysis panel, so a phone keeps a strip of dashboard. */
const PANEL_WIDTH = `min(${ANALYSIS_PANEL_WIDTH_PX}px, 92vw)`;
/** Mantine's Drawer default, which the content column's padding matches. */
const PANEL_TRANSITION_MS = 250;

/**
 * Header home of "Ask the dashboard": a third occupant of the right edge,
 * beside Analysis and Metadata.
 *
 * Built like `GroupingHeaderControl` on purpose: the same header button, the
 * same docked non-modal drawer below the header, the same width announcement
 * to the grid (it is as wide as the Analysis panel, so it shares that event).
 * The app opens one right panel at a time.
 */
const AIHeaderControl: React.FC<{
  opened: boolean;
  onOpenedChange: (opened: boolean) => void;
  /** Whether the app pads its content column for this panel (false on a phone). */
  pushesContent: boolean;
  children: React.ReactNode;
}> = ({ opened, onOpenedChange, pushesContent, children }) => {
  // Announce only real toggles: the grid applies the swing as a delta on the
  // width it measures at that moment.
  const announced = React.useRef(false);
  React.useEffect(() => {
    if (!announced.current) {
      announced.current = true;
      return;
    }
    if (!pushesContent) return;
    dispatchPanelToggle(ANALYSIS_PANEL_TOGGLE_EVENT, {
      willBeOpen: opened,
      swingPx: ANALYSIS_PANEL_WIDTH_PX,
      durationMs: PANEL_TRANSITION_MS,
    });
  }, [opened, pushesContent]);

  return (
    <>
      <ChromeButton
        role="toggle"
        collapse
        active={opened}
        icon="ai"
        label="Ask AI"
        tooltip="Ask the dashboard a question, or run a team of agents on it"
        aria-pressed={opened}
        className="dc-dock--ai"
        data-testid="ai-button"
        onClick={() => onOpenedChange(!opened)}
      />
      <Drawer
        opened={opened}
        onClose={() => onOpenedChange(false)}
        position="right"
        // Kept mounted: a streaming answer or a running team must outlive a
        // close of the panel.
        keepMounted
        size={PANEL_WIDTH}
        classNames={{ content: 'dc-analysis-panel dc-panel--ai', inner: 'dc-analysis-panel-inner' }}
        padding="md"
        // Above the floating map card, like the other right panels.
        zIndex={Z_LAYERS.mapPanel + 10}
        // A dock, not a modal: the dashboard stays live while the answer streams.
        withOverlay={false}
        trapFocus={false}
        lockScroll={false}
        closeOnClickOutside={false}
        shadow="xl"
        styles={{ inner: { top: getChromeStyle().layout.headerHeight } }}
        title={
          <PanelTitle
            icon={AI_ICON}
            title="Ask the dashboard"
            subtitle="Questions, proposed changes and agent teams"
          />
        }
        data-testid="ai-panel"
      >
        {children}
      </Drawer>
    </>
  );
};

export default AIHeaderControl;
