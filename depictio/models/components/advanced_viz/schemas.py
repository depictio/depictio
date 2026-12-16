"""Canonical column schemas per viz_kind, plus editor-time binding validation.

Each viz declares a small required schema keyed by ROLE (not by raw column
name). When the user binds a viz to a DC, the editor reads the DC's polars
schema, calls validate_binding(config, dc_schema), and surfaces any
missing-column or wrong-dtype problems in the builder UI.

Per-pipeline recipes are responsible for producing DCs whose columns can
play these roles; the recipe's own OUTPUT_SCHEMA validates the actual
column names + dtypes (see depictio/recipes/__init__.py:validate_schema).
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from depictio.models.components.advanced_viz.configs import (
    EmbeddingConfig,
    ManhattanConfig,
    StackedBarConfig,
    VizConfig,
    VolcanoConfig,
)
from depictio.models.components.types import AdvancedVizKind

# Canonical, viz-side required schema. Role -> set of acceptable polars dtype
# names. We accept dtype NAMES (strings as polars emits via `str(dtype)`)
# rather than polars classes so this module stays import-cheap and works
# against the JSON-stringified schemas the API exposes.
#
# Numeric roles accept the broader family (Int8..Int64, Float32/64) to keep
# the validator forgiving across pipelines that emit different widths.
_INT = frozenset({"Int8", "Int16", "Int32", "Int64", "UInt8", "UInt16", "UInt32", "UInt64"})
_FLOAT = frozenset({"Float32", "Float64"})
_NUMERIC = _INT | _FLOAT
_STRING = frozenset({"String", "Utf8"})
# A membership flag. Recipes that cannot emit a real Boolean write 0/1, so the
# integer types are accepted alongside it rather than rejected as a mismatch.
_BOOLEAN = frozenset({"Boolean"}) | _INT

CANONICAL_SCHEMAS: dict[AdvancedVizKind, dict[str, frozenset[str]]] = {
    # The plain plane: one point per row. Only the two axes are required, which
    # is what lets it bind almost anything; colour, size and the hover/selection
    # label are optional because the twenty-eight code-mode scatters it replaces
    # use them in every combination.
    "scatter_xy": {
        "x": _NUMERIC,
        "y": _NUMERIC,
    },
    # One curve per series over an ordered numeric axis. Deliberately named for
    # the shape, not a domain: a TSS enrichment profile, a fragment-length
    # ladder, a Hill diversity curve and a rank-abundance curve are the same
    # three columns. `rarefaction` is this shape with ecology role names.
    "profile": {
        "series": _STRING,
        "x": _NUMERIC,
        "y": _NUMERIC,
    },
    # The metagene heatmap that sits under a `profile`: one row per region, one
    # column per position offset, rows ordered by signal. Long format, because a
    # wide frame would need one column per bin.
    "signal_matrix": {
        "region_id": _STRING,
        "position": _NUMERIC,
        "value": _NUMERIC,
    },
    # A fusion drawn as its two partners with the retained protein domains laid
    # along them. One row per domain, plus the breakpoint offset per partner.
    "fusion_structure": {
        "fusion_id": _STRING,
        "partner": _STRING,
        "feature": _STRING,
        "start": _NUMERIC,
        "end": _NUMERIC,
    },
    # A locus map: arrow glyphs per coding sequence along a contig, which is how
    # a biosynthetic gene cluster or a resistance cassette is read.
    "gene_arrow_track": {
        "contig": _STRING,
        "feature_id": _STRING,
        "start": _NUMERIC,
        "end": _NUMERIC,
        "strand": _STRING,
    },
    # The GSEA running enrichment score along the ranked gene list, with the set
    # members as a rug underneath.
    "gsea_running_score": {
        "gene_set": _STRING,
        "rank": _NUMERIC,
        "running_es": _FLOAT,
    },
    # Splice junctions as arcs over a genomic interval, weighted by read support.
    "sashimi": {
        "chr": _STRING,
        "start": _NUMERIC,
        "end": _NUMERIC,
        "count": _NUMERIC,
    },
    "volcano": {
        "feature_id": _STRING,
        "effect_size": _FLOAT,
        "significance": _FLOAT,
    },
    "embedding": {
        "sample_id": _STRING,
        "dim_1": _FLOAT,
        "dim_2": _FLOAT,
    },
    "manhattan": {
        "chr": _STRING,
        "pos": _INT,
        "score": _FLOAT,
    },
    # Strand-seq bins (MosaiCatcher counts): one row per cell and bin, the two
    # strands' read counts in two columns. `state` / `sv` / `sv_color` are the
    # optional annotations (see `_OPTIONAL_ROLES`).
    "strandseq": {
        "cell": _STRING,
        "chr": _STRING,
        "start": _INT,
        "end": _INT,
        "watson": _NUMERIC,
        "crick": _NUMERIC,
    },
    # Same three roles as `manhattan`, drawn by GenomeSpy on a locus scale. Kept
    # identical on purpose so any DC a Manhattan binds renders here unchanged;
    # the optional roles (end, sample, category) are what turn the same rows
    # into intervals, per-sample lanes and a coloured coverage profile.
    "genome_view": {
        "chr": _STRING,
        "pos": _INT,
        "score": _FLOAT,
    },
    # `rank` is optional (see `_OPTIONAL_ROLES`): a single-level composition
    # (BUSCO classes, CCS outcomes) has no rank to pick.
    "stacked_bar": {
        "sample_id": _STRING,
        "taxon": _STRING,
        "abundance": _NUMERIC,
    },
    # Phylogenetic validates the *metadata* DC only: the tree DC is a
    # phylogeny-type DC (not tabular) so it has no column schema. The
    # `taxon` role joins metadata rows to tip labels in the tree.
    "phylogenetic": {
        "taxon": _STRING,
    },
    "rarefaction": {
        "sample_id": _STRING,
        "depth": _NUMERIC,
        "metric": _NUMERIC,
    },
    "da_barplot": {
        "feature_id": _STRING,
        "contrast": _STRING,
        "lfc": _FLOAT,
    },
    "enrichment": {
        "term": _STRING,
        "nes": _FLOAT,
        "padj": _FLOAT,
        "gene_count": _NUMERIC,
    },
    # ComplexHeatmap doesn't follow the column-role pattern — its only
    # required column is the row-id (index_column). Numeric matrix columns
    # are inferred from the rest of the DC schema by the Celery worker.
    "complex_heatmap": {
        "index": _STRING,
    },
    # UpSet — no canonical column-role schema; the renderer enumerates
    # binary columns at compute time. Editor validation is a no-op.
    "upset_plot": {},
    "ma": {
        "feature_id": _STRING,
        "avg_log_intensity": _FLOAT,
        "log2_fold_change": _FLOAT,
    },
    "dot_plot": {
        "cluster": _STRING,
        "gene": _STRING,
        "mean_expression": _FLOAT,
        "frac_expressing": _FLOAT,
    },
    "lollipop": {
        "feature_id": _STRING,
        "position": _INT,
        "category": _STRING,
    },
    "qq": {
        "p_value": _FLOAT,
    },
    # Sunburst uses a multi-column `rank_cols` list (no single <role>_col
    # mapping). Only `abundance` validates against the standard pattern;
    # the renderer enforces the rank columns at runtime.
    "sunburst": {
        "abundance": _NUMERIC,
    },
    "oncoplot": {
        "sample_id": _STRING,
        "gene": _STRING,
        "mutation_type": _STRING,
    },
    "coverage_track": {
        "chromosome": _STRING,
        "position": _INT,
        "value": _NUMERIC,
    },
    # Sankey's ``step_cols`` is a multi-column list (no single <role>_col
    # mapping) — like Sunburst's rank_cols. The renderer validates step
    # presence at compute time; the editor enforces ≥2 columns via the
    # Pydantic config's ``min_length=2``.
    "sankey": {},
    "pr_benchmark": {
        "label": _STRING,
        "recall": _FLOAT,
        "precision": _FLOAT,
        "f1": _FLOAT,
    },
    "roc_pr_curve": {
        "recall": _FLOAT,
        "precision": _FLOAT,
    },
    "confusion_matrix": {
        "label": _STRING,
        "tp": _NUMERIC,
        "fp": _NUMERIC,
        "fn": _NUMERIC,
    },
    "metric_ci_bars": {
        "label": _STRING,
        "value": _FLOAT,
        "lower": _FLOAT,
        "upper": _FLOAT,
    },
    # One binned resolution of a Hi-C matrix, one row per (bin, bin) pair,
    # intra- or inter-chromosomal. Coordinate-bound and below the JBrowse
    # boundary: bins, never per-read pairs. Only a triangle needs to be
    # present; the renderer mirrors it (`symmetric`).
    "contact_map": {
        "chrom1": _STRING,
        "start1": _NUMERIC,
        "chrom2": _STRING,
        "start2": _NUMERIC,
        "count": _NUMERIC,
    },
    # Barcode-rank ("knee") curve: one row per barcode rank per sample, UMI
    # count descending with rank. The cell-calling threshold comes from the
    # optional `is_cell` flag, or is estimated from the curve.
    "knee_plot": {
        "sample": _STRING,
        "rank": _NUMERIC,
        "umi_count": _NUMERIC,
    },
    # Ancient-DNA misincorporation profile: frequency of each base change at
    # each position from a read end, for both ends. `end` is "5p" or "3p".
    "damage_profile": {
        "sample": _STRING,
        "end": _STRING,
        "position": _NUMERIC,
        "base_change": _STRING,
        "frequency": _NUMERIC,
    },
    # Two-group comparison computed on demand: one row per observation
    # (cell, sample) named by `index`; the feature columns are inferred like
    # complex_heatmap's matrix. The two groups are the dashboard's saved
    # selection groups, resolved at compute time, not a bound column.
    "group_compare": {
        "index": _STRING,
    },
    # Isoform structures: one row per exon / CDS block of a transcript on a
    # base-pair axis, transcripts stacked per gene.
    "transcript_structure": {
        "transcript_id": _STRING,
        "gene_id": _STRING,
        "chrom": _STRING,
        "start": _NUMERIC,
        "end": _NUMERIC,
        "feature": _STRING,
        "strand": _STRING,
    },
    # Copy-number profile: one row per bin or per called segment with its
    # log2 ratio; the optional `segment` role tells the two apart.
    "cnv_profile": {
        "sample": _STRING,
        "chrom": _STRING,
        "start": _NUMERIC,
        "end": _NUMERIC,
        "log2": _NUMERIC,
    },
    # Chord diagram: one row per link between two loci (fusion partners,
    # structural-variant breakends, translocations).
    "genome_chord": {
        "chrom_a": _STRING,
        "pos_a": _NUMERIC,
        "chrom_b": _STRING,
        "pos_b": _NUMERIC,
    },
    # Karyotype: one row per feature (a gene, a variant, a bin) on a
    # chromosome; the bars come from the chromosomes the rows name.
    "ideogram": {
        "chrom": _STRING,
        "start": _NUMERIC,
        "end": _NUMERIC,
    },
    # One row read as text. Only the identifier is a role: every other column
    # of the collection is a field the card can show, so listing them here
    # would be a second copy of the schema that goes stale on the next
    # pipeline release.
    "record_card": {
        "id": _STRING,
    },
    # One polyline per sample across N numeric axes. The axes are inferred
    # from the numeric columns the same way `complex_heatmap` infers its
    # matrix, so only the line identity is a required role.
    "parallel_coordinates": {
        "sample": _STRING,
    },
    # Protein kinds (lot 3). The 3D structure and the sequence track read a
    # residue or variant table where only the residue number is required: the
    # structure itself comes from an indexed_file DC (pdb / mmcif) or from the
    # structure resolver, and every other column only colours or marks it.
    "molecule_3d": {
        "position": _NUMERIC,
    },
    # One row per aligned sequence; every row of one `msa_id` has the same
    # length (a3m insertions removed by the recipe). The `sequence` role binds
    # `sequence_col`, whose canonical column is `aligned_sequence`.
    "msa": {
        "msa_id": _STRING,
        "seq_id": _STRING,
        "sequence": _STRING,
    },
    "sequence_track": {
        "position": _NUMERIC,
    },
    # Protein kinds, wave 2. `hmm_logo` is keyed by the match state of a profile
    # HMM (`profile_source: hmm`, the default; the long table of
    # `recipes/lib/hmm.py`). Its other mode, `profile_source: msa`, binds an
    # alignment table instead: see `_HMM_LOGO_MSA_REQUIRED` and `_roles_for`.
    "hmm_logo": {
        "state": _NUMERIC,
        "letter": _STRING,
        "emission": _FLOAT,
    },
    # One row per residue (and per source): the residue number and the state
    # called there. The probabilities only shade and stack it.
    "secondary_structure": {
        "position": _NUMERIC,
        "state": _STRING,
    },
    # One row per domain hit: the protein, its span and its label. `start` and
    # `end` are the envelope on the protein, not the HMM states.
    "domain_architecture": {
        "entity": _STRING,
        "start": _NUMERIC,
        "end": _NUMERIC,
        "label": _STRING,
    },
    # The matrix itself comes from a companion `pae` indexed_file DC; the bound
    # residue table only gives the axes their residue numbers (and pLDDT).
    "pae_matrix": {
        "position": _NUMERIC,
    },
    # The angles are computed in the browser from the structure's backbone; the
    # bound residue table only colours the points.
    "ramachandran": {
        "position": _NUMERIC,
    },
    # Top-N features ranked by a score, each with its distribution across
    # samples. Only the feature and its score are required: the distribution
    # comes either long form (`value`, one row per feature and sample) or
    # pre-aggregated (`q1` / `median` / `q3`), both optional roles here, and
    # `validate_binding` reports a binding that gives neither.
    "ranked_distribution": {
        "feature_id": _STRING,
        "score": _NUMERIC,
    },
    # One row per segmented cell: its id and its centroid in the frame of the
    # image it was segmented from (mcquant's CellID / X_centroid / Y_centroid).
    # The id is a string or an integer, because mcquant writes an integer
    # label and a multi-image table a sample-qualified string.
    "spatial_cells": {
        "cell_id": _STRING | _INT,
        "x": _NUMERIC,
        "y": _NUMERIC,
    },
    # One row per allele call: a sample, a locus and the allele called there,
    # two rows per diploid locus (OptiType's A1/A2 melted long, LILAC as it is).
    # The allele is a nomenclature string ("HLA-A*02:01:01"), parsed and
    # truncated to the display resolution by the renderer.
    "allele_grid": {
        "sample_id": _STRING,
        "locus": _STRING,
        "allele": _STRING,
    },
    # One row per individual of a PED-like table: who it is, who its parents
    # are (0, empty or null for a founder), its sex and its affected status.
    # Identifiers may be numbers or strings (a PED file writes either), and sex
    # and status are 1 / 2 / 0 codes or words, so they accept both.
    # A leaderboard needs a name to show and a number to order by; everything
    # else it draws is a column named in the config (``columns``,
    # ``popover_columns``), so listing them as roles would be a second copy of
    # the schema that goes stale on the next pipeline release.
    "ranked_table": {
        "title": _STRING | _INT,
        "score": _NUMERIC,
    },
    "pedigree": {
        "individual": _STRING | _INT,
        "father": _STRING | _INT,
        "mother": _STRING | _INT,
        "sex": _NUMERIC | _STRING,
        "status": _NUMERIC | _STRING,
    },
}

# Per-role column-name aliases used by `suggest_viz_kinds`. The suggester
# matches schemas against viz kinds by checking that each required role has
# a column whose NAME is in the role's alias set AND whose dtype is in the
# role's accepted dtype set (CANONICAL_SCHEMAS above). Pure dtype matches no
# longer count toward confidence — they were turning every Numeric+String
# DC into a 13-viz suggestion soup.
#
# Aliases are matched case-insensitively. Each set contains the literal role
# name plus common real-world variants (nf-core / QIIME2 / DESeq2 outputs,
# typical short forms). When adding support for a new tool output whose columns
# map to a viz role, mirror those column names here so the dtype-aware suggester
# surfaces the matching viz kind.
# Shared by the protein kinds (molecule_3d, sequence_track).
_RESIDUE_POSITION_NAMES = frozenset(
    {"position", "residue_number", "resnum", "resi", "aa_pos", "protein_position", "pos"}
)
_PROTEIN_ENTITY_NAMES = frozenset(
    {"entity", "protein", "uniprot", "gene", "target", "structure_id"}
)

ROLE_NAMES: dict[AdvancedVizKind, dict[str, frozenset[str]]] = {
    "volcano": {
        "feature_id": frozenset(
            {
                "feature_id",
                "gene_id",
                "id",
                "gene",
                "feature",
                "name",
                "symbol",
            }
        ),
        "effect_size": frozenset(
            {
                "effect_size",
                "log2foldchange",
                "log2_fold_change",
                "lfc",
                "logfc",
                "log2fc",
                "fc",
            }
        ),
        "significance": frozenset(
            {
                "significance",
                "padj",
                "pvalue",
                "p_value",
                "p_adj",
                "q_val",
                "qvalue",
                "qval",
                "fdr",
            }
        ),
    },
    "embedding": {
        "sample_id": frozenset({"sample_id", "sample-id", "sample"}),
        "dim_1": frozenset(
            {
                "dim_1",
                "dim1",
                "x",
                "pc1",
                "pca1",
                "umap1",
                "umap_1",
                "tsne1",
                "tsne_1",
                "comp1",
            }
        ),
        "dim_2": frozenset(
            {
                "dim_2",
                "dim2",
                "y",
                "pc2",
                "pca2",
                "umap2",
                "umap_2",
                "tsne2",
                "tsne_2",
                "comp2",
            }
        ),
    },
    "manhattan": {
        "chr": frozenset({"chr", "chrom", "chromosome", "#chrom"}),
        "pos": frozenset({"pos", "position", "bp"}),
        "score": frozenset(
            {
                "score",
                "p_value",
                "pvalue",
                "p",
                "neg_log_p",
                "minus_log10_p",
                "af",
            }
        ),
    },
    "strandseq": {
        "cell": frozenset({"cell", "cell_id", "library", "sample_cell", "barcode"}),
        "chr": frozenset({"chr", "chrom", "chromosome", "#chrom", "contig"}),
        "start": frozenset({"start", "chromstart", "bin_start", "begin"}),
        "end": frozenset({"end", "chromend", "bin_end", "stop"}),
        "watson": frozenset({"watson", "w", "w_count", "watson_count", "minus", "reads_w"}),
        "crick": frozenset({"crick", "c", "c_count", "crick_count", "plus", "reads_c"}),
        "state": frozenset({"state", "strand_state", "class", "strandstate"}),
        "sv": frozenset({"sv", "sv_call", "sv_class", "call"}),
        "sv_color": frozenset({"sv_color", "color", "colour", "sv_colour"}),
    },
    "genome_view": {
        "chr": frozenset({"chr", "chrom", "chromosome", "#chrom", "contig"}),
        "pos": frozenset({"pos", "position", "bp", "start", "chromstart"}),
        "score": frozenset(
            {
                "score",
                "p_value",
                "pvalue",
                "neg_log_p",
                "minus_log10_p",
                "af",
                "coverage",
                "depth",
                "value",
                "signal",
            }
        ),
    },
    "stacked_bar": {
        "sample_id": frozenset({"sample_id", "sample-id", "sample"}),
        "taxon": frozenset(
            {"taxon", "taxonomy", "lineage", "name", "otu", "otu_id", "asv", "taxa"}
        ),
        "rank": frozenset({"rank", "taxonomy_lvl", "level", "taxon_rank"}),
        "abundance": frozenset(
            {
                "abundance",
                "rel_abundance",
                "relative_abundance",
                "new_est_reads",
                "fraction_total_reads",
                "count",
                "reads",
                "frequency",
            }
        ),
    },
    "phylogenetic": {
        "taxon": frozenset({"taxon", "tip", "tip_label", "label", "leaf", "name"}),
    },
    "rarefaction": {
        "sample_id": frozenset({"sample_id", "sample-id", "sample"}),
        "depth": frozenset({"depth", "sampling_depth", "rarefaction_depth"}),
        "metric": frozenset(
            {
                "metric",
                "shannon",
                "observed_features",
                "faith_pd",
                "evenness",
                "chao1",
                "simpson",
                "value",
            }
        ),
    },
    "da_barplot": {
        "feature_id": frozenset({"feature_id", "id", "name", "gene"}),
        "contrast": frozenset({"contrast", "comparison", "group"}),
        "lfc": frozenset({"lfc", "log2fc", "log2_fold_change", "logfc"}),
    },
    "enrichment": {
        "term": frozenset({"term", "pathway", "go_term", "gene_set", "description"}),
        "nes": frozenset({"nes", "normalized_enrichment_score"}),
        "padj": frozenset({"padj", "p_adj", "fdr", "q_val", "qvalue"}),
        "gene_count": frozenset({"gene_count", "size", "n_genes", "count"}),
    },
    "complex_heatmap": {
        # complex_heatmap's only required role is a string row-id — make it
        # explicit rather than matching any String column.
        "index": frozenset(
            {
                "index",
                "id",
                "feature_id",
                "gene_id",
                "sample_id",
                "name",
                "row",
            }
        ),
    },
    "upset_plot": {},
    "ma": {
        "feature_id": frozenset({"feature_id", "gene_id", "id"}),
        "avg_log_intensity": frozenset(
            {
                "avg_log_intensity",
                "basemean",
                "log_basemean",
                "log_intensity",
                "a",
            }
        ),
        "log2_fold_change": frozenset(
            {
                "log2_fold_change",
                "log2foldchange",
                "lfc",
                "logfc",
                "m",
            }
        ),
    },
    "dot_plot": {
        "cluster": frozenset({"cluster", "celltype", "cell_type", "group"}),
        "gene": frozenset({"gene", "feature", "marker"}),
        "mean_expression": frozenset(
            {
                "mean_expression",
                "avg_expression",
                "mean_expr",
            }
        ),
        "frac_expressing": frozenset(
            {
                "frac_expressing",
                "pct_expressing",
                "frac",
                "pct",
            }
        ),
    },
    "lollipop": {
        "feature_id": frozenset({"feature_id", "gene", "feature"}),
        "position": frozenset({"position", "pos", "aa_pos", "site"}),
        "category": frozenset({"category", "effect", "type", "consequence"}),
        # Optional roles are scored against their own name server-side
        # (`_score_kind` only consults this map for required roles), but the
        # backend-less picker in Tool Studio ranks every role's candidates
        # through `role_names`; without these a `label` binding offers the
        # DC's string columns in alphabetical order.
        "label": frozenset({"label", "name", "gene_name", "symbol", "gene_symbol"}),
    },
    "qq": {
        "p_value": frozenset({"p_value", "pvalue", "p", "padj", "fdr"}),
    },
    "sunburst": {
        "abundance": frozenset(
            {
                "abundance",
                "rel_abundance",
                "relative_abundance",
                "count",
                "reads",
                "frequency",
                "new_est_reads",
                "fraction_total_reads",
            }
        ),
    },
    "oncoplot": {
        "sample_id": frozenset({"sample_id", "sample", "tumor_sample_barcode"}),
        "gene": frozenset({"gene", "hugo_symbol"}),
        "mutation_type": frozenset(
            {
                "mutation_type",
                "variant_classification",
                "effect",
                "consequence",
            }
        ),
    },
    "coverage_track": {
        "chromosome": frozenset({"chromosome", "chrom", "chr", "#chrom"}),
        "position": frozenset({"position", "pos", "start"}),
        "value": frozenset({"value", "coverage", "depth", "score"}),
    },
    "sankey": {},
    "pr_benchmark": {
        "label": frozenset({"label", "tool", "caller", "sample", "name"}),
        "recall": frozenset({"recall", "sensitivity", "tpr"}),
        "precision": frozenset({"precision", "ppv"}),
        "f1": frozenset({"f1", "f1_score", "fmeasure"}),
    },
    "roc_pr_curve": {
        "recall": frozenset({"recall", "sensitivity", "tpr"}),
        "precision": frozenset({"precision", "ppv"}),
    },
    "confusion_matrix": {
        "label": frozenset({"label", "tool", "caller", "sample", "name"}),
        "tp": frozenset({"tp", "tp_comp", "tp_base", "true_positives"}),
        "fp": frozenset({"fp", "false_positives"}),
        "fn": frozenset({"fn", "false_negatives"}),
    },
    "metric_ci_bars": {
        "label": frozenset({"label", "tool", "caller", "sample", "name"}),
        "value": frozenset({"value", "precision", "recall", "f1"}),
        "lower": frozenset({"lower", "ci_lower", "recall_lower", "precision_lower"}),
        "upper": frozenset({"upper", "ci_upper", "recall_upper", "precision_upper"}),
    },
    "scatter_xy": {
        "x": frozenset({"x", "x_value", "value_x"}),
        "y": frozenset({"y", "y_value", "value_y"}),
        "label": frozenset({"label", "name", "id", "feature_id", "sample", "sample_id"}),
        "color": frozenset({"color", "colour", "group", "category", "class", "condition"}),
        "size": frozenset({"size", "weight", "count", "n", "magnitude"}),
    },
    "profile": {
        "series": frozenset({"series", "sample", "sample_id", "group", "curve", "track"}),
        "x": frozenset({"x", "position", "distance", "offset", "bin", "depth", "tss_distance"}),
        "y": frozenset({"y", "value", "signal", "score", "coverage", "mean", "enrichment"}),
    },
    "signal_matrix": {
        "region_id": frozenset({"region_id", "peak_id", "region", "interval_id", "id", "name"}),
        "position": frozenset({"position", "offset", "bin", "distance", "tss_distance", "x"}),
        "value": frozenset({"value", "signal", "score", "coverage", "count", "enrichment"}),
    },
    "fusion_structure": {
        "fusion_id": frozenset({"fusion_id", "fusion", "fusion_name", "name", "id"}),
        "partner": frozenset({"partner", "gene", "gene_name", "side", "partner_gene"}),
        "feature": frozenset({"feature", "domain", "domain_name", "pfam", "name"}),
        "start": frozenset({"start", "begin", "from", "aa_start", "domain_start"}),
        "end": frozenset({"end", "stop", "to", "aa_end", "domain_end"}),
    },
    "gene_arrow_track": {
        "contig": frozenset({"contig", "chr", "chrom", "chromosome", "scaffold", "seqid"}),
        "feature_id": frozenset({"feature_id", "gene_id", "locus_tag", "id", "name", "gene"}),
        "start": frozenset({"start", "begin", "from", "feature_start"}),
        "end": frozenset({"end", "stop", "to", "feature_end"}),
        "strand": frozenset({"strand", "sense", "orientation", "direction"}),
    },
    "gsea_running_score": {
        "gene_set": frozenset({"gene_set", "geneset", "pathway", "term", "set", "id"}),
        "rank": frozenset({"rank", "rank_in_list", "position", "index", "order"}),
        "running_es": frozenset({"running_es", "running_score", "res", "enrichment_score", "es"}),
    },
    "sashimi": {
        "chr": frozenset({"chr", "chrom", "chromosome", "contig", "seqid", "reference"}),
        "start": frozenset({"start", "begin", "donor", "intron_start", "junction_start"}),
        "end": frozenset({"end", "stop", "acceptor", "intron_end", "junction_end"}),
        "count": frozenset({"count", "reads", "n_reads", "unique_reads", "support", "depth"}),
    },
    "contact_map": {
        "chrom1": frozenset({"chrom1", "chr1", "chromosome1", "chrom_1", "chr_1", "chrom_a"}),
        "start1": frozenset({"start1", "start_1", "pos1", "bin1", "bin1_start", "start_a"}),
        "chrom2": frozenset({"chrom2", "chr2", "chromosome2", "chrom_2", "chr_2", "chrom_b"}),
        "start2": frozenset({"start2", "start_2", "pos2", "bin2", "bin2_start", "start_b"}),
        "count": frozenset({"count", "contacts", "value", "score", "balanced", "iced", "n"}),
        "sample": frozenset({"sample", "sample_id", "library", "replicate"}),
        "end1": frozenset({"end1", "end_1", "bin1_end", "end_a"}),
        "end2": frozenset({"end2", "end_2", "bin2_end", "end_b"}),
        "resolution": frozenset({"resolution", "bin_size", "binsize"}),
    },
    "knee_plot": {
        "sample": frozenset({"sample", "sample_id", "library", "run"}),
        "rank": frozenset({"rank", "barcode_rank", "index", "order"}),
        "umi_count": frozenset({"umi_count", "umis", "umi", "total_umi", "counts", "total"}),
        "is_cell": frozenset({"is_cell", "cell", "called", "filtered", "in_filtered"}),
    },
    "damage_profile": {
        "sample": frozenset({"sample", "sample_id", "library", "run"}),
        "end": frozenset({"end", "read_end", "side", "terminus", "strand_end"}),
        "position": frozenset({"position", "pos", "offset", "distance", "cycle"}),
        "base_change": frozenset({"base_change", "change", "substitution", "mutation", "type"}),
        "frequency": frozenset({"frequency", "freq", "rate", "fraction", "value", "damage"}),
    },
    "group_compare": {
        "index": frozenset({"index", "cell_id", "barcode", "cell", "sample_id", "sample", "id"}),
    },
    "transcript_structure": {
        "transcript_id": frozenset(
            {"transcript_id", "transcript", "isoform_id", "isoform", "tx_id"}
        ),
        "gene_id": frozenset({"gene_id", "gene", "gene_name", "symbol"}),
        "chrom": frozenset({"chrom", "chr", "chromosome", "contig", "seqid", "seqname"}),
        "start": frozenset({"start", "begin", "from", "exon_start", "block_start"}),
        "end": frozenset({"end", "stop", "to", "exon_end", "block_end"}),
        "feature": frozenset({"feature", "feature_type", "type", "block", "block_type"}),
        "strand": frozenset({"strand", "sense", "orientation"}),
    },
    "cnv_profile": {
        "sample": frozenset({"sample", "sample_id", "tumour", "tumor", "library", "id"}),
        "chrom": frozenset({"chrom", "chr", "chromosome", "contig", "seqid"}),
        "start": frozenset({"start", "begin", "bin_start", "from", "loc_start"}),
        "end": frozenset({"end", "stop", "bin_end", "to", "loc_end"}),
        "log2": frozenset(
            {"log2", "log2_ratio", "log2ratio", "ratio", "logr", "lrr", "depth_ratio", "seg_mean"}
        ),
    },
    "genome_chord": {
        "chrom_a": frozenset(
            {"chrom_a", "chrom1", "chr1", "chr_a", "left_chrom", "chromosome_1", "chrom_left"}
        ),
        "pos_a": frozenset(
            {"pos_a", "pos1", "start1", "breakpoint1", "left_pos", "pos_left", "start_a"}
        ),
        "chrom_b": frozenset(
            {"chrom_b", "chrom2", "chr2", "chr_b", "right_chrom", "chromosome_2", "chrom_right"}
        ),
        "pos_b": frozenset(
            {"pos_b", "pos2", "start2", "breakpoint2", "right_pos", "pos_right", "start_b"}
        ),
    },
    # BUSCO's full_table writes `Sequence`, `Gene Start`, `Gene End`; a binned
    # VCF density table writes `bin_start` / `bin_end`.
    "ideogram": {
        "chrom": frozenset(
            {"chrom", "chr", "chromosome", "contig", "seqid", "seqname", "sequence", "scaffold"}
        ),
        "start": frozenset({"start", "begin", "gene_start", "bin_start", "from"}),
        "end": frozenset({"end", "stop", "gene_end", "bin_end", "to"}),
        "value": frozenset(
            {"value", "density", "count", "variant_count", "n_variants", "score", "depth"}
        ),
        "category": frozenset({"category", "status", "busco_status", "class", "type"}),
        "sample": frozenset({"sample", "sample_id", "genome", "assembly", "library", "id"}),
        "label": frozenset({"label", "name", "busco_id", "gene", "gene_name", "feature"}),
        "chrom_length": frozenset(
            {"chrom_length", "chrom_len", "length", "sequence_length", "seq_length", "size"}
        ),
    },
    "record_card": {
        "id": frozenset({"id", "sample", "sample_id", "run_id", "library", "name", "feature_id"}),
        "title": frozenset({"title", "name", "label", "description", "sample_name"}),
    },
    "parallel_coordinates": {
        "sample": frozenset({"sample", "sample_id", "library", "run", "run_id", "id", "name"}),
        "group": frozenset({"group", "condition", "treatment", "batch", "category", "class"}),
    },
    "molecule_3d": {
        "position": _RESIDUE_POSITION_NAMES,
        "entity": _PROTEIN_ENTITY_NAMES,
        "chain": frozenset({"chain", "chain_id", "auth_asym_id"}),
        "value": frozenset({"value", "plddt", "score", "bfactor", "b_factor", "vaf"}),
        "category": frozenset({"category", "consequence", "domain", "secondary_structure", "ss"}),
        "ref_aa": frozenset({"ref_aa", "ref", "wt_aa", "reference_aa", "aa_ref"}),
        "alt_aa": frozenset({"alt_aa", "alt", "mut_aa", "alternate_aa", "aa_alt"}),
        "label": frozenset({"label", "hgvsp", "protein_change", "aa_change", "name"}),
        "uniprot": frozenset({"uniprot", "uniprot_id", "accession", "uniprot_accession"}),
        "gene": frozenset({"gene", "gene_name", "symbol", "gene_symbol"}),
        "sequence": frozenset({"sequence", "protein_sequence", "aa_sequence", "seq"}),
    },
    "msa": {
        "msa_id": frozenset({"msa_id", "alignment_id", "family", "entity", "query", "target"}),
        "seq_id": frozenset({"seq_id", "sequence_id", "id", "name", "accession", "hit"}),
        "sequence": frozenset(
            {"aligned_sequence", "alignment", "aligned_seq", "sequence", "seq", "aln"}
        ),
        "rank": frozenset({"rank", "order", "index", "hit_rank"}),
        "identity": frozenset({"identity", "pident", "seq_identity", "percent_identity"}),
        "coverage": frozenset({"coverage", "cov", "query_coverage", "qcov"}),
    },
    "sequence_track": {
        "position": _RESIDUE_POSITION_NAMES,
        "entity": _PROTEIN_ENTITY_NAMES,
        "residue": frozenset({"residue", "aa", "amino_acid", "resn", "residue_name"}),
        "value": frozenset({"value", "plddt", "score", "conservation", "disorder"}),
        "category": frozenset({"category", "secondary_structure", "ss", "domain", "region"}),
    },
    # The profile table of `recipes/lib/hmm.py`. The msa-mode roles are not
    # listed: the suggester only ever reads the default (hmm) mode, and an
    # alignment table is the `msa` kind's.
    "hmm_logo": {
        "state": frozenset(
            {"hmm_position", "hmm_pos", "hmm_state", "hmm_node", "match_state", "state", "node"}
        ),
        "letter": frozenset({"hmm_letter", "letter", "residue_letter", "amino_acid", "symbol"}),
        "emission": frozenset(
            {
                "emission",
                "emission_prob",
                "emission_probability",
                "match_emission",
                "probability",
                "frequency",
            }
        ),
        "entity": _PROTEIN_ENTITY_NAMES,
        "position": _RESIDUE_POSITION_NAMES,
        "model": frozenset(
            {"hmm_name", "model", "model_name", "hmm", "profile", "profile_name", "family"}
        ),
        "insert_prob": frozenset(
            {"insert_prob", "insert_probability", "insert_p", "ins_prob", "insert_occupancy"}
        ),
        "insert_length": frozenset(
            {"insert_length", "insert_len", "expected_insert_length", "ins_len"}
        ),
        "occupancy": frozenset({"occupancy", "match_occupancy", "occ"}),
        "consensus": frozenset({"consensus", "consensus_residue", "consensus_seq"}),
        "rf": frozenset({"rf", "reference_annotation"}),
        "cs": frozenset({"cs", "consensus_structure"}),
    },
    "secondary_structure": {
        "position": _RESIDUE_POSITION_NAMES,
        "state": frozenset(
            {"ss_code", "ss", "ss_state", "secondary_structure", "sec_struct", "dssp", "dssp_code"}
        ),
        "entity": _PROTEIN_ENTITY_NAMES,
        "residue": frozenset({"residue", "aa", "amino_acid", "resn", "residue_name"}),
        "source": frozenset({"source", "method", "predictor", "tool", "ss_source", "database"}),
        "p_helix": frozenset({"p_helix", "prob_helix", "helix_prob", "helix_probability"}),
        "p_strand": frozenset(
            {"p_strand", "prob_strand", "strand_prob", "strand_probability", "p_sheet"}
        ),
        "p_coil": frozenset({"p_coil", "prob_coil", "coil_prob", "coil_probability"}),
        "confidence": frozenset({"confidence", "ss_confidence", "conf", "value", "score"}),
    },
    "domain_architecture": {
        "entity": _PROTEIN_ENTITY_NAMES
        | frozenset({"protein_id", "sequence_id", "seq_id", "query"}),
        "start": frozenset({"start", "domain_start", "env_from", "env_start", "begin"}),
        "end": frozenset({"end", "domain_end", "env_to", "env_end", "stop"}),
        "label": frozenset(
            {"label", "domain", "domain_name", "family", "name", "hmm_name", "pfam", "hmm"}
        ),
        "protein_length": frozenset(
            {"protein_length", "sequence_length", "seq_length", "target_length", "tlen", "length"}
        ),
        "hmm_from": frozenset({"hmm_from", "hmm_start"}),
        "hmm_to": frozenset({"hmm_to", "hmm_end"}),
        "hmm_length": frozenset({"hmm_length", "hmm_len", "model_length", "qlen"}),
        "hmm_coverage": frozenset({"hmm_coverage", "hmm_cov", "domain_coverage", "coverage"}),
        "evalue": frozenset({"i_evalue", "evalue", "e_value", "c_evalue", "independent_evalue"}),
        "source": frozenset({"source", "database", "member_database", "db"}),
        "description": frozenset({"description", "domain_description", "desc"}),
        "accession": frozenset({"accession", "pfam_acc", "interpro_acc", "hmm_acc"}),
    },
    "pae_matrix": {
        "position": _RESIDUE_POSITION_NAMES,
        "entity": _PROTEIN_ENTITY_NAMES,
        "value": frozenset({"value", "plddt", "score", "bfactor", "b_factor"}),
        "chain": frozenset({"chain", "chain_id", "auth_asym_id"}),
    },
    "ramachandran": {
        "position": _RESIDUE_POSITION_NAMES,
        "entity": _PROTEIN_ENTITY_NAMES,
        "chain": frozenset({"chain", "chain_id", "auth_asym_id"}),
        "value": frozenset({"value", "plddt", "score", "bfactor", "b_factor"}),
        "category": frozenset({"category", "secondary_structure", "ss", "domain", "region"}),
        "uniprot": frozenset({"uniprot", "uniprot_id", "accession", "uniprot_accession"}),
        "gene": frozenset({"gene", "gene_name", "symbol", "gene_symbol"}),
        "sequence": frozenset({"sequence", "protein_sequence", "aa_sequence", "seq"}),
    },
    # nf-core/stableexpression's `all_genes_summary.csv` names, plus the
    # generic ones a housekeeping or NanoString normaliser table carries. The
    # score aliases are deliberately specific: a bare `score` column is far
    # too common to make every table a ranked distribution.
    "ranked_distribution": {
        "feature_id": frozenset({"feature_id", "gene_id", "ensembl_gene_id", "gene", "probe_id"}),
        "score": frozenset(
            {
                "stability_score",
                "stability",
                "stability_value",
                "normfinder_stability",
                "genorm_m",
                "m_value",
                "coefficient_of_variation",
                "cv",
                "robust_cv",
            }
        ),
        "rank": frozenset({"rank", "stability_rank", "gene_rank"}),
        "label": frozenset({"label", "gene_name", "symbol", "gene_symbol", "name"}),
        "group": frozenset({"section", "group", "category", "expression_level", "class"}),
        "value": frozenset({"value", "normalised_count", "normalized_count", "expression", "tpm"}),
        "q1": frozenset({"q1", "quartile_1", "q25", "p25", "first_quartile"}),
        "median": frozenset({"median", "q2", "q50", "p50"}),
        "q3": frozenset({"q3", "quartile_3", "q75", "p75", "third_quartile"}),
        "lower": frozenset({"lower", "lower_fence", "whisker_low", "min", "p5"}),
        "upper": frozenset({"upper", "upper_fence", "whisker_high", "max", "p95"}),
        "mean": frozenset({"mean", "average", "avg"}),
    },
    # mcquant (nf-core/mcmicro), Xenium `cells.csv`, molkart and SpatialData
    # tables. Names are matched after snake_casing, so `X_centroid` is
    # `x_centroid` here.
    "spatial_cells": {
        "cell_id": frozenset(
            {"cell_id", "cellid", "cell", "cell_uid", "object_id", "objectnumber", "cell_label"}
        ),
        "x": frozenset(
            {
                "x_centroid",
                "centroid_x",
                "x_location",
                "x_position",
                "center_x",
                "cell_x",
                "x_coord",
                "spatial_x",
                "x",
            }
        ),
        "y": frozenset(
            {
                "y_centroid",
                "centroid_y",
                "y_location",
                "y_position",
                "center_y",
                "cell_y",
                "y_coord",
                "spatial_y",
                "y",
            }
        ),
        "value": frozenset({"value", "intensity", "mean_intensity", "expression"}),
        "category": frozenset(
            {"category", "cell_type", "celltype", "phenotype", "cluster", "annotation"}
        ),
        "sample": frozenset({"sample", "sample_id", "image", "roi", "fov", "core"}),
        "area": frozenset({"area", "cell_area", "nucleus_area", "size"}),
    },
    # The names OptiType (melted), LILAC, arcasHLA and HLA-HD write. `gene` is
    # LILAC's locus column ("HLA-A"), which is why it is an alias of the locus
    # rather than of anything gene-like.
    "allele_grid": {
        "sample_id": frozenset({"sample_id", "sample", "sample_name", "subject", "donor"}),
        "locus": frozenset({"locus", "hla_locus", "gene", "hla_gene", "hla"}),
        "allele": frozenset({"allele", "hla_allele", "genotype", "allele_name", "call"}),
        "haplotype": frozenset({"haplotype", "hap", "allele_index", "copy", "chromosome_copy"}),
        "category": frozenset({"category", "hla_class", "class", "mhc_class", "locus_class"}),
        "value": frozenset({"value", "objective", "score", "quality", "confidence"}),
        "reads": frozenset({"reads", "read_count", "n_reads", "fragments", "ref_fragments"}),
    },
    # The PED header (FID IID PAT MAT SEX PHENOTYPE) and the names peddy, somalier
    # and nf-core samplesheets write.
    # Rank-score vocabulary of the callers that rank candidates: GADO / Genmod
    # (raredisease), the DROP result tables, and plain "rank_score" columns.
    "ranked_table": {
        "title": frozenset(
            {
                "title",
                "gene",
                "gene_name",
                "gene_symbol",
                "hgnc_symbol",
                "symbol",
                "candidate",
                "variant_id",
                "variant",
            }
        ),
        "score": frozenset(
            {
                "score",
                "rank_score",
                "ranking_score",
                "priority_score",
                "priority",
                "combined_score",
                "weighted_score",
            }
        ),
        "subtitle": frozenset(
            {"subtitle", "hgvs", "hgvs_p", "hgvsp", "hgvs_c", "change", "protein_change"}
        ),
        "rank": frozenset({"rank", "ranking", "rank_position", "position_in_rank"}),
    },
    "pedigree": {
        "individual": frozenset(
            {"individual", "individual_id", "iid", "sample", "sample_id", "person", "id"}
        ),
        "father": frozenset({"father", "father_id", "paternal_id", "pat", "dad", "paternal"}),
        "mother": frozenset({"mother", "mother_id", "maternal_id", "mat", "mom", "maternal"}),
        "sex": frozenset({"sex", "gender", "reported_sex", "inferred_sex"}),
        "status": frozenset(
            {"status", "affected", "phenotype", "affection", "affected_status", "disease_status"}
        ),
        "family": frozenset({"family", "family_id", "fid", "pedigree", "kindred"}),
        "label": frozenset({"label", "name", "display_name", "sample_name"}),
        "deceased": frozenset({"deceased", "dead", "is_deceased", "vital_status"}),
        "proband": frozenset({"proband", "is_proband", "index_case", "index", "propositus"}),
    },
}


# Optional roles — validated only if the user has bound a column for them.
_OPTIONAL_ROLES: dict[AdvancedVizKind, dict[str, frozenset[str]]] = {
    "volcano": {
        "label": _STRING,
        "category": _STRING,
        # Each adds a view to the volcano's View switch: QQ, MA.
        "p_value": _FLOAT,
        "avg_log_intensity": _FLOAT,
    },
    "embedding": {
        "dim_3": _FLOAT,
        "cluster": _STRING,
        "color": _NUMERIC | _STRING,
    },
    "manhattan": {
        "feature": _STRING,
        "effect": _FLOAT,
    },
    "strandseq": {
        "state": _STRING,
        "sv": _STRING,
        "sv_color": _STRING,
    },
    # `end` makes a row an interval (peak, coverage bin), `sample` stacks one
    # lane per sample on a shared genome axis, `category` colours the marks by
    # a per-row annotation (gene region, peak caller) instead of by chromosome.
    "genome_view": {
        "feature": _STRING,
        "end": _INT,
        "sample": _STRING,
        "category": _STRING,
    },
    # A level column turns the bars into a rank picker (Phylum / Genus, region
    # class / feature); without one the composition is drawn as it comes.
    "stacked_bar": {"rank": _STRING},
    "phylogenetic": {
        "color": _NUMERIC | _STRING,
        "label": _STRING,
    },
    "rarefaction": {
        "iter": _NUMERIC,
        "group": _STRING,
    },
    "da_barplot": {
        "significance": _FLOAT,
        "label": _STRING,
    },
    "enrichment": {
        "source": _STRING,
    },
    "complex_heatmap": {},
    "upset_plot": {},
    "ma": {
        "significance": _FLOAT,
        "label": _STRING,
    },
    "dot_plot": {},
    "lollipop": {
        "effect": _FLOAT,
        # Names the stem. `feature_id` is the lane, not the mark, so a lollipop
        # keyed on a contrast or a chromosome has no way to say which gene a
        # stem is without this.
        "label": _STRING,
    },
    "qq": {
        "feature_id": _STRING,
        "category": _STRING,
    },
    "sunburst": {},
    "oncoplot": {},
    "coverage_track": {
        "end": _INT,
        "sample": _STRING,
        "category": _STRING,
    },
    # The weight of each flow; without it every row counts as 1. The builder
    # offers it as a plain optional role (`value_col`).
    "sankey": {"value": _NUMERIC},
    "pr_benchmark": {
        "support": _NUMERIC,
        "category": _STRING,
    },
    "roc_pr_curve": {
        "threshold": _NUMERIC,
        "group": _STRING,
    },
    "confusion_matrix": {
        "tn": _NUMERIC,
    },
    "metric_ci_bars": {},
    "scatter_xy": {
        "label": _STRING,
        "color": _STRING,
        "size": _NUMERIC,
    },
    "profile": {
        "lower": _FLOAT,
        "upper": _FLOAT,
    },
    "signal_matrix": {
        "group": _STRING,
    },
    "fusion_structure": {
        "breakpoint": _NUMERIC,
        # A retention fraction in [0, 1], but a 0/1 flag is just as common.
        "retained": _NUMERIC,
        "colour_by": _STRING,
    },
    "gene_arrow_track": {
        "class": _STRING,
        "label": _STRING,
        # The neighbourhood window each feature belongs to, when the frame
        # carries one; without it the lane spans the features it holds.
        "region_start": _NUMERIC,
        "region_end": _NUMERIC,
    },
    "gsea_running_score": {
        # `member_col` marks which ranks are set members: the hit rug reads it
        # as a flag, not as a label.
        "member": _BOOLEAN,
        "metric": _FLOAT,
    },
    "sashimi": {
        "sample": _STRING,
        "annotation": _STRING,
    },
    "contact_map": {
        "sample": _STRING,
        "end1": _NUMERIC,
        "end2": _NUMERIC,
        "resolution": _NUMERIC,
    },
    "knee_plot": {
        "is_cell": _BOOLEAN,
    },
    "damage_profile": {},
    "group_compare": {
        "group": _STRING,
    },
    "transcript_structure": {
        "sample": _STRING,
        "gene_name": _STRING,
        "transcript_class": _STRING,
        "expression": _NUMERIC,
    },
    "cnv_profile": {
        "baf": _FLOAT,
        "copy_number": _NUMERIC,
        "segment": _STRING,
        "label": _STRING,
    },
    "genome_chord": {
        "label": _STRING,
        "weight": _NUMERIC,
        "category": _STRING,
        "sample": _STRING,
    },
    "ideogram": {
        "value": _NUMERIC,
        "category": _STRING,
        "sample": _STRING,
        "label": _STRING,
        "chrom_length": _NUMERIC,
    },
    "record_card": {
        "title": _STRING,
    },
    "parallel_coordinates": {
        "group": _STRING,
    },
    "molecule_3d": {
        "entity": _STRING,
        "chain": _STRING,
        "value": _NUMERIC,
        "category": _STRING,
        "ref_aa": _STRING,
        "alt_aa": _STRING,
        "label": _STRING,
        "uniprot": _STRING,
        "gene": _STRING,
        "sequence": _STRING,
    },
    # `coverage` is a canonical MSA column with no config role yet: the
    # renderer reads it by name when present, so it is not listed here (an
    # optional role must map to a `<role>_col` field).
    "msa": {
        "rank": _NUMERIC,
        "identity": _NUMERIC,
    },
    "sequence_track": {
        "entity": _STRING,
        "residue": _STRING,
        "value": _NUMERIC,
        "category": _STRING,
    },
    # hmm_logo, default (hmm) mode. `position` is nullable: a match state with
    # no residue on the reference has none.
    "hmm_logo": {
        "entity": _STRING,
        "position": _NUMERIC,
        "model": _STRING,
        "insert_prob": _FLOAT,
        "insert_length": _FLOAT,
        "occupancy": _FLOAT,
        "consensus": _STRING,
        "rf": _STRING,
        "cs": _STRING,
    },
    "secondary_structure": {
        "entity": _STRING,
        "residue": _STRING,
        "source": _STRING,
        "p_helix": _FLOAT,
        "p_strand": _FLOAT,
        "p_coil": _FLOAT,
        "confidence": _FLOAT,
    },
    "domain_architecture": {
        "protein_length": _NUMERIC,
        "hmm_from": _NUMERIC,
        "hmm_to": _NUMERIC,
        "hmm_length": _NUMERIC,
        "hmm_coverage": _FLOAT,
        "evalue": _FLOAT,
        "source": _STRING,
        "description": _STRING,
        "accession": _STRING,
    },
    "pae_matrix": {
        "entity": _STRING,
        "value": _NUMERIC,
        "chain": _STRING,
    },
    "ramachandran": {
        "entity": _STRING,
        "chain": _STRING,
        "value": _NUMERIC,
        "category": _STRING,
        "uniprot": _STRING,
        "gene": _STRING,
        "sequence": _STRING,
    },
    # The two distribution shapes are both optional here; `_SHAPE_CHECKS`
    # below is what requires one of them.
    "ranked_distribution": {
        "rank": _NUMERIC,
        "label": _STRING,
        "group": _STRING,
        "value": _NUMERIC,
        "q1": _NUMERIC,
        "median": _NUMERIC,
        "q3": _NUMERIC,
        "lower": _NUMERIC,
        "upper": _NUMERIC,
        "mean": _NUMERIC,
    },
    # `value` is the first marker shown (the picker offers `value_columns`, a
    # list field rather than a role), `area` sizes the markers, `sample` keeps
    # each image in its own frame.
    "spatial_cells": {
        "value": _NUMERIC,
        "category": _STRING,
        "sample": _STRING,
        "area": _NUMERIC,
    },
    # `haplotype` is 1 / 2 (or a string ending in one: "A1", "hap2"); without it
    # the order of a sample's rows at a locus decides. `value` and `reads` are
    # per-sample numbers repeated on every row of the long table.
    "allele_grid": {
        "haplotype": _NUMERIC | _STRING,
        "category": _STRING,
        "value": _NUMERIC,
        "reads": _NUMERIC,
    },
    # `family` is a PED family id (a string or an integer); `deceased` is a flag
    # written as a boolean, 0 / 1 or a word.
    "ranked_table": {
        "subtitle": _STRING,
        "rank": _NUMERIC,
    },
    "pedigree": {
        "family": _STRING | _INT,
        "label": _STRING,
        "deceased": _BOOLEAN | _STRING,
        "proband": _BOOLEAN | _STRING,
    },
}

# `hmm_logo` with `profile_source: msa` derives the logo from an alignment table
# (`recipes/lib/msa.py`, the `msa` kind's own roles), so the roles that make a
# profile table valid do not apply to it and these do. The `sequence` role binds
# `sequence_col`, whose canonical column is `aligned_sequence`.
_HMM_LOGO_MSA_REQUIRED: dict[str, frozenset[str]] = {
    "msa_id": _STRING,
    "seq_id": _STRING,
    "sequence": _STRING,
}
_HMM_LOGO_MSA_OPTIONAL: dict[str, frozenset[str]] = {
    "rank": _NUMERIC,
}

_STACKED_WIDE_REQUIRED: dict[str, frozenset[str]] = {"sample_id": _STRING}

_RolesByMode = dict[str, tuple[dict[str, frozenset[str]], dict[str, frozenset[str]]]]

# Kinds whose roles depend on a mode setting of their config:
# ``kind -> (config field, {field value: (required roles, optional roles)})``.
# A value with no entry (every other value, and the field's default) keeps the
# kind's ``CANONICAL_SCHEMAS`` / ``_OPTIONAL_ROLES``, so a kind only lists the
# modes that differ from them. Read through ``_roles_for``.
_MODE_ROLES: dict[AdvancedVizKind, tuple[str, _RolesByMode]] = {
    "hmm_logo": ("profile_source", {"msa": (_HMM_LOGO_MSA_REQUIRED, _HMM_LOGO_MSA_OPTIONAL)}),
}


def _roles_for(
    kind: AdvancedVizKind, config: VizConfig | None = None
) -> tuple[dict[str, frozenset[str]], dict[str, frozenset[str]]]:
    """``(required, optional)`` roles of a kind, narrowed by the config's mode.

    Without a config, or for a kind whose roles do not depend on a mode
    (everything but ``hmm_logo`` today), this is exactly
    ``(CANONICAL_SCHEMAS[kind], _OPTIONAL_ROLES.get(kind, {}))``. It exists so
    that one mode of one kind can bind other columns than its sibling without
    a second kind: ``hmm_logo`` reads a profile table by default and an
    alignment table with ``profile_source: msa``.
    """
    # A wide stacked_bar table (`value_cols`) has one numeric column per
    # category, so only the sample id is a role; `validate_binding` checks the
    # value columns themselves.
    if kind == "stacked_bar" and config is not None and getattr(config, "value_cols", None):
        return _STACKED_WIDE_REQUIRED, {}
    mode = _MODE_ROLES.get(kind)
    if mode is not None and config is not None:
        field, by_value = mode
        narrowed = by_value.get(str(getattr(config, field, "")))
        if narrowed is not None:
            return narrowed
    return CANONICAL_SCHEMAS[kind], _OPTIONAL_ROLES.get(kind, {})


# ---------------------------------------------------------------------------
# Graded dtype / name compatibility scoring.
#
# These pure helpers turn the old binary "does column X satisfy role Y?" check
# into a graded score in [0, 1], so the suggester can RANK every viz kind
# instead of filtering down to perfect matches. Both `validate_binding` and
# `suggest_viz_kinds` share them, keeping the backend the single source of
# truth for compatibility (the React builder consumes the scores instead of
# re-deriving them).
# ---------------------------------------------------------------------------

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# A column whose dtype isn't an exact member of a role's accepted set may still
# be *castable* into it. Castable matches score below exact ones so the
# suggester prefers exact dtypes but tolerates close shapes.
_CASTABLE_INT_TO_FLOAT = 0.6
_CASTABLE_CATEGORICAL = 0.8


def _normalize_name(name: str) -> str:
    """Lowercase a column name and collapse separators to ``_`` (snake_case).

    Mirrors the builder's normalisation so ``sample-id`` / ``Sample ID`` /
    ``sample.id`` all align with the snake_case alias sets.
    """
    return _NON_ALNUM_RE.sub("_", name.lower()).strip("_")


def _dtype_score(actual: str, accepted: frozenset[str]) -> float:
    """Graded dtype compatibility: 1.0 exact, castable < 1.0, 0.0 incompatible."""
    if actual in accepted:
        return 1.0
    # Int widens losslessly into a Float role (Int64 → Float64).
    if actual in _INT and accepted <= _FLOAT:
        return _CASTABLE_INT_TO_FLOAT
    # Categorical is interchangeable with String for label/id roles.
    if actual == "Categorical" and accepted & _STRING:
        return _CASTABLE_CATEGORICAL
    return 0.0


def _name_score(col: str, aliases: frozenset[str]) -> float:
    """Fuzzy column-name match against a role's aliases, in [0, 1].

    1.0 = exact alias hit. Otherwise a graded fuzzy score (substring
    containment, shared snake_case tokens, or `difflib` ratio), capped below
    1.0 so a fuzzy hit never outranks an exact one. 0.0 = no name signal.
    """
    norm_aliases = {_normalize_name(a) for a in aliases if a}
    if not norm_aliases:
        return 0.0
    n = _normalize_name(col)
    if n in norm_aliases:
        return 1.0
    n_tokens = {t for t in n.split("_") if t}
    best = 0.0
    for alias in norm_aliases:
        a_tokens = {t for t in alias.split("_") if t}
        shared = n_tokens & a_tokens
        if shared:
            overlap = len(shared) / max(len(n_tokens), len(a_tokens))
            best = max(best, 0.5 + 0.35 * overlap)
        # Substring / fuzzy matching only for aliases long enough to be
        # meaningful. A 1-2 char alias ("p", "x", "fc", "bp", "es") otherwise
        # matches any column that merely *contains* that letter, flooding the
        # picker with false positives (e.g. qq scored ~1.0 on a penguin
        # morphometrics table because "bill_depth_mm" contains "p"). Such short
        # aliases still match a column named exactly that, via the exact-hit and
        # shared-token branches above.
        if len(alias) >= 3:
            # Same guard the other way round: a one-letter column ("a") sits
            # inside half the alias vocabulary.
            if alias in n or (len(n) >= 3 and n in alias):
                best = max(best, 0.85)
            ratio = difflib.SequenceMatcher(None, n, alias).ratio()
            if ratio > 0.8:
                best = max(best, 0.6 + (ratio - 0.8))
    return min(best, 0.9)


def _score_role(
    dc_schema: dict[str, str],
    aliases: frozenset[str],
    accepted: frozenset[str],
) -> tuple[float, list[str]]:
    """Score a single role against the DC schema.

    Returns ``(role_score, candidates)`` where role_score is the best
    column's combined score ``dtype × (0.5 + 0.5 × name)`` and candidates is
    the list of dtype-compatible columns ranked best-first (used by the UI to
    pre-fill the binding dropdown).
    """
    scored: list[tuple[float, str]] = []
    for col, dtype in dc_schema.items():
        d = _dtype_score(dtype, accepted)
        if d == 0.0:
            continue
        scored.append((d * (0.5 + 0.5 * _name_score(col, aliases)), col))
    scored.sort(key=lambda sc: (-sc[0], sc[1]))
    role_score = scored[0][0] if scored else 0.0
    return role_score, [col for _, col in scored]


@dataclass(frozen=True)
class BindingError:
    role: str
    column: str | None
    reason: str  # e.g. "column not in DC", "wrong dtype: got Int64 expected Float64"
    # "error" blocks the render; "warning" is a tolerant heads-up (e.g. a
    # castable dtype mismatch the renderer can coerce) that the editor surfaces
    # without disabling save.
    severity: Literal["error", "warning"] = "error"


def _role_to_config_field(role: str) -> str:
    """Roles map to ``<role>_col`` fields on each VizConfig submodel."""
    return f"{role}_col"


def _dtype_binding_error(
    role: str, col: str, actual: str, accepted: frozenset[str], *, optional: bool
) -> BindingError:
    """Build a dtype-mismatch BindingError, downgrading castable cases to a warning."""
    castable = _dtype_score(actual, accepted) > 0.0
    prefix = "optional column" if optional else "column"
    return BindingError(
        role=role,
        column=col,
        reason=(f"{prefix} '{col}' has dtype {actual!r}, expected one of {sorted(accepted)}"),
        severity="warning" if castable else "error",
    )


def validate_binding(config: VizConfig, dc_schema: dict[str, str]) -> list[BindingError]:
    """Validate that the DC schema satisfies the viz's canonical schema.

    Args:
        config: The viz's per-kind config (e.g. VolcanoConfig).
        dc_schema: Map of column name -> polars dtype name (e.g. {"lfc": "Float64"}).
                   Dtype names are the strings polars produces via ``str(dtype)``.

    Returns:
        List of BindingError (each tagged with ``severity``). A castable dtype
        mismatch (e.g. an Int column for a Float role) is reported as a
        ``warning`` rather than a blocking ``error``. Empty list = valid.
    """
    kind: AdvancedVizKind = config.viz_kind
    errors: list[BindingError] = []

    required, optional = _roles_for(kind, config)

    for role, accepted_dtypes in required.items():
        col = getattr(config, _role_to_config_field(role), None)
        if not col:
            errors.append(BindingError(role=role, column=None, reason="role not bound"))
            continue
        if col not in dc_schema:
            errors.append(BindingError(role=role, column=col, reason=f"column '{col}' not in DC"))
            continue
        actual = dc_schema[col]
        if actual not in accepted_dtypes:
            errors.append(_dtype_binding_error(role, col, actual, accepted_dtypes, optional=False))

    for role, accepted_dtypes in optional.items():
        col = getattr(config, _role_to_config_field(role), None)
        if not col:
            continue  # optional + unbound = fine
        if col not in dc_schema:
            errors.append(BindingError(role=role, column=col, reason=f"column '{col}' not in DC"))
            continue
        actual = dc_schema[col]
        if actual not in accepted_dtypes:
            errors.append(_dtype_binding_error(role, col, actual, accepted_dtypes, optional=True))

    shape_check = _SHAPE_CHECKS.get(kind)
    if shape_check is not None:
        errors.extend(shape_check(config))

    # Wide stacked_taxonomy: every value column is an abundance column.
    wide_cols = (getattr(config, "value_cols", None) or []) if kind == "stacked_bar" else []
    for col in wide_cols:
        if col not in dc_schema:
            errors.append(
                BindingError(role="abundance", column=col, reason=f"column '{col}' not in DC")
            )
        elif dc_schema[col] not in _NUMERIC:
            errors.append(
                _dtype_binding_error("abundance", col, dc_schema[col], _NUMERIC, optional=False)
            )

    return errors


def _ranked_distribution_shape(config: VizConfig) -> list[BindingError]:
    """A ranked distribution draws a box per feature, so it needs values or stats.

    Both shapes are optional roles (one row per feature and sample, or one row
    per feature with its quartiles), which leaves the role loop above happy with
    a binding that gives neither. The model refuses half a shape; this is the
    check that refuses no shape at all, at binding time rather than at save
    time, because the builder stores configs before every role is bound.
    """
    if getattr(config, "value_col", None):
        return []
    if all(getattr(config, f"{role}_col", None) for role in ("q1", "median", "q3")):
        return []
    return [
        BindingError(
            role="value",
            column=None,
            reason=(
                "bind either value (one row per feature and sample) or q1, median "
                "and q3 (one row per feature)"
            ),
        )
    ]


# Kinds whose valid bindings are not "every required role bound": a check run
# after the role loop of `validate_binding`, adding its own errors.
_SHAPE_CHECKS: dict[str, Callable[[VizConfig], list[BindingError]]] = {
    "ranked_distribution": _ranked_distribution_shape,
}


# ---------------------------------------------------------------------------
# Reverse-lookup: "given a DC schema, how well does each viz kind fit?"
#
# Drives the React builder's ranked viz-kind picker (Recommended vs. the rest)
# and the DC card's suggestion chips. Pure functions — no DB, no IO, no DC
# mutation. Testable against any (col → dtype) dict.
#
# Every kind is scored and returned (ranked); nothing is filtered out by
# default, so the builder can present a "suggest but tolerate" picker where the
# user may still pick a low-scoring kind and bind columns manually.
# ---------------------------------------------------------------------------

# Structural gates ported from the builder so the backend stays the single
# source of truth. Kinds whose Pydantic config has a permissive role schema but
# whose renderer needs a wide matrix / many set columns get a structural floor;
# falling short multiplies the score down rather than hiding the kind.
# group_compare reads a wide observation x feature matrix exactly like
# complex_heatmap does, and its only required role is a string row id, so the
# same gate keeps it from claiming every metadata table.
_MIN_FLOAT_COLS: dict[AdvancedVizKind, int] = {"complex_heatmap": 8, "group_compare": 8}
_MIN_INT_COLS: dict[AdvancedVizKind, int] = {"upset_plot": 3}
_MIN_STRING_COLS: dict[AdvancedVizKind, int] = {"sankey": 2}
_KIND_REQUIRES_DC_TYPE: dict[AdvancedVizKind, str] = {"phylogenetic": "phylogeny"}
_EMBEDDING_LIVE_MIN_NUMERIC = 10
# A live embedding is the obvious read only on a wide matrix (an expression or
# abundance table). Between the two floors it stays pickable but unannounced: a
# dozen QC metrics can be projected, but a scatter or parallel axes say more.
_EMBEDDING_LIVE_STRONG_NUMERIC = 30

# Float columns whose name is purely a statistic (DESeq2-style results) — used
# to reject complex_heatmap / sankey, which want a sample matrix / categorical
# flow, not a stats table.
_STAT_LIKE_FLOAT_RE = re.compile(
    r"^(basemean|base_mean|log2foldchange|log2_fold_change|lfcse|lfc_se|stat|pvalue|p_value|"
    r"padj|p_adj|qvalue|q_value|p_?val|fdr|log2fc|lfc|effect_size|significance|nes|es|score)$"
)

# Numeric columns that are coordinates rather than measurements (genomic,
# ordinal or geographic: a latitude/longitude pair belongs on a map). They are
# not axes a parallel-coordinates plot or a generic scatter should propose.
_POSITIONAL_RE = re.compile(
    r"^(start|end|stop|begin|pos|position|bp|chromstart|chromend|"
    r"start_?\d|end_?\d|pos_?\d|rank|index|order|row|row_id|iter|iteration|"
    r"lat|latitude|lon|lng|long|longitude)$"
)

# A String column that names the row: what a scatter labels its points with,
# what a parallel-coordinates line is keyed on, and what a record card shows as
# its heading. Deliberately about the name only: any String column can be an
# id, but these are the ones an author would pick.
_ID_NAME_RE = re.compile(
    r"^(id|name|label|sample|samples|barcode|cell|gene|feature|accession|run|library|"
    r"assembly|bin|contig|taxon|transcript|isoform|peak|region|species|strain|tool|caller)$"
    r"|_(id|name|label|barcode|accession)$|^sample_"
)

# Coordinate pairs: two numeric columns whose names differ only in the axis
# marker (`dim_1`/`dim_2`, `pc1`/`pc2`, `umap_x`/`umap_y`, `x_pos`/`y_pos`).
_PAIR_DIGIT_RE = re.compile(r"^(?P<stem>[a-z][a-z0-9_]*?)_?(?P<axis>[12])$")
_PAIR_SUFFIX_RE = re.compile(r"^(?P<stem>[a-z0-9_]+)_(?P<axis>[xy])$")
_PAIR_PREFIX_RE = re.compile(r"^(?P<axis>[xy])_(?P<stem>[a-z0-9_]+)$")
# Stems that mean the pair is a dimensionality reduction, which `embedding`
# reads better than a plain scatter (it adds colour-by and live recompute).
_EMBEDDING_STEMS = frozenset(
    {"dim", "pc", "pca", "umap", "tsne", "t_sne", "comp", "component", "mds", "lsi", "phate"}
)
# Taxonomic or hierarchy level names: the rank columns a sunburst nests. Its
# only required role is a numeric abundance, which on its own fits any table.
_RANK_NAME_RE = re.compile(
    r"^(domain|superkingdom|kingdom|phylum|class|order|family|genus|species|strain|"
    r"subspecies|rank|level|lineage|taxonomy|taxonomy_lvl|taxon_rank|level_\d+|l\d)$"
)

# Multiplier applied when a structural gate isn't met: the kind stays in the
# ranked list but drops well below the "recommended" threshold.
_GATE_PENALTY = 0.25

# A column name scoring at/above this against a role's aliases is a real name
# match (an exact alias, or an alias that is a whole snake_case part of it).
# Below it the role is satisfied by dtype, or by a partial token overlap, only.
_NAMED_ROLE = 0.85

# Roles that only say which column names the row. Every tabular output has
# one, so a match on them is no evidence for a kind: a knee plot is not argued
# by a `sample` column, only by a barcode rank and a UMI count.
_IDENTITY_ROLES = frozenset({"sample", "sample_id", "feature_id", "id", "index", "label", "series"})

# Score at/above which the builder surfaces a kind under "Recommended".
RECOMMENDED_SCORE = 0.8

# A kind whose distinctive roles are not all matched by name tops out here,
# under the recommended bar, however well its dtypes line up.
_WEAK_CAP = 0.75
_WEAK_FACTOR = 0.85
# A named match resting on a partial alias hit tops out here, under an exact one.
_PARTIAL_NAMED_CAP = 0.95

# Kinds with no required roles (upset_plot, sankey) can only ever be matched on
# the shape of the table, never on what its columns are called. That is enough
# to rank them and keep them pickable, but not enough to advertise them: a flat
# score equal to RECOMMENDED_SCORE meant "has 2 String columns" recommended a
# Sankey on every metadata table there is. Sit them just under the bar instead,
# so a structural-only match is offered but never announced.
_STRUCTURAL_ONLY_SCORE = 0.7

# Shape scores for the generic kinds, which bind columns by shape rather than by
# domain name. A coordinate pair is a strong read; any two measurements plus a
# row label sit at the bar (a scatter is a sound default, never the only one);
# two measurements with nothing to label the points stay just under it.
_SHAPE_PAIR_SCORE = 0.9
_SHAPE_NUMERIC_ID_SCORE = RECOMMENDED_SCORE
_SHAPE_NUMERIC_SCORE = 0.7
# parallel_coordinates' only required role is a string line id, so without a
# floor it would match every table that has a `sample` column. Its point is the
# many-metric read, and below four axes a scatter or a small-multiples grid says
# the same thing more plainly, so a narrow table drops out of "recommended"
# while staying pickable. Counted over numeric measurement columns (Ints
# included: read counts and lengths are exactly the axes a QC table carries),
# not coordinates or statistics. See `_shape_parallel`.
_PARALLEL_MIN_AXES = 4
_PARALLEL_WIDE_AXES = 6

# A record card is the detail half of a master/detail pair, so what makes it
# right is the dashboard, not the columns: another tile on the tab has to select
# rows the card can look up. With that context it is recommended when the
# collection holds the selected column and enough fields to be worth a card;
# without it the card stays pickable under the bar.
_CONTEXT_SCORE = 0.9
_RECORD_CARD_MIN_FIELDS = 4

MatchKind = Literal["named", "shape", "context", "weak"]


@dataclass(frozen=True)
class SuggestionContext:
    """What the builder knows about the dashboard tab the new tile lands on.

    selection_columns: columns emitted by the tab's selection-capable tiles
    (a table with row selection, a lasso scatter). A record card needs one.
    existing_kinds: advanced-viz kinds already on the tab, surfaced as a reason
    only; they do not change the score.
    """

    selection_columns: frozenset[str] = frozenset()
    existing_kinds: frozenset[str] = frozenset()


@dataclass(frozen=True)
class VizSuggestion:
    """How well a viz kind fits a DC schema, plus the matching detail.

    score is 0.0 - 1.0 and exists to rank. It is not a quality measure: what
    the UI shows is `match`, the kind of evidence behind the score:

      - ``named``: every distinctive role has a column named like it.
      - ``shape``: the table has the shape the kind reads (a numeric pair, many
        numeric axes, set-membership columns), whatever the columns are called.
      - ``context``: the dashboard tab makes the kind right (a record card
        following another tile's selection).
      - ``weak``: dtypes line up, names and shape do not argue for it.

    reasons are short, human strings behind the match (e.g. "x/y: numeric pair
    dim_1, dim_2"), shown in the picker's tooltip.

    role_candidates maps each required role → dtype-compatible column names,
    ranked best-first. The UI uses this to pre-fill the binding dropdowns.

    unmet_roles are required roles with no compatible column at all; weak_roles
    have a compatible column but none named like the role.
    """

    viz_kind: AdvancedVizKind
    score: float
    role_candidates: dict[str, list[str]]
    unmet_roles: list[str]
    weak_roles: list[str]
    match: MatchKind = "weak"
    reasons: tuple[str, ...] = ()


def _count_dtypes(dc_schema: dict[str, str], dtypes: frozenset[str]) -> int:
    return sum(1 for d in dc_schema.values() if d in dtypes)


def _is_string(dtype: str) -> bool:
    return dtype in _STRING or dtype == "Categorical"


def _id_columns(dc_schema: dict[str, str]) -> list[str]:
    """String columns whose name says they identify the row."""
    return [
        c for c, d in dc_schema.items() if _is_string(d) and _ID_NAME_RE.search(_normalize_name(c))
    ]


def _measure_columns(dc_schema: dict[str, str]) -> list[str]:
    """Numeric columns that are measurements: not coordinates, not statistics."""
    out: list[str] = []
    for c, d in dc_schema.items():
        if d not in _NUMERIC:
            continue
        n = _normalize_name(c)
        if _POSITIONAL_RE.match(n) or _STAT_LIKE_FLOAT_RE.match(n):
            continue
        out.append(c)
    return out


def _long_heatmap_columns(dc_schema: dict[str, str]) -> tuple[str, str, str] | None:
    """``(row, column, value)`` of a long table the heatmap can pivot, else None.

    A long table is one line per (row, column) pair: two categorical columns that
    name the axes and a numeric column that fills the cell (funder, country,
    success rate). Schema order is kept, so the first two String columns are
    the proposed axes and the first measurement the value; the builder lets the
    author re-point them. Coordinates (``position``, ``lat``) are not values.
    """
    strings = [c for c, d in dc_schema.items() if _is_string(d)]
    if len(strings) < 2:
        return None
    values = [
        c
        for c, d in dc_schema.items()
        if d in _NUMERIC and not _POSITIONAL_RE.match(_normalize_name(c))
    ]
    if not values:
        return None
    return strings[0], strings[1], values[0]


def _numeric_pairs(dc_schema: dict[str, str]) -> list[tuple[str, str, str]]:
    """Coordinate pairs among the numeric columns, as ``(stem, first, second)``.

    Schema order is kept, so the first pair a table declares comes first.
    """
    firsts: dict[tuple[str, str], str] = {}
    seconds: dict[tuple[str, str], str] = {}
    order: list[tuple[str, str]] = []
    for c, d in dc_schema.items():
        if d not in _NUMERIC:
            continue
        n = _normalize_name(c)
        if n in ("x", "y"):
            key, axis = ("xy", ""), n
        else:
            m = _PAIR_DIGIT_RE.match(n) or _PAIR_SUFFIX_RE.match(n) or _PAIR_PREFIX_RE.match(n)
            if not m:
                continue
            kind = "digit" if m.re is _PAIR_DIGIT_RE else "xy"
            key, axis = (kind, m.group("stem")), m.group("axis")
        if key not in order:
            order.append(key)
        (firsts if axis in ("1", "x") else seconds).setdefault(key, c)
    return [
        (key[1], firsts[key], seconds[key]) for key in order if key in firsts and key in seconds
    ]


def _role_reason(role: str, column: str) -> str:
    """``"effect_size: log2fc"``, or ``"dim_1 column"`` when the names agree."""
    return f"{column} column" if _normalize_name(column) == role else f"{role}: {column}"


def _front(candidates: list[str], first: str) -> list[str]:
    """``candidates`` with ``first`` moved to the front."""
    return [first, *[c for c in candidates if c != first]]


def _gate_reason(
    kind: AdvancedVizKind, dc_schema: dict[str, str], dc_type: str | None
) -> str | None:
    """Why a structural gate held the kind down, or None when every gate passed."""
    min_float = _MIN_FLOAT_COLS.get(kind)
    if min_float is not None:
        float_cols = [c for c, d in dc_schema.items() if d in _FLOAT]
        if len(float_cols) < min_float:
            if kind == "complex_heatmap" and _long_heatmap_columns(dc_schema) is not None:
                return None  # a long table the heatmap pivots: the gate is met
            suffix = (
                " or a long table (2 categorical columns and 1 numeric)"
                if kind == "complex_heatmap"
                else ""
            )
            return (
                f"needs a wide numeric matrix ({min_float}+ float columns, has "
                f"{len(float_cols)}){suffix}"
            )
        if all(_STAT_LIKE_FLOAT_RE.match(_normalize_name(c)) for c in float_cols):
            return "the float columns are statistics, not a sample matrix"
    min_int = _MIN_INT_COLS.get(kind)
    if min_int is not None and _count_dtypes(dc_schema, _INT) < min_int:
        return f"needs {min_int}+ integer set-membership columns"
    min_string = _MIN_STRING_COLS.get(kind)
    if min_string is not None:
        if _count_dtypes(dc_schema, _STRING) < min_string:
            return f"needs {min_string}+ categorical columns"
        if any(
            _STAT_LIKE_FLOAT_RE.match(_normalize_name(c))
            for c, d in dc_schema.items()
            if d in _FLOAT
        ):
            return "reads like a statistics table, not a categorical flow"
    required_dc_type = _KIND_REQUIRES_DC_TYPE.get(kind)
    if required_dc_type is not None and dc_type is not None and dc_type != required_dc_type:
        return f"needs a {required_dc_type} data collection"
    return None


def _apply_structural_gates(
    kind: AdvancedVizKind, dc_schema: dict[str, str], score: float, dc_type: str | None
) -> float:
    """Adjust a kind's base score for renderer-level structural requirements."""
    min_float = _MIN_FLOAT_COLS.get(kind)
    if min_float is not None:
        float_cols = [c for c, d in dc_schema.items() if d in _FLOAT]
        if len(float_cols) < min_float:
            if kind == "complex_heatmap" and _long_heatmap_columns(dc_schema) is not None:
                # Pivoted to a matrix by the long-format input: pickable, never
                # announced (two categorical columns and a number fit any table).
                score = _STRUCTURAL_ONLY_SCORE
            else:
                score *= _GATE_PENALTY
        elif float_cols and all(_STAT_LIKE_FLOAT_RE.match(_normalize_name(c)) for c in float_cols):
            # Structurally a wide matrix but semantically a stats table.
            score *= _GATE_PENALTY

    min_int = _MIN_INT_COLS.get(kind)
    if min_int is not None:
        # upset_plot has no required roles — derive its score from the count of
        # binary (Int) set-membership columns.
        ints = _count_dtypes(dc_schema, _INT)
        score = (
            _STRUCTURAL_ONLY_SCORE if ints >= min_int else _GATE_PENALTY * min(ints / min_int, 1.0)
        )

    min_string = _MIN_STRING_COLS.get(kind)
    if min_string is not None:
        # sankey has no required roles — needs ≥N categorical columns and no
        # statistic-looking floats (those are results tables, not flows).
        strings = _count_dtypes(dc_schema, _STRING)
        stat_floats = any(
            _STAT_LIKE_FLOAT_RE.match(_normalize_name(c))
            for c, d in dc_schema.items()
            if d in _FLOAT
        )
        score = (
            _STRUCTURAL_ONLY_SCORE if (strings >= min_string and not stat_floats) else _GATE_PENALTY
        )

    required_dc_type = _KIND_REQUIRES_DC_TYPE.get(kind)
    if required_dc_type is not None and dc_type is not None and dc_type != required_dc_type:
        score *= _GATE_PENALTY

    return min(score, 1.0)


@dataclass
class _Draft:
    """A kind's score while the evidence rules refine it."""

    score: float
    match: MatchKind
    reasons: list[str]
    role_candidates: dict[str, list[str]]


# molecule_3d, sequence_track, secondary_structure, pae_matrix and ramachandran
# require little more than a residue `position`, which half the genomic tables
# carry too (damage profiles, coverage, lollipops). A named match on it alone is
# no evidence for a protein kind, so the table must also speak protein: a
# residue, an amino-acid change, a per-residue confidence or secondary-structure
# call, a protein identifier or an HMM column. Without one the kinds stay
# pickable under the bar.
_PROTEIN_KINDS = frozenset(
    {"molecule_3d", "sequence_track", "secondary_structure", "pae_matrix", "ramachandran"}
)
_PROTEIN_EVIDENCE_RE = re.compile(
    r"^(entity|residue|residue_name|resn|aa|amino_acid|ref_aa|alt_aa|wt_aa|mut_aa|"
    r"plddt|uniprot|uniprot_id|protein|protein_id|hgvsp|protein_change|aa_change|"
    r"chain|chain_id|secondary_structure|ss_code|p_helix|p_strand|p_coil)$|^hmm_"
)

# domain_architecture requires an entity, a start, an end and a label, which a
# gene BED (`chrom, start, end, name`) or any annotation interval table carries
# too. What makes a table a set of protein domain hits is a column only a hit
# has: the HMM span, the protein's length, an E-value or a family accession.
_DOMAIN_EVIDENCE = frozenset({"hmm_from", "protein_length", "i_evalue", "evalue", "accession"})


# spatial_cells binds an id and an x / y pair, which every scatter table has.
# What makes a table segmented cells is a centroid column or a morphology
# column of the segmentation (regionprops: area, eccentricity, solidity...).
_SPATIAL_EVIDENCE_RE = re.compile(
    r"centroid|^(area|cell_area|nucleus_area|eccentricity|solidity|extent|orientation|"
    r"perimeter|major_axis_length|minor_axis_length|majoraxislength|minoraxislength)$"
)


def _shape_spatial_cells(dc_schema: dict[str, str], draft: _Draft) -> None:
    """spatial_cells: an x / y pair is only a cell table with a centroid or a morphology column."""
    if any(_SPATIAL_EVIDENCE_RE.search(_normalize_name(c)) for c in dc_schema):
        return
    draft.score = min(draft.score, _STRUCTURAL_ONLY_SCORE)
    draft.match = "weak"
    draft.reasons = ["no centroid or cell morphology column (X_centroid, Area, Eccentricity)"]


# A table is a ranking when a column says so: a title and any number would
# otherwise make every results table a leaderboard.
_RANKED_EVIDENCE_RE = re.compile(r"(^|_)(rank|ranking|ranked|priority)(_|$)")


def _shape_ranked_table(dc_schema: dict[str, str], draft: _Draft) -> None:
    """ranked_table: a name and a number are a leaderboard only with a rank-like column."""
    if any(_RANKED_EVIDENCE_RE.search(_normalize_name(c)) for c in dc_schema):
        return
    draft.score = min(draft.score, _STRUCTURAL_ONLY_SCORE)
    draft.match = "weak"
    draft.reasons = ["no rank or priority column (rank, rank_score, priority_score)"]


def _shape_protein(dc_schema: dict[str, str], draft: _Draft) -> None:
    """Residue-keyed protein kinds: a position alone does not make a protein table."""
    if any(_PROTEIN_EVIDENCE_RE.match(_normalize_name(c)) for c in dc_schema):
        return
    draft.score = min(draft.score, _STRUCTURAL_ONLY_SCORE)
    draft.match = "weak"
    draft.reasons = ["no residue or protein column (residue, ref_aa, plddt, uniprot, entity)"]


def _shape_domain_architecture(dc_schema: dict[str, str], draft: _Draft) -> None:
    """domain_architecture: an interval with a label is not yet a protein domain hit."""
    if any(_normalize_name(c) in _DOMAIN_EVIDENCE for c in dc_schema):
        return
    draft.score = min(draft.score, _STRUCTURAL_ONLY_SCORE)
    draft.match = "weak"
    draft.reasons = ["no domain-hit column (hmm_from, protein_length, i_evalue, accession)"]


def _shape_hmm_logo(dc_schema: dict[str, str], draft: _Draft) -> None:
    """hmm_logo: a state, a letter and a probability are only a profile with an HMM column."""
    names = [_normalize_name(c) for c in dc_schema]
    if any(n.startswith("hmm_") or n == "emission" for n in names):
        return
    draft.score = min(draft.score, _STRUCTURAL_ONLY_SCORE)
    draft.match = "weak"
    draft.reasons = ["no profile HMM column (hmm_name, hmm_position, hmm_letter, emission)"]


def _shape_scatter(dc_schema: dict[str, str], draft: _Draft) -> None:
    """scatter_xy by shape: a coordinate pair, or two measurements plus a label."""
    ids = _id_columns(dc_schema)
    pairs = _numeric_pairs(dc_schema)
    # Statistics are fair axes here (base mean against log2 fold change is an
    # MA plot); coordinates are not.
    measures = [
        c
        for c, d in dc_schema.items()
        if d in _NUMERIC and not _POSITIONAL_RE.match(_normalize_name(c))
    ]
    if pairs:
        _stem, first, second = pairs[0]
        score, reasons = _SHAPE_PAIR_SCORE, [f"x/y: numeric pair {first}, {second}"]
    elif len(measures) >= 2:
        first, second = measures[0], measures[1]
        score = _SHAPE_NUMERIC_ID_SCORE if ids else _SHAPE_NUMERIC_SCORE
        reasons = [f"x/y: {len(measures)} numeric columns, starting with {first}, {second}"]
    else:
        return
    if ids:
        reasons.append(f"points labelled by {ids[0]}")
    if score <= draft.score and draft.match == "named":
        return
    draft.score, draft.match, draft.reasons = score, "shape", reasons
    draft.role_candidates["x"] = _front(draft.role_candidates.get("x", []), first)
    draft.role_candidates["y"] = _front(draft.role_candidates.get("y", []), second)


def _shape_heatmap_long(dc_schema: dict[str, str], draft: _Draft) -> None:
    """complex_heatmap: below the wide-matrix floor, a long table is read by pivoting it."""
    if _count_dtypes(dc_schema, _FLOAT) >= _MIN_FLOAT_COLS["complex_heatmap"]:
        return
    long_cols = _long_heatmap_columns(dc_schema)
    if long_cols is None:
        return
    row, col, value = long_cols
    draft.match = "shape"
    draft.reasons = [f"long table: {row} (rows) x {col} (columns), cells from {value}"]
    # What the builder's long-format pickers start from (the config's
    # `long_row_column` / `long_col_column` / `long_value_column`).
    strings = [c for c, d in dc_schema.items() if _is_string(d)]
    draft.role_candidates["long_row"] = _front(strings, row)
    draft.role_candidates["long_col"] = _front([c for c in strings if c != row], col)
    draft.role_candidates["long_value"] = _front(
        [
            c
            for c, d in dc_schema.items()
            if d in _NUMERIC and not _POSITIONAL_RE.match(_normalize_name(c))
        ],
        value,
    )


def _shape_parallel(dc_schema: dict[str, str], draft: _Draft) -> None:
    """parallel_coordinates by shape: a line id and several measurement axes."""
    axes = _measure_columns(dc_schema)
    if not draft.role_candidates.get("sample"):
        draft.score, draft.match = min(draft.score, _GATE_PENALTY), "weak"
        draft.reasons = ["needs a String column to key each line on"]
        return
    line = draft.role_candidates["sample"][0]
    if len(axes) < _PARALLEL_MIN_AXES:
        draft.score *= _GATE_PENALTY
        draft.match = "weak"
        draft.reasons = [f"needs {_PARALLEL_MIN_AXES}+ numeric measurement axes, has {len(axes)}"]
        return
    draft.score = RECOMMENDED_SCORE + (0.05 if len(axes) >= _PARALLEL_WIDE_AXES else 0.0)
    draft.match = "shape"
    draft.reasons = [f"{len(axes)} numeric axes", f"one line per {line}"]


def _shape_profile(dc_schema: dict[str, str], draft: _Draft, named: dict[str, str]) -> None:
    """profile by shape: an ordered, position-like x plus a numeric y per series."""
    if draft.match == "named" or "x" not in named:
        return
    series = draft.role_candidates.get("series") or []
    ys = [c for c in draft.role_candidates.get("y", []) if c != named["x"]]
    if not series or not ys:
        return
    draft.score, draft.match = RECOMMENDED_SCORE, "shape"
    draft.reasons = [f"x: ordered axis {named['x']}", f"y: {ys[0]}", f"one curve per {series[0]}"]
    draft.role_candidates["y"] = _front(draft.role_candidates["y"], ys[0])


def _shape_embedding(dc_schema: dict[str, str], draft: _Draft) -> None:
    """embedding: a reduction pair (dim/PC/UMAP/tSNE), or a wide matrix to project."""
    if draft.match == "named":
        return
    dims = set(draft.role_candidates.get("dim_1", []))
    for stem, first, second in _numeric_pairs(dc_schema):
        if stem in _EMBEDDING_STEMS and first in dims and second in dims:
            draft.score, draft.match = 1.0, "named"
            draft.reasons = [f"dim_1/dim_2: reduction pair {first}, {second}"]
            draft.role_candidates["dim_1"] = _front(draft.role_candidates.get("dim_1", []), first)
            draft.role_candidates["dim_2"] = _front(draft.role_candidates.get("dim_2", []), second)
            return
    if not draft.role_candidates.get("sample_id"):
        return
    n_numeric = _count_dtypes(dc_schema, _NUMERIC)
    if n_numeric >= _EMBEDDING_LIVE_MIN_NUMERIC:
        score = 0.85 if n_numeric >= _EMBEDDING_LIVE_STRONG_NUMERIC else _WEAK_CAP
        if score > draft.score:
            draft.score, draft.match = score, "shape"
            draft.reasons = [f"PCA / UMAP computed live over {n_numeric} numeric columns"]


def _context_record_card(
    dc_schema: dict[str, str], draft: _Draft, context: SuggestionContext | None
) -> None:
    """record_card: recommended only when a tile on the tab selects its rows."""
    draft.match = "weak"
    draft.score = min(draft.score, _STRUCTURAL_ONLY_SCORE)
    if context is None or not context.selection_columns:
        draft.reasons = ["needs a selecting component (a table or a lasso) on this tab"]
        return
    hits = [c for c, d in dc_schema.items() if c in context.selection_columns and _is_string(d)]
    if not hits:
        draft.reasons = ["no selecting component on this tab emits a column of this table"]
        return
    ids = set(_id_columns(dc_schema))
    fields = [c for c in dc_schema if c not in ids and c not in hits]
    draft.role_candidates["id"] = _front(draft.role_candidates.get("id", []), hits[0])
    if len(fields) < _RECORD_CARD_MIN_FIELDS:
        draft.reasons = [
            f"{hits[0]} matches the selection, but only {len(fields)} other columns to show"
        ]
        return
    draft.score, draft.match = _CONTEXT_SCORE, "context"
    draft.reasons = [
        f"id column {hits[0]} matches the selection on this tab",
        f"{len(fields)} descriptive columns to show",
    ]


def _score_kind(
    kind: AdvancedVizKind,
    dc_schema: dict[str, str],
    dc_type: str | None,
    context: SuggestionContext | None = None,
) -> VizSuggestion:
    """Score one viz kind against the DC schema and say what the score rests on."""
    required = CANONICAL_SCHEMAS[kind]
    role_aliases = ROLE_NAMES.get(kind, {})
    role_scores: dict[str, float] = {}
    role_candidates: dict[str, list[str]] = {}
    # Role -> the column that matches it by name, for roles that have one.
    named: dict[str, str] = {}
    for role, accepted in required.items():
        aliases = role_aliases.get(role, frozenset({role}))
        role_scores[role], role_candidates[role] = _score_role(dc_schema, aliases, accepted)
        best = next(
            (c for c in role_candidates[role] if _name_score(c, aliases) >= _NAMED_ROLE), None
        )
        if best is not None:
            named[role] = best

    base = sum(role_scores.values()) / len(required) if required else 0.0

    # Optional-role matches nudge an already-matching kind upward (capped).
    optional = _OPTIONAL_ROLES.get(kind, {})
    if base > 0 and optional:
        opt = sum(
            _score_role(dc_schema, frozenset({role}), accepted)[0]
            for role, accepted in optional.items()
        )
        base = base + 0.1 * (opt / len(optional))

    # Evidence from names: a kind is a named match only when every distinctive
    # (non-identity) role has a column named like it. Otherwise it tops out
    # under the bar, so a vocabulary-rich kind cannot win on dtypes plus a
    # `sample` column.
    distinctive = [r for r in required if r not in _IDENTITY_ROLES]
    draft = _Draft(score=base, match="shape", reasons=[], role_candidates=role_candidates)
    if distinctive:
        missing = [r for r in distinctive if r not in named]
        if not missing:
            draft.match = "named"
            # The identity roles are no evidence either way: a volcano keyed on
            # an oddly named id column is still a volcano.
            draft.score = max(base, sum(role_scores[r] for r in distinctive) / len(distinctive))
            draft.reasons = [_role_reason(r, named[r]) for r in distinctive][:4]
            # An exact alias for every role outranks a partial one ("name" in
            # `gene_name`, "log2" in `log2fc`), so the kind whose vocabulary
            # the table actually speaks comes first.
            if any(
                _name_score(named[r], role_aliases.get(r, frozenset({r}))) < 1.0
                for r in distinctive
            ):
                draft.score = min(draft.score, _PARTIAL_NAMED_CAP)
        else:
            draft.match = "weak"
            draft.score = min(base * _WEAK_FACTOR, _WEAK_CAP)
            draft.reasons = [f"{r}: no column named like it" for r in missing][:3]
            draft.reasons += [_role_reason(r, named[r]) for r in distinctive if r in named][:2]
    elif not required:
        draft.reasons = []
    else:
        role = next(iter(required))
        if role_candidates[role]:
            draft.reasons = [f"{role}: {role_candidates[role][0]}"]
        if kind in _MIN_FLOAT_COLS:
            n_float = _count_dtypes(dc_schema, _FLOAT)
            draft.reasons.append(f"{n_float} float columns as the matrix")

    if kind == "scatter_xy":
        _shape_scatter(dc_schema, draft)
    elif kind == "parallel_coordinates":
        _shape_parallel(dc_schema, draft)
    elif kind == "complex_heatmap":
        _shape_heatmap_long(dc_schema, draft)
    elif kind == "profile":
        _shape_profile(dc_schema, draft, named)
    elif kind == "embedding":
        _shape_embedding(dc_schema, draft)
    elif kind in _PROTEIN_KINDS:
        _shape_protein(dc_schema, draft)
    elif kind == "domain_architecture":
        _shape_domain_architecture(dc_schema, draft)
    elif kind == "hmm_logo":
        _shape_hmm_logo(dc_schema, draft)
    elif kind == "spatial_cells":
        _shape_spatial_cells(dc_schema, draft)
    elif kind == "ranked_table":
        _shape_ranked_table(dc_schema, draft)
    elif kind == "sunburst" and not any(
        _is_string(d) and _RANK_NAME_RE.match(_normalize_name(c)) for c, d in dc_schema.items()
    ):
        draft.score = min(draft.score, _STRUCTURAL_ONLY_SCORE)
        draft.match = "weak"
        draft.reasons = ["no rank columns to nest (kingdom, phylum, ... or level_N)"]

    gated = _apply_structural_gates(kind, dc_schema, draft.score, dc_type)
    if gated < draft.score or (not required and kind in (*_MIN_INT_COLS, *_MIN_STRING_COLS)):
        reason = _gate_reason(kind, dc_schema, dc_type)
        if reason is not None:
            draft.match = "weak"
            draft.reasons = [reason]
        elif not required:
            n = _count_dtypes(dc_schema, _INT if kind in _MIN_INT_COLS else _STRING)
            label = (
                "integer columns read as set membership"
                if kind in _MIN_INT_COLS
                else "categorical columns"
            )
            draft.reasons = [f"{n} {label}"]
    draft.score = gated

    if kind == "record_card":
        _context_record_card(dc_schema, draft, context)

    if draft.match != "weak" and draft.score < 0.5:
        draft.match = "weak"
    if context is not None and kind in context.existing_kinds:
        draft.reasons.append("already used on this tab")

    unmet = [r for r, s in role_scores.items() if s == 0.0]
    weak = [r for r, s in role_scores.items() if s > 0.0 and r not in named]
    return VizSuggestion(
        viz_kind=kind,
        score=round(min(draft.score, 1.0), 4),
        role_candidates=draft.role_candidates,
        unmet_roles=unmet,
        weak_roles=weak,
        match=draft.match,
        reasons=tuple(draft.reasons),
    )


def suggest_viz_kinds(
    dc_schema: dict[str, str],
    min_confidence: float = 0.0,
    dc_type: str | None = None,
    context: SuggestionContext | None = None,
) -> list[VizSuggestion]:
    """Rank every viz kind by how well `dc_schema` fits it.

    Three kinds of evidence feed the score, and each suggestion says which one
    it rests on (`match`) and why (`reasons`):

      - names: a domain kind (volcano, knee plot, sunburst) is a named match
        only when every distinctive role has a column named like it; a partial
        or dtype-only match stays under the recommended bar;
      - shape: the generic kinds read a table by its shape (a coordinate pair
        for scatter_xy, a reduction pair for embedding, several measurement
        axes for parallel_coordinates), and the role-less kinds by their
        structural gates;
      - context: a record card is recommended only when the dashboard tab has
        a tile whose selection it can follow (``context.selection_columns``).

    NO kind is dropped by default: the builder presents a ranked "suggest but
    tolerate" picker.

    Args:
        dc_schema: Map of column name → polars dtype name (the strings polars
            emits via `str(dtype)`).
        min_confidence: Optional score floor. Default 0.0 returns every kind,
            ranked. Raise it (e.g. 0.8) to keep only confident matches.
        dc_type: The DC's `config.type` (e.g. "table", "phylogeny"), used by
            kinds with a hard DC-type requirement. None = unknown (no gate).
        context: What the builder knows about the target dashboard tab. None =
            no dashboard (the DC card, the CLI): context-only kinds stay
            under the bar.

    Returns:
        List of VizSuggestion sorted by score desc, then viz_kind asc.
    """
    suggestions = [
        _score_kind(kind, dc_schema, dc_type, context)
        for kind in CANONICAL_SCHEMAS
        if kind not in _RENAMED_KINDS
    ]
    suggestions = [s for s in suggestions if s.score >= min_confidence]
    suggestions.sort(key=lambda s: (-s.score, s.viz_kind))
    return suggestions


# Short human descriptions per role, keyed by role name (roles are reused
# across viz kinds). Surfaced in the builder's per-binding tooltip alongside the
# accepted dtypes. Roles without an entry fall back to an empty description.
_ROLE_DESCRIPTIONS: dict[str, str] = {
    "feature_id": "Identifier for each feature / gene / row (e.g. gene_id, ENSEMBL id).",
    "effect_size": "Magnitude of change, typically log2 fold change.",
    "significance": "Statistical significance — p-value or adjusted p / FDR.",
    "sample_id": "Identifier for each sample / observation.",
    "dim_1": "First embedding coordinate (PC1 / UMAP1 / tSNE1).",
    "dim_2": "Second embedding coordinate (PC2 / UMAP2 / tSNE2).",
    "dim_3": "Optional third embedding coordinate for 3D plots.",
    "chr": "Chromosome / contig name.",
    "chromosome": "Chromosome / contig name.",
    "pos": "Genomic or sequence position (integer).",
    "position": "Genomic or sequence position (integer).",
    "score": "Value plotted on the y-axis (e.g. -log10 p, signal).",
    "taxon": "Taxon / lineage name, or tree tip label.",
    "rank": "Taxonomic rank / level (e.g. Phylum, Genus).",
    "abundance": "Abundance / count / relative frequency.",
    "depth": "Sequencing / sampling depth.",
    "metric": "Diversity or summary metric value.",
    "contrast": "Comparison / contrast label (group vs group).",
    "lfc": "Log2 fold change.",
    "term": "Pathway / GO term / gene-set name.",
    "nes": "Normalised enrichment score.",
    "padj": "Adjusted p-value / FDR.",
    "gene_count": "Number of genes in the set.",
    "index": "Row identifier used as the heatmap index.",
    "avg_log_intensity": "Average log intensity — MA-plot x-axis (e.g. baseMean).",
    "log2_fold_change": "Log2 fold change — MA-plot y-axis.",
    "cluster": "Cluster / cell-type label.",
    "gene": "Gene / feature name.",
    "mean_expression": "Mean expression level (dot colour).",
    "frac_expressing": "Fraction of cells expressing (dot size).",
    "category": "Categorical grouping / annotation.",
    "p_value": "P-value for the QQ distribution.",
    "mutation_type": "Mutation class / variant consequence.",
    "value": "Numeric value plotted (e.g. coverage).",
    "label": "Optional text label for points.",
    "color": "Optional column mapped to point colour.",
    "feature": "Optional feature annotation.",
    "effect": "Optional effect-size column.",
    "iter": "Rarefaction iteration index.",
    "group": "Grouping column for colouring / faceting.",
    "source": "Source / database of the term.",
    "end": "End coordinate of the interval.",
    "start": "Start coordinate of the interval.",
    "sample": "Optional sample column for faceting.",
}

# Per-kind overrides for roles whose meaning is not the one the flat map above
# assumes. Role names are shared across kinds, so `rank` reads as a taxonomic
# level for stacked_taxonomy and as a position in a ranked gene list for GSEA;
# a single description cannot be right for both. Consulted before the flat map.
_KIND_ROLE_DESCRIPTIONS: dict[AdvancedVizKind, dict[str, str]] = {
    "strandseq": {
        "cell": "Single-cell library id: one lane per cell",
        "chr": "Chromosome of the bin",
        "start": "Bin start (bp)",
        "end": "Bin end (bp)",
        "watson": "Watson (minus-strand) reads in the bin, drawn above the baseline",
        "crick": "Crick (plus-strand) reads in the bin, drawn below the baseline",
        "state": "Strand state of the bin (WW, WC, CC); derived from the counts when unbound",
        "sv": "SV call covering the bin (inv_h1, del_hom, ...); empty when none",
        "sv_color": "Colour of the SV call (a CSS colour)",
    },
    "volcano": {
        "p_value": "Optional raw p-value (0-1): adds a QQ view to the volcano.",
        "avg_log_intensity": "Optional mean (log) abundance: adds an MA view to the volcano.",
    },
    "profile": {
        "series": "One curve per distinct value (sample, group, target).",
        "x": "Shared x-axis: distance to a reference point, bin, or length.",
        "y": "Curve height: signal, coverage, or frequency.",
        "lower": "Optional lower bound of the confidence ribbon.",
        "upper": "Optional upper bound of the confidence ribbon.",
    },
    "sankey": {
        "value": "Optional numeric weight: each flow sums this column. Empty counts one per row.",
    },
    "signal_matrix": {
        "region_id": "One matrix row per region (peak, gene, interval).",
        "position": "Offset from the reference point, one matrix column each.",
        "value": "Signal at that region and offset, drawn as the cell colour.",
    },
    "fusion_structure": {
        "fusion_id": "One small multiple per fusion (e.g. GENE1--GENE2).",
        "partner": "Which partner gene the feature sits on: one lane each.",
        "feature": "Annotated feature drawn along the partner, e.g. a protein domain.",
        "start": "Feature start along the partner.",
        "end": "Feature end along the partner.",
        "breakpoint": "Optional fusion breakpoint, marked on the lane.",
        "retained": "Optional retained fraction of the feature, in [0, 1] or a 0/1 flag.",
        "colour_by": "Optional column driving the feature colour.",
    },
    "gene_arrow_track": {
        "contig": "One lane per contig / scaffold.",
        "feature_id": "Identifier of the gene or CDS drawn as an arrow.",
        "strand": "Arrow direction: '+' points right, '-' points left.",
        "class": "Optional feature class driving the arrow colour.",
        "region_start": "Optional start of the neighbourhood band behind the arrows.",
        "region_end": "Optional end of the neighbourhood band behind the arrows.",
    },
    "stacked_bar": {
        "rank": (
            "Optional level column (e.g. Phylum, Genus): adds a rank picker. "
            "Omit for a single-level composition."
        ),
    },
    "gsea_running_score": {
        "gene_set": "Gene set / pathway the running score belongs to.",
        "rank": "Position in the ranked gene list.",
        "running_es": "Running enrichment score at that rank.",
        "member": "Optional flag marking the ranks that are set members.",
        "metric": "Optional ranking metric, drawn as bars under the curve.",
    },
    "sashimi": {
        "start": "Junction donor position.",
        "end": "Junction acceptor position.",
        "count": "Reads supporting the junction, driving the arc width.",
        "annotation": "Optional junction annotation (known / novel, gene).",
    },
    # The flat map reads `feature_id` as "the identifier of each row", which is
    # the one thing it is not here: it is the lane the stems are drawn on, and
    # binding it to something with thousands of levels collapses the panel into
    # a single-value dropdown.
    "lollipop": {
        "feature_id": "One subplot lane per distinct value: the track the stems sit on.",
        "position": "Where each stem stands along the lane's shared x-axis.",
        "category": "Stem and head colour: consequence, direction, class.",
        "effect": "Optional magnitude, drawn as the stem height and the head size.",
        "label": "Optional name for each stem, used in the hover and the top-N labels.",
    },
    "ideogram": {
        "chrom": "Chromosome the feature sits on: one bar per distinct value.",
        "start": "Feature start along its chromosome, in base pairs.",
        "end": "Feature end along its chromosome, in base pairs.",
        "value": "Optional number (a density, a count) drawn on a sequential colour scale.",
        "category": "Optional class (BUSCO status, variant type) drawn in categorical colours.",
        "sample": "Optional sample or genome: one karyotype per distinct value.",
        "label": "Optional feature name shown in the hover.",
        "chrom_length": "Optional chromosome length in base pairs; scales the bar.",
    },
    "record_card": {
        "id": "Column the incoming selection is matched against: which row the card shows.",
        "title": "Optional column shown as the card's heading.",
    },
    "parallel_coordinates": {
        "sample": "One polyline per distinct value: the line identity, not a facet.",
        "group": "Optional categorical column driving the line colour.",
    },
    "molecule_3d": {
        "position": "Residue number in the structure numbering (1-based).",
        "entity": "Which structure a row belongs to; the filtered entity is the one shown.",
        "chain": "Optional chain id, for multi-chain structures.",
        "value": "Optional per-residue score, used by the value colour mode.",
        "category": "Optional per-residue class (domain, consequence), used by the category colour mode.",
        "ref_aa": "Optional reference amino acid of a variant.",
        "alt_aa": "Optional alternate amino acid; rows carrying one are marked on the structure.",
        "label": "Optional residue or variant label (for example a protein change).",
        "uniprot": "UniProt accession used to fetch a predicted structure (resolve mode).",
        "gene": "Gene symbol used to fetch a predicted structure (resolve mode).",
        "sequence": "Protein sequence folded on demand when no accession resolves (resolve mode).",
    },
    "msa": {
        "msa_id": "Which alignment a row belongs to (entity or family).",
        "seq_id": "Name of each aligned sequence: one row of the alignment.",
        "sequence": "Aligned sequence with gaps as '-', the same length within one alignment.",
        "rank": "Optional row order; rank 0 is the query or reference row.",
        "identity": "Optional identity to the reference row, from 0 to 1.",
    },
    "sequence_track": {
        "position": "Residue number (1-based) along the sequence ruler.",
        "entity": "Which protein a row belongs to; the filtered entity is the one drawn.",
        "residue": "Optional one-letter amino acid shown on the ruler.",
        "value": "Optional per-residue score drawn as a lane (pLDDT, conservation).",
        "category": "Optional per-residue class drawn as a coloured lane.",
    },
    "hmm_logo": {
        "state": "Match-state number along the HMM (1-based): one letter stack per state.",
        "letter": "Residue letter an emission probability belongs to.",
        "emission": "Match emission probability of the letter at the state, from 0 to 1.",
        "entity": "Optional reference sequence a state maps onto; the filtered entity is shown.",
        "position": "Optional reference residue number of a state (null where it has none).",
        "model": "Optional name of the profile HMM a row belongs to, one logo per model.",
        "insert_prob": "Optional probability of an insert after the state.",
        "insert_length": "Optional expected length of an insert after the state.",
        "occupancy": "Optional fraction of sequences that visit the state.",
        "consensus": "Optional consensus residue of the state.",
        "rf": "Optional reference annotation character of the state.",
        "cs": "Optional consensus structure character of the state.",
        # The roles of `profile_source: msa`.
        "msa_id": "Which alignment a row belongs to (alignment mode).",
        "seq_id": "Name of each aligned sequence (alignment mode).",
        "sequence": "Aligned sequence with gaps as '-', same length within one alignment.",
        "rank": "Optional row order; rank 0 is the reference row (alignment mode).",
    },
    "secondary_structure": {
        "position": "Residue number (1-based) along the ribbon.",
        "state": "Secondary-structure state called at the residue (a DSSP or S4PRED code).",
        "entity": "Which protein a row belongs to; the filtered entity is the one drawn.",
        "residue": "Optional one-letter amino acid written under the ribbon.",
        "source": "Optional prediction source of a row; several sources are compared.",
        "p_helix": "Optional probability of helix at the residue, from 0 to 1.",
        "p_strand": "Optional probability of strand at the residue, from 0 to 1.",
        "p_coil": "Optional probability of coil at the residue, from 0 to 1.",
        "confidence": "Optional confidence shading the ribbon, from 0 to 1.",
    },
    "domain_architecture": {
        "entity": "Which protein a domain belongs to: one backbone per entity.",
        "start": "First residue of the domain on the protein (1-based).",
        "end": "Last residue of the domain on the protein (inclusive).",
        "label": "Domain or family name: colours the domain and names it in the legend.",
        "protein_length": "Optional length of the protein, to draw the backbone to scale.",
        "hmm_from": "Optional first HMM state aligned; above 1 the left edge is zigzag.",
        "hmm_to": "Optional last HMM state aligned; below the HMM length the right edge is zigzag.",
        "hmm_length": "Optional length of the HMM the domain matched.",
        "hmm_coverage": "Optional fraction of the HMM covered, from 0 to 1.",
        "evalue": "Optional E-value of the hit, shown in the tooltip and used by the threshold.",
        "source": "Optional annotation database of the hit (Pfam, SMART).",
        "description": "Optional free-text description of the family.",
        "accession": "Optional accession of the family (for example PF00069).",
    },
    "pae_matrix": {
        "position": "Residue number (1-based) of the matrix axes.",
        "entity": "Which protein a row belongs to; the filtered entity selects the PAE file shown.",
        "value": "Optional per-residue score (pLDDT) drawn as a strip along the axes.",
        "chain": "Optional chain id, to mark chain boundaries on a complex.",
    },
    "ramachandran": {
        "position": "Residue number in the structure numbering (1-based).",
        "entity": "Which structure a row belongs to; the filtered entity is the one shown.",
        "chain": "Optional chain id, for multi-chain structures.",
        "value": "Optional per-residue score, used by the value colour mode.",
        "category": "Optional per-residue class, used by the category colour mode.",
        "uniprot": "UniProt accession used to fetch a predicted structure (resolve mode).",
        "gene": "Gene symbol used to fetch a predicted structure (resolve mode).",
        "sequence": "Protein sequence folded on demand when no accession resolves (resolve mode).",
    },
    "ranked_distribution": {
        "feature_id": "One feature per value (gene id): a category on the shared axis.",
        "score": "Score the features are ranked by (stability score, CV), drawn as the lollipop.",
        "rank": "Optional precomputed rank, 1 first; otherwise ranked by the score.",
        "label": "Optional display name (gene symbol) shown on the category axis.",
        "group": "Optional class colouring each feature (a stability section, a gene class).",
        "value": "Long form: one value per feature and sample, summarised as a box or violin.",
        "q1": "Pre-aggregated: first quartile of the feature's values.",
        "median": "Pre-aggregated: median of the feature's values.",
        "q3": "Pre-aggregated: third quartile of the feature's values.",
        "lower": "Pre-aggregated: optional lower whisker end.",
        "upper": "Pre-aggregated: optional upper whisker end.",
        "mean": "Pre-aggregated: optional mean, drawn as a dashed line in the box.",
    },
    "spatial_cells": {
        "cell_id": "One row per segmented cell; a lasso emits these ids, so keep them unique.",
        "x": "Cell centroid x in the image frame (pixels, or microns with a pixel size).",
        "y": "Cell centroid y in the image frame, growing downwards from the top-left.",
        "value": "Optional marker intensity the cells are coloured by first.",
        "category": "Optional cell type, phenotype or segmenter, coloured categorically.",
        "sample": "Optional image the cell belongs to: each one is drawn in its own frame.",
        "area": "Optional cell area, which sizes each marker like the cell it stands for.",
    },
    "allele_grid": {
        "sample_id": "One grid row per sample (donor, tumour, library).",
        "locus": "One grid column per locus (HLA-A, HLA-B, DRB1); the 'HLA-' prefix is dropped.",
        "allele": "Allele called at the locus, in HLA nomenclature (A*02:01, HLA-A*02:01:01).",
        "haplotype": "Optional 1 or 2: which half of the cell a call fills; else row order.",
        "category": "Optional locus class (HLA class I / II): groups the columns under a header.",
        "value": "Optional per-sample score (OptiType objective), drawn as a side bar.",
        "reads": "Optional per-sample read support, drawn as a side bar or as cell opacity.",
    },
    "ranked_table": {
        "title": "Row name, drawn bold: a gene, a sample or a variant.",
        "score": "Numeric column the rows are ordered by (the ranking metric).",
        "subtitle": "Optional text in monospace beside the title (a protein change).",
        "rank": "Optional precomputed rank shown in the medal; else the position by score.",
    },
    "pedigree": {
        "individual": "One symbol per distinct value: the person a row describes.",
        "father": "Identifier of the person's father; 0, empty or null for a founder.",
        "mother": "Identifier of the person's mother; 0, empty or null for a founder.",
        "sex": "Sex as 1 / 2 / 0 or male / female / unknown: square, circle or diamond.",
        "status": "Affected status as 2 / 1 / 0 (or -9) or the words: filled, open or hatched.",
        "family": "Optional family identifier: one tree per value, drawn side by side.",
        "label": "Optional text under each symbol; the individual identifier when unbound.",
        "deceased": "Optional flag drawn as a diagonal slash across the symbol.",
        "proband": "Optional flag (1 / true / yes / proband) marking the proband with an arrow.",
    },
}


def _role_description(kind: AdvancedVizKind, role: str) -> str:
    """The tooltip for one role of one kind, kind-specific text winning."""
    return _KIND_ROLE_DESCRIPTIONS.get(kind, {}).get(role) or _ROLE_DESCRIPTIONS.get(role, "")


def role_dtype_specs(
    kind: AdvancedVizKind, config: VizConfig | None = None
) -> dict[str, dict[str, object]]:
    """Per-role spec for a viz kind, required first then optional.

    Returns ``{role: {"required": bool, "dtypes": sorted([...]), "description": str}}``.
    Exposed via the `/advanced_viz/kinds` descriptor so the React builder drives
    its binding dropdowns, dtype validation and per-binding tooltips from the
    backend instead of duplicating the dtype tables in TypeScript.

    The kind-level descriptor has no config and so lists the kind's default
    roles; a config whose mode binds other roles (``hmm_logo`` with
    ``profile_source: msa``) gets those through ``_roles_for``.
    """
    required, optional = _roles_for(kind, config)
    specs: dict[str, dict[str, object]] = {}
    for role, accepted in required.items():
        specs[role] = {
            "required": True,
            "dtypes": sorted(accepted),
            "description": _role_description(kind, role),
        }
    for role, accepted in optional.items():
        specs[role] = {
            "required": False,
            "dtypes": sorted(accepted),
            "description": _role_description(kind, role),
        }
    return specs


__all__ = [
    "BindingError",
    "CANONICAL_SCHEMAS",
    "EmbeddingConfig",
    "ManhattanConfig",
    "RECOMMENDED_SCORE",
    "ROLE_NAMES",
    "StackedBarConfig",
    "VizSuggestion",
    "VolcanoConfig",
    "role_dtype_specs",
    "suggest_viz_kinds",
    "validate_binding",
]

# ---------------------------------------------------------------------------
# Kind descriptors — what the builder's viz-kind picker shows
# ---------------------------------------------------------------------------

# Lives here rather than in the API route that serves it because two consumers
# need it and only one of them can import FastAPI: `GET /advanced_viz/kinds`
# (the running app) and `depictio dev catalog kinds --json` (the snapshot Tool
# Studio ships, so its picker matches the app's with no backend). It is data,
# not behaviour — label, one-line description, icon, and the "tool" flag for
# the kinds that compute a statistic before plotting it.
KIND_METADATA: dict[AdvancedVizKind, dict[str, Any]] = {
    "phylogenetic": {
        "label": "Phylogenetic tree",
        "description": "Newick tree + tip metadata (Microreact-style): 5 layouts, tip search, subtree highlight.",
        "icon": "tabler:hierarchy-3",
    },
    "scatter_xy": {
        "label": "Scatter (X/Y)",
        "description": "Numeric against numeric, with optional colour, marker size, point labels and a reference line.",
        "icon": "tabler:chart-dots",
    },
    "volcano": {
        "label": "Volcano plot",
        "description": "Effect size vs significance, threshold lines, search & top-N labels.",
        "icon": "tabler:chart-scatter",
    },
    "embedding": {
        "label": "Embedding / clustering",
        "description": (
            "2D/3D sample embedding (PCA / UMAP / t-SNE / PCoA) — accepts a "
            "pre-computed DC (dim_1, dim_2 columns) or runs the reduction "
            "live on a wide sample×feature matrix DC via Celery."
        ),
        "icon": "tabler:atom",
    },
    "manhattan": {
        "label": "Manhattan plot",
        "description": "chr / pos / score scatter — works for true GWAS, peak qvalues, and variant AF.",
        "icon": "tabler:chart-histogram",
        "category": "tool",
    },
    "strandseq": {
        "label": "Strand-seq cells",
        "description": (
            "Single-cell Strand-seq on a genome axis: Watson reads above, Crick "
            "reads below the baseline per bin, a WW / WC / CC strand-state ribbon "
            "and structural-variant calls under each cell, many cells stacked "
            "with a cell picker. Click a cell to filter the dashboard to it."
        ),
        "icon": "tabler:dna-2",
        "category": "tool",
    },
    "genome_view": {
        "label": "Genome view",
        "description": (
            "chr / pos / score drawn by GenomeSpy on a chromosome-aware locus axis: "
            "native genome zoom, points, intervals or coverage bars, per-sample lanes, "
            "a gene annotation lane, and a region brush that filters the dashboard."
        ),
        "icon": "tabler:dna-2",
        "category": "tool",
    },
    "stacked_bar": {
        "label": "Stacked bar",
        "description": "Per-sample stacked bar of a composition (taxa, classes, outcomes), with a level picker, zoom and sorting.",
        "icon": "tabler:chart-bar",
    },
    "stacked_taxonomy": {
        "label": "Stacked taxonomy",
        "description": "Retired name of the stacked bar; a stored tile of this kind opens as one.",
        "icon": "tabler:chart-bar",
        "legacy": True,
    },
    "rarefaction": {
        "label": "Rarefaction curves",
        "description": "Alpha-diversity vs sequencing depth — one line per sample with ±SE band and group colouring.",
        "icon": "tabler:chart-line",
    },
    "da_barplot": {
        "label": "Differential-abundance bars (tool)",
        "description": (
            'Ranked signed-LFC top-N features for differential abundance — `contrast_view: "all"` '
            "(default) faceted small-multiples, or any specific contrast value for a single-panel drill-in. "
            "Replaces the previous ancombc_differentials kind (auto-migrated)."
        ),
        "icon": "tabler:chart-bar-popular",
        "category": "tool",
    },
    "enrichment": {
        "label": "GSEA / pathway enrichment (tool)",
        "description": "Dot plot: term on y, NES on x, dot size = gene-set size, colour = -log10(padj).",
        "icon": "tabler:chart-dots",
        "category": "tool",
        "legacy": True,
    },
    "complex_heatmap": {
        "label": "ComplexHeatmap (clustered)",
        "description": "Clustered heatmap with dendrograms + annotation tracks. Server-side clustering via plotly-complexheatmap, dispatched as a Celery task.",
        "icon": "tabler:grid-pattern",
    },
    "upset_plot": {
        "label": "UpSet plot",
        "description": "Set-intersection visualisation (alternative to Venn diagrams). Server-side compute via plotly-upset, dispatched as a Celery task.",
        "icon": "tabler:chart-bar-popular",
    },
    "ma": {
        "label": "MA plot",
        "description": "Mean log intensity vs log2 fold change — same hits as a volcano, classic DE / proteomics layout.",
        "icon": "tabler:chart-bubble",  # tabler has no chart-bell; that one rendered blank
        "legacy": True,
    },
    "dot_plot": {
        "label": "Dot plot",
        "description": "scanpy / Seurat marker dot plot: cluster × gene with size = fraction expressing, colour = mean expression.",
        "icon": "tabler:circle-dot",
    },
    "lollipop": {
        "label": "Lollipop / needle plot",
        "description": "Variant tracks along genes: vertical stems coloured by consequence, marker size = effect.",
        "icon": "tabler:chart-arcs",
    },
    "qq": {
        "label": "QQ plot",
        "description": "Quantile-quantile of -log10(p) vs uniform null — standard p-value distribution QC.",
        "icon": "tabler:chart-line",
        "legacy": True,
    },
    "sunburst": {
        "label": "Sunburst",
        "description": "Hierarchical taxonomy / pathway viewer — concentric rings from root to leaf.",
        "icon": "tabler:sun",
    },
    "oncoplot": {
        "label": "Oncoplot",
        "description": "Sample × gene mutation matrix with discrete mutation-type colours and frequency strips.",
        "icon": "tabler:grid-pattern",
    },
    "coverage_track": {
        "label": "Coverage track",
        "description": "Read depth / signal along a coordinate axis. Optional per-sample faceting and categorical annotation lane (gene region, peak class, …).",
        "icon": "tabler:chart-area-line",
    },
    "sankey": {
        "label": "Sankey (categorical flow)",
        "description": "Flow across N ordered categorical levels (e.g. sample → lineage → clade). Server-side aggregation, client-side colour / opacity tweaks.",
        "icon": "tabler:chart-sankey",
    },
    "pr_benchmark": {
        "label": "Precision-recall benchmark",
        "description": "Recall vs precision per callset with F1 iso-contours and y=x diagonal — top-right is best.",
        "icon": "tabler:target-arrow",
    },
    "roc_pr_curve": {
        "label": "ROC / PR curve",
        "description": "Threshold-sweep precision-recall curve with AUC, one line per tool / caller.",
        "icon": "tabler:chart-line",
        "legacy": True,
    },
    "confusion_matrix": {
        "label": "Confusion matrix",
        "description": "TP / FP / FN (/ TN) counts per callset as a compact heatmap; optional row-normalisation.",
        "icon": "tabler:grid-dots",
    },
    "metric_ci_bars": {
        "label": "Metric bars with CI",
        "description": "Precision / recall / F1 bars with 95% confidence-interval whiskers.",
        "icon": "tabler:chart-bar",
    },
    "profile": {
        "label": "Signal profile",
        "description": (
            "Multi-series curve over a shared axis, with optional confidence "
            "ribbons and a reference line: metagene / TSS enrichment, "
            "fragment-length and insert-size distributions."
        ),
        "icon": "tabler:chart-line",
    },
    "signal_matrix": {
        "label": "Signal matrix",
        "description": (
            "One row per region, one column per offset: the heatmap half of a "
            "metagene plot, rows binned by mean rather than truncated."
        ),
        "icon": "tabler:grid-pattern",
    },
    "fusion_structure": {
        "label": "Fusion structure",
        "description": (
            "A gene fusion as its two partners end to end, one lane each, with "
            "protein domains placed along them and the breakpoint marked."
        ),
        "icon": "tabler:arrows-join-2",
    },
    "gene_arrow_track": {
        "label": "Gene arrow track",
        "description": (
            "Strand-aware arrows on a base-pair axis, one lane per contig: "
            "biosynthetic gene clusters, resistance islands, prophage regions."
        ),
        "icon": "tabler:arrow-big-right-lines",
    },
    "gsea_running_score": {
        "label": "GSEA running score",
        "description": (
            "The enrichment-score curve over the ranked list, its hit rug and "
            "the ranked metric, with the leading edge shaded."
        ),
        "icon": "tabler:chart-area-line",
    },
    "sashimi": {
        "label": "Splice junctions",
        "description": (
            "Junction arcs on a base-pair axis, arc width scaled by supporting "
            "reads: splicing evidence per locus."
        ),
        "icon": "tabler:chart-arcs",
    },
    "contact_map": {
        "label": "Contact map",
        "description": (
            "Binned Hi-C style contact matrix, symmetric heatmap with log "
            "colour scale, chromosome selector and optional row/column "
            "balancing."
        ),
        "icon": "tabler:layout-grid",
    },
    "knee_plot": {
        "label": "Knee plot",
        "description": (
            "Barcode-rank curve, UMI count vs rank on log-log axes, one line "
            "per sample, cell-calling cutoff marked."
        ),
        "icon": "tabler:trending-down",
    },
    "damage_profile": {
        "label": "Damage profile",
        "description": (
            "Ancient-DNA misincorporation frequency by position from the read "
            "end, 5p and 3p panels, C>T / G>A substitutions highlighted."
        ),
        "icon": "tabler:dna-2",
    },
    "group_compare": {
        "label": "Group comparison",
        "description": (
            "Differential test between two saved selection groups, computed on "
            "demand: a volcano of the features and the ranked table behind it."
        ),
        "icon": "tabler:arrows-diff",
    },
    "transcript_structure": {
        "label": "Transcript structure",
        "description": (
            "Isoforms of one gene stacked on a base-pair axis, exons as blocks "
            "and introns as lines, novel and known transcripts told apart."
        ),
        "icon": "tabler:layout-rows",
    },
    "cnv_profile": {
        "label": "Copy-number profile",
        "description": (
            "Log2 ratio per bin along the genome with the called segments over "
            "it and, when bound, the B-allele frequency underneath."
        ),
        "icon": "tabler:chart-dots-3",
    },
    "genome_chord": {
        "label": "Genome chord",
        "description": (
            "Chromosomes on a ring, one chord per link between two loci: gene "
            "fusions, translocations, structural variants."
        ),
        "icon": "tabler:circle-dotted",
    },
    "ideogram": {
        "label": "Ideogram",
        "description": (
            "A karyotype: one bar per chromosome scaled to its length, with a glyph "
            "per feature or density bins. Click a chromosome to zoom along it, then "
            "filter the dashboard to it or to the visible range."
        ),
        "icon": "tabler:align-left",
    },
    "record_card": {
        "label": "Record card",
        "description": (
            "One row of a collection read as labelled fields and links, filled "
            "by the selection another tile emits. The detail half of a "
            "master/detail dashboard."
        ),
        "icon": "tabler:id",
    },
    "parallel_coordinates": {
        "label": "Parallel coordinates",
        "description": (
            "One polyline per sample across N metric axes, each axis brushable. "
            "Reads a many-column QC table as a whole where a scatter would need "
            "one panel per pair."
        ),
        "icon": "tabler:chart-line",
    },
    "molecule_3d": {
        "label": "3D structure",
        "description": (
            "A protein structure in 3D, coloured by confidence, chain or a "
            "per-residue column, with variants marked on it. Linked to the "
            "sequence and alignment tiles of the same protein."
        ),
        "icon": "tabler:cube-3d-sphere",
    },
    "msa": {
        "label": "Sequence alignment",
        "description": (
            "A multiple sequence alignment, one row per sequence, coloured by "
            "residue, with consensus and conservation. A column brush selects "
            "residues on the linked structure."
        ),
        "icon": "tabler:align-justified",
    },
    "sequence_track": {
        "label": "Sequence track",
        "description": (
            "One protein's sequence as a residue ruler with per-residue score "
            "and class lanes, domain spans and variant ticks. Brush to select "
            "residues."
        ),
        "icon": "tabler:ruler-2",
    },
    "hmm_logo": {
        "label": "HMM logo",
        "description": (
            "The sequence logo of a profile HMM: a stack of letters per match "
            "state sized by information, with insert probability and length, "
            "and the hits that matched it. A brush selects residues on the "
            "linked tiles."
        ),
        "icon": "tabler:letter-case",
    },
    "secondary_structure": {
        "label": "Secondary structure",
        "description": (
            "The secondary structure of a protein as a ribbon of helices, "
            "strands and coil shaded by confidence, with the helix, strand and "
            "coil probabilities, several sources compared and the segment list."
        ),
        "icon": "tabler:wave-sine",
    },
    "domain_architecture": {
        "label": "Domain architecture",
        "description": (
            "Protein domains drawn on a backbone, coloured by family, with "
            "zigzag edges where the HMM match is partial, or proteins grouped "
            "by their ordered domains and counted."
        ),
        "icon": "tabler:timeline",
    },
    "pae_matrix": {
        "label": "Predicted aligned error",
        "description": (
            "The predicted aligned error of a structure as a residue-by-residue "
            "heatmap, with confidence strips on the axes. A brush selects "
            "residues on the linked tiles."
        ),
        "icon": "tabler:chart-grid-dots",
    },
    "ramachandran": {
        "label": "Ramachandran plot",
        "description": (
            "The phi and psi backbone angles of every residue of a structure, "
            "computed in the browser, with glycine and proline marked and the "
            "favoured regions outlined. A selection marks residues on the "
            "linked tiles."
        ),
        "icon": "tabler:angle",
    },
    "ranked_distribution": {
        "label": "Ranked distribution",
        "description": (
            "The top-N features ranked by a score, each with its distribution "
            "across samples as a box or violin beside a lollipop of the score, "
            "on one shared feature axis. Gene stability, housekeeping genes."
        ),
        "icon": "tabler:chart-candle",
    },
    "spatial_cells": {
        "label": "Spatial cells",
        "description": (
            "Segmented cells where they sit in the image: one marker per cell "
            "at its centroid, sized by its area, coloured by a marker picked "
            "from the panel or by cell type, over an optional image of the "
            "sample. A lasso selects cells."
        ),
        "icon": "tabler:microscope",
    },
    "allele_grid": {
        "label": "Allele grid",
        "description": (
            "Sample by locus grid of diploid genotypes: each cell split into its "
            "two haplotypes, coloured by allele group, homozygous loci merged. "
            "Click an allele to filter the dashboard to it (HLA typing)."
        ),
        "icon": "tabler:layout-columns",
    },
    "ranked_table": {
        "label": "Ranked table",
        "description": (
            "A leaderboard of candidates ordered by a score: medals on the first "
            "three, badges coloured by value and bars in the cells, the fields "
            "behind a row in a hover popover. Click a row to filter the dashboard "
            "to it."
        ),
        "icon": "mdi:podium",
    },
    "pedigree": {
        "label": "Pedigree",
        "description": (
            "A family tree from a PED table: generations top to bottom, couple "
            "and sibship lines, square / circle / diamond by sex, filled when "
            "affected. Click an individual to filter the dashboard to it."
        ),
        "icon": "mdi:family-tree",
    },
}


#: Kinds that ship without a producer binding them yet.
#:
#: The registry test ``test_every_kind_is_reachable`` asserts that every kind
#: in ``AdvancedVizKind`` is reachable from a catalog ``renders_as`` entry or a
#: shipped dashboard, so a kind cannot be added, forgotten, and then found
#: years later with no way for a user to see it. This set is the audit list of
#: the exceptions, and it is meant to shrink: an entry here is a promise, not a
#: parking space. Retired kinds (``ma``, ``qq``, ``enrichment``,
#: ``roc_pr_curve``) are exempt by a different route, the alias table in
#: ``configs.py``.
INCUBATING: frozenset[str] = frozenset(
    {
        # differentialabundance's pinned prefix publishes no `tables/gsea/`, so
        # no pipeline run produces the ranked list this kind reads and only the
        # showcase's synthetic fixture binds it. Kept and flagged rather than
        # deleted; revisit on a re-pin.
        "gsea_running_score",
        # Pending the section 8 gate review against an embedding spatial view
        # (an `embedding` bound to the centroids with an equal aspect); the
        # showcase's spatial_cells tab draws both on the same cells so the
        # review can compare them. No catalog output binds it yet: the
        # nf-core/mcmicro mcquant tables are its first producer.
        "spatial_cells",
        # Bound only by the showcase tab, which draws it beside an oncoplot of
        # the same table: pending the §8 gate review against oncoplot view;
        # showcase tab compares both. The candidate marks (a cell split per
        # haplotype, a merged homozygous cell, hue families per allele group)
        # and the allele pick are the case for a kind; an oncoplot `view` is
        # the case against.
        "allele_grid",
    }
)


# The renamed kind keeps the same roles under its old name, so a raw stored
# `stacked_taxonomy` (a catalog entry, a dashboard document read unvalidated)
# resolves in every table above. It is a legacy kind: the builder's picker hides
# it and the binding suggestions below skip it, so nothing is offered twice.
_RENAMED_KINDS: dict[str, str] = {"stacked_taxonomy": "stacked_bar"}
CANONICAL_SCHEMAS["stacked_taxonomy"] = CANONICAL_SCHEMAS["stacked_bar"]
ROLE_NAMES["stacked_taxonomy"] = ROLE_NAMES["stacked_bar"]
_OPTIONAL_ROLES["stacked_taxonomy"] = _OPTIONAL_ROLES["stacked_bar"]
_KIND_ROLE_DESCRIPTIONS["stacked_taxonomy"] = _KIND_ROLE_DESCRIPTIONS["stacked_bar"]


def _wide_heatmap_example() -> dict[str, Any]:
    """A small matrix: one row per gene, one numeric column per sample (8, the gate's floor)."""
    samples = [f"sample_{i}" for i in range(1, 9)]
    genes = ["TP53", "BRCA1", "EGFR", "MYC", "KRAS"]
    rows = [
        [gene, *[round(1 + ((g * 7 + s * 3) % 10) * 0.5, 1) for s in range(len(samples))]]
        for g, gene in enumerate(genes)
    ]
    return {
        "id": "matrix",
        "label": "A matrix",
        "description": (
            "One row per item, one numeric column per sample: the table already is the heatmap."
        ),
        "filename": "complex_heatmap_matrix_example.csv",
        "header": ["gene", *samples],
        "rows": rows,
    }


#: What a table must look like for a kind, with a small example the builder turns
#: into a downloadable CSV (generated client-side from these rows). Only the
#: kinds whose input is not obvious from a column role carry one: a user with a
#: spreadsheet cannot guess that a Sankey wants steps as columns, or that a
#: heatmap can read either a matrix or a long list of pairs. ``examples[*].rows``
#: are literal cells; the client writes them as-is.
EXPECTED_SHAPES: dict[str, dict[str, Any]] = {
    "sankey": {
        "summary": (
            "One line per flow. Two or more categorical columns are the steps, read "
            "left to right; an optional numeric column weights each flow (otherwise "
            "every line counts as 1)."
        ),
        "examples": [
            {
                "id": "flows",
                "label": "Steps and a weight",
                "description": (
                    "Three step columns (funder, career stage, outcome) and a count of "
                    "applications on each line."
                ),
                "filename": "sankey_example.csv",
                "header": ["funder", "career_stage", "outcome", "applications"],
                "rows": [
                    ["Research Council", "Early career", "Funded", 14],
                    ["Research Council", "Early career", "Rejected", 52],
                    ["Research Council", "Established", "Funded", 31],
                    ["Research Council", "Established", "Rejected", 66],
                    ["Foundation", "Early career", "Funded", 9],
                    ["Foundation", "Early career", "Rejected", 21],
                    ["Foundation", "Established", "Funded", 12],
                    ["Foundation", "Established", "Rejected", 18],
                ],
            }
        ],
    },
    "complex_heatmap": {
        "summary": (
            "Either a matrix (one row per item, one numeric column per sample, 8 or "
            "more) or a long list with one line per row/column pair, which the "
            'builder pivots for you: choose "Long list" under Table shape, then pick the '
            "row, column and value columns."
        ),
        "examples": [
            {
                "id": "long",
                "label": "A long list (pivoted for you)",
                "description": (
                    "One line per funder and country: two categorical columns and a "
                    "numeric one. A pair with no line is drawn as no data."
                ),
                "filename": "complex_heatmap_long_example.csv",
                "header": ["funder", "country", "success_rate"],
                "rows": [
                    ["Research Council", "France", 0.31],
                    ["Research Council", "Germany", 0.27],
                    ["Research Council", "Spain", 0.18],
                    ["Foundation", "France", 0.12],
                    ["Foundation", "Germany", 0.22],
                    ["Foundation", "Spain", 0.09],
                    ["Industry", "France", 0.41],
                    ["Industry", "Germany", 0.35],
                    ["Charity", "Spain", 0.15],
                    ["Charity", "Germany", 0.19],
                ],
            },
            _wide_heatmap_example(),
        ],
    },
}


def kind_descriptors() -> list[dict[str, Any]]:
    """Every advanced-viz kind as the builder's picker consumes it.

    `roles` carries the per-role accepted dtypes (required + optional) so the
    builder drives its binding dropdowns and validation from here rather than
    duplicating the dtype tables in TypeScript. `required_roles` is kept for
    backwards compatibility.
    """
    return [
        {
            "viz_kind": kind,
            "label": meta["label"],
            "description": meta["description"],
            "icon": meta["icon"],
            "required_roles": list(CANONICAL_SCHEMAS[kind].keys()),
            "roles": role_dtype_specs(kind),
            # Entries without an explicit category are pure visualisations.
            "category": meta.get("category", "plot"),
            # True for a kind that survives only so stored dashboards keep
            # loading: it is rewritten into a view of another kind at read
            # time (see `_KIND_ALIASES` in configs.py). Pickers hide these;
            # every other consumer treats an absent flag as False, which is
            # what makes adding it safe for a snapshot read by an older
            # client.
            "legacy": bool(meta.get("legacy", False)),
            # What the table must look like, with example rows the builder
            # offers as a CSV download; null for kinds whose roles say it all.
            "expected_shape": EXPECTED_SHAPES.get(kind),
        }
        for kind, meta in KIND_METADATA.items()
    ]
