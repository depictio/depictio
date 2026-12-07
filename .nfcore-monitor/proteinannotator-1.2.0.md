# nf-core/proteinannotator drift report — 1.1.0 → 1.2.0

**🟡 probable — 9 path(s) the template reads are unchanged; 2 directory change(s) elsewhere** · Megatest: `s3://nf-core-awsmegatests/proteinannotator/results-2c0f7ba25829d92bb50a3fea525fe927fc3a1953/`

Upstream changes: https://github.com/nf-core/proteinannotator/blob/master/CHANGELOG.md

## Params (from_params rules) — 1.1.0 → 1.2.0
- ➕ new skip flags, a route to check: `skip_kofamscan`

## Differential ingestion — 1.1.0 → 1.2.0: 0 error(s), 1 warning(s)
### Parameters
- ⚠️ `skip_kofamscan` — new (boolean, default None)
- ℹ️ `interproscan_applications` — run value "Hamap,TIGRFAM,sfld" → "TIGRFAM,sfld"
- ℹ️ `kofamscan_profiles_url` — new (string, default 'https://www.genome.jp/ftp/db/kofam/profiles.tar.gz')
- ℹ️ `kofamscan_profiles`, `kofamscan_ko_list` — new (string, default None)
- ℹ️ `kofamscan_ko_list_url` — new (string, default 'https://www.genome.jp/ftp/db/kofam/ko_list.gz')
- ℹ️ `interproscan_applications` — default 'Hamap,PANTHER,PIRSF,TIGRFAM,sfld' → 'Hamap,PANTHER,TIGRFAM,sfld'
- ℹ️ `modules_testdata_base_path` — default None → 'https://raw.githubusercontent.com/nf-core/test-datasets/modules/data/'
- ℹ️ `interproscan_db_url` — default 'https://ftp.ebi.ac.uk/pub/software/unix/iprscan/5/5.72-103.0/interproscan-5.72-103.0-64-bit.tar.gz' → 'https://ftp.ebi.ac.uk/pub/software/unix/iprscan/5/5.59-91.0/interproscan-5.59-91.0-64-bit.tar.gz'
### New outputs no collection reads
- ℹ️ `downloaded_dbs/kofam/` — new in the release, read by no collection (91 file(s)) · _a new output: a collection to add, or nothing to do_
- ℹ️ `functional_annotation/kofamscan/` — new in the release, read by no collection (3 file(s)) · _a new output: a collection to add, or nothing to do_

## Run structure vs 1.1.0 — 101 → 228 keys
- ➕ `downloaded_dbs/kofam/` only in the release
- ➕ `functional_annotation/kofamscan/` only in the release

## Recipe execution — 0 pass, 0 fail, 11 skipped
- ⚪ `seqfu_stats` (seqfu/stats.py) — consumes upstream DCs (dc_ref)
- ⚪ `seqkit_sequences` (seqkit/sequences.py) — consumes upstream DCs (dc_ref)
- ⚪ `hmmer_hmmsearch_domtbl` (hmmer/hmmsearch_domtbl.py) — consumes upstream DCs (dc_ref)
- ⚪ `interproscan_matches` (interproscan/matches.py) — consumes upstream DCs (dc_ref)
- ⚪ `s4pred_secondary_structure` (s4pred/secondary_structure.py) — consumes upstream DCs (dc_ref)
- ⚪ `proteinannotator_domains` (proteinannotator/domains.py) — consumes upstream DCs (dc_ref)
- ⚪ `proteinannotator_proteins` (proteinannotator/proteins.py) — consumes upstream DCs (dc_ref)
- ⚪ `proteinannotator_residues` (proteinannotator/residues.py) — consumes upstream DCs (dc_ref)
- ⚪ `proteinannotator_database_coverage` (proteinannotator/database_coverage.py) — consumes upstream DCs (dc_ref)
- ⚪ `proteinannotator_database_sets` (proteinannotator/database_sets.py) — consumes upstream DCs (dc_ref)
- ⚪ `samples` (proteinannotator/sample_summary.py) — consumes upstream DCs (dc_ref)

## Catalog validate — ✅ PASS
- OK: 136 catalog tool(s) valid in /home/runner/work/depictio/depictio/depictio/catalog

## Source paths — 0 resolved, 0 missing, 0 optional-absent (of 0)

## Next steps
Ship the new version with:
```
python scripts/bump_template_version.py --pipeline proteinannotator --new-version 1.2.0
```
then follow the checklist it prints. Seeding, CLI (`--template …/latest`), CI and docs all pick the new version up automatically.
