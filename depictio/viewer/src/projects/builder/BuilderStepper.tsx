/**
 * The builder's one stepper bar: an arrow at each end (previous / next step)
 * and the steps between them, all clickable. A step that cannot be opened yet
 * stays clickable-looking: the click does nothing and a tooltip says why.
 */
import React from 'react';
import { ActionIcon, Box, Group, Text, ThemeIcon, Tooltip, UnstyledButton } from '@mantine/core';
import { Icon } from '@iconify/react';

import { useBrandAccents, Z_LAYERS } from 'depictio-react-core';

export interface BuilderStepInfo {
  name: string;
  /** One short line under the name, on wide screens. */
  hint: string;
}

interface BuilderStepperProps {
  steps: readonly BuilderStepInfo[];
  active: number;
  /** Why this step cannot be opened now; null when it can (or already is). */
  reasonFor: (target: number) => string | null;
  onSelect: (target: number) => void;
  /** Mantine palette of the bar; the brand's secondary colour by default. */
  color?: string;
}

export const BuilderStepper: React.FC<BuilderStepperProps> = ({
  steps,
  active,
  reasonFor,
  onSelect,
  color,
}) => {
  const accent = useBrandAccents();
  const palette = color ?? accent.secondary;
  const last = steps.length - 1;
  const nextReason = active < last ? reasonFor(active + 1) : null;
  const colour = (n: number) => `var(--mantine-color-${palette}-${n})`;

  return (
    <Group gap="sm" wrap="nowrap" align="center" data-testid="builder-stepper" data-active={active}>
      <ActionIcon
        variant="default"
        size="lg"
        radius="xl"
        aria-label="Previous step"
        data-disabled={active === 0 || undefined}
        aria-disabled={active === 0 || undefined}
        onClick={() => {
          if (active > 0) onSelect(active - 1);
        }}
        data-testid="builder-stepper-prev"
      >
        <Icon icon="mdi:arrow-left" width={18} />
      </ActionIcon>

      <Group gap={0} wrap="nowrap" align="center" style={{ flex: 1, minWidth: 0 }} role="tablist" aria-label="Steps">
        {steps.map((step, index) => {
          const current = index === active;
          const done = index < active;
          const reason = reasonFor(index);
          return (
            <React.Fragment key={step.name}>
              {index > 0 && (
                <Box
                  aria-hidden
                  style={{
                    flex: 1,
                    minWidth: 12,
                    height: 2,
                    margin: '0 8px',
                    borderRadius: 2,
                    background: done || current ? colour(6) : 'var(--mantine-color-default-border)',
                  }}
                />
              )}
              <Tooltip
                label={reason ?? ''}
                disabled={!reason}
                withArrow
                multiline
                maw={280}
                zIndex={Z_LAYERS.tooltip}
              >
                <UnstyledButton
                  role="tab"
                  aria-selected={current}
                  aria-current={current ? 'step' : undefined}
                  aria-disabled={reason ? true : undefined}
                  onClick={() => {
                    if (!current && !reason) onSelect(index);
                  }}
                  data-testid={`builder-step-${index}`}
                  data-state={current ? 'current' : done ? 'done' : 'next'}
                  data-blocked={reason ? 'true' : undefined}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 8,
                    flexShrink: 0,
                    padding: '4px 6px',
                    borderRadius: 'var(--mantine-radius-md)',
                    cursor: current ? 'default' : 'pointer',
                  }}
                >
                  <ThemeIcon
                    variant={current ? 'filled' : 'light'}
                    color={done ? 'green' : palette}
                    size={28}
                    radius="xl"
                  >
                    {done ? <Icon icon="mdi:check" width={16} /> : <Text size="sm" fw={700}>{index + 1}</Text>}
                  </ThemeIcon>
                  {/* On a narrow screen only the current step keeps its name. */}
                  <Box style={{ minWidth: 0 }} visibleFrom={current ? undefined : 'sm'}>
                    <Text size="sm" fw={current ? 700 : 500} lh={1.2} style={{ whiteSpace: 'nowrap' }}>
                      {step.name}
                    </Text>
                    <Text size="xs" c="dimmed" lh={1.2} visibleFrom="lg" style={{ whiteSpace: 'nowrap' }}>
                      {step.hint}
                    </Text>
                  </Box>
                </UnstyledButton>
              </Tooltip>
            </React.Fragment>
          );
        })}
      </Group>

      <Tooltip label={nextReason ?? ''} disabled={!nextReason} withArrow multiline maw={280} zIndex={Z_LAYERS.tooltip}>
        <ActionIcon
          variant="default"
          size="lg"
          radius="xl"
          aria-label="Next step"
          data-disabled={active === last || undefined}
          aria-disabled={active === last || nextReason ? true : undefined}
          onClick={() => {
            if (active < last && !nextReason) onSelect(active + 1);
          }}
          data-testid="builder-stepper-next"
        >
          <Icon icon="mdi:arrow-right" width={18} />
        </ActionIcon>
      </Tooltip>
    </Group>
  );
};
