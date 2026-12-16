# Strand-seq visualisation in Depictio

Status: analysis + phase 1 (this PR). Audience: maintainers.

Strand-seq sequences only the template strand of each daughter cell after one
round of replication in BrdU. Reads of one cell therefore fall on the Watson (W,
minus-strand reads) or Crick (C, plus-strand reads) strand of a chromosome in a
pattern that reveals the inherited template state: **WW**, **CC** (homozygous
template, both homologues inherited the same strand) or **WC** (heterozygous).
Read depth, strand state and haplotype phase are three "channels" from which
structural variants (SV) are called per cell.

This document records how the field draws that data, what Depictio already
has, and what this PR adds. Statements about published figures come from the
papers and pipeline documentation named in each row; where a figure could not
be checked against the full text, the row says so.

## 1. Sources reviewed

| Source | What it contributes to visualisation |
| --- | --- |
| Falconer et al., *Nat Methods* 2012 | The original method. Per-chromosome, per-cell **ideogram-like read plots**: W reads drawn above the axis, C below, in 200 kb-ish bins, one cell per panel; sister chromatid exchange (SCE) seen as a W/C switch inside a chromosome. |
| Sanders et al., *Nat Protoc* 2017 | Protocol plus the canonical QC/overview figures: genome-wide per-cell W/C bar plots (chromosomes side by side), library-quality gallery. |
| Sanders et al., *Nat Biotechnol* 2020 (scTRIP) | **Tri-channel** figures: per cell and SV, three stacked panels (read depth, W/C strand ratio, haplotype-resolved reads) with the called segment shaded; SV classes (del, dup, inv, inv-dup, translocations, complex) each with a diagnostic footprint. Summary heatmaps of SV calls across hundreds of cells. |
| Porubsky et al. (breakpointR, StrandPhaseR, 2016-2017) | breakpointR plots: per chromosome W/C bins with the **strand-state ribbon** (WW/CC/WC) and SCE breakpoints below; StrandPhaseR: haplotype-resolved W/C coloured per haplotype. |
| Porubsky et al. 2016/2020 inversion papers; Ebert et al., *Science* 2021 (HGSVC) | Population-scale **inversion** callsets shown as per-sample tracks in a genome browser (UCSC/IGV style): interval features coloured by genotype, with the Strand-seq W/C panel of a representative cell. |
| Hanlon et al. 2022 (ASHLEYS) | Cell QC: classifier probability per library, plate/well views, example "good" and "bad" W/C profiles. |
| MosaiCatcher v2: Weber et al., *Bioinformatics* 2023 | The pipeline whose outputs Depictio ingests: 100-200 kb bins, `counts` (W/C per cell/bin), strand-state calls, SV calls, per-cell ideograms (`plots/<sample>/counts/`), karyotype overview plots, SV call heatmaps/"stringent filter" plots. |
| friendsofstrandseq/mosaicatcher-pipeline docs | Output layout (`counts/`, `strandphaser/`, `segmentation/`, `sv_calls/`, `plots/`), colour conventions of SV classes. |

I could confirm the scTRIP three-channel design and the MosaiCatcher v2
binning/strand-state/haplotype/SV workflow from the paper abstracts and
documentation. Exact panel layouts of the older papers are described from the
papers' well-known figures; they should be re-checked against the full text
before this doc is cited externally.

## 2. Visual idioms

Colour conventions: W/C are almost universally **orange/teal** (MosaiCatcher
uses sandy brown for W and teal for C; breakpointR the same pair). SV classes in
MosaiCatcher: del `#DD7777`-ish red family, dup blue family, inv yellow
(`#DDDD77` het, `#777711` hom), inv-dup/idup purple, complex grey/black. Depictio
already carries the call colour in the `color` column.

| # | Idiom | Encodes | Scale (cells) | Interactions in the source | Drawn by |
| --- | --- | --- | --- | --- | --- |
| 1 | **Mirrored W/C bin bars** (per cell) | W count above, C below the axis per 100-200 kb bin; genome-wide chromosomes side by side or one chromosome | 1 cell (publication) to a 96-384 well plate gallery | none (static PDF/PNG) | MosaiCatcher R plots, breakpointR |
| 2 | **Strand-state ribbon** | Segment coloured WW / WC / CC under the bars | 1 per cell | none | breakpointR, MosaiCatcher |
| 3 | **SV call track(s)** | Interval features coloured by class and haplotype, one row per cell or per class | 10s-100s of cells (HGSVC browsers) | pan/zoom, click for feature | UCSC, IGV, JBrowse |
| 4 | **Tri-channel panel** | depth / strand ratio / haplotype reads of one SV in one cell | single cell | none | scTRIP figures |
| 5 | **Cell x genome heatmap** | per-cell strand state (or SV call) as a row, genome as columns | 100-1000 cells | clustering, annotation bars | scTRIP/MosaiCatcher summary plots, ComplexHeatmap |
| 6 | **SCE marks** | breakpoint ticks on the strand-state ribbon | per cell | none | breakpointR |
| 7 | **Haplotype-resolved tracks** | W/C coloured by haplotype (H1/H2) | 1 cell | none | StrandPhaseR |
| 8 | **Karyotype overview** | genome-wide W/C per cell for all chromosomes in one figure, SV classes shaded | 1 cell | none | MosaiCatcher `plots/` |
| 9 | **Cell QC** | ASHLEYS probability, coverage, plate map | all cells | threshold sliders in dashboards | ASHLEYS, MultiQC, Depictio (#1494 planned) |
| 10 | **Population SV catalogue** | inversion/SV frequency across samples | 10-100s of samples | browser tracks | UCSC/IGV in Ebert et al. |

Nothing in the published tooling is interactive across many cells with a cell
picker; every Strand-seq figure is a static per-cell plot or a browser track.
That is the gap a dashboard can fill: idioms 1+2+3 for many cells with
linked navigation.

## 3. What Depictio already has

| Piece | State |
| --- | --- |
| `genome_tracks_examples` project (#1123) | 384 cells (HGSVC, 4 samples), ASHLEYS call, 6k SV calls (`sv_calls`), 213 per-cell SV BEDs as `genomic_tracks` in **JBrowse2**, hg38. Dashboard `strandseq.yaml`. |
| `JBrowseRenderer.tsx`, `config_builder.py` | Per-cell tracks, cell <-> table cross-filtering, `locus_from` stepping through calls. |
| GenomeSpy `genome_view` (#1083, #1308, #1311) | One data collection per tile, roles chr/pos/score, optional end, sample lanes (`sample_col`, capped by `max_facets`), brush -> `genome_selection`, window publish, contig renaming. |
| `cnv_profile`, `coverage_track` | Plotly/GenomeSpy per-sample profiles; no strand mirroring. |
| #1539 | GenomeSpy 1.x (columnar engine, `facet`) evaluation, open. Decides the ceiling on rows. |
| #1494 | EVAs cell-QC (plate view), open; separate from genome rendering. |
| Missing | **Per-bin W/C counts anywhere**, a strand-state track, a many-cell stacked W/C view, a cell picker aligned with it. `cells.tsv` has only `medbin`. |

JBrowse2 cannot draw mirrored W/C bars from a BED. Its fit is signal tracks
(bigWig/bedGraph, a `signal` preset exists) and the SV call tracks already
shipped. So JBrowse2 stays the **locus-detail** surface, GenomeSpy the
**cell overview** surface (matching `jbrowse-genome-tracks.md`, "Genome views and
roles").

## 4. Mapping: idiom -> target

| Idiom | Target | Data needed | Effort | In this PR |
| --- | --- | --- | --- | --- |
| 1 Mirrored W/C bins, per cell, multi-cell stack | New advanced_viz kind `strandseq` (GenomeSpy) | `bins`: cell, chrom, start, end, watson, crick | M | **yes** |
| 2 Strand-state ribbon | same view, lane under the bars | `states`: cell, chrom, start, end, state | S (once 1 exists) | **yes** (derived from counts in the example data) |
| 3 SV call track aligned with bars | same view, interval lane from `sv_calls` | existing `sv_calls` columns | S | **yes** |
| 3b SV calls per cell at a locus | JBrowse2 `genomic_tracks` | existing BEDs | done | existing |
| 5 Cell x genome heatmap | GenomeSpy `rect` rows per cell (strand state) | `states` | M | later |
| 6 SCE marks | tick marks on the ribbon | breakpointR/MosaiCatcher segmentation | S-M | later |
| 7 Haplotype-resolved | extra channel on 1 | StrandPhaseR output | M | later |
| 4 Tri-channel panel | stacked tiles per SV | depth + strand + phase | L | later |
| 8 Karyotype overview | whole-genome mode of 1 | same bins | S | **yes** (genome-wide view) |
| 9 Cell QC / plate | separate component | EVAs files | M | #1494 |
| 10 Population catalogue | Plotly + existing browser | `sv_calls` | S | existing |
| Linked navigation | brush/locus <-> JBrowse2 | `genome_selection`, `locus_from` | S | **yes**, via the existing region filter |

## 5. Design

**Data collections** (MosaiCatcher outputs -> Depictio):

- `strandseq_bins`: `counts.txt.gz` per sample, melted to
  `cell, chrom, start, end, watson, crick` (W/C = read counts per bin).
- `strandseq_states` (optional): strand state per segment,
  `cell, chrom, start, end, state in {WW, WC, CC}`; when absent the view derives
  states from the counts (majority strand per bin, WC when neither exceeds the
  threshold).
- `sv_calls`: unchanged.
- `cells`: unchanged (drives the cell picker and cross-filter).

**View** (`strandseq`, GenomeSpy): a stack of lanes, one per picked cell. Each
lane: Watson bars above the baseline, Crick below (signed score, colour from
theme tokens, `category` = strand), a thin strand-state ribbon, and the cell's
SV calls as intervals coloured by their class colour. A cell picker
(MultiSelect inside the tile, fed by the `cells` collection and the dashboard
selection) bounds the number of lanes (default 8, max 24) because one embed
uses one WebGL context (`webglBudget.ts`). Genome-wide or one chromosome via
the locus box; the brush publishes `genome_selection` so a `jbrowse` tile on
the same dashboard follows (existing machinery).

**Validation**: Pydantic config with roles (`cell_col`, `chr_col`, `start_col`,
`end_col`, `watson_col`, `crick_col`, optional `state_col`, `sv_*`), checked
against the collection schema with column-naming errors.

**Row budget**: 384 cells x ~15k bins (200 kb) is ~5.8M rows; the view loads
only picked cells (server-side filter on `cell`), so it stays at
lanes x bins (24 x 15k = 360k worst case, pre-binned further by zoom). Using
GenomeSpy 1.x `facet`/columnar reads (#1539) would lift this and is a phase 3.

## 6. Phases

1. **This PR**: analysis; models + validation; `strandseq` view (W/C mirrored
   bars, state ribbon, SV lane, multi-cell stack with cell picker, genome-wide
   and chromosome zoom); builder; example data and dashboard wiring; link to
   JBrowse via the existing region filter.
2. Cell x genome strand-state heatmap for 100+ cells; SCE ticks from
   segmentation; haplotype channel (StrandPhaseR); click on an SV lane filters
   on the cell.
3. Tri-channel SV panel; GenomeSpy 1.x facet/Arrow once #1539 decides;
   per-cell bigWig W/C signal tracks in JBrowse2 for locus detail; EVAs plate
   QC (#1494).

## 7. Open questions

1. Is `counts` ingestion a recipe in the MosaiCatcher templates (bins melted
   by the CLI) or a user-side step? Phase 1 documents the expected table.
2. Strand-state ribbon: derive client-side (done here) or ingest MosaiCatcher's
   own state calls? Own calls are authoritative; derived is a fallback.
3. Should the W/C pair become a generic `signed_strand` mark for nascent-style
   data (#1311 already draws plus-above-minus)? Deferred.
