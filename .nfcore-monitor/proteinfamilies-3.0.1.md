# nf-core/proteinfamilies drift report — 2.6.0 → 3.0.1

**❌ review needed — major version bump 2.6.0 → 3.0.1** · Megatest: `s3://nf-core-awsmegatests/proteinfamilies/results-dbc74135b495419437b3ad64ad3ad2febd3108a3/`

Upstream changes: https://github.com/nf-core/proteinfamilies/blob/master/CHANGELOG.md

## Params (from_params rules) — 2.6.0 → 3.0.1
- ➕ new skip flags, a route to check: `skip_recruiting`, `skip_seed_msa_trimming`, `skip_update_refinement`
- ➖ skip flags gone: `skip_additional_sequence_recruiting`, `skip_family_merging`, `skip_family_redundancy_removal`, `skip_msa_trimming`, `skip_phylogenetic_inference`, `skip_proteinannotator_samplesheet`, `skip_proteinfold_samplesheet`

## Differential ingestion — 2.5.0 → 3.0.1: 5 error(s), 38 warning(s)
### Files the collections find
- ❌ `proteinfamilies_family_meta_raw` — found its data in 2.5.0 (3 file(s)), empty in 3.0.1 · _`family_reps/mgnifams_create/mgnifams_create_meta_mqc.csv` → likely `families/mgnifams_create/mgnifams_create_meta_mqc.csv`_
- ❌ `proteinfamilies_family_members_raw` — found its data in 2.5.0 (3 file(s)), empty in 3.0.1 · _`family_reps/mgnifams_create/mgnifams_create.tsv` → likely `clustering/mgnifams_create/mgnifams_create.tsv`_
- ❌ `famsa_alignment_raw` — found its data in 2.5.0 (13 file(s)), empty in 3.0.1
- ❌ `hmmer_hmm_raw` — found its data in 2.5.0 (23 file(s)), empty in 3.0.1 · _`hmm/filtered/mgnifams_create/mgnifams_create_1.hmm.gz` → likely `families/mgnifams_create/mgnifams_create.lib.gz`_
- ❌ `hmmer_hmmalign_raw` — found its data in 2.5.0 (10 file(s)), empty in 3.0.1 · _`full_msa/raw/hmmer_hmmalign/mgnifams_create/mgnifams_create_1.sto.gz` → likely `families/mgnifams_create/mgnifams_create_faa.tar.gz`_
- ℹ️ `proteinfamilies_family_meta_raw` — 1 collection(s) built on it follow: families
- ℹ️ `proteinfamilies_family_members_raw` — 1 collection(s) built on it follow: family_members
- ℹ️ `famsa_alignment_raw` — 2 collection(s) built on it follow: family_msa, family_residues
- ℹ️ `hmmer_hmm_raw` — 1 collection(s) built on it follow: hmm_profile
- ℹ️ `hmmer_hmmalign_raw` — 1 collection(s) built on it follow: hmmalign_hits
### Collections built on both runs
- ⚠️ `proteinfamilies_cluster_distribution_raw` — `Number of Clusters` values changed: 1, 127, 152, 2 → 1, 10, 129, 154
- ⚠️ `proteinfamilies_cluster_distribution_raw` — `source_path` values changed: mmseqs/initial_clustering/mgnifams_create_clustering_distribution_mqc.csv, mmseqs/initial_clustering/mgnifams_update_clustering_distribution_mqc.csv → clustering/mgnifams_create/mgnifams_create_clustering_distribution_mqc.csv, clustering/mgnifams_update/mgnifams_update_clustering_distribution_mqc.csv
### Parameters
- ⚠️ `remove_duplicates_on_sequence`, `save_update_families_pre_clipped_fasta`, `save_update_families_clipped_fasta`, `save_mmseqs_db`, `save_mmseqs_clustering`, `save_mmseqs_chunked_fasta`, `save_iterative_family_metadata`, `clipkit_out_format`, `hmmsearch_write_target`, `hmmsearch_write_domain`, `save_hmmsearch_results`, `save_hmmsearch_filtered_fasta`, `save_non_redundant_fams_fasta`, `save_non_redundant_seqs_fasta`, `skip_proteinfold_samplesheet`, `skip_proteinannotator_samplesheet` — removed
- ⚠️ `cluster_seq_identity` — renamed `--clustering_min_seq_identity`?
- ⚠️ `cluster_coverage` — renamed `--clustering_min_coverage`?
- ⚠️ `cluster_cov_mode` — renamed `--clustering_cov_mode`?
- ⚠️ `cluster_size_threshold` — renamed `--clustering_min_cluster_size`?
- ⚠️ `clusters_per_chunk` — renamed `--iterative_clusters_per_chunk`?
- ⚠️ `skip_msa_trimming` — renamed `--skip_seed_msa_trimming`?
- ⚠️ `trim_ends_only` — renamed `--seed_msa_trimming_ends_only`?
- ⚠️ `gap_threshold` — renamed `--seed_msa_trimming_max_gap_fraction`?
- ⚠️ `skip_additional_sequence_recruiting` — renamed `--skip_recruiting`?
- ⚠️ `hmmsearch_evalue_cutoff` — renamed `--search_evalue_cutoff`?
- ⚠️ `hmmsearch_query_length_threshold` — renamed `--recruit_min_model_coverage`?
- ⚠️ `skip_family_redundancy_removal` — renamed `--family_redundancy_removal`?
- ⚠️ `skip_family_merging` — renamed `--family_merging`?
- ⚠️ `hmmsearch_family_redundancy_length_threshold` — renamed `--family_redundancy_min_model_coverage`?
- ⚠️ `hmmsearch_family_similarity_length_threshold` — renamed `--family_similarity_min_model_coverage`?
- ⚠️ `cluster_seq_identity_for_redundancy` — renamed `--seq_redundancy_min_seq_identity`?
- ⚠️ `cluster_coverage_for_redundancy` — renamed `--seq_redundancy_min_coverage`?
- ⚠️ `cluster_cov_mode_for_redundancy` — renamed `--seq_redundancy_cov_mode`?
- ⚠️ `skip_phylogenetic_inference` — renamed `--run_phylogenetic_inference`?
- ⚠️ `skip_update_refinement` — new (boolean, default None)
- ℹ️ `save_intermediates` — new (boolean, default None)
- ℹ️ `deduplicate_by` — new (string, default 'name')
- ℹ️ `merged_family_name` — new (string, default 'existing')
### New outputs no collection reads
- ℹ️ `families/` — new in the release, read by no collection (20 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `phylogeny/mgnifams_create/` — new in the release, read by no collection (10 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `phylogeny/mgnifams_update/` — new in the release, read by no collection (12 file(s)) · _a new output: a collection to add, or nothing to do_

## Run structure vs 2.5.0 — 247 → 136 keys
- ❌ `manifest` (keys) reads `mmseqs/initial_clustering/*_clustering_distribution_mqc.csv`, gone from the run folder
- ❌ `manifest` (keys) reads `family_reps/*/*_meta_mqc.csv`, gone from the run folder
- ❌ `manifest` (keys) reads `family_reps/*/*.tsv`, gone from the run folder
- ❌ `manifest` (keys) reads `update_families/family_reps/*/*_meta_mqc.csv`, gone from the run folder
- ❌ `manifest` (keys) reads `update_families/family_reps/*/*.tsv`, gone from the run folder
- ❌ `manifest` (keys) reads `full_msa/filtered/famsa_align/*/*.aln`, gone from the run folder
- ❌ `manifest` (keys) reads `update_families/full_msa/famsa_align/*/*.aln`, gone from the run folder
- ❌ `manifest` (keys) reads `hmm/filtered/*/*.hmm.gz`, gone from the run folder
- ❌ `manifest` (keys) reads `update_families/hmm/*/*.hmm.gz`, gone from the run folder
- ❌ `manifest` (keys) reads `full_msa/raw/hmmer_hmmalign/*/*.sto.gz`, gone from the run folder
- 🔀 `family_reps/mgnifams_create/` → `clustering/mgnifams_create/` (moved or renamed)
- 🔀 `family_reps/mgnifams_update/` → `clustering/mgnifams_update/` (moved or renamed)
- 🔀 `mmseqs/initial_clustering/` → `clustering/` (moved or renamed)
- 🔀 `mmseqs/update_families/` → `families/` (moved or renamed)
- 🔀 `proteinannotator/mgnifams_create/` → `families/mgnifams_create/` (moved or renamed)
- 🔀 `proteinannotator/mgnifams_update/` → `families/mgnifams_update/` (moved or renamed)
- 🔀 `proteinfold/mgnifams_create/` → `phylogeny/mgnifams_create/` (moved or renamed)
- 🔀 `proteinfold/mgnifams_update/` → `phylogeny/mgnifams_update/` (moved or renamed)
- ➖ `family_reps/` only in 2.5.0
- ➖ `fasta/` only in 2.5.0
- ➖ `fasta/non_redundant_sequences_filtered/` only in 2.5.0
- ➖ `full_msa/` only in 2.5.0
- ➖ `full_msa/filtered/` only in 2.5.0
- ➖ `full_msa/raw/` only in 2.5.0
- ➖ `hmm/` only in 2.5.0
- ➖ `hmm/filtered/` only in 2.5.0
- ➖ `hmm/library/` only in 2.5.0
- ➖ `hmm/raw/` only in 2.5.0
- ➖ `mmseqs/` only in 2.5.0
- ➖ `mmseqs/redundancy_clustering/` only in 2.5.0
- ➖ `phylogeny/cmaple/` only in 2.5.0
- ➖ `proteinannotator/` only in 2.5.0
- ➖ `proteinfold/` only in 2.5.0
- ➖ `… and 11 more` only in 2.5.0

## Recipe execution — 0 pass, 0 fail, 9 skipped
- ⚪ `samples` (nf-core/proteinfamilies/samples.py) — user input, not a run output: input/samplesheet.csv
- ⚪ `sequence_stats` (seqfu/stats.py) — consumes upstream DCs (dc_ref)
- ⚪ `cluster_sizes` (proteinfamilies/cluster_size_distribution.py) — consumes upstream DCs (dc_ref)
- ⚪ `families` (proteinfamilies/family_metadata.py) — consumes upstream DCs (dc_ref)
- ⚪ `family_members` (proteinfamilies/family_members.py) — consumes upstream DCs (dc_ref)
- ⚪ `family_msa` (famsa/alignment.py) — consumes upstream DCs (dc_ref)
- ⚪ `family_residues` (famsa/conservation.py) — consumes upstream DCs (dc_ref)
- ⚪ `hmm_profile` (hmmer/hmm_profile.py) — consumes upstream DCs (dc_ref)
- ⚪ `hmmalign_hits` (hmmer/hmmalign_hits.py) — consumes upstream DCs (dc_ref)

## Catalog validate — ✅ PASS
- OK: 136 catalog tool(s) valid in /home/runner/work/depictio/depictio/depictio/catalog

## Source paths — 0 resolved, 0 missing, 0 optional-absent (of 0)

## Next steps
Read the changelog and this report first, then ship the new version with:
```
python scripts/bump_template_version.py --pipeline proteinfamilies --new-version 3.0.1
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
