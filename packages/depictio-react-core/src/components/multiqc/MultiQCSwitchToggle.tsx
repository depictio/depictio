import React from 'react';
import { Group, SegmentedControl } from '@mantine/core';

import type { MultiQCSwitches, MultiQCView } from './multiqcSwitches';

/**
 * Counts / Percentages and Log10, as MultiQC draws them (#1501). Shown only for
 * a plot whose config declares the switch; a view setting, never saved.
 */
const MultiQCSwitchToggle: React.FC<{
  switches: MultiQCSwitches;
  view: MultiQCView;
  onChange: (view: MultiQCView) => void;
}> = ({ switches, view, onChange }) => (
  <Group gap="xs" wrap="nowrap" data-testid="multiqc-switches">
    {switches.cp && (
      <SegmentedControl
        size="xs"
        aria-label="Counts or percentages"
        value={view.pct ? 'pct' : 'counts'}
        onChange={(v) => onChange({ ...view, pct: v === 'pct' })}
        data={[
          { value: 'counts', label: switches.counts_label },
          { value: 'pct', label: switches.percent_label },
        ]}
      />
    )}
    {switches.log && (
      <SegmentedControl
        size="xs"
        aria-label="Linear or log scale"
        value={view.log ? 'log' : 'linear'}
        onChange={(v) => onChange({ ...view, log: v === 'log' })}
        data={[
          { value: 'linear', label: 'Linear' },
          { value: 'log', label: switches.log_label },
        ]}
      />
    )}
  </Group>
);

export default MultiQCSwitchToggle;
