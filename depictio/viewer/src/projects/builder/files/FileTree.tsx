/**
 * The data root as a tree, read one folder at a time (`POST
 * /projects/builder/tree`) as folders open. A click on a file previews it and
 * starts a collection from it; its checkbox adds it as another example of the
 * same collection, which generalises the suggested pattern. The checkbox is
 * checked (in the accent colour) for every file the collection reads: the
 * examples, and the files the scan matches; clicking a matched one adds it as
 * an example, clicking an example removes it (the first stays).
 *
 * A `*.zarr` folder is a store: one leaf, never opened, picked like a file.
 *
 * Two highlights: the files the collection being edited or opened matches
 * (live, a tinted row with a bar, its folders opened and counted, the tree
 * scrolled to the first) and the files any collection reads, the template's
 * included (a lighter tint, the collection named on hover). Rows never
 * truncate: long names scroll sideways.
 *
 * "Show matched files" (`showMatches`) opens every folder holding a file some
 * collection reads, from the matches the collections already carry (no
 * listing beyond those folders) and names the collection on each file; off,
 * the tree is back to the folders the reader opened. `revealRequest` scrolls
 * to one file (a click on a collection of the sidebar).
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActionIcon,
  Badge,
  Box,
  Checkbox,
  Group,
  Loader,
  Text,
  Tooltip,
  UnstyledButton,
} from '@mantine/core';
import { Icon } from '@iconify/react';

import { apiErrorCode, builderTree, useBrandAccents } from 'depictio-react-core';
import type { BuilderRootSpec, BuilderTreeEntry, BuilderTreeListing } from 'depictio-react-core';

import { fileSize } from '../../fromRun/fileSize';
import { ancestorFolders } from '../paths';

/** What a picked entry is: a file, or a store (a `*.zarr` folder). */
export type TreePickKind = 'file' | 'store';

type FolderState =
  | { status: 'loading' }
  | { status: 'error'; error: string; code: string | null }
  | { status: 'ready'; listing: BuilderTreeListing };

interface FileTreeProps {
  root: BuilderRootSpec;
  /** Bumped to read every open folder again. */
  refreshKey: number;
  activeFile: string | null;
  picked: Set<string>;
  /** Files the collection being edited matches. */
  matched: Set<string>;
  /** File → tag of the saved collection that claimed it. */
  claimed: Map<string, string>;
  onActivate: (path: string, kind: TreePickKind) => void;
  onTogglePick: (path: string, kind: TreePickKind) => void;
  /** A refusal the page can act on (a private bucket's details). */
  onError?: (code: string | null) => void;
  /** Open the folders of every file a collection reads, and tag those files. */
  showMatches?: boolean;
  /** Scroll to this file (its folders open); a new nonce asks again. */
  revealRequest?: { path: string; nonce: number } | null;
  /** Show what the default ignore list leaves out (greyed); else it is folded away. */
  showIgnored?: boolean;
  /** Fold every folder (`collapse`), or open the folders of the files collections read
   *  (`expand-matched`); a new nonce asks again. */
  command?: { kind: 'collapse' | 'expand-matched'; nonce: number } | null;
}

/** Above this many matched files, their folders are counted but not opened:
 *  a scan over hundreds of runs would unfold the whole tree. */
const MAX_FOLDERS_OPENED = 30;
/** "Show matched files" opens at most this many folders (parents first). */
const MAX_MATCH_FOLDERS = 150;
const NO_FOLDERS: ReadonlySet<string> = new Set();

// A row is as wide as the tree: a long name is cut with an ellipsis (its full
// path on hover) so the tag and size badges after it are never cut.
const ROW: React.CSSProperties = { minWidth: 0, width: '100%' };
const CUT: React.CSSProperties = { minWidth: 0, overflow: 'hidden' };
const KEEP: React.CSSProperties = { flexShrink: 0, whiteSpace: 'nowrap' };
const NOWRAP: React.CSSProperties = { whiteSpace: 'nowrap' };

export const FileTree: React.FC<FileTreeProps> = ({
  root,
  refreshKey,
  activeFile,
  picked,
  matched,
  claimed,
  onActivate,
  onTogglePick,
  onError,
  showMatches = false,
  revealRequest = null,
  showIgnored = false,
  command = null,
}) => {
  const accent = useBrandAccents();
  const container = useRef<HTMLDivElement | null>(null);
  const [folders, setFolders] = useState<Record<string, FolderState>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  /** Folders "Show matched files" opened that the reader closed again. */
  const [closedMatches, setClosedMatches] = useState<Set<string>>(new Set());
  const controllers = useRef<Map<string, AbortController>>(new Map());
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  // Read through a ref: a re-render handing a new but equal root object must
  // not read the whole tree again (the effect below keys on `rootKey`).
  const rootRef = useRef(root);
  rootRef.current = root;

  const load = useCallback(
    (path: string) => {
      controllers.current.get(path)?.abort();
      const controller = new AbortController();
      controllers.current.set(path, controller);
      setFolders((prev) => ({ ...prev, [path]: { status: 'loading' } }));
      builderTree(rootRef.current, path, { signal: controller.signal })
        .then((listing) => {
          if (controller.signal.aborted) return;
          setFolders((prev) => ({ ...prev, [path]: { status: 'ready', listing } }));
        })
        .catch((err: Error) => {
          if (controller.signal.aborted) return;
          const code = apiErrorCode(err);
          setFolders((prev) => ({
            ...prev,
            [path]: { status: 'error', error: err.message || 'This folder could not be read.', code },
          }));
          if (path === '') onErrorRef.current?.(code);
        });
    },
    [],
  );

  // A new root starts a fresh tree; a refresh reads the open folders again.
  const expandedRef = useRef(expanded);
  expandedRef.current = expanded;
  // In memory only: new connection details read the tree again.
  const rootKey = `${root.data_root}\n${JSON.stringify(root.storage ?? null)}`;
  const lastRootKey = useRef<string | null>(null);
  useEffect(() => {
    const sameRoot = lastRootKey.current === rootKey;
    lastRootKey.current = rootKey;
    controllers.current.forEach((c) => c.abort());
    controllers.current.clear();
    if (!sameRoot) {
      setFolders({});
      setExpanded(new Set());
      load('');
      return;
    }
    load('');
    new Set([...expandedRef.current, ...matchFoldersRef.current]).forEach((path) => load(path));
  }, [rootKey, refreshKey, load]);

  useEffect(
    () => () => {
      controllers.current.forEach((c) => c.abort());
    },
    [],
  );

  const foldersRef = useRef(folders);
  foldersRef.current = folders;
  /** Open the folders not yet open, reading those not yet read. */
  const reveal = useCallback(
    (paths: string[]) => {
      const missing = paths.filter((f) => !expandedRef.current.has(f));
      if (!missing.length) return;
      setExpanded((prev) => new Set([...prev, ...missing]));
      for (const f of missing) {
        if (!foldersRef.current[f]) load(f);
      }
    },
    [load],
  );

  // The folders above every file a collection reads, while "Show matched
  // files" is on: open on top of what the reader opened, never stored in it, so
  // turning it off folds them back.
  const matchFolders = useMemo<ReadonlySet<string>>(() => {
    if (!showMatches || claimed.size === 0) return NO_FOLDERS;
    const all = new Set<string>();
    claimed.forEach((_tag, file) => ancestorFolders(file).forEach((a) => all.add(a)));
    // Sorted, a folder comes before what it holds: a cut keeps whole branches.
    return new Set([...all].sort().slice(0, MAX_MATCH_FOLDERS));
  }, [showMatches, claimed]);
  const matchFoldersRef = useRef(matchFolders);
  matchFoldersRef.current = matchFolders;
  const isOpen = (path: string) =>
    expanded.has(path) || (matchFolders.has(path) && !closedMatches.has(path));
  useEffect(() => {
    setClosedMatches(new Set());
  }, [showMatches]);
  // Only the folders above matched files are read, none else.
  useEffect(() => {
    matchFolders.forEach((f) => {
      if (!foldersRef.current[f]) load(f);
    });
  }, [matchFolders, load]);

  // The header's "Collapse all" / "Expand matched".
  const commandNonce = command?.nonce ?? null;
  useEffect(() => {
    if (!command) return;
    if (command.kind === 'collapse') {
      setExpanded(new Set());
      setClosedMatches(new Set());
      return;
    }
    setClosedMatches(new Set());
    const wanted = new Set<string>();
    claimed.forEach((_tag, file) => ancestorFolders(file).forEach((a) => wanted.add(a)));
    reveal([...wanted].sort().slice(0, MAX_MATCH_FOLDERS));
    // A new request is a new nonce.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [commandNonce]);

  // A file opened from elsewhere (a saved collection) shows in the tree.
  useEffect(() => {
    if (activeFile) reveal(ancestorFolders(activeFile));
  }, [activeFile, reveal]);

  // The files the collection matches show in the tree, wherever they are:
  // their folders open, unless that would unfold too much.
  useEffect(() => {
    if (matched.size === 0) return;
    const wanted = new Set<string>();
    matched.forEach((f) => ancestorFolders(f).forEach((a) => wanted.add(a)));
    if (wanted.size > MAX_FOLDERS_OPENED) return;
    reveal([...wanted]);
  }, [matched, reveal]);

  // Then the tree goes to them: the first one is scrolled into view once its
  // folder is read (folders load one request at a time, so it is looked for
  // a few times). Once per set of files, so browsing afterwards is free.
  const matchedKey = [...matched].sort().join('\n');
  useEffect(() => {
    if (!matchedKey) return;
    let tries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const go = () => {
      const row = container.current?.querySelector<HTMLElement>('[data-matched="true"]');
      if (row) {
        row.scrollIntoView({ block: 'center', behavior: 'smooth' });
        return;
      }
      tries += 1;
      if (tries < 20) timer = setTimeout(go, 150);
    };
    timer = setTimeout(go, 50);
    return () => clearTimeout(timer);
  }, [matchedKey]);

  /** Scroll to the first row `find` accepts, once its folder is read (folders
   *  load one request at a time, so it is looked for a few times). */
  const scrollToRow = useCallback((find: (row: HTMLElement) => boolean) => {
    let tries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const go = () => {
      const rows = container.current?.querySelectorAll<HTMLElement>('[data-kind="file"],[data-kind="store"]');
      const row = rows && [...rows].find(find);
      if (row) {
        row.scrollIntoView({ block: 'center', behavior: 'smooth' });
        return;
      }
      tries += 1;
      if (tries < 20) timer = setTimeout(go, 150);
    };
    timer = setTimeout(go, 50);
    return () => clearTimeout(timer);
  }, []);

  // A click on a collection of the sidebar: its file is shown.
  const revealNonce = revealRequest?.nonce ?? null;
  useEffect(() => {
    if (!revealRequest) return undefined;
    reveal(ancestorFolders(revealRequest.path));
    const path = revealRequest.path;
    return scrollToRow((row) => row.dataset.path === path);
    // A new request is a new nonce.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [revealNonce]);

  // "Show matched files" turned on (or a first collection made it default):
  // the tree goes to the first file a collection reads.
  const shown = useRef(showMatches);
  useEffect(() => {
    const wasShown = shown.current;
    shown.current = showMatches;
    if (!showMatches || wasShown) return undefined;
    return scrollToRow((row) => row.dataset.claimedTag !== undefined);
  }, [showMatches, scrollToRow]);

  /** Files a collection reads (and, with the switch on, the matched ones) under a folder. */
  const matchedUnder = (folder: string): number => {
    let n = 0;
    const prefix = `${folder}/`;
    matched.forEach((f) => {
      if (f.startsWith(prefix)) n += 1;
    });
    if (showMatches) {
      claimed.forEach((_tag, f) => {
        if (f.startsWith(prefix) && !matched.has(f)) n += 1;
      });
    }
    return n;
  };

  const toggle = useCallback(
    (path: string) => {
      const open = expandedRef.current.has(path) || (matchFolders.has(path) && !closedMatches.has(path));
      setExpanded((prev) => {
        const next = new Set(prev);
        if (open) next.delete(path);
        else next.add(path);
        return next;
      });
      setClosedMatches((prev) => {
        const next = new Set(prev);
        if (open) next.add(path);
        else next.delete(path);
        return next;
      });
      if (!open && (!folders[path] || folders[path].status === 'error')) load(path);
    },
    [folders, load, matchFolders, closedMatches],
  );

  const renderFolder = (path: string, depth: number): React.ReactNode => {
    const folder = folders[path];
    if (!folder || folder.status === 'loading') {
      return (
        <Group gap={6} py={2} style={{ paddingLeft: depth * 10 + 6 }} wrap="nowrap">
          <Loader size={10} />
          <Text size="xs" c="dimmed">
            Reading...
          </Text>
        </Group>
      );
    }
    if (folder.status === 'error') {
      return (
        <Group gap={6} py={2} style={{ paddingLeft: depth * 10 + 6 }} wrap="nowrap">
          <Icon icon="mdi:alert-circle-outline" width={14} color="var(--mantine-color-red-6)" />
          <Text size="xs" c="red" style={NOWRAP}>
            {folder.error}
          </Text>
          <ActionIcon size="xs" variant="subtle" color="gray" onClick={() => load(path)} aria-label="Try again">
            <Icon icon="mdi:refresh" width={12} />
          </ActionIcon>
        </Group>
      );
    }
    const { truncated } = folder.listing;
    // The ignore list folds away unless asked for; a file in use stays.
    const entries = folder.listing.entries.filter(
      (e) =>
        showIgnored ||
        !e.ignored ||
        e.path === activeFile ||
        picked.has(e.path) ||
        claimed.has(e.path) ||
        matchedUnder(e.path) > 0,
    );
    const hiddenCount = folder.listing.entries.length - entries.length;
    if (entries.length === 0 && hiddenCount === 0) {
      return (
        <Text size="xs" c="dimmed" py={2} style={{ paddingLeft: depth * 10 + 6 }}>
          Empty folder
        </Text>
      );
    }
    return (
      <>
        {entries.map((entry) =>
          entry.is_dir && !entry.store ? (
            <Box key={entry.path} style={entry.ignored ? { opacity: 0.5 } : undefined} data-ignored={entry.ignored ? 'true' : undefined}>
              <DirRow
                entry={entry}
                depth={depth}
                open={isOpen(entry.path)}
                matchedCount={matchedUnder(entry.path)}
                accent={accent.secondary}
                onToggle={toggle}
              />
              {isOpen(entry.path) && renderFolder(entry.path, depth + 1)}
            </Box>
          ) : (
            <FileRow
              key={entry.path}
              entry={entry}
              depth={depth}
              active={entry.path === activeFile}
              picked={picked.has(entry.path)}
              matched={matched.has(entry.path)}
              tag={claimed.get(entry.path) ?? null}
              showTag={showMatches}
              accent={accent.secondary}
              onActivate={onActivate}
              onTogglePick={onTogglePick}
            />
          ),
        )}
        {hiddenCount > 0 && (
          <Text
            size="xs"
            c="dimmed"
            fs="italic"
            py={2}
            style={{ paddingLeft: depth * 10 + 6, ...NOWRAP }}
            data-testid="builder-tree-ignored-note"
          >
            {hiddenCount} ignored (pipeline_info, logs, reports...)
          </Text>
        )}
        {truncated && (
          <Text size="xs" c="dimmed" fs="italic" py={2} style={{ paddingLeft: depth * 10 + 6 }}>
            More entries than the server lists.
          </Text>
        )}
      </>
    );
  };

  return (
    <Box ref={container} p="xs" style={{ width: '100%', minWidth: 0 }} data-testid="builder-file-tree">
      {renderFolder('', 0)}
    </Box>
  );
};

const DirRow: React.FC<{
  entry: BuilderTreeEntry;
  depth: number;
  open: boolean;
  /** Files of the collection being edited under this folder. */
  matchedCount: number;
  accent: string;
  onToggle: (path: string) => void;
}> = ({ entry, depth, open, matchedCount, accent, onToggle }) => (
  <UnstyledButton
    onClick={() => onToggle(entry.path)}
    style={{ display: 'block', padding: '2px 0', paddingLeft: depth * 10, ...ROW }}
    title={entry.name}
    aria-expanded={open}
    data-testid="builder-tree-item"
    data-kind="dir"
    data-path={entry.path}
  >
    <Group gap={4} wrap="nowrap" style={{ minWidth: 0 }}>
      <Icon icon={open ? 'mdi:chevron-down' : 'mdi:chevron-right'} width={14} style={KEEP} />
      <Icon icon={open ? 'mdi:folder-open-outline' : 'mdi:folder-outline'} width={14} color="var(--mantine-color-yellow-6)" style={KEEP} />
      <Text size="sm" truncate style={{ minWidth: 0 }}>
        {entry.name}
      </Text>
      {matchedCount > 0 && (
        // Light: a dot and a count; the full badge is for the matched file rows.
        <Tooltip
          label={`${matchedCount} matched file${matchedCount === 1 ? '' : 's'} below`}
          withArrow
          openDelay={300}
        >
          <Group gap={3} wrap="nowrap" style={KEEP} data-testid="builder-tree-dir-matched">
            <Box
              style={{
                width: 6,
                height: 6,
                borderRadius: '50%',
                background: `var(--mantine-color-${accent}-6)`,
              }}
            />
            <Text size="xs" c="dimmed" style={KEEP}>
              {matchedCount}
            </Text>
          </Group>
        </Tooltip>
      )}
    </Group>
  </UnstyledButton>
);

const FileRow: React.FC<{
  entry: BuilderTreeEntry;
  depth: number;
  active: boolean;
  picked: boolean;
  matched: boolean;
  tag: string | null;
  /** Name the collection on the row. */
  showTag: boolean;
  accent: string;
  onActivate: (path: string, kind: TreePickKind) => void;
  onTogglePick: (path: string, kind: TreePickKind) => void;
}> = ({ entry, depth, active, picked, matched, tag, showTag, accent, onActivate, onTogglePick }) => {
  const kind: TreePickKind = entry.store ? 'store' : 'file';
  const pickLabel =
    matched && !picked
      ? 'Matched by the scan. Click to also use it as an example'
      : 'Another example of the same collection';
  const size = kind === 'store' ? null : fileSize(entry.size);
  const ignored = Boolean(entry.ignored);
  let icon = 'mdi:file-outline';
  if (kind === 'store') icon = 'mdi:cube-outline';
  if (tag) icon = 'mdi:database-check';
  let background: string | undefined;
  if (matched) background = `var(--mantine-color-${accent}-light)`;
  else if (tag) background = `color-mix(in srgb, var(--mantine-color-${accent}-light) 45%, transparent)`;
  else if (active) background = 'var(--mantine-color-default-hover)';
  let bar = 'transparent';
  if (matched) bar = `var(--mantine-color-${accent}-5)`;
  else if (tag) bar = `var(--mantine-color-${accent}-2)`;
  return (
    <Group
      gap={6}
      wrap="nowrap"
      style={{
        ...ROW,
        paddingLeft: depth * 10 + 4,
        paddingTop: 2,
        paddingBottom: 2,
        borderRadius: 4,
        // The border is always reserved so the text never shifts.
        borderLeft: `2px solid ${bar}`,
        background,
        opacity: ignored && !active && !picked && !tag ? 0.5 : undefined,
      }}
      data-ignored={ignored ? 'true' : undefined}
      data-testid="builder-tree-item"
      data-kind={kind}
      data-path={entry.path}
      data-active={active || undefined}
      data-matched={matched || undefined}
      data-picked={picked || undefined}
      data-claimed-tag={tag ?? undefined}
    >
      <Tooltip label={pickLabel} withArrow openDelay={500}>
        <Checkbox
          size="xs"
          // Checked for every file the collection reads: the ones the reader
          // ticked as examples, and the ones the scan matches (green, as the row).
          checked={picked || matched}
          color={accent}
          onChange={() => onTogglePick(entry.path, kind)}
          aria-label={`Use ${entry.name} as an example`}
          data-testid="builder-tree-pick"
        />
      </Tooltip>
      <Tooltip label={`Read by “${tag}”`} withArrow openDelay={300} disabled={!tag}>
      <UnstyledButton
        onClick={() => onActivate(entry.path, kind)}
        style={{ ...CUT, flex: 1 }}
        title={entry.name}
        data-testid="builder-tree-file"
      >
        <Group gap={4} wrap="nowrap" style={{ minWidth: 0 }}>
          <Icon
            icon={matched && !tag ? 'mdi:file-check-outline' : icon}
            width={14}
            color={tag || matched ? `var(--mantine-color-${accent}-6)` : 'var(--mantine-color-dimmed)'}
            style={KEEP}
          />
          <Text
            size="sm"
            fw={active || matched ? 600 : undefined}
            c={matched ? `${accent}.7` : tag ? `${accent}.6` : undefined}
            truncate
            style={{ minWidth: 0 }}
          >
            {entry.name}
          </Text>
          {size && (
            <Text size="xs" c="dimmed" style={KEEP}>
              {size}
            </Text>
          )}
          {kind === 'store' && (
            <Badge size="xs" variant="light" color="gray" radius="sm" tt="none" style={{ flexShrink: 0 }}>
              store
            </Badge>
          )}
          {entry.large && (
            <Tooltip label="Over 50 MB: never added on its own" withArrow openDelay={300}>
              <Badge size="xs" variant="light" color="orange" radius="sm" tt="none" style={{ flexShrink: 0 }} data-testid="builder-tree-large">
                large
              </Badge>
            </Tooltip>
          )}
          {showTag && tag && (
            <Badge
              size="xs"
              variant="light"
              color={accent}
              radius="sm"
              tt="none"
              style={{ flexShrink: 0 }}
              data-testid="builder-tree-file-tag"
            >
              {tag}
            </Badge>
          )}
        </Group>
      </UnstyledButton>
      </Tooltip>
    </Group>
  );
};
