import './panelAccents.css';
import './panelsPhone.css';
import React from 'react';
import { createPortal } from 'react-dom';
import { Drawer } from '@mantine/core';
import {
  ANALYSIS_PANEL_TOGGLE_EVENT,
  beginPanelResize,
  ChromeButton,
  dispatchPanelToggle,
  endPanelResize,
  getChromeStyle,
  Z_LAYERS,
} from 'depictio-react-core';
import { AI_ICON } from 'depictio-react-ai';
import PanelTitle from './PanelTitle';
import { ANALYSIS_PANEL_WIDTH_PX } from './GroupingHeaderControl';

/** The panel opens as wide as the Analysis panel and never narrower; the
 *  reader can drag its left edge wider (a team's stage flow lays out side by
 *  side from about 600px, the report reads better still). Pixels, so the apps
 *  pad their content column by exactly this much. */
export const AI_PANEL_WIDTH_PX = ANALYSIS_PANEL_WIDTH_PX;
export const AI_PANEL_MIN_WIDTH_PX = ANALYSIS_PANEL_WIDTH_PX;
const AI_PANEL_MAX_WIDTH_PX = 1200;
/** Share of the window the panel may take: past it the dashboard is gone. */
const MAX_WIDTH_FRACTION = 0.85;
const WIDTH_KEY = 'ai-panel-width';
/** Arrow-key step of the resize handle. */
const KEYBOARD_STEP_PX = 24;
const PANEL_Z = Z_LAYERS.mapPanel + 10;

const maxWidth = (): number =>
  Math.max(
    AI_PANEL_MIN_WIDTH_PX,
    Math.min(
      AI_PANEL_MAX_WIDTH_PX,
      Math.round((typeof window === 'undefined' ? 0 : window.innerWidth) * MAX_WIDTH_FRACTION),
    ),
  );
const clampWidth = (px: number): number =>
  Math.min(maxWidth(), Math.max(AI_PANEL_MIN_WIDTH_PX, Math.round(px)));

function readWidth(): number {
  try {
    const parsed = Number(localStorage.getItem(WIDTH_KEY));
    return Number.isFinite(parsed) && parsed > 0 ? clampWidth(parsed) : AI_PANEL_WIDTH_PX;
  } catch {
    return AI_PANEL_WIDTH_PX;
  }
}

/** The panel's width, remembered in this browser. A narrower window clamps it
 *  for now without forgetting the width that was chosen. */
export function useAIPanelWidth(): [number, (px: number) => void] {
  const [width, setWidth] = React.useState<number>(readWidth);
  const chosen = React.useRef(width);
  React.useEffect(() => {
    const onResize = () => setWidth(clampWidth(chosen.current));
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);
  const update = React.useCallback((px: number) => {
    const next = clampWidth(px);
    chosen.current = next;
    setWidth(next);
    try {
      localStorage.setItem(WIDTH_KEY, String(next));
    } catch {
      // storage off: the width lasts for this page
    }
  }, []);
  return [width, update];
}

/** Capped in vw like the Analysis panel, so a phone keeps a strip of dashboard. */
const panelWidth = (px: number) => `min(${px}px, 92vw)`;
/** Mantine's Drawer default, which the content column's padding matches. */
const PANEL_TRANSITION_MS = 250;

/**
 * Header home of "Ask the dashboard": a third occupant of the right edge,
 * beside Analysis and Metadata.
 *
 * Built like `GroupingHeaderControl` on purpose: the same header button, the
 * same docked non-modal drawer below the header, the same width announcement
 * to the grid (it shares the Analysis panel's event). The app opens one right
 * panel at a time. Like the Metadata panel, its left edge can be dragged: the
 * deep-check report and the stage flow use the room.
 */
const AIHeaderControl: React.FC<{
  opened: boolean;
  onOpenedChange: (opened: boolean) => void;
  /** Whether the app pads its content column for this panel (false on a phone). */
  pushesContent: boolean;
  /** The panel's width, and the app's way to change it (on release of a drag). */
  width: number;
  onWidthChange: (px: number) => void;
  children: React.ReactNode;
}> = ({ opened, onOpenedChange, pushesContent, width, onWidthChange, children }) => {
  const widthRef = React.useRef(width);
  widthRef.current = width;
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
      swingPx: widthRef.current,
      durationMs: PANEL_TRANSITION_MS,
    });
  }, [opened, pushesContent]);

  // ---- Resizing: drag the left edge, or use the arrow keys on it ---------------
  // The panel follows the pointer through local state, so the dashboard behind
  // is not re-rendered at every pointer move; the app learns the width once,
  // on release, and pads its content column then.
  const [live, setLive] = React.useState<number | null>(null);
  const shown = live ?? width;
  // The handle waits for the panel's slide-in, or it would sit in the air.
  const [settled, setSettled] = React.useState(false);
  // Where the panel's left edge is, measured: a chrome style may leave a margin
  // between the panel and the window, so the width alone does not say.
  const [edge, setEdge] = React.useState<number | null>(null);
  React.useLayoutEffect(() => {
    if (!opened || !settled) return;
    const measure = () => {
      const panel = document.querySelector('.dc-analysis-panel.dc-panel--ai');
      if (panel) setEdge(panel.getBoundingClientRect().left);
    };
    measure();
    window.addEventListener('resize', measure);
    return () => window.removeEventListener('resize', measure);
  }, [opened, settled, shown]);
  React.useEffect(() => {
    if (!opened) {
      setSettled(false);
      return;
    }
    const timer = setTimeout(() => setSettled(true), PANEL_TRANSITION_MS + 30);
    return () => clearTimeout(timer);
  }, [opened]);
  const endDragRef = React.useRef<(() => void) | null>(null);
  React.useEffect(() => () => endDragRef.current?.(), []);
  const beginResize = (event: React.PointerEvent<HTMLElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    endDragRef.current?.();
    const startX = event.clientX;
    const startWidth = widthRef.current;
    let latest = startWidth;
    const onMove = (e: PointerEvent) => {
      latest = clampWidth(startWidth + (startX - e.clientX));
      setLive(latest);
    };
    const endDrag = () => {
      endDragRef.current = null;
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', endDrag);
      window.removeEventListener('pointercancel', endDrag);
      document.body.style.userSelect = '';
      document.body.style.cursor = '';
      setLive(null);
      onWidthChange(latest);
      endPanelResize();
      // Plotly and the grids re-measure once the content column has settled.
      setTimeout(() => window.dispatchEvent(new Event('resize')), PANEL_TRANSITION_MS + 50);
    };
    endDragRef.current = endDrag;
    beginPanelResize();
    document.body.style.userSelect = 'none';
    document.body.style.cursor = 'col-resize';
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', endDrag);
    window.addEventListener('pointercancel', endDrag);
  };
  const nudge = (deltaPx: number) => {
    onWidthChange(widthRef.current + deltaPx);
    setTimeout(() => window.dispatchEvent(new Event('resize')), PANEL_TRANSITION_MS + 50);
  };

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
        size={panelWidth(shown)}
        classNames={{ content: 'dc-analysis-panel dc-panel--ai', inner: 'dc-analysis-panel-inner' }}
        padding="md"
        // Above the floating map card, like the other right panels.
        zIndex={PANEL_Z}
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
      {opened &&
        settled &&
        edge !== null &&
        createPortal(
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize the Ask AI panel"
            aria-valuenow={shown}
            aria-valuemin={AI_PANEL_MIN_WIDTH_PX}
            tabIndex={0}
            onPointerDown={beginResize}
            onKeyDown={(e) => {
              if (e.key === 'ArrowLeft') {
                e.preventDefault();
                nudge(KEYBOARD_STEP_PX);
              } else if (e.key === 'ArrowRight') {
                e.preventDefault();
                nudge(-KEYBOARD_STEP_PX);
              }
            }}
            data-testid="ai-panel-resizer"
            style={{
              position: 'fixed',
              top: getChromeStyle().layout.headerHeight,
              bottom: 0,
              left: edge - 5,
              width: 10,
              cursor: 'col-resize',
              touchAction: 'none',
              zIndex: PANEL_Z + 1,
              display: 'flex',
              justifyContent: 'center',
              alignItems: 'center',
            }}
          >
            {/* A short grip on a full-height hit area: a hairline the height of
                the window ran past the panel card's rounded corners. */}
            <div
              aria-hidden
              style={{
                width: 4,
                height: 48,
                borderRadius: 2,
                background: 'var(--mantine-color-default-border)',
              }}
            />
          </div>,
          document.body,
        )}
    </>
  );
};

export default AIHeaderControl;
