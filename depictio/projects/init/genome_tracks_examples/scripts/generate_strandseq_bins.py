"""Write data/strandseq/bins.tsv.gz: per-bin Watson/Crick counts for a few cells.

The Strand-seq showcase ships the real per-cell SV calls and ASHLEYS QC of
depictio-example-data, but not the MosaiCatcher count tables (too large). This
script SIMULATES counts for 12 of those cells so the `strandseq` view has data:

* 1 Mb bins on chr1-22, depth from the cell's real `medbin` (200 kb median);
* a template state (WW / WC / CC) per chromosome, drawn once per cell (seeded);
* `sv_call` / `sv_color` give the best-supported real call covering each bin;
* the cell's REAL SV calls (sv_calls.tsv) change the counts inside their
  interval: del -> depth x0 (hom) / x0.5 (het), dup -> x2 / x1.5, inv -> strand
  swap (WW<->CC) or WC -> WW/CC, idup -> inversion plus x1.5.

The output is a stand-in for MosaiCatcher's `counts` + strand-state tables, not
a measurement. Run: python scripts/generate_strandseq_bins.py
"""

from __future__ import annotations

import csv
import gzip
import io
import random
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "strandseq"
BIN = 1_000_000
HG38 = {  # chr1-22 lengths
    "chr1": 248956422,
    "chr2": 242193529,
    "chr3": 198295559,
    "chr4": 190214555,
    "chr5": 181538259,
    "chr6": 170805979,
    "chr7": 159345973,
    "chr8": 145138636,
    "chr9": 138394717,
    "chr10": 133797422,
    "chr11": 135086622,
    "chr12": 133275309,
    "chr13": 114364328,
    "chr14": 107043718,
    "chr15": 101991189,
    "chr16": 90338345,
    "chr17": 83257441,
    "chr18": 80373285,
    "chr19": 58617616,
    "chr20": 64444167,
    "chr21": 46709983,
    "chr22": 50818468,
}
PER_SAMPLE = 3


def pick_cells() -> list[dict]:
    n_calls: dict[str, int] = defaultdict(int)
    with open(DATA / "sv_calls.tsv") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            n_calls[r["cell"]] += 1
    by_sample: dict[str, list[dict]] = defaultdict(list)
    with open(DATA / "cells.tsv") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            if (
                r["ashleys_call"] == "selected"
                and 5 <= n_calls[r["cell"]] <= 40
                and int(r["medbin"]) >= 10
            ):
                by_sample[r["sample"]].append(r)
    out = []
    for s in sorted(by_sample):
        out += sorted(by_sample[s], key=lambda r: r["cell"])[:PER_SAMPLE]
    return out


def main() -> None:
    cells = pick_cells()
    calls: dict[str, list[dict]] = defaultdict(list)
    with open(DATA / "sv_calls.tsv") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            calls[r["cell"]].append(r)
    rng = random.Random(1384)
    rows = []
    for cell in cells:
        depth = int(cell["medbin"]) * 5 / 1.0  # 200 kb median -> 1 Mb
        chrom_state = {c: rng.choices(["WW", "WC", "CC"], [1, 2, 1])[0] for c in HG38}
        for chrom, size in HG38.items():
            for start in range(0, size, BIN):
                end = min(start + BIN, size)
                mid = (start + end) / 2
                state = chrom_state[chrom]
                mult = 1.0
                for c in calls[cell["cell"]]:
                    if c["chrom"] != chrom or not (int(c["start"]) <= mid < int(c["end"])):
                        continue
                    kind, hap = c["sv_type"], c["haplotype"]
                    if kind == "del":
                        mult *= 0.0 if hap == "hom" else 0.5
                    elif kind == "dup":
                        mult *= 2.0 if hap == "hom" else 1.5
                    elif kind in ("inv", "idup"):
                        if kind == "idup":
                            mult *= 1.5
                        state = {"WW": "CC", "CC": "WW"}.get(state) or (
                            "WW" if hap == "h1" else "CC" if hap == "h2" else "WC"
                        )
                        if hap == "hom" and chrom_state[chrom] == "WC":
                            state = "WC"
                    else:  # complex
                        mult *= 1.2
                best = None  # the call covering the bin's middle, best supported first
                for c in calls[cell["cell"]]:
                    if c["chrom"] == chrom and int(c["start"]) <= mid < int(c["end"]):
                        if best is None or float(c["llr_to_ref"]) > float(best["llr_to_ref"]):
                            best = c
                w_frac = {"WW": 0.97, "CC": 0.03, "WC": 0.5}[state]
                if (end - start) < BIN:
                    mult *= (end - start) / BIN
                mean = depth * mult
                w = _poisson(rng, mean * w_frac)
                cc = _poisson(rng, mean * (1 - w_frac))
                rows.append(
                    (
                        cell["cell"],
                        chrom,
                        start,
                        end,
                        w,
                        cc,
                        state,
                        best["sv_call"] if best else "",
                        best["color"] if best else "",
                    )
                )
    # gzip (mtime 0: byte-identical reruns): polars reads it as is, and the table
    # stays under the repository's large-file limit.
    with (
        gzip.GzipFile(DATA / "bins.tsv.gz", "wb", mtime=0) as raw,
        io.TextIOWrapper(raw, encoding="utf-8", newline="") as f,
    ):
        wr = csv.writer(f, delimiter="\t", lineterminator="\n")
        wr.writerow(
            ["cell", "chrom", "start", "end", "watson", "crick", "state", "sv_call", "sv_color"]
        )
        wr.writerows(rows)
    print(len(cells), "cells,", len(rows), "bins")


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 60:  # normal approximation, fine at this depth
        return max(0, round(rng.gauss(lam, lam**0.5)))
    import math

    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


if __name__ == "__main__":
    main()
