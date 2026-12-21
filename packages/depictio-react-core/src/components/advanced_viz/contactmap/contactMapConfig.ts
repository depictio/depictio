import type { ColourScale } from '../colourScales';

/** Square puts genomic position on both axes; triangle rotates the matrix 45
 *  degrees so x alone carries position, on the same scale a `genome_view`
 *  track above it uses, and y carries the separation between the two bins. */
export type ContactMapDisplay = 'square' | 'triangle';

/** One 1D track under a GenomeSpy triangle map. Mirrors `ContactMapTrack`. */
export interface ContactMapTrackConfig {
  kind: 'genes' | 'bars' | 'rect';
  label?: string | null;
  wf_id?: string | null;
  dc_id?: string | null;
  dc_tag?: string | null;
  chrom_col?: string;
  start_col?: string;
  end_col?: string | null;
  value_col?: string | null;
  sample_col?: string | null;
}

/** Mirrors `ContactMapConfig` in depictio/models/components/advanced_viz/configs.py.
 *  Every key a renderer reads has a field there, and `test_advanced_viz_config_alignment`
 *  enforces it. */
export interface ContactMapConfig {
  chrom1_col: string;
  start1_col: string;
  chrom2_col: string;
  start2_col: string;
  count_col: string;
  end1_col?: string | null;
  end2_col?: string | null;
  sample_col?: string | null;
  resolution_col?: string | null;
  chrom?: string | null;
  window_start?: number | null;
  window_end?: number | null;
  /** Tiles naming the same group share one genomic window (pan and zoom). */
  link_group?: string | null;
  log_scale?: boolean;
  colour_scale?: ColourScale;
  balance?: boolean;
  display?: ContactMapDisplay;
  max_separation_bins?: number;
  max_bins?: number;
  // GenomeSpy renderer.
  renderer?: 'plotly' | 'genomespy';
  source?: 'table' | 'hic';
  assembly?: string | null;
  normalization?: string;
  hic_sample?: string | null;
  raster_scheme?: string | null;
  colour_domain?: number[] | null;
  /** `robust` (default) ends the colour scale at the 99th percentile of the window, `full` at its maximum. */
  colour_range?: 'robust' | 'full' | null;
  compare?: { samples: string[] } | null;
  tracks?: ContactMapTrackConfig[];
}
