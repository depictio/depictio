/**
 * "Compare columns": pick two collections and see which of their columns hold
 * the same values, most shared first, each one click from becoming a link. The
 * same `links_check` question as the suggestions, asked about the pair (the
 * server sample is bounded; a pair that shares nothing is not listed).
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Badge, Button, Collapse, Group, Loader, Select, Stack, Text } from '@mantine/core';
import { Icon } from '@iconify/react';

import { builderLinksCheck, linkSourceTags, linkTargetTags, useBrandAccents } from 'depictio-react-core';
import type {
  BuilderCapabilities,
  BuilderColumnPair,
  BuilderLinkSuggestion,
  BuilderRootSpec,
  BuilderState,
} from 'depictio-react-core';

import { draftCollections } from './useLinksCheck';

const DEBOUNCE_MS = 300;

type Pairs = { status: 'idle' | 'loading' | 'ready' | 'error'; pairs: BuilderColumnPair[] };

export const CompareColumns: React.FC<{
  state: BuilderState;
  root: BuilderRootSpec;
  remote: boolean;
  capabilities: BuilderCapabilities;
  /** A pair becomes a link (the link suggestion path). */
  onAdd: (suggestion: BuilderLinkSuggestion) => void;
}> = ({ state, root, remote, capabilities, onAdd }) => {
  const accent = useBrandAccents();
  const [open, setOpen] = useState(false);
  const [source, setSource] = useState<string | null>(null);
  const [target, setTarget] = useState<string | null>(null);
  const [result, setResult] = useState<Pairs>({ status: 'idle', pairs: [] });

  const sources = linkSourceTags(state);
  const targets = source ? linkTargetTags(state, capabilities, source) : [];
  const collections = useMemo(
    () => (open ? draftCollections(state, remote, capabilities) : []),
    [open, state, remote, capabilities],
  );
  const key = JSON.stringify([collections, source, target, root.data_root]);

  useEffect(() => {
    if (!open || !source || !target || source === target || collections.length === 0) {
      setResult({ status: 'idle', pairs: [] });
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setResult((prev) => ({ ...prev, status: 'loading' }));
      builderLinksCheck(root, collections, [], { suggest: false, compare: [source, target], signal: controller.signal })
        .then((answer) => {
          if (!controller.signal.aborted) setResult({ status: 'ready', pairs: answer.pairs });
        })
        .catch(() => {
          if (!controller.signal.aborted) setResult({ status: 'error', pairs: [] });
        });
    }, DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
    // The key stands for the question and the root.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  return (
    <Stack gap={6} data-testid="builder-compare">
      <Group gap="xs">
        <Button
          size="compact-xs"
          variant="subtle"
          color="gray"
          leftSection={<Icon icon="mdi:table-compare" width={14} />}
          rightSection={<Icon icon={open ? 'mdi:chevron-up' : 'mdi:chevron-down'} width={14} />}
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          data-testid="builder-compare-toggle"
        >
          Compare columns
        </Button>
      </Group>
      <Collapse in={open}>
        <Stack gap="xs" data-testid="builder-compare-panel">
          <Group gap="xs" wrap="nowrap" align="flex-end">
            <Select
              size="xs"
              label="From"
              placeholder="A collection"
              data={sources}
              value={source}
              onChange={(v) => {
                setSource(v);
                setTarget(null);
              }}
              allowDeselect={false}
              style={{ flex: 1 }}
              data-testid="builder-compare-source"
            />
            <Icon icon="mdi:arrow-right" width={16} style={{ marginBottom: 8, flexShrink: 0 }} />
            <Select
              size="xs"
              label="To"
              placeholder={source ? 'Another collection' : 'Pick the first one'}
              data={targets}
              value={target}
              onChange={setTarget}
              disabled={!source}
              allowDeselect={false}
              style={{ flex: 1 }}
              data-testid="builder-compare-target"
            />
          </Group>
          {result.status === 'loading' && (
            <Group gap={6}>
              <Loader size={12} />
              <Text size="xs" c="dimmed">
                Comparing the values...
              </Text>
            </Group>
          )}
          {result.status === 'error' && (
            <Text size="xs" c="red">
              The columns could not be compared.
            </Text>
          )}
          {result.status === 'ready' && result.pairs.length === 0 && (
            <Text size="xs" c="dimmed" data-testid="builder-compare-none">
              No column of {source} holds a value that {target} holds.
            </Text>
          )}
          {source &&
            target &&
            result.pairs.map((pair) => (
              <Group
                key={`${pair.source_column}>${pair.target_field}`}
                gap="xs"
                wrap="nowrap"
                justify="space-between"
                data-testid="builder-compare-pair"
                data-source-column={pair.source_column}
                data-target-field={pair.target_field}
              >
                <Group gap={8} wrap="wrap" style={{ minWidth: 0 }}>
                  <Text size="sm" ff="monospace">
                    {source}.{pair.source_column} → {target}
                    {pair.resolver === 'sample_mapping' ? ' (sample mapping)' : `.${pair.target_field}`}
                  </Text>
                  <Badge
                    size="sm"
                    variant="light"
                    color={pair.matched === pair.total ? 'green' : 'yellow'}
                    tt="none"
                  >
                    {pair.partial ? 'At least ' : ''}
                    {pair.matched} of {pair.total} values found
                    {pair.partial ? ' (sample of the files)' : ''}
                  </Badge>
                  <Text size="xs" c="dimmed" ff="monospace">
                    {pair.source_examples.join(', ')}
                  </Text>
                </Group>
                <Button
                  size="compact-xs"
                  variant="light"
                  color={accent.secondary}
                  leftSection={<Icon icon="mdi:plus" width={13} />}
                  style={{ flexShrink: 0 }}
                  onClick={() =>
                    onAdd({
                      source_tag: source,
                      source_column: pair.source_column,
                      target_tag: target,
                      target_field: pair.target_field,
                      resolver: pair.resolver,
                      matched: pair.matched,
                      total: pair.total,
                      source_examples: pair.source_examples,
                      target_examples: pair.target_examples,
                      metadata: false,
                      partial: pair.partial,
                    })
                  }
                  data-testid="builder-compare-add"
                >
                  Add link
                </Button>
              </Group>
            ))}
        </Stack>
      </Collapse>
    </Stack>
  );
};
