# nf-core/oncoanalyser drift report — 3.0.0 → 3.0.1

**🟡 probable — 24 path(s) the template reads are unchanged; 0 of 18 recipes ran** · Megatest: `s3://nf-core-awsmegatests/oncoanalyser/results-20362dbcb24f8625e3266c3da0a811a3795e1c69/`

Upstream changes: https://github.com/nf-core/oncoanalyser/blob/master/CHANGELOG.md

## Params (from_params rules) — 3.0.0 → 3.0.1
- every rule reads a param of the release, with the same default result

## Differential ingestion — 3.0.0 → 3.0.1: 0 error(s), 0 warning(s)
- the template finds, reads and builds the same on both runs

## Run structure vs 3.0.0 — 680 → 690 keys
- same directories (to 2 levels) as 3.0.0

## Recipe execution — 0 pass, 0 fail, 21 skipped
- ⚪ `samples` (nf-core/oncoanalyser/samples.py) — user input, not a run output: input/samplesheet.csv
- ⚪ `tracks` (nf-core/oncoanalyser/tracks.py) — user input, not a run output: input/samplesheet.csv
- ⚪ `purple_purity` (purple/purity.py) — glob source not executed
- ⚪ `purple_cnv_segments` (purple/cnv_segments.py) — glob source not executed
- ⚪ `purple_gene_copy_number` (purple/gene_copy_number.py) — glob source not executed
- ⚪ `purple_drivers` (purple/drivers.py) — glob source not executed
- ⚪ `purple_somatic_variants` (purple/somatic_variants.py) — glob source not executed
- ⚪ `purple_protein_changes` (purple/protein_changes.py) — consumes upstream DCs (dc_ref)
- ⚪ `purple_protein_genes` (nf-core/oncoanalyser/protein_genes.py) — consumes upstream DCs (dc_ref)
- ⚪ `linx_svs` (linx/svs.py) — glob source not executed
- ⚪ `linx_fusions` (linx/fusions.py) — glob source not executed
- ⚪ `linx_fusion_structure` (linx/fusion_structure.py) — consumes upstream DCs (dc_ref)
- ⚪ `cuppa_predictions` (cuppa/predictions.py) — glob source not executed
- ⚪ `cuppa_classifier_matrix` (cuppa/classifier_matrix.py) — glob source not executed
- ⚪ `sigs_allocation` (sigs/allocation.py) — glob source not executed
- ⚪ `lilac_alleles` (lilac/alleles.py) — glob source not executed
- ⚪ `neo_neoepitopes` (neo/neoepitopes.py) — glob source not executed
- ⚪ `hmf_bamtools_summary` (hmf_bamtools/summary.py) — glob source not executed
- ⚪ `hmf_bamtools_coverage_profile` (hmf_bamtools/coverage_profile.py) — glob source not executed
- ⚪ `hmf_bamtools_fragment_length` (hmf_bamtools/fragment_length.py) — glob source not executed
- ⚪ `qsee_status` (qsee/status.py) — glob source not executed

## Catalog validate — ✅ PASS
- OK: 136 catalog tool(s) valid in /home/runner/work/depictio/depictio/depictio/catalog

## Source paths — 0 resolved, 0 missing, 0 optional-absent (of 0)

## Next steps
Ship the new version with:
```
python scripts/bump_template_version.py --pipeline oncoanalyser --new-version 3.0.1
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
