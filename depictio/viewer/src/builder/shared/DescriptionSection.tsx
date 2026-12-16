/**
 * "About this component": the text behind a tile's info popover.
 *
 * One component, slotted beside `PlacementSection` in every builder.
 * `buildMetadata` saves `config.description` on the base for every component
 * type, so the control must not be copied per builder (card and image each used
 * to carry their own, and the other types had none).
 *
 * Collapsed by default: it is optional, like the placement.
 */
import React from 'react';
import { Textarea } from '@mantine/core';

import { useBuilderStore } from '../store/useBuilderStore';
import { BuilderSection } from './BuilderSections';

export interface DescriptionSectionProps {
  /** Section value — keep it out of the builder's `required` list. */
  itemValue?: string;
}

const DescriptionSection: React.FC<DescriptionSectionProps> = ({ itemValue = 'description' }) => {
  const description = useBuilderStore(
    (s) => (s.config as { description?: string | null }).description ?? '',
  );
  const patchConfig = useBuilderStore((s) => s.patchConfig);

  return (
    <BuilderSection
      value={itemValue}
      icon="mdi:information-outline"
      title="About this component"
      subtitle="What it shows and how to read it, in the tile's info popover"
    >
      <Textarea
        label="Description"
        description="Purpose and reading guide, shown when a viewer opens the tile's info icon."
        placeholder="e.g. Reads per sample after trimming; samples under 1M reads are flagged."
        autosize
        minRows={3}
        value={description}
        onChange={(e) => patchConfig({ description: e.currentTarget.value })}
        data-testid="builder-description-input"
      />
    </BuilderSection>
  );
};

export default DescriptionSection;
