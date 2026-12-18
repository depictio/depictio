import React from 'react';
import { ChromeButton, useCommentsControl } from 'depictio-react-core';
import { useUiStore } from '../../store/useUiStore';

const sum = (m: Record<string, number>) => Object.values(m).reduce((a, b) => a + b, 0);

/** Header entry point to every comment on the tab. Renders nothing unless the
 *  comments context is mounted: the user may comment, or is a guest who could
 *  by signing in (the button then says so and asks them to). */
const CommentsHeaderButton: React.FC = () => {
  const control = useCommentsControl();
  const drawerOpen = useUiStore((s) => s.commentsOpen);
  const closeComments = useUiStore((s) => s.closeComments);
  if (!control) return null;
  const open = sum(control.openCounts);
  const proposed = sum(control.proposedCounts);
  const stale = sum(control.staleCounts);
  const tooltip = !control.canComment
    ? 'Sign in to comment on this dashboard'
    : open || proposed
      ? `${open} open thread${open === 1 ? '' : 's'}${proposed ? `, ${proposed} awaiting review` : ''}${
          stale ? `, ${stale} with changed data` : ''
        }`
      : 'Comment on this dashboard';
  return (
    <ChromeButton
      role="secondary"
      collapse
      icon="comments"
      label="Notes &amp; comments"
      tooltip={tooltip}
      badge={open > 0 ? open : proposed}
      // The same key opens and closes the drawer, like the other docked panels.
      onClick={() => (drawerOpen ? closeComments() : control.openDrawer(null))}
      data-tour-id="comments-header"
    />
  );
};

export default CommentsHeaderButton;
