# nf-core/rnasplice drift report — 2.0.0 → 2.1.0

**❌ review needed — 3 error(s) when the template is run on both runs** · Megatest: `s3://nf-core-awsmegatests/rnasplice/results-db825518714c0e6ba99b002d90cad1e218ef9f35/`

Upstream changes: https://github.com/nf-core/rnasplice/blob/master/CHANGELOG.md

## Params (from_params rules) — 2.0.0 → 2.1.0
- ➕ new skip flags, a route to check: `skip_junction_saturation`, `skip_poly_g_trimming`, `skip_psi_pca`

## Differential ingestion — 2.0.0 → 2.1.0: 3 error(s), 5 warning(s)
### Files the collections find
- ❌ `edger_genes.genes` — source `**/contrast_*.usage.gene.csv` found 2 file(s) in 2.0.0, none in 2.1.0
- ❌ `edger_genes.simes` — source `**/contrast_*.usage.simes.csv` found 2 file(s) in 2.0.0, none in 2.1.0
- ❌ `edger_genes.exons` — source `**/contrast_*.usage.exon.csv` found 2 file(s) in 2.0.0, none in 2.1.0
### Columns of the files read
- ⚠️ `sample_pca.matrix`, `expression_heatmap.matrix` — 1 new column(s): `gene_name`
### Parameters
- ⚠️ `skip_poly_g_trimming`, `skip_junction_saturation`, `skip_psi_pca` — new (boolean, default None)
- ℹ️ `leafcutter` — run value false → true
- ℹ️ `force_completion_email`, `strand_check`, `aspli` — new (boolean, default None)
- ℹ️ `psi_pca_min_tpm` — new (number, default 1)
- ℹ️ `psi_pca_missing_fraction`, `aspli_bin_fdr`, `stager_alpha` — new (number, default 0.05)
- ℹ️ `max_intron_length`, `leafcutter_max_intron_len`, `aspli_read_len`, `aspli_max_intron_len` — new (integer, default None)
- ℹ️ `stranded_threshold` — new (number, default 0.8)
- ℹ️ `unstranded_threshold` — new (number, default 0.1)
- ℹ️ `leafcutter_min_cluster_reads` — new (integer, default 10)
- ℹ️ `leafcutter_min_cluster_ratio` — new (number, default 0.001)
- ℹ️ `leafcutter_ds_min_samples_per_intron` — new (integer, default 5)
- ℹ️ `leafcutter_ds_min_samples_per_group` — new (integer, default 3)
- ℹ️ `leafcutter_ds_min_coverage` — new (integer, default 20)
- ℹ️ `source` — default 'fastq' → None
- ℹ️ `rmats_read_len` — default 40 → None
### New outputs no collection reads
- ℹ️ `annotation/` — new in the release, read by no collection (2 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `isoformswitchanalyzer/GS689-PC3E/`, `isoformswitchanalyzer/PC3E-GS689/` — new in the release, read by no collection (381 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `star_salmon/aspli/` — new in the release, read by no collection (104 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `star_salmon/leafcutter/` — new in the release, read by no collection (21 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `star_salmon/rseqc/` — new in the release, read by no collection (18 file(s)) · _a new output: a collection to add, or nothing to do_

## Run structure vs 2.0.0 — 85389 → 85785 keys
- ❌ `manifest` (keys) reads `star_salmon/edger/contrast_*.usage.*.csv`, gone from the run folder
- ➖ `isoformswitchanalyzer/results/` only in 2.0.0
- ➕ `annotation/` only in the release
- ➕ `isoformswitchanalyzer/GS689-PC3E/` only in the release
- ➕ `isoformswitchanalyzer/PC3E-GS689/` only in the release
- ➕ `star_salmon/aspli/` only in the release
- ➕ `star_salmon/leafcutter/` only in the release
- ➕ `star_salmon/rseqc/` only in the release

## Recipe execution — 0 pass, 0 fail, 11 skipped
- ⚪ `samples` (nf-core/rnasplice/samples.py) — consumes upstream DCs (dc_ref)
- ⚪ `sample_pca` (salmon/sample_pca.py) — user input, not a run output: input/metadata.tsv
- ⚪ `expression_heatmap` (salmon/top_variable_genes.py) — user input, not a run output: input/metadata.tsv
- ⚪ `dexseq_exon_genes` (dexseq/exon_genes.py) — glob source not executed
- ⚪ `edger_genes` (edger/diffsplice_genes.py) — glob source not executed
- ⚪ `dexseq_dtu` (dexseq/dtu.py) — glob source not executed
- ⚪ `rmats_events` (rmats/events.py) — glob source not executed
- ⚪ `event_junctions` (nf-core/rnasplice/event_junctions.py) — consumes upstream DCs (dc_ref)
- ⚪ `suppa_events` (suppa/local_events.py) — glob source not executed
- ⚪ `splicing_genes` (nf-core/rnasplice/splicing_genes.py) — consumes upstream DCs (dc_ref)
- ⚪ `tracks` (nf-core/rnasplice/tracks.py) — user input, not a run output: input/samplesheet.csv

## Catalog validate — ✅ PASS
- OK: 136 catalog tool(s) valid in /home/runner/work/depictio/depictio/depictio/catalog

## Source paths — 2 resolved, 0 missing, 0 optional-absent (of 2)

## Next steps
Read the changelog and this report first, then ship the new version with:
```
python scripts/bump_template_version.py --pipeline rnasplice --new-version 2.1.0
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
