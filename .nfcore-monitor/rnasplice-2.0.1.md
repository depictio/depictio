# nf-core/rnasplice drift report — 2.0.0 → 2.0.1

**🟡 probable — 13 path(s) the template reads are unchanged; 0 of 8 recipes ran** · Megatest: `s3://nf-core-awsmegatests/rnasplice/results-d21c89fbce8cfbc5d22ed0ca73c45ec3b2e1289b/`

Upstream changes: https://github.com/nf-core/rnasplice/blob/master/CHANGELOG.md

## Params (from_params rules) — 2.0.0 → 2.0.1
- every rule reads a param of the release, with the same default result

## Differential ingestion — 2.0.0 → 2.0.1: 0 error(s), 0 warning(s)
- the template finds, reads and builds the same on both runs

## Run structure vs 2.0.0 — 85389 → 85387 keys
- same directories (to 2 levels) as 2.0.0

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
Ship the new version with:
```
python scripts/bump_template_version.py --pipeline rnasplice --new-version 2.0.1
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
