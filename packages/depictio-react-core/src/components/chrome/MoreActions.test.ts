import React from 'react';
import { describe, expect, it } from 'vitest';

import { SECTIONS, TILE_SLOT_VIEW, isViewAction, sectionOf } from './MoreActions';

const title = (label: string) => SECTIONS[sectionOf(label)]?.title ?? 'Other';

describe('More list sections', () => {
  it.each([
    ['Show data', 'Data'],
    ['Show underlying data', 'Data'],
    ['Load all', 'Data'],
    ['Download CSV', 'Data'],
    ['Comments', 'Annotate and discuss'],
    ['Annotate', 'Annotate and discuss'],
    ['Sync zoom with other tiles', 'View'],
    ['Hide plot settings', 'View'],
    ['Show plot settings', 'View'],
    ['Viz settings', 'View'],
    ['Export / embed', 'Share'],
    ['Inspect', 'Share'],
    ['Data source and settings', 'About'],
    ['About this component', 'About'],
    ['Edit', 'Manage'],
    ['History', 'Manage'],
    ['Delete', 'Manage'],
    ['Copy to tab…', 'Manage'],
    ['Reset to auto height', 'Manage'],
  ])('%s goes under %s', (label, expected) => {
    expect(title(label)).toBe(expected);
  });

  it('puts an unknown action last, under Other', () => {
    expect(sectionOf('Something new')).toBe(SECTIONS.length);
    expect(title('Something new')).toBe('Other');
  });
});

describe('isViewAction', () => {
  it('keeps a component marked with the view slot in the row', () => {
    const View = () => null;
    Object.assign(View, { tileSlot: TILE_SLOT_VIEW });
    expect(isViewAction(React.createElement(View))).toBe(true);
  });

  it('sends anything else to More', () => {
    const Plain = () => null;
    expect(isViewAction(React.createElement(Plain))).toBe(false);
    expect(isViewAction(React.createElement('button'))).toBe(false);
    expect(isViewAction('text')).toBe(false);
  });
});
