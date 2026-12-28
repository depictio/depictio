# nf-core wave: 13 release(s) — ❌7 🟡3 ⚪3

| Pipeline | Template → release | Verdict | Why | Report |
|---|---|---|---|---|
| `ampliseq` | 3.1.0 → 3.2.0 | ❌ review needed | 1 error(s) when the template is run on both runs | `.nfcore-monitor/ampliseq-3.2.0.md` |
| `hic` | 2.1.0 → 3.0.0 | ❌ review needed | major version bump 2.1.0 → 3.0.0 | `.nfcore-monitor/hic-3.0.0.md` |
| `methylseq` | 2.3.0 → 5.0.0 | ❌ review needed | major version bump 2.3.0 → 5.0.0 | `.nfcore-monitor/methylseq-5.0.0.md` |
| `proteinfamilies` | 2.6.0 → 3.0.1 | ❌ review needed | major version bump 2.6.0 → 3.0.1 | `.nfcore-monitor/proteinfamilies-3.0.1.md` |
| `raredisease` | 3.1.2 → 4.0.0 | ❌ review needed | major version bump 3.1.2 → 4.0.0 | `.nfcore-monitor/raredisease-4.0.0.md` |
| `rnasplice` | 2.0.0 → 2.1.0 | ❌ review needed | 3 error(s) when the template is run on both runs | `.nfcore-monitor/rnasplice-2.1.0.md` |
| `smrnaseq` | 2.4.1 → 3.0.0 | ❌ review needed | major version bump 2.4.1 → 3.0.0 | `.nfcore-monitor/smrnaseq-3.0.0.md` |
| `oncoanalyser` | 3.0.0 → 3.0.1 | 🟡 probable | 24 path(s) the template reads are unchanged; 0 of 18 recipes ran | `.nfcore-monitor/oncoanalyser-3.0.1.md` |
| `pairgenomealign` | 3.0.4 → 3.0.5 | 🟡 probable | 8 path(s) the template reads are unchanged; 0 of 7 recipes ran | `.nfcore-monitor/pairgenomealign-3.0.5.md` |
| `proteinannotator` | 1.1.0 → 1.2.0 | 🟡 probable | 9 path(s) the template reads are unchanged; 2 directory change(s) elsewhere | `.nfcore-monitor/proteinannotator-1.2.0.md` |
| `genomeassembler` | 2.0.0 → 2.0.1 | ⚪ unverified | no usable megatest run for this release | `.nfcore-monitor/genomeassembler-2.0.1.md` |
| `nanoseq` | 3.0.0 → 3.1.0 | ⚪ unverified | no usable megatest run for this release | `.nfcore-monitor/nanoseq-3.1.0.md` |
| `rnafusion` | 4.1.3 → 4.2.1 | ⚪ unverified | no usable megatest run for this release | `.nfcore-monitor/rnafusion-4.2.1.md` |

**How to ship:** bump the ✅ and 🟡 together in one PR, each ❌ in its own, and wait for a real run before bumping a ⚪ unless its changelog is trivial.
```
python scripts/bump_template_version.py --pipeline <name> --new-version <version>
```
This PR only carries the reports. Do not merge it: close it once the wave is handled; the next run reopens one.
