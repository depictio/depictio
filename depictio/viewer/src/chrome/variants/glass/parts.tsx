import React from 'react';
import { Modal, Popover, Tooltip } from '@mantine/core';
import { useBrandScopeAttributes, useIsStaticBundle, Z_LAYERS, appUrl } from 'depictio-react-core';
import {
  ArrowLeft,
  Bell,
  BookOpenText,
  ChevronRight,
  Compass,
  FileText,
  FolderKanban,
  Globe,
  LogIn,
  Moon,
  Package,
  Server,
  Sun,
  UserRound,
  X,
  type LucideIcon,
} from 'lucide-react';

import BrandLogo from '../../BrandLogo';
import NotificationsBell from '../../NotificationsBell';
import PoweredBy from '../../PoweredBy';
import { useBrandLogoMode } from '../../useBrandLogoMode';
import DepictioRose from '../../../components/rose/DepictioRose';
import { useColorScheme } from '../../../hooks/useColorScheme';
import { getEmbedColorScheme } from '../../../lib/embedColorScheme';
import { useCurrentUser } from '../../../hooks/useCurrentUser';
import { useServerStatus } from '../../../hooks/useServerStatus';
import { useUpdateNotice } from '../../../hooks/useUpdateNotice';
import { AvatarPicture, useAccountIdentity } from '../../account';
import { ServerInfoPanel, ServerInfoPopover, UpdateDot } from '../../server';
import type { HeaderModel } from '../../Header';
import type { TabNavModel } from '../../Sidebar';
import { findCombinedHost } from 'depictio-static-core';
import { SIGN_IN_PATH, rememberHere } from '../../../auth/guestSignIn';
import { StaticSnapshotDetails, exportedDay, useStaticManifest } from '../../StaticProvenance';
import { cn } from './cn';
import { STROKE } from './icons';

/* -------------------------------------------------------------------- tile */

interface TileProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  icon: LucideIcon;
  label: string;
  /** A rail tile, a top bar key (icon), or a labelled sheet row. */
  place?: 'rail' | 'top' | 'sheet';
}

/** A control that is not a chrome action (the theme switch), drawn like the
 *  rail's own keys. */
export const Tile = React.forwardRef<HTMLButtonElement, TileProps>(function Tile(
  { icon: I, label, place = 'rail', className, ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type="button"
      aria-label={label}
      data-hy-place={place}
      data-hy-look="icon"
      className={cn(
        'hy-key hy-key--icon',
        place === 'sheet'
          ? 'hy-key--sheet hy-key--labelled'
          : place === 'top'
            ? 'hy-key--top hy-key--square'
            : 'hy-key--rail hy-key--square',
        className,
      )}
      {...rest}
    >
      <I size={place === 'sheet' ? 18 : 21} strokeWidth={STROKE} aria-hidden className="hy-glyph" />
      {place === 'sheet' && <span className="hy-key-label">{label}</span>}
    </button>
  );
});

/* -------------------------------------------------------------- rail tabs */

const tabTint = (color: string) =>
  ({
    ['--gl-tab-color' as string]: `var(--mantine-color-${color}-5)`,
    ['--gl-tab-ink' as string]: `light-dark(var(--mantine-color-${color}-7), var(--mantine-color-${color}-3))`,
  }) as React.CSSProperties;

/** The tabs as icons, one tile each, a short rule between groups. */
export const RailTabs: React.FC<{ nav: TabNavModel }> = ({ nav }) => (
  <>
    {nav.sections.map((section, i) => (
      <React.Fragment key={section.group ?? `__ungrouped_${i}`}>
        {i > 0 && <div className="hy-sep" role="separator" aria-label={section.group ?? undefined} />}
        {section.items.map((tab) => (
          <Tooltip
            key={tab.id}
            label={
              section.group ? (
                <span>
                  <span className="hy-tip-eyebrow">{section.group}</span>
                  {tab.label}
                </span>
              ) : (
                tab.label
              )
            }
            withArrow
            openDelay={150}
          >
            <a
              href={appUrl(tab.href)}
              className="hy-tab"
              data-active={tab.active || undefined}
              aria-current={tab.active ? 'page' : undefined}
              aria-label={tab.label}
              style={tabTint(tab.color)}
            >
              {tab.icon}
            </a>
          </Tooltip>
        ))}
      </React.Fragment>
    ))}
  </>
);

/** The tabs with their names and groups: the Tabs drawer, the phone sheet. */
export const TabList: React.FC<{
  nav: TabNavModel;
  onNavigate?: () => void;
  /** The Guide and the way home as a last section (the phone sheet); the
   *  desktop sidebar has rows of its own for both. */
  tools?: boolean;
}> = ({ nav, onNavigate, tools = true }) => (
  <nav className="hy-tablist" aria-label="Tabs">
    {nav.sections.map((section, i) => (
      <div key={section.group ?? `__ungrouped_${i}`} className="hy-tablist-section">
        {section.group && <div className="hy-eyebrow hy-tablist-group">{section.group}</div>}
        {section.items.map((tab) => (
          <a
            key={tab.id}
            href={appUrl(tab.href)}
            className="hy-tablist-item"
            data-active={tab.active || undefined}
            aria-current={tab.active ? 'page' : undefined}
            onClick={onNavigate}
            style={tabTint(tab.color)}
          >
            <span className="hy-tablist-icon">{tab.icon}</span>
            <span className="hy-tablist-label">{tab.label}</span>
          </a>
        ))}
      </div>
    ))}
    {tools && <div className="hy-tablist-section">
      {nav.guide && (
        <a
          href={appUrl(nav.guide.href)}
          onClick={(e) => {
            nav.guide?.onClick(e);
            onNavigate?.();
          }}
          className="hy-tablist-item hy-tablist-quiet"
          data-active={nav.guide.open || undefined}
          data-tour-id="guide"
        >
          <span className="hy-tablist-icon">
            <BookOpenText size={20} strokeWidth={1.9} aria-hidden />
          </span>
          <span className="hy-tablist-label">Guide</span>
        </a>
      )}
      {nav.project && (
        <button
          type="button"
          onClick={() => {
            nav.project?.onClick();
            onNavigate?.();
          }}
          className="hy-tablist-item hy-tablist-quiet"
          data-active={nav.project.open || undefined}
          aria-pressed={nav.project.open}
          data-testid="glass-project-sheet"
        >
          <span className="hy-tablist-icon">
            <FolderKanban size={20} strokeWidth={1.9} aria-hidden />
          </span>
          <span className="hy-tablist-label">Project · {nav.project.name}</span>
        </button>
      )}
      <BackToDashboards href={appUrl(nav.backHref)} />
    </div>}
  </nav>
);

/* ------------------------------------------------------------- side rows */

/** A sidebar row that is not a chrome action (the Guide, the way home, the
 *  collapse switch): icon and name, the name folding away with the sidebar,
 *  a tooltip standing in for it then. */
export const SideRow: React.FC<{
  icon: React.ReactNode;
  label: string;
  /** The sidebar shows names. */
  open: boolean;
  href?: string;
  onClick?: (e: React.MouseEvent<HTMLAnchorElement>) => void;
  active?: boolean;
  tooltip?: string;
  testId?: string;
  /** `data-tour-id`, for a hint anchored on this row. */
  tourId?: string;
  ariaExpanded?: boolean;
}> = ({ icon, label, open, href, onClick, active, tooltip, testId, tourId, ariaExpanded }) => {
  const body = (
    <>
      <span className="hy-row-icon">{icon}</span>
      <span className="hy-row-label">{label}</span>
    </>
  );
  const shared = {
    className: 'hy-row',
    'data-active': active || undefined,
    'aria-label': label,
    'data-testid': testId,
    'data-tour-id': tourId,
  };
  const el = href ? (
    <a href={appUrl(href)} onClick={onClick} {...shared}>
      {body}
    </a>
  ) : (
    <button
      type="button"
      onClick={onClick as unknown as React.MouseEventHandler<HTMLButtonElement>}
      aria-expanded={ariaExpanded} {...shared}>
      {body}
    </button>
  );
  return (
    <Tooltip label={tooltip ?? label} withArrow openDelay={200} disabled={open}>
      {el}
    </Tooltip>
  );
};

/* ------------------------------------------------------- theme and profile */

export const ThemeTile: React.FC<{ place?: 'rail' | 'top' | 'sheet' }> = ({ place = 'rail' }) => {
  const { colorScheme, setColorScheme } = useColorScheme();
  // Inside a dashboard BrandScope the nested provider's own scheme can drift
  // from the app's (it never sees a borrowed ?theme=); the scope attributes
  // carry the app-level scheme, which is the one on screen.
  const scope = useBrandScopeAttributes();
  const scoped = scope !== null;
  const dark = (scope ? scope['data-mantine-color-scheme'] : colorScheme) === 'dark';
  const label = dark ? 'Switch to light theme' : 'Switch to dark theme';
  const flip = () => {
    const next = dark ? 'light' : 'dark';
    setColorScheme(next);
    // A dashboard with its own brand runs inside a nested MantineProvider
    // (BrandScope) whose setColorScheme never reaches <html> or the app-level
    // provider, so the app provider has to be told separately.
    if (!scoped) return;
    if (getEmbedColorScheme()) {
      // Borrowed scheme (?theme= or an embed): the app manager ignores every
      // update while borrowing, so carry the choice in the URL and reload.
      const url = new URL(window.location.href);
      if (url.searchParams.has('theme') || !/(^#|&)theme=/.test(url.hash)) {
        url.searchParams.set('theme', next);
      } else {
        const hash = new URLSearchParams(url.hash.slice(1));
        hash.set('theme', next);
        url.hash = hash.toString();
      }
      window.location.replace(url.toString());
      return;
    }
    // Mantine's root manager listens for `storage` events on its key, so
    // replaying the write as one lets the app provider follow.
    try {
      window.dispatchEvent(
        new StorageEvent('storage', {
          key: 'mantine-color-scheme-value',
          newValue: next,
          storageArea: window.localStorage,
        }),
      );
    } catch {
      // storage disabled: the scoped toggle still applies inside the dashboard
    }
  };
  const tile = (
    <Tile
      place={place}
      icon={dark ? Sun : Moon}
      label={place === 'sheet' ? (dark ? 'Light theme' : 'Dark theme') : label}
      onClick={flip}
      data-testid="theme-toggle"
    />
  );
  return place !== 'sheet' ? (
    <Tooltip label={label} withArrow openDelay={300}>
      {tile}
    </Tooltip>
  ) : (
    tile
  );
};

/** The changes bell, as a top-bar tile. Renders nothing while the feature is off. */
export const BellTile: React.FC = () => (
  <NotificationsBell
    position="bottom-end"
    renderTrigger={({ label, onClick }) => (
      <Tooltip label={label} withArrow openDelay={300}>
        <Tile place="top" icon={Bell} label={label} onClick={onClick} data-testid="notifications-bell" />
      </Tooltip>
    )}
  />
);

/** The reader: initials (or a figure) linking straight to Account settings. */
const ProfileTileLive: React.FC = () => {
  const who = useAccountIdentity();
  if (who.signIn) {
    return (
      <Tooltip label={who.signInLabel} withArrow>
        <a href={appUrl(SIGN_IN_PATH)} onClick={rememberHere} className="hy-avatar" aria-label={who.signInLabel}>
          <LogIn size={18} strokeWidth={1.9} aria-hidden />
        </a>
      </Tooltip>
    );
  }
  return (
    <Tooltip label="Account settings" withArrow>
      <a href={appUrl('/profile')} className="hy-avatar" aria-label="Account settings" data-testid="profile-tile">
        {who.avatarUrl ? (
          <AvatarPicture src={appUrl(who.avatarUrl)} />
        ) : (
          (who.mono ?? <UserRound size={18} strokeWidth={1.9} aria-hidden />)
        )}
      </a>
    </Tooltip>
  );
};

/** The same, as the phone's More sheet row: avatar and name, linking to
 *  Account settings. */
const ProfileRowsLive: React.FC = () => {
  const who = useAccountIdentity();
  if (who.signIn) {
    return (
      <a href={appUrl(SIGN_IN_PATH)} onClick={rememberHere} className="hy-sheet-link">
        <LogIn size={18} strokeWidth={STROKE} aria-hidden />
        <span>{who.signInLabel}</span>
      </a>
    );
  }
  return (
    <a href={appUrl('/profile')} className="hy-sheet-link" data-testid="profile-rows">
      <span className="hy-avatar hy-avatar--sm" aria-hidden>
        {who.avatarUrl ? (
          <AvatarPicture src={appUrl(who.avatarUrl)} />
        ) : (
          (who.mono ?? <UserRound size={14} strokeWidth={1.9} />)
        )}
      </span>
      <span className="hy-sheet-link-text">
        {who.name}
        <span className="hy-sheet-link-note">Account settings</span>
      </span>
    </a>
  );
};

/* ----------------------------------------------------------------- server */

function statusLabel(status: string, version: string | null): string {
  if (status === 'online') return version ? `Online · v${version}` : 'Online';
  return status === 'unknown' ? 'Checking server' : 'Server offline';
}

/** The server's state at the sidebar's foot, laid out like the landing pages'
 *  footer: one soft card holding the live dot with "Online" and the dimmed
 *  version, then the instance mode (single user, public, demo). Folded, the
 *  dot alone. It opens the server info popover. */
const SideStatusLive: React.FC<{ open: boolean }> = ({ open }) => {
  const { status, version } = useServerStatus();
  const { isPublicMode, isDemoMode, isSingleUserMode } = useCurrentUser();
  const label = statusLabel(status, version);
  const online = status === 'online';
  const main = online ? 'Online' : status === 'unknown' ? 'Checking server' : 'Server offline';
  const ver = online && version ? `v${version}` : null;
  const mode = isDemoMode
    ? 'Demo mode'
    : isPublicMode
      ? 'Public mode'
      : isSingleUserMode
        ? 'Single user mode'
        : null;
  const ModeIcon = isDemoMode ? Compass : isPublicMode ? Globe : UserRound;
  return (
    <div className="hy-status-card">
      <ServerInfoPopover tooltip={open ? null : online ? 'Server online' : label}>
        {({ label: named, updateDot }) => (
          <button
            type="button"
            className="hy-status"
            data-state={status}
            aria-label={named(label)}
            data-testid="hy-status"
          >
            <span className="hy-status-dot" aria-hidden />
            <span className="hy-status-text">
              <span>{main}</span>
              {ver && <span className="hy-status-ver">{ver}</span>}
            </span>
            {updateDot && <UpdateDot />}
          </button>
        )}
      </ServerInfoPopover>
      {mode && open && (
        <span className="hy-mode">
          <ModeIcon size={14} strokeWidth={STROKE} aria-hidden />
          {mode}
        </span>
      )}
    </div>
  );
};

/** The same as a row of the phone's More sheet: a popover has no room on a
 *  phone, so the panel opens in a modal above the sheet. */
const ServerSheetRowLive: React.FC = () => {
  const { status, version } = useServerStatus();
  const { show } = useUpdateNotice();
  const [opened, setOpened] = React.useState(false);
  const label = statusLabel(status, version);
  return (
    <>
      <button
        type="button"
        className="hy-sheet-link"
        onClick={() => setOpened(true)}
        aria-haspopup="dialog"
        aria-label={show ? 'Server. Update available' : undefined}
        data-testid="hy-sheet-server"
      >
        <span className="hy-sheet-server-icon">
          <Server size={18} strokeWidth={STROKE} aria-hidden />
          {show && <UpdateDot />}
        </span>
        <span className="hy-sheet-link-text">
          Server
          <span className="hy-sheet-link-note">{label}</span>
        </span>
      </button>
      <Modal
        opened={opened}
        onClose={() => setOpened(false)}
        title="Server"
        centered
        size="sm"
        zIndex={Z_LAYERS.nestedOverlay}
      >
        <ServerInfoPanel variant="popover" />
      </Modal>
    </>
  );
};

/* ----------------------------------------------------------------- top bar */

/** Home. A dashboard leads with its own title, so under depictio's brand the
 *  bar keeps only the rose (its petals moving on hover) as the way home and credits
 *  depictio on the right. A dashboard's or instance's own logo stays whole:
 *  it is that dashboard's identity. */
const HomeMark: React.FC<{ home: string; height: number; markSize: number }> = ({
  home,
  height,
  markSize,
}) => {
  const mode = useBrandLogoMode();
  const [hovered, setHovered] = React.useState(false);
  const isStaticBundle = useIsStaticBundle();
  if (mode === 'none') return null;
  const markOnly = mode === 'inherit';
  if (isStaticBundle) {
    // No "all dashboards" to go home to from a file: the mark is identity only.
    return (
      <span
        className={cn('hy-top-brand', markOnly && 'hy-top-brand--mark')}
        data-testid={markOnly ? 'glass-logo' : undefined}
      >
        {markOnly ? (
          <DepictioRose mode="logo" size={markSize} label="depictio" />
        ) : (
          <BrandLogo height={height} width="auto" testId="glass-logo" />
        )}
      </span>
    );
  }
  return (
    <Tooltip label="All dashboards" withArrow openDelay={400}>
      <a
        href={appUrl(home)}
        className={cn('hy-top-brand', markOnly && 'hy-top-brand--mark')}
        aria-label="depictio: all dashboards"
        data-testid={markOnly ? 'glass-logo' : undefined}
        data-tour-id="home-mark"
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
      >
        {markOnly ? (
          <DepictioRose mode={hovered ? 'petals' : 'logo'} size={markSize} label="" />
        ) : (
          <BrandLogo height={height} width="auto" testId="glass-logo" />
        )}
      </a>
    </Tooltip>
  );
};

/** The top bar's identity and place: the way home, then where the reader is,
 *  the dashboard's title first and the tab after it, with the load indicator.
 *  `after` takes the bar's keys on the right, past the depictio credit. */
export const TopBar: React.FC<{
  model: HeaderModel;
  home: string;
  compact?: boolean;
  /** The reader's compact page width: a lower bar. */
  dense?: boolean;
  editing?: boolean;
  after?: React.ReactNode;
}> = ({ model, home, compact, dense, editing, after }) => (
  <header className={cn('hy-top', compact && 'hy-top--compact')}>
    <HomeMark
      home={home}
      height={compact ? 34 : dense ? 38 : 44}
      markSize={compact ? 28 : dense ? 30 : 34}
    />
    <span className="hy-top-rule" aria-hidden />
    <div
      className={cn('hy-top-title dc-header', !model.dashboardName && 'hy-top-title--solo')}
      data-tour-id="header-title"
      data-testid="header-breadcrumb"
      style={{ ['--gl-title-color' as string]: model.titleColor } as React.CSSProperties}
    >
      {model.dashboardName && (
        <span className="hy-top-dash dc-header-title-parent" title={model.dashboardName}>
          {model.dashboardName}
        </span>
      )}
      {model.dashboardName && (
        <ChevronRight className="hy-top-chev" size={17} strokeWidth={2} aria-hidden />
      )}
      {model.tabIcon && <span className="hy-top-icon">{model.tabIcon}</span>}
      <h1 className="hy-top-tab dc-header-title" title={model.titleText}>
        <span className="dc-header-title-tab">{model.activeLabel}</span>
      </h1>
      {model.titleExtras && (
        <span className="hy-top-extras dc-header-title-extras">{model.titleExtras}</span>
      )}
    </div>
    {editing && <span className="hy-top-mode">Editing</span>}
    <span className="hy-flex" />
    {/* The title has the left, so depictio is credited here, always. */}
    {!compact && (
      <span className="hy-top-powered" data-tour-id="powered-by">
        <PoweredBy always />
      </span>
    )}
    {after}
  </header>
);

/* ------------------------------------------------------------ drawer head */

export const DrawerHead: React.FC<{
  title: string;
  meta?: React.ReactNode;
  onClose: () => void;
}> = ({ title, meta, onClose }) => (
  <div className="hy-drawer-head">
    <span className="hy-drawer-title">{title}</span>
    {meta}
    <span className="hy-flex" />
    <Tooltip label="Close panel (Esc)" withArrow openDelay={300}>
      <button type="button" className="hy-close" aria-label={`Close ${title.toLowerCase()}`} onClick={onClose}>
        <X size={16} strokeWidth={2} aria-hidden />
      </button>
    </Tooltip>
  </div>
);

/** A static bundle has no account and no server: ProfileTile draws nothing there. */
export const ProfileTile: React.FC = () => (useIsStaticBundle() ? null : <ProfileTileLive />);

/** A static bundle has no account and no server: ProfileRows draws nothing there. */
export const ProfileRows: React.FC = () => (useIsStaticBundle() ? null : <ProfileRowsLive />);

/** A static bundle has no account and no server: ServerSheetRow draws nothing there. */
export const ServerSheetRow: React.FC = () => (useIsStaticBundle() ? null : <ServerSheetRowLive />);

/** The server card at the sidebar's foot; nothing in a static bundle. */
export const SideStatus: React.FC<{ open: boolean }> = ({ open }) =>
  useIsStaticBundle() ? null : <SideStatusLive open={open} />;

/* ------------------------------------------------------- static bundle */

/**
 * The snapshot card at the foot of a static bundle's sidebar, where the live
 * app shows its server card ("● Online v1.21.0"). A file has no server to be
 * online: the card says what the file is instead, on ONE line like the live
 * card — "Static snapshot" and the export day — and opens the whole provenance
 * (who, from where, which depictio built it, the live copy) in a popover, as
 * the server card opens the server's. Folded, the package glyph alone.
 *
 * One line, not two: with the project row below it, a two-line card made the
 * bundle's foot taller than the live one, and the tab list above scrolled where
 * the live rail shows every tab (ampliseq's last tab, Phylogeny, went under).
 */
export const SnapshotStatus: React.FC<{ open: boolean }> = ({ open }) => {
  const manifest = useStaticManifest();
  if (!manifest) return null;
  const day = exportedDay(manifest);
  const version = manifest.depictio_version ? `v${manifest.depictio_version}` : null;
  const summary = [day ? `exported ${day}` : null, version ? `depictio ${version}` : null]
    .filter(Boolean)
    .join(', ');
  const label = `Static snapshot${summary ? `, ${summary}` : ''}. Show export details`;
  return (
    <div className="hy-status-card hy-status-card--static" data-testid="hy-snapshot-card">
      <Popover position="right-end" withArrow width={300} shadow="md" offset={12}>
        <Popover.Target>
          <Tooltip
            label={[`Static snapshot`, day, version].filter(Boolean).join(' · ')}
            withArrow
            openDelay={200}
            disabled={open}
          >
            <button
              type="button"
              className="hy-status"
              data-state="static"
              aria-label={label}
              aria-haspopup="dialog"
              data-testid="hy-snapshot"
            >
              <Package size={14} strokeWidth={STROKE} aria-hidden className="hy-status-glyph" />
              <span className="hy-status-text">
                <span>Static snapshot</span>
                {day && (
                  <span className="hy-status-ver" title={`Exported ${day}`}>
                    {day}
                  </span>
                )}
              </span>
            </button>
          </Tooltip>
        </Popover.Target>
        <Popover.Dropdown>
          <StaticSnapshotDetails manifest={manifest} />
        </Popover.Dropdown>
      </Popover>
    </div>
  );
};

/** The snapshot card as a row of the phone's More sheet: its details open in
 *  a dialog above the sheet, as the server row's do. */
export const SnapshotSheetRow: React.FC = () => {
  const manifest = useStaticManifest();
  const [opened, setOpened] = React.useState(false);
  if (!manifest) return null;
  const day = exportedDay(manifest);
  return (
    <>
      <button
        type="button"
        className="hy-sheet-link"
        onClick={() => setOpened(true)}
        aria-haspopup="dialog"
        data-testid="hy-sheet-snapshot"
      >
        <Package size={18} strokeWidth={STROKE} aria-hidden />
        <span className="hy-sheet-link-text">
          Static snapshot
          <span className="hy-sheet-link-note">
            {[day ? `Exported ${day}` : null, manifest.depictio_version ? `v${manifest.depictio_version}` : null]
              .filter(Boolean)
              .join(' · ') || 'A self-contained copy'}
          </span>
        </span>
      </button>
      <Modal
        opened={opened}
        onClose={() => setOpened(false)}
        title="About this file"
        centered
        size="sm"
        zIndex={Z_LAYERS.nestedOverlay}
      >
        <StaticSnapshotDetails manifest={manifest} />
      </Modal>
    </>
  );
};

/**
 * The way to the project, at the sidebar's foot where the live app has "All
 * dashboards": a static bundle's project page. The row names the project
 * under a small "Project" eyebrow (a project name is long, and the eyebrow
 * says what the row is when it is cut); folded, the folder glyph with the
 * name in its tooltip. Lit while the page is open.
 */
export const ProjectRow: React.FC<{
  project: NonNullable<TabNavModel['project']>;
  open: boolean;
}> = ({ project, open }) => (
  <Tooltip
    label={project.open ? 'Back to the dashboard' : `Project: ${project.name}`}
    withArrow
    openDelay={200}
    disabled={open && !project.open}
  >
    <button
      type="button"
      className="hy-row hy-row--project"
      onClick={project.onClick}
      data-active={project.open || undefined}
      aria-pressed={project.open}
      aria-label={`Project: ${project.name}`}
      data-testid="glass-project"
      data-tour-id="project"
    >
      <span className="hy-row-icon">
        <FolderKanban size={20} strokeWidth={STROKE} aria-hidden />
      </span>
      {/* One line, as "All dashboards" is in the live foot: the folder glyph
          and the tooltip say it is the project. */}
      <span className="hy-row-label hy-row-name" title={`Project: ${project.name}`}>
        {project.name}
      </span>
    </button>
  </Tooltip>
);

/**
 * The way back to the report, in a combined report + dashboard file: a row
 * under the project's, at the rail's foot. Nothing anywhere else (a plain
 * bundle, the server app): `findCombinedHost` only answers inside a combined
 * file's dashboard view.
 */
export const ReportRow: React.FC<{ open: boolean }> = ({ open }) => {
  const host = findCombinedHost(window);
  if (!host?.showReport) return null;
  return (
    <Tooltip label="Back to the report" withArrow openDelay={200} disabled={open}>
      <button
        type="button"
        className="hy-row hy-row--project"
        onClick={() => host.showReport?.()}
        aria-label="Back to the report"
        data-testid="glass-report"
      >
        <span className="hy-row-icon">
          <FileText size={20} strokeWidth={STROKE} aria-hidden />
        </span>
        <span className="hy-row-label hy-row-name">Report</span>
      </button>
    </Tooltip>
  );
};

/** "All dashboards" in the phone sheet; a static bundle has no such page. */
const BackToDashboards: React.FC<{ href: string }> = ({ href }) =>
  useIsStaticBundle() ? null : (
    <a href={appUrl(href)} className="hy-tablist-item hy-tablist-quiet">
      <span className="hy-tablist-icon">
        <ArrowLeft size={20} strokeWidth={1.9} aria-hidden />
      </span>
      <span className="hy-tablist-label">All dashboards</span>
    </a>
  );
