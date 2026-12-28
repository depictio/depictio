# nf-core/ampliseq drift report — 3.1.0 → 3.2.0

**❌ review needed — 1 error(s) when the template is run on both runs** · Megatest: `s3://nf-core-awsmegatests/ampliseq/results-1a94ab4d0e084230b66cfca3dfe12a78f2d441e7/`

Upstream changes: https://github.com/nf-core/ampliseq/blob/master/CHANGELOG.md

## Params (from_params rules) — 3.1.0 → 3.2.0
- every rule reads a param of the release, with the same default result

## Differential ingestion — 3.1.0 → 3.2.0: 1 error(s), 12 warning(s)
### Columns of the files read
- ⚠️ `taxonomy_composition.barplot_csv` — column `;` is gone · _the recipe names it, but the collection still builds_
- ⚠️ `taxonomy_composition.barplot_csv` — column `Bacteria;Synergistota` is gone
- ⚠️ `taxonomy_composition.barplot_csv` — 5 new column(s): `Archaea;Micrarchaeota`, `Archaea;Methanobacteriota`, `Archaea;Thermoplasmatota`, `Archaea;Iainarchaeota`, `Archaea;Hydrothermarchaeota` · _a family (*ota): a recipe that reads every other column as a sample counts them_
- ⚠️ `sunburst_canonical.asv_tax`, `sankey_canonical.asv_tax` — column `Species` is gone
- ⚠️ `sunburst_canonical.asv_tax`, `sankey_canonical.asv_tax`, `phylogenetic_tree_metadata_canonical.asv_tax` — column `species_confidence` is gone
- ⚠️ `phylogenetic_tree_metadata_canonical.asv_tax` — column `Species` is gone · _the recipe names it, but the collection still builds_
### Collections built on both runs
- ❌ `phylogenetic_tree_metadata_canonical` — output column `Species` is gone · _the template still names it_
- ⚠️ `ancombc_results` — `p_val` scale 0.000214 → 9.35e-07 (×100+): a unit changed?
- ⚠️ `ancombc_results` — `q_val` scale 0.007 → 2.99e-05 (×100+): a unit changed?
- ⚠️ `ma_canonical` — `significance` scale 0.007 → 2.99e-05 (×100+): a unit changed?
### Parameters
- ℹ️ `run_pplace` — run value true → false
- ℹ️ `consolidation_rules` — new (string, default None)
- ℹ️ `dada_ref_taxonomy` — default 'sbdi-gtdb=R11-RS232-1' → 'sbdi-gtdb=R11-RS232-2'

## Run structure vs 3.1.0 — 3559 → 3539 keys
- same directories (to 2 levels) as 3.1.0

## Recipe execution — 4 pass, 0 fail, 18 skipped
- ✅ `read_tracking` (nf-core/ampliseq/read_tracking.py) — 12 rows × 6 cols
- ✅ `alpha_rarefaction` (qiime2/alpha_rarefaction.py) — 24670 rows × 4 cols
- ✅ `taxonomy_composition` (qiime2/taxonomy_composition.py) — 419 rows × 9 cols
- ✅ `alpha_diversity_multi_canonical` (qiime2/alpha_diversity_multi_canonical.py) — 12 rows × 8 cols
- ⚪ `alpha_rarefaction_summary` (qiime2/alpha_rarefaction_summary.py) — consumes upstream DCs (dc_ref)
- ⚪ `taxonomy_rel_abundance` (nf-core/ampliseq/taxonomy_rel_abundance.py) — consumes upstream DCs (dc_ref)
- ⚪ `sintax_rel_abundance` (vsearch/sintax_abundance.py) — consumes upstream DCs (dc_ref)
- ⚪ `taxonomy_heatmap` (qiime2/taxonomy_heatmap.py) — consumes upstream DCs (dc_ref)
- ⚪ `ancombc_results` (qiime2/ancombc.py) — glob source not executed
- ⚪ `stacked_taxonomy_canonical` (qiime2/stacked_taxonomy_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `embedding_pcoa` (qiime2/embedding_pcoa.py) — consumes upstream DCs (dc_ref)
- ⚪ `rarefaction_canonical` (qiime2/rarefaction_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `complex_heatmap_canonical` (nf-core/ampliseq/complex_heatmap_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `sunburst_canonical` (nf-core/ampliseq/sunburst_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `sankey_canonical` (nf-core/ampliseq/sankey_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `upset_canonical` (nf-core/ampliseq/upset_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `ma_canonical` (nf-core/ampliseq/ma_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `bray_curtis_canonical` (nf-core/ampliseq/bray_curtis_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `beta_adonis` (nf-core/ampliseq/beta_adonis.py) — glob source not executed
- ⚪ `phylogenetic_tree_metadata_canonical` (nf-core/ampliseq/tree_metadata_canonical.py) — consumes upstream DCs (dc_ref)
- ⚪ `sidle_reconstructed` (sidle/reconstructed.py) — optional route not exercised by megatest (source absent: sidle/reconstructed/reconstructed_merged.tsv)
- ⚪ `sidle_reconstruction_qc` (sidle/reconstruction_qc.py) — optional route not exercised by megatest (source absent: sidle/DB/3_reconstructed/reconstruction_summary/metadata.tsv)

## Catalog validate — ✅ PASS
- OK: 136 catalog tool(s) valid in /home/runner/work/depictio/depictio/depictio/catalog

## Source paths — 23 resolved, 0 missing, 2 optional-absent (of 25)
- ⚪ `sidle_reconstructed` (reconstructed) → sidle/reconstructed/reconstructed_merged.tsv — optional route, not exercised by megatest
- ⚪ `sidle_reconstruction_qc` (qc) → sidle/DB/3_reconstructed/reconstruction_summary/metadata.tsv — optional route, not exercised by megatest

## Next steps
Read the changelog and this report first, then ship the new version with:
```
python scripts/bump_template_version.py --pipeline ampliseq --new-version 3.2.0
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
