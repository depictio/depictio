# nf-core/smrnaseq drift report — 2.4.1 → 3.0.0

**❌ review needed — major version bump 2.4.1 → 3.0.0** · Megatest: `s3://nf-core-awsmegatests/smrnaseq/results-cc2cc57a6d56855eb6812eb36952032d1a15d5d0/`

Upstream changes: https://github.com/nf-core/smrnaseq/blob/master/CHANGELOG.md

## Params (from_params rules) — 2.4.1 → 3.0.0
- ➕ new skip flags, a route to check: `skip_mirtop`

## Differential ingestion — 2.4.1 → 3.0.0: 0 error(s), 13 warning(s)
### Columns of the files read
- ⚠️ `multiqc_data`, `mirtrace_composition.report`, `mirtrace_length.report`, `mirtrace_complexity.report` — 1 new column(s): `row_sample`
### Collections built on both runs
- ⚠️ `mirtop_sample_matrix` — output column `hsa-miR-548u` is gone · _the template no longer names it_
- ⚠️ `mirtrace_length` — `reads` scale 1.41e+04 → 1 (×100+): a unit changed?
- ⚠️ `mirtrace_length` — `percent` scale 0.1 → 5.64e-06 (×100+): a unit changed?
- ⚠️ `mirdeep2_results_raw` — `source_path` values changed: result_c1.csv, result_c2.csv, result_c3.csv, result_c4.csv → mirdeep2/result_c1.csv, mirdeep2/result_c2.csv, mirdeep2/result_c3.csv, mirdeep2/result_c4.csv
- ⚠️ `samples` — `mirna_pct` scale 45.5 → 0.0037 (×100+): a unit changed?
- ⚠️ `samples` — `artifact_pct` scale 0.143 → 34.3 (×100+): a unit changed?
### Parameters
- ⚠️ `hook_url` — removed
- ⚠️ `skip_mirtop` — new (boolean, default None)
- ⚠️ `skip_umi_extract_before_dedup` — default True → None
- ℹ️ `umi_dedup_method` — new (string, default 'umicollapse')
- ℹ️ `umi_dedup_strategy` — new (string, default 'identity')
- ℹ️ `umi_extract_tool` — new (string, default 'chelae')
- ℹ️ `chelae_read_structure`, `mirna_species`, `mirgenedb_star`, `bowtie_align_args` — new (string, default None)
- ℹ️ `mirna_forward_only`, `force_completion_email` — new (boolean, default None)
- ℹ️ `mirdeep2_consensus_min_samples`, `mirdeep2_consensus_min_probability` — new (integer, default 0)
### New outputs no collection reads
- ℹ️ `fastp/`, `genome_quant/` — new in the release, read by no collection (84 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `mirna_quant/edger_qc/` — new in the release, read by no collection (24 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `multiqc/multiqc_plots/` — new in the release, read by no collection (132 file(s)) · _a new output: a collection to add, or nothing to do_

## Run structure vs 2.4.1 — 268 → 936 keys
- ❌ `manifest` (keys) reads `result_*.csv`, gone from the run folder
- ❌ `manifest` (keys) reads `result_*.bed`, gone from the run folder
- ➕ `mirdeep2/` only in the release

## Recipe execution — 0 pass, 0 fail, 14 skipped
- ⚪ `mirtop_mirna_counts` (mirtop/mirna_counts.py) — consumes upstream DCs (dc_ref)
- ⚪ `mirtop_sample_matrix` (mirtop/sample_matrix.py) — consumes upstream DCs (dc_ref)
- ⚪ `mirtop_sample_pca` (mirtop/sample_pca.py) — consumes upstream DCs (dc_ref)
- ⚪ `mirtop_top_variable_heatmap` (mirtop/top_variable_heatmap.py) — consumes upstream DCs (dc_ref)
- ⚪ `mirtop_mirna_summary` (mirtop/mirna_summary.py) — consumes upstream DCs (dc_ref)
- ⚪ `mirtop_isomir_composition` (mirtop/isomir_composition.py) — glob source not executed
- ⚪ `mirtop_isomir_landscape` (mirtop/isomir_landscape.py) — glob source not executed
- ⚪ `mirtrace_composition` (multiqc/mirtrace_composition.py) — glob source not executed
- ⚪ `mirtrace_length` (multiqc/mirtrace_length.py) — glob source not executed
- ⚪ `mirtrace_complexity` (multiqc/mirtrace_complexity.py) — glob source not executed
- ⚪ `mirdeep2_predictions` (mirdeep2/predictions.py) — consumes upstream DCs (dc_ref)
- ⚪ `mirdeep2_novel_precursors` (mirdeep2/novel_precursors.py) — consumes upstream DCs (dc_ref)
- ⚪ `mirdeep2_score_summary` (mirdeep2/score_summary.py) — consumes upstream DCs (dc_ref)
- ⚪ `samples` (nf-core/smrnaseq/samples.py) — consumes upstream DCs (dc_ref)

## Catalog validate — ✅ PASS
- OK: 136 catalog tool(s) valid in /home/runner/work/depictio/depictio/depictio/catalog

## Source paths — 0 resolved, 0 missing, 0 optional-absent (of 0)

## Next steps
Read the changelog and this report first, then ship the new version with:
```
python scripts/bump_template_version.py --pipeline smrnaseq --new-version 3.0.0
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
