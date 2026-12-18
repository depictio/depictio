import { createContext, type ReactNode } from 'react';

/**
 * A control that a router puts ahead of the renderer's own, at the head of the
 * settings: the switch between the views of one component (volcano, MA, QQ),
 * which belongs to none of the renderers it picks between.
 */
export const ControlsLeadContext = createContext<ReactNode>(null);

export interface GroupPlan {
  /** The caption drawn over the group, or null for none. */
  caption: string | null;
  /** The group's only control is unlabelled and takes the group's title as
   *  its own label (on the single line, where captions are not drawn). */
  adoptTitle: boolean;
}

function sameLabel(a: string | null | undefined, b: string): boolean {
  return (a ?? '').trim().toLowerCase() === b.trim().toLowerCase();
}

/**
 * How a titled group of controls (`VizControlGroup`) is labelled.
 *
 * Among the chips (`row`) groups are not drawn at all: their controls join
 * the bar, each under its own label. A group of one unlabelled control lends
 * it its title, so it is not left unnamed. Stacked (`stack`: the column of the
 * settings panel, the popovers, the inspector), the caption is dropped only
 * where it would repeat: a "Legend" group holding nothing but a "Legend"
 * dropdown said "Legend" twice.
 *
 * `labels` are the group's controls' own labels, null for one without a text
 * label.
 */
export function planGroup(
  title: string,
  labels: readonly (string | null | undefined)[],
  layout: 'row' | 'stack',
): GroupPlan {
  const single = labels.length === 1;
  if (layout === 'row') {
    return { caption: null, adoptTitle: single && !(labels[0] ?? '').trim() };
  }
  return {
    caption: single && sameLabel(labels[0], title) ? null : title,
    adoptTitle: false,
  };
}
