import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { ActionIcon, Popover, Stack, Text, Tooltip, UnstyledButton } from '@mantine/core';
import { Icon } from '@iconify/react';

import { Z_LAYERS } from '../../zLayers';

/** Marks a renderer action that stays in the row: the plot's view menu. */
export const TILE_SLOT_VIEW = 'view';
export const isViewAction = (child: React.ReactNode) =>
  React.isValidElement(child) &&
  typeof child.type !== 'string' &&
  (child.type as { tileSlot?: string }).tileSlot === TILE_SLOT_VIEW;

/** The list's sections, in order; an action lands in the first that names it. */
export const SECTIONS: { title: string; match: RegExp }[] = [
  { title: 'Data', match: /data$|underlying|load all|download|csv/i },
  { title: 'Annotate and discuss', match: /annotat|comment/i },
  { title: 'View', match: /sync|zoom|plot settings|viz settings/i },
  { title: 'Share', match: /export|embed|inspect/i },
  { title: 'About', match: /source and settings|catalog|about/i },
  {
    title: 'Manage',
    match: /^(edit|history|duplicate|highlight on|copy to tab|move to section|reset to auto height|font size|delete)/i,
  },
];
export const sectionOf = (label: string) => {
  const i = SECTIONS.findIndex((s) => s.match.test(label));
  return i < 0 ? SECTIONS.length : i;
};

/** One line of the list: the action's own control, named by its aria-label. */
const MoreEntry: React.FC<{ children: React.ReactNode; onSection: (section: number) => void }> = ({
  children,
  onSection,
}) => {
  const ref = useRef<HTMLDivElement>(null);
  const [label, setLabel] = useState('');
  // A control that renders several actions (the editor's) lists each one on
  // its own line, labelled from its aria-label by CSS.
  const [multi, setMulti] = useState(false);
  useLayoutEffect(() => {
    const el = ref.current?.querySelector('[aria-label]');
    const next = el?.getAttribute('aria-label') ?? '';
    const many = (ref.current?.querySelectorAll('button[aria-label]').length ?? 0) > 1;
    if (many !== multi) setMulti(many);
    if (next !== label) {
      setLabel(next);
      onSection(sectionOf(next));
    }
  });
  const section = sectionOf(label);
  return (
    <UnstyledButton
      component="div"
      ref={ref}
      className="depictio-more-entry"
      onClick={(e: React.MouseEvent<HTMLDivElement>) => {
        const button = ref.current?.querySelector<HTMLElement>('button, [role=button]');
        // Each line of a multi-action entry is its own button.
        if (!multi && button && !button.contains(e.target as Node)) button.click();
      }}
      style={{
        order: section * 100 + 1,
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        padding: '3px 8px 3px 4px',
        borderRadius: 4,
      }}
    >
      <span
        className={multi ? 'depictio-more-multi' : undefined}
        style={{ display: multi ? 'flex' : 'inline-flex' }}
      >
        {children}
      </span>
      {!multi && <Text size="sm">{label}</Text>}
    </UnstyledButton>
  );
};

const MULTI_CSS = `
.depictio-more-multi { flex-direction: column; width: 100%; }
.depictio-more-multi > button {
  width: 100% !important; height: auto !important; min-height: 28px;
  justify-content: flex-start; gap: 8px; padding: 3px 8px 3px 0;
}
.depictio-more-multi > button > span { flex: 0 0 auto; width: auto; justify-content: flex-start; gap: 8px; }
.depictio-more-multi > button::after {
  content: attr(aria-label); font-size: var(--mantine-font-size-sm);
  color: var(--mantine-color-text);
}
.depictio-more-multi > button[data-variant][style*="red"]::after,
.depictio-more-multi > button.mantine-ActionIcon-root[data-color="red"]::after { color: inherit; }
`;

/** Opening one tile's list closes any other: two lists open at once read as one. */
const MORE_OPENED = 'depictio:more-actions-opened';

const MoreActions: React.FC<{ items: React.ReactNode[] }> = ({ items }) => {
  const id = useId();
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (open) window.dispatchEvent(new CustomEvent(MORE_OPENED, { detail: id }));
  }, [open, id]);
  useEffect(() => {
    const onOther = (e: Event) => {
      if ((e as CustomEvent<string>).detail !== id) setOpen(false);
    };
    window.addEventListener(MORE_OPENED, onOther);
    return () => window.removeEventListener(MORE_OPENED, onOther);
  }, [id]);
  const [sections, setSections] = useState<Record<number, number>>({});
  if (items.length === 0) return null;
  const used = [...new Set(Object.values(sections))].sort((x, y) => x - y);
  return (
    // The list's own controls open popovers of their own, outside this one:
    // a click there must not close it, so only Escape and the icon do.
    <Popover
      opened={open}
      onChange={setOpen}
      position="left-start"
      withinPortal
      shadow="md"
      closeOnClickOutside={false}
      zIndex={Z_LAYERS.tooltip}
    >
      <Popover.Target>
        <Tooltip label="More" withArrow disabled={open}>
          <ActionIcon
            variant={open ? 'light' : 'subtle'}
            color="gray"
            size="sm"
            aria-label="More actions"
            data-testid="tile-more-actions"
            onClick={() => setOpen((o) => !o)}
          >
            <Icon icon="tabler:dots-vertical" width={16} height={16} />
          </ActionIcon>
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown p={4} miw={220}>
        <style>{MULTI_CSS}</style>
        <Stack gap={0} style={{ display: 'flex', flexDirection: 'column' }}>
          {used.map((section, k) => (
            <Text
              key={`h-${section}`}
              size="xs"
              c="dimmed"
              fw={500}
              px={6}
              pt={k === 0 ? 4 : 8}
              pb={2}
              style={{
                order: section * 100,
                borderTop: k === 0 ? undefined : '1px solid var(--mantine-color-default-border)',
              }}
            >
              {SECTIONS[section]?.title ?? 'Other'}
            </Text>
          ))}
          {items.map((node, i) => (
            <MoreEntry
              key={i}
              onSection={(section) =>
                setSections((prev) => (prev[i] === section ? prev : { ...prev, [i]: section }))
              }
            >
              {node}
            </MoreEntry>
          ))}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
};

export default MoreActions;
