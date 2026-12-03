/**
 * Catalog-preview app shell: hands off either to the Gallery (the catalogue
 * browser, which owns its own gallery↔detail switching) or straight to one
 * output's detail view. The CLI decides which via `initialOutputId` — `catalog
 * gallery` leaves it null and ships every tool, `catalog preview <id>` sets it
 * and ships one. Both embed the same payload schema, so this is the only place
 * that branches.
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { AdvancedVizConfigDraftProvider } from 'depictio-react-core';
import Gallery from './Gallery';
import Landing from './Landing';
import { useCatalogPaper } from './shared';
import OutputView from './OutputView';
import type { CatalogGlobal, OutputEntry } from './shared';

/** Read render_id from the URL hash (#render_id=...) — works inside an iframe
 *  without any backend-side injection, so no backend restart required. */
function readHashRenderId(): string | null {
  const m = window.location.hash.match(/[#&]render_id=([^&]*)/);
  return m ? decodeURIComponent(m[1]) : null;
}

/** Read the tile height the embedder wants the single render pinned to
 *  (#tile_h=204). Set by the builder's catalog picker for card renders, whose
 *  viewport is deliberately taller than the tile so the metric strip's tooltip
 *  has somewhere to go — an iframe clips it otherwise. Absent everywhere else,
 *  and the render then fills the viewport as before. */
function readHashTileHeight(): number | null {
  const m = window.location.hash.match(/[#&]tile_h=(\d+)/);
  if (!m) return null;
  const value = Number(m[1]);
  return Number.isFinite(value) && value > 0 ? value : null;
}

/** Read the selected output id from the URL hash (#output=...). */
function readHashOutputId(): string | null {
  const m = window.location.hash.match(/[#&]output=([^&]*)/);
  return m ? decodeURIComponent(m[1]) : null;
}

/** Read the tool id from the URL hash (#tool=...). */
function readHashToolId(): string | null {
  const m = window.location.hash.match(/[#&]tool=([^&]*)/);
  return m ? decodeURIComponent(m[1]) : null;
}

/** Set/clear one key of the hash, keeping every other param (render_id, tile_h…). */
function hashWith(key: string, value: string | null, drop: string[] = []): string {
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ''));
  for (const k of drop) params.delete(k);
  if (value) params.set(key, value);
  else params.delete(key);
  const h = params.toString();
  return `${window.location.pathname}${window.location.search}${h ? `#${h}` : ''}`;
}

/** Forward a Tier-2 control change to whoever embedded this preview.
 *
 * The preview runs in its own document inside an iframe, so the builder's
 * in-process draft context cannot reach across. Without this hop, a dot size or
 * palette tuned in the picker's own settings popover showed in the preview and
 * was then silently dropped by Add, which is precisely where the preview is
 * supposed to be telling the truth about what you are about to get.
 *
 * The message carries the render it belongs to so the embedder can ignore
 * anything that arrives after the selection has moved on, and it is posted to
 * this document's own origin, which is the embedder's too. */
function postConfigDraft(renderId: string | null) {
  return (componentIndex: string, patch: Record<string, unknown>) => {
    if (window.parent === window) return;
    window.parent.postMessage(
      { type: 'depictio:viz-config-draft', renderId, componentIndex, patch },
      window.location.origin,
    );
  };
}

/** Whether the URL names something to open (otherwise the site shows its front page). */
const hashNamesRoute = () => /[#&](output|tool|browse|type|category)(=|&|$)/.test(window.location.hash);

/** Component type to pre-filter the gallery on (#type=figure). */
function readHashType(): string | null {
  const m = window.location.hash.match(/[#&]type=([^&]*)/);
  return m ? decodeURIComponent(m[1]) : null;
}

/** Tool category to pre-filter the gallery on (#category=qc). */
function readHashCategory(): string | null {
  const m = window.location.hash.match(/[#&]category=([^&]*)/);
  return m ? decodeURIComponent(m[1]) : null;
}

const CatalogApp: React.FC<{ g: CatalogGlobal }> = ({ g }) => {
  const tools = g.tools || [];
  const { paper } = useCatalogPaper();
  const totalOutputs = useMemo(() => tools.reduce((n, t) => n + t.outputs.length, 0), [tools]);
  // `#tool=<id>` selects a tool: its first output opens and the gallery filters to it.
  const initialTool = useMemo(() => {
    const id = readHashToolId();
    return id && tools.some((t) => t.id === id) ? id : null;
  }, [tools]);
  const toolFirstOutput = (id: string | null): string | null =>
    (id && tools.find((t) => t.id === id)?.outputs[0]?.output.id) || null;
  const [selected, setSelected] = useState<string | null>(
    readHashOutputId() ?? g.initialOutputId ?? toolFirstOutput(initialTool),
  );
  // A tool opened from the front page filters the gallery as a #tool= link does.
  const [toolRoute, setToolRoute] = useState<string | null>(initialTool);
  const [typeRoute, setTypeRoute] = useState<string | null>(readHashType());
  const [categoryRoute, setCategoryRoute] = useState<string | null>(readHashCategory());

  // Hash takes priority over injected value (works without backend restart).
  const renderId = readHashRenderId() ?? g.initialRenderId ?? null;
  const tileHeight = readHashTileHeight();

  // The embedder paints the surface behind a pinned tile, so the document must
  // not paint one of its own: an opaque page would draw a slab across the
  // headroom the tile's tooltips need. `html` is the one that matters —
  // Mantine's reset leaves `body` transparent and colours the root element.
  useEffect(() => {
    if (tileHeight === null) return;
    const root = document.documentElement;
    const previous = { html: root.style.background, body: document.body.style.background };
    root.style.background = 'transparent';
    document.body.style.background = 'transparent';
    return () => {
      root.style.background = previous.html;
      document.body.style.background = previous.body;
    };
  }, [tileHeight]);

  // Drive gallery↔detail through the History API so the browser back/forward
  // buttons navigate (and #output=<id> deep-links a detail view).
  const navigate = useCallback((id: string | null) => {
    setSelected(id);
    window.history.pushState(
      { outputId: id },
      '',
      hashWith('output', id ? id : null, ['tool']),
    );
  }, []);

  // The front page: the site only (a single-file gallery and the editor's
  // picker open on the list), in Paper, when the URL names nothing to open.
  const pinnedRender = renderId !== null || tileHeight !== null;
  const siteFront = Boolean(g.lazyOutputs) && paper && !pinnedRender && !g.initialOutputId;
  const [landing, setLanding] = useState<boolean>(siteFront && !hashNamesRoute());

  const leaveLanding = useCallback((hash: string) => {
    setLanding(false);
    window.history.pushState(null, '', `${window.location.pathname}${window.location.search}${hash}`);
  }, []);
  // "Tools" in the bar: the tool list, with nothing open and no tool, type or
  // category route left in the state or the URL. `#browse` names the route so a
  // forward step back to it lands here, not on the front page.
  const showToolList = useCallback(() => {
    setLanding(false);
    setSelected(null);
    setToolRoute(null);
    setTypeRoute(null);
    setCategoryRoute(null);
    const next = hashWith('browse', '1', ['output', 'tool', 'type', 'category']);
    if (next !== `${window.location.pathname}${window.location.search}${window.location.hash}`) {
      window.history.pushState({ outputId: null }, '', next);
    }
  }, []);
  const goHome = useCallback(() => {
    setLanding(true);
    setSelected(null);
    setToolRoute(null);
    setTypeRoute(null);
    setCategoryRoute(null);
    window.history.pushState(null, '', `${window.location.pathname}${window.location.search}`);
  }, []);

  useEffect(() => {
    const onPop = (e: PopStateEvent) => {
      const id =
        (e.state?.outputId as string | null | undefined) ??
        readHashOutputId() ??
        toolFirstOutput(readHashToolId());
      setSelected(id ?? null);
      setLanding(siteFront && !hashNamesRoute());
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, [siteFront]);

  const draftSink = useMemo(() => postConfigDraft(renderId), [renderId]);

  const entry: OutputEntry | undefined = useMemo(() => {
    if (!selected) return undefined;
    for (const t of tools) {
      const found = t.outputs.find((o) => o.output.id === selected);
      if (found) return found;
    }
    return undefined;
  }, [selected, tools]);

  // Two embedder-driven paths keep going straight to the detail, because in both
  // the catalogue around it would be noise: a pinned single render (the builder's
  // picker iframes one tile) and `catalog preview <id>`, whose payload carries
  // exactly one output. Everything else lands in the browser, which owns the
  // selection from here on — its default view shows the catalogue and the opened
  // output side by side, so handing it `selected` is what keeps #output= deep
  // links and the back button working.
  const pinned = pinnedRender;
  const body = landing ? (
    <Landing
      tools={tools}
      onBrowse={() => leaveLanding('#browse')}
      onBrowseType={(type) => {
        setTypeRoute(type);
        leaveLanding(`#type=${encodeURIComponent(type)}`);
      }}
      onBrowseCategory={(c) => {
        setCategoryRoute(c);
        leaveLanding(`#category=${encodeURIComponent(c)}`);
      }}
      onOpenOutput={(id) => {
        setSelected(id);
        leaveLanding(`#output=${encodeURIComponent(id)}`);
      }}
      onOpenTool={(id) => {
        setToolRoute(id);
        setSelected(toolFirstOutput(id));
        leaveLanding(`#tool=${encodeURIComponent(id)}`);
      }}
    />
  ) : entry && (pinned || totalOutputs <= 1) ? (
      <OutputView
        entry={entry}
        onBack={totalOutputs > 1 ? () => navigate(null) : undefined}
        theme={g.theme}
        renderId={renderId}
        tileHeight={tileHeight}
      />
    ) : (
      <Gallery
        tools={tools}
        selected={selected}
        onOpen={navigate}
        theme={g.theme}
        initialToolFilter={toolRoute ? [toolRoute] : undefined}
        onHome={siteFront ? goHome : undefined}
        onShowTools={showToolList}
        initialTypeFilter={typeRoute ? [typeRoute] : undefined}
        initialCategoryFilter={categoryRoute ? [categoryRoute] : undefined}
        key={`${typeRoute ?? 'all'}|${categoryRoute ?? 'all'}`}
      />
    );

  return (
    <AdvancedVizConfigDraftProvider value={draftSink}>{body}</AdvancedVizConfigDraftProvider>
  );
};

export default CatalogApp;
