# nf-core/methylseq drift report — 2.3.0 → 5.0.0

**❌ review needed — major version bump 2.3.0 → 5.0.0** · Megatest: `s3://nf-core-awsmegatests/methylseq/results-46c8b0a474ec379d4bd6b20d7f496c7d32455cc5/bismark/` · run_root: `bismark/`

Upstream changes: https://github.com/nf-core/methylseq/blob/master/CHANGELOG.md

## Params (from_params rules) — 2.3.0 → 5.0.0
- ➕ new skip flags, a route to check: `skip_fastqc`, `skip_trimming_presets`

## Differential ingestion — 2.3.0 → 5.0.0: 4 error(s), 26 warning(s)
### Files the collections find
- ❌ `qualimap_bamqc_genome_results_raw`, `qualimap_coverage_across_reference_raw`, `qualimap_coverage_histogram_raw`, `qualimap_genome_fraction_coverage_raw` — found its data in 2.3.0 (7 file(s)), empty in 5.0.0
- ℹ️ `qualimap_bamqc_genome_results_raw` — 1 collection(s) built on it follow: qualimap_bamqc_genome_results
- ℹ️ `qualimap_coverage_across_reference_raw` — 1 collection(s) built on it follow: qualimap_coverage_across_reference
- ℹ️ `qualimap_coverage_histogram_raw` — 1 collection(s) built on it follow: qualimap_coverage_histogram
- ℹ️ `qualimap_genome_fraction_coverage_raw` — 1 collection(s) built on it follow: qualimap_genome_fraction_coverage
### Columns of the files read
- ⚠️ `bismark_alignment_raw` — column `Bismark report for: SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1.fq.gz and SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_2_val_2.fq.gz (version: v0.24.0)` became `Bismark report for: SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1.fq.gz and SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_2_val_2.fq.gz (version: v3.6.0)` (same position)
### Collections built on both runs
- ⚠️ `bismark_alignment_raw` — `source_path` values changed: bismark/alignments/logs/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_PE_report.txt, bismark/alignments/logs/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_PE_report.txt, bismark/alignments/logs/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_PE_report.txt, bismark/alignments/logs/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_PE_report.txt → alignments/logs/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_PE_report.txt, alignments/logs/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_PE_report.txt, alignments/logs/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_PE_report.txt, alignments/logs/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_PE_report.txt
- ⚠️ `bismark_dedup_raw` — `source_path` values changed: bismark/deduplicated/logs/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_pe.deduplication_report.txt, bismark/deduplicated/logs/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_pe.deduplication_report.txt, bismark/deduplicated/logs/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_pe.deduplication_report.txt, bismark/deduplicated/logs/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_pe.deduplication_report.txt → deduplicated/logs/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_pe.deduplication_report.txt, deduplicated/logs/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_pe.deduplication_report.txt, deduplicated/logs/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_pe.deduplication_report.txt, deduplicated/logs/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_pe.deduplication_report.txt
- ⚠️ `bismark_splitting_raw` — `source_path` values changed: bismark/methylation_calls/splitting_report/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt, bismark/methylation_calls/splitting_report/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt, bismark/methylation_calls/splitting_report/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt, bismark/methylation_calls/splitting_report/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt → methylation_calls/splitting_report/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt, methylation_calls/splitting_report/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt, methylation_calls/splitting_report/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt, methylation_calls/splitting_report/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_pe.deduplicated_splitting_report.txt
- ⚠️ `bismark_mbias_raw` — `source_path` values changed: bismark/methylation_calls/mbias/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt, bismark/methylation_calls/mbias/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt, bismark/methylation_calls/mbias/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt, bismark/methylation_calls/mbias/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt → methylation_calls/mbias/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt, methylation_calls/mbias/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt, methylation_calls/mbias/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt, methylation_calls/mbias/SRR7961150_GSM3415714_MShef4_bulk_1_val_1_bismark_bt2_pe.deduplicated.M-bias.txt
### Parameters
- ⚠️ `bwa_meth_index` — renamed `--bwameth_index`?
- ⚠️ `cegx`, `epignome`, `hook_url`, `tracedir`, `enable_conda`, `max_cpus`, `max_memory`, `max_time`, `test_data_base` — removed
- ⚠️ `show_hidden_params` — renamed `--show_hidden`?
- ⚠️ `skip_trimming_presets`, `skip_fastqc`, `run_preseq`, `run_methurator`, `run_methylation_summary`, `run_qualimap`, `run_riker`, `run_methylsieve`, `run_targeted_sequencing` — new (boolean, default None)
- ⚠️ `help` — type boolean → ['boolean', 'string']
- ℹ️ `bwamem_index`, `bwamem3_index`, `control_contigs`, `control_fasta`, `dedup_tool`, `trim_OT`, `trim_OB`, `rastair2_mbias_region`, `bamqc_regions_file`, `target_regions_file`, `umi_read_structure`, `trace_report_suffix` — new (string, default None)
- ℹ️ `control_reads` — new (integer, default 2000000)
- ℹ️ `use_mem2`, `dupblaster_sequencing_duplicates`, `taps`, `illumina_5base`, `all_contexts`, `merge_context`, `accept_rastair2_license`, `rastair2_all_sites`, `rastair2_no_ml`, `collecthsmetrics`, `with_umi`, `help_full` — new (boolean, default None)
- ℹ️ `length_trim` — new (integer, default None)
- ℹ️ `ignore_r1`, `ignore_3prime_r1`, `five_base_baseq` — new (integer, default 0)
- ℹ️ `combined_index` — new (['boolean', 'null'], default None)
- ℹ️ `taps_caller` — new (string, default 'rastair')
- ℹ️ `rastair2_ml_threshold` — new (number, default None)
- ℹ️ `methurator_minimum_coverage` — new (['string', 'integer'], default '1,10,15')
- ℹ️ `methurator_compute_ci` — new (boolean, default False)
- ℹ️ `methurator_t_max` — new (integer, default 10)
- ℹ️ `umi_dedup_strategy` — new (string, default 'adjacency')
- ℹ️ `pipelines_testdata_base_path` — new (string, default 'https://raw.githubusercontent.com/nf-core/test-datasets/methylseq/')
- ℹ️ `ignore_3prime_r2`, `ignore_r2` — default 2 → None
- ℹ️ `igenomes_base` — default 's3://ngi-igenomes/igenomes' → 's3://ngi-igenomes/igenomes/'
- ℹ️ `outdir` — default './results' → None
### New outputs no collection reads
- ℹ️ `reports/` — new in the release, read by no collection (7 file(s)) · _a new output: a collection to add, or nothing to do_

## Run structure vs 2.3.0 — 700 → 117 keys
- ❌ `manifest` (keys) reads `pipeline_info/*software*versions*.yml`, gone from the run folder
- ❌ `manifest` (keys) reads `pipeline_info/*.csv`, gone from the run folder
- ❌ `manifest` (keys) reads `pipeline_info/*.txt`, gone from the run folder
- ❌ `manifest` (keys) reads `multiqc/*/multiqc_data/multiqc_data.json`, gone from the run folder
- ❌ `manifest` (keys) reads `multiqc/*/multiqc_data/*.txt`, gone from the run folder
- ❌ `manifest` (keys) reads `fastqc/*.zip`, gone from the run folder
- ❌ `manifest` (keys) reads `trimgalore/*.txt`, gone from the run folder
- ❌ `manifest` (keys) reads `trimgalore/*.zip`, gone from the run folder
- ❌ `manifest` (keys) reads `bismark/alignments/logs/*`, gone from the run folder
- ❌ `manifest` (keys) reads `bismark/deduplicated/logs/*`, gone from the run folder
- ❌ `manifest` (keys) reads `bismark/methylation_calls/mbias/*`, gone from the run folder
- ❌ `manifest` (keys) reads `bismark/methylation_calls/splitting_report/*`, gone from the run folder
- ❌ `manifest` (keys) reads `bismark/methylation_calls/bedGraph/*`, gone from the run folder
- ❌ `manifest` (keys) reads `bismark/reports/*.html`, gone from the run folder
- ❌ `manifest` (keys) reads `bismark/summary/*`, gone from the run folder
- ❌ `manifest` (keys) reads `qualimap/*.txt`, gone from the run folder
- 🔀 `bismark/alignments/` → `alignments/` (moved or renamed)
- 🔀 `bismark/deduplicated/` → `deduplicated/` (moved or renamed)
- 🔀 `bismark/methylation_calls/` → `methylation_calls/` (moved or renamed)
- 🔀 `bismark/reports/` → `reports/` (moved or renamed)
- 🔀 `bismark/summary/` → `summary/` (moved or renamed)
- 🔀 `trimgalore/logs/` → `alignments/logs/` (moved or renamed)
- ➖ `bismark/` only in 2.3.0
- ➖ `bismark/preseq/` only in 2.3.0
- ➖ `fastqc/` only in 2.3.0
- ➖ `fastqc/zips/` only in 2.3.0
- ➖ `multiqc/` only in 2.3.0
- ➖ `multiqc/bismark/` only in 2.3.0
- ➖ `pipeline_info/` only in 2.3.0
- ➖ `qualimap/` only in 2.3.0
- ➖ `qualimap/SRR7961102_GSM3415666_MShef11_low_oxygen_Q1/` only in 2.3.0
- ➖ `qualimap/SRR7961103_GSM3415667_MShef11_low_oxygen_Q2/` only in 2.3.0
- ➖ `qualimap/SRR7961104_GSM3415668_MShef11_low_oxygen_Q3/` only in 2.3.0
- ➖ `qualimap/SRR7961150_GSM3415714_MShef4_bulk/` only in 2.3.0
- ➖ `qualimap/SRR7961161_GSM3415725_MShef4_J1/` only in 2.3.0
- ➖ `qualimap/SRR7961163_GSM3415727_MShef4_J2/` only in 2.3.0
- ➖ `qualimap/SRR7961164_GSM3415728_MShef4_J3/` only in 2.3.0
- ➖ `… and 2 more` only in 2.3.0
- ➕ `deduplicated/logs/` only in the release
- ➕ `methylation_calls/bedGraph/` only in the release
- ➕ `methylation_calls/mbias/` only in the release
- ➕ `methylation_calls/methylation_calls/` only in the release
- ➕ `methylation_calls/methylation_coverage/` only in the release
- ➕ `methylation_calls/splitting_report/` only in the release

## Recipe execution — 0 pass, 0 fail, 17 skipped
- ⚪ `samples` (nf-core/methylseq/samples.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_alignment_summary` (bismark/alignment_summary.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_deduplication_summary` (bismark/deduplication_summary.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_methylation_context_summary` (bismark/methylation_context_summary.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_mbias_curve` (bismark/mbias_curve.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_summary_report` (bismark/summary_report.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_mbias_all_contexts` (bismark/mbias_all_contexts.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_binned_methylation` (bismark/binned_methylation.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_methylation_density` (bismark/methylation_density.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_window_pca` (bismark/window_pca.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_window_correlation` (bismark/window_correlation.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_top_variable_windows` (bismark/top_variable_windows.py) — consumes upstream DCs (dc_ref)
- ⚪ `bismark_window_group_compare` (bismark/window_group_compare.py) — consumes upstream DCs (dc_ref)
- ⚪ `qualimap_bamqc_genome_results` (qualimap/bamqc_genome_results.py) — consumes upstream DCs (dc_ref)
- ⚪ `qualimap_coverage_across_reference` (qualimap/coverage_across_reference.py) — consumes upstream DCs (dc_ref)
- ⚪ `qualimap_coverage_histogram` (qualimap/coverage_histogram.py) — consumes upstream DCs (dc_ref)
- ⚪ `qualimap_genome_fraction_coverage` (qualimap/genome_fraction_coverage.py) — consumes upstream DCs (dc_ref)

## Catalog validate — ✅ PASS
- OK: 136 catalog tool(s) valid in /home/runner/work/depictio/depictio/depictio/catalog

## Source paths — 0 resolved, 0 missing, 0 optional-absent (of 0)

## Next steps
Read the changelog and this report first, then ship the new version with:
```
python scripts/bump_template_version.py --pipeline methylseq --new-version 5.0.0
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
