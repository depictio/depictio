"""Write the synthetic CIDER outputs the oncoanalyser template tests read.

    uv run --extra dev python depictio/tests/fixtures/oncoanalyser_cider/make_fixture.py

oncoanalyser publishes ``<group_id>/cider/<sample>.cider.{vdj.tsv.gz,locus_stats.tsv}``
per tumor DNA and tumor RNA sample. The files here have the layout of a real
oncoanalyser 3.0.0 run (the 57 columns of ``vdj.tsv.gz``, the six columns of
``locus_stats.tsv`` with TRA and TRD reported as one ``TRA/TRD`` locus), and
invented content, seeded so the files regenerate byte for byte. Four patients
tell four stories, each with a tumor DNA and a tumor RNA sample (the RNA holds
more receptor reads than the DNA, whose locus reads are mostly germline):

* PT1: hot and clonal. One TRB clone holds about 40% of the T-cell reads.
* PT2: hot and diverse. Many small TRB and TRA/TRD clones, a flat repertoire.
* PT3: cold. Candidate sequences, none of them PASS.
* PT4: B-cell rich. Many IGH clones, most of them somatically hypermutated, a
  single T-cell clone in the DNA.

Every sample also carries rows the recipes must drop: ``PARTIAL`` (only a V or a J
found) and ``NO_VDJ_ALIGNMENT;NO_HIGH_QUAL_SUPPORT``. ``SHMStatus`` takes the
README's three values: ``UNMUTATED`` (V identity >= 98%), ``MUTATED_BORDERLINE``
(>= 97%) and ``MUTATED`` (< 97%).
"""

from __future__ import annotations

import gzip
import math
import random
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent

# The header of a real oncoanalyser 3.0.0 CIDER vdj.tsv.gz, verbatim.
VDJ_HEADER = (
    "cdr3Seq\tcdr3AA\tlocus\tfilter\talignmentStatus\tminHighQualBaseReads\tassignedReads\t"
    "vAlignedReads\tjAlignedReads\tinFrame\tcontainsStop\tvType\tvAnchorStart\tvAnchorEnd\t"
    "vAnchorSeq\tvAnchorTemplateSeq\tvAnchorAA\tvAnchorTemplateAA\tvMatchMethod\t"
    "vSimilarityScore\tvNonSplitReads\tjType\tjAnchorStart\tjAnchorEnd\tjAnchorSeq\t"
    "jAnchorTemplateSeq\tjAnchorAA\tjAnchorTemplateAA\tjMatchMethod\tjSimilarityScore\t"
    "jNonSplitReads\tvGene\tvGeneSupplementary\tvPIdent\tvPIdentLen\tvPIdentIndelBases\t"
    "vPIdentClipBases\tSHMStatus\tvAlignStart\tvAlignEnd\tdGene\tdGeneSupplementary\t"
    "dAlignStart\tdAlignEnd\tjGene\tjGeneSupplementary\tjPIdent\tjPIdentLen\t"
    "jPIdentIndelBases\tjPIdentClipBases\tjAlignStart\tjAlignEnd\tvPrimerMatches\t"
    "jPrimerMatches\tlayoutId\tfullSeq\tsupport"
).split("\t")
LOCUS_HEADER = ["locus", "readsUsed", "readsTotal", "downSampled", "sequences", "passSequences"]
LOCI = ["IGH", "IGK", "IGL", "TRA/TRD", "TRB", "TRG"]
T_LOCI = {"TRA/TRD": 0.40, "TRB": 0.55, "TRG": 0.05}
B_LOCI = {"IGH": 0.50, "IGK": 0.30, "IGL": 0.20}

CODONS = {
    "A": "GCC", "C": "TGT", "D": "GAC", "E": "GAG", "F": "TTC", "G": "GGC", "H": "CAC",
    "I": "ATC", "K": "AAG", "L": "CTG", "M": "ATG", "N": "AAC", "P": "CCC", "Q": "CAG",
    "R": "CGG", "S": "AGC", "T": "ACC", "V": "GTG", "W": "TGG", "Y": "TAC", "_": "TAA",
}  # fmt: skip
ALT_CODONS = {"A": "GCT", "G": "GGA", "S": "TCT", "T": "ACA", "L": "TTA", "R": "AGA", "V": "GTT"}
MIDDLE = "GGGGSSSTTAAALLYYRRDDEEQNVPKWIF"

# (start motifs, end motifs, min length, max length) of a CDR3 by locus, in amino acids.
CDR3 = {
    "TRB": (
        ["CASS", "CAS", "CSA", "CAW", "CASR"],
        ["EQYF", "YEQYF", "TQYF", "NEQFF", "ETQYF"],
        11,
        17,
    ),
    "TRA/TRD": (["CAV", "CAA", "CAE", "CIV"], ["NLIF", "NKLVF", "ALIF", "TDKLIF", "YKLSF"], 10, 15),
    "TRG": (["CATW", "CAL"], ["KKLF", "YYKKLF"], 11, 14),
    "IGH": (["CAR", "CAK", "CAT", "CAS"], ["DYW", "FDYW", "MDVW", "FDPW", "AFDIW"], 10, 25),
    "IGK": (["CQQ", "CMQ"], ["PLTF", "PWTF", "RTF"], 9, 11),
    "IGL": (["CQS", "CSS", "CAA"], ["VVF", "WVF", "VF"], 10, 13),
}
V_GENES = {
    "TRB": ["TRBV2", "TRBV3-1", "TRBV4-1", "TRBV5-1", "TRBV6-5", "TRBV7-2", "TRBV7-9", "TRBV9",
            "TRBV10-3", "TRBV11-2", "TRBV12-3", "TRBV19", "TRBV20-1", "TRBV27", "TRBV28"],
    "TRA/TRD": ["TRAV1-2", "TRAV8-6", "TRAV12-2", "TRAV13-1", "TRAV14/DV4", "TRAV21", "TRAV25",
                "TRAV26-1", "TRAV38-2/DV8", "TRDV1"],
    "TRG": ["TRGV2", "TRGV3", "TRGV8", "TRGV9"],
    "IGH": ["IGHV1-69", "IGHV3-23", "IGHV3-30", "IGHV3-33", "IGHV4-34", "IGHV4-59", "IGHV5-51"],
    "IGK": ["IGKV1-39", "IGKV3-20", "IGKV3-11", "IGKV1-5", "IGKV4-1"],
    "IGL": ["IGLV2-14", "IGLV3-21", "IGLV1-44", "IGLV1-40", "IGLV2-11"],
}  # fmt: skip
J_GENES = {
    "TRB": ["TRBJ1-1", "TRBJ1-2", "TRBJ1-5", "TRBJ2-1", "TRBJ2-2", "TRBJ2-3", "TRBJ2-7"],
    "TRA/TRD": ["TRAJ3", "TRAJ9", "TRAJ12", "TRAJ20", "TRAJ33", "TRAJ42", "TRAJ49", "TRDJ1"],
    "TRG": ["TRGJ1", "TRGJP1", "TRGJP2"],
    "IGH": ["IGHJ4", "IGHJ3", "IGHJ6", "IGHJ5", "IGHJ1"],
    "IGK": ["IGKJ1", "IGKJ2", "IGKJ4", "IGKJ5"],
    "IGL": ["IGLJ1", "IGLJ2", "IGLJ3"],
}  # fmt: skip
D_GENES = {"TRB": ["TRBD1", "TRBD2"], "IGH": ["IGHD3-10", "IGHD2-2", "IGHD6-19", "IGHD3-22"]}

BASES = "ACGT"


def shares_diverse(n: int, sigma: float, rng: random.Random) -> list[float]:
    """n log-normal shares, largest first: a flat repertoire at a small sigma."""
    raw = sorted((rng.lognormvariate(0, sigma) for _ in range(n)), reverse=True)
    total = sum(raw)
    return [x / total for x in raw]


def reads_from_shares(shares: Sequence[float], total: int) -> list[int]:
    """Whole read counts (at least 1 each) that follow the shares and add up to ``total``."""
    s = sum(shares)
    exact = [x / s * total for x in shares]
    out = [max(1, math.floor(x)) for x in exact]
    order = sorted(range(len(exact)), key=lambda i: exact[i] - math.floor(exact[i]), reverse=True)
    k = 0
    while sum(out) < total:
        out[order[k % len(order)]] += 1
        k += 1
    return out


def back_translate(aa: str, rng: random.Random) -> str:
    return "".join(
        ALT_CODONS[a] if a in ALT_CODONS and rng.random() < 0.3 else CODONS[a] for a in aa
    )


def make_cdr3(locus: str, rng: random.Random, stop: bool) -> str:
    starts, ends, lo, hi = CDR3[locus]
    start, end = rng.choice(starts), rng.choice(ends)
    length = rng.randint(max(lo, len(start) + len(end) + 1), hi)
    middle = "".join(rng.choice(MIDDLE) for _ in range(length - len(start) - len(end)))
    if stop:
        i = rng.randrange(len(middle))
        middle = middle[:i] + "_" + middle[i + 1 :]
    return start + middle + end


def gene(names: list[str], rng: random.Random) -> str:
    return f"{rng.choice(names)}*0{rng.choice([1, 1, 1, 2])}"


def dna(n: int, rng: random.Random) -> str:
    return "".join(rng.choice(BASES) for _ in range(n))


def pident(status: str, rng: random.Random) -> float:
    """V gene identity in the README's bands: >= 98 unmutated, >= 97 borderline, else mutated."""
    if status == "UNMUTATED":
        return round(rng.uniform(98.0, 100.0), 1)
    if status == "MUTATED_BORDERLINE":
        return round(rng.uniform(97.0, 97.9), 1)
    return round(rng.uniform(89.0, 96.9), 1)


def pass_row(
    locus: str, reads: int, shm: str, productive: bool, rng: random.Random, used: set[str]
) -> dict[str, str]:
    while True:
        aa = make_cdr3(locus, rng, stop=not productive)
        seq = back_translate(aa, rng)
        if seq not in used:
            used.add(seq)
            break
    vtype = V_GENES[locus][0][:4]
    d = rng.choice(D_GENES[locus]) if locus in D_GENES and rng.random() < 0.7 else ""
    j = gene(J_GENES[locus], rng)
    full = dna(24, rng) + seq + dna(24, rng)
    return {
        "cdr3Seq": seq,
        "cdr3AA": aa,
        "locus": locus,
        "filter": "PASS",
        "alignmentStatus": "V_D_J" if d else "V_J",
        "minHighQualBaseReads": str(max(1, reads // 3)),
        "assignedReads": str(reads),
        "vAlignedReads": str(reads),
        "jAlignedReads": str(max(1, reads - rng.randint(0, 1 + reads // 5))),
        "inFrame": "true" if productive else "false",
        "containsStop": "false" if productive else "true",
        "vType": vtype,
        "vAnchorStart": "2",
        "vAnchorEnd": "32",
        "vAnchorSeq": seq[:30] if len(seq) >= 30 else seq,
        "vMatchMethod": "align",
        "vSimilarityScore": str(rng.randint(2, 40)),
        "vNonSplitReads": str(reads // 2),
        "jType": J_GENES[locus][0][:4],
        "jAnchorStart": str(len(seq) - 28),
        "jAnchorEnd": str(len(seq) + 2),
        "jAnchorSeq": seq[-30:],
        "jMatchMethod": "align",
        "jSimilarityScore": str(rng.randint(10, 24)),
        "jNonSplitReads": str(reads // 2),
        "vGene": gene(V_GENES[locus], rng),
        "vPIdent": f"{pident(shm, rng):.1f}",
        "vPIdentLen": str(rng.randint(240, 300)),
        "vPIdentIndelBases": "0",
        "vPIdentClipBases": "0",
        "SHMStatus": shm,
        "vAlignStart": "0",
        "vAlignEnd": "290",
        "dGene": f"{d}*01" if d else "",
        "jGene": j,
        "jPIdent": "100.0",
        "jPIdentLen": str(rng.randint(34, 48)),
        "jPIdentIndelBases": "0",
        "jPIdentClipBases": "0",
        "jAlignStart": "30",
        "jAlignEnd": "80",
        "vPrimerMatches": "0",
        "jPrimerMatches": "0",
        "layoutId": str(rng.randint(1, 900)),
        "fullSeq": full,
        "support": "".join(rng.choice("3333332") for _ in full),
    }


def partial_row(locus: str, reads: int, rng: random.Random) -> dict[str, str]:
    """A candidate with only a V or only a J: filter PARTIAL."""
    v_only = rng.random() < 0.5
    aa = make_cdr3(locus, rng, stop=False)[: rng.randint(8, 14)]
    seq = back_translate(aa, rng)
    row: dict[str, str] = {
        "cdr3Seq": seq,
        "cdr3AA": aa,
        "locus": locus,
        "filter": "PARTIAL",
        "alignmentStatus": "V_ONLY" if v_only else "J_ONLY",
        "minHighQualBaseReads": "1",
        "assignedReads": str(reads),
        "vAlignedReads": str(reads if v_only else 0),
        "jAlignedReads": "0" if v_only else str(reads),
        "inFrame": "true",
        "containsStop": "false",
        "vNonSplitReads": "0",
        "jNonSplitReads": "0",
        "vPrimerMatches": "0",
        "jPrimerMatches": "0",
        "layoutId": str(rng.randint(1, 900)),
        "fullSeq": dna(12, rng) + seq + dna(12, rng),
    }
    row["support"] = "1" * len(row["fullSeq"])
    if v_only:
        row.update(
            vType=V_GENES[locus][0][:4],
            vGene=gene(V_GENES[locus], rng),
            vPIdent="100.0",
            SHMStatus="UNMUTATED",
        )
    else:
        row.update(jType=J_GENES[locus][0][:4], jGene=gene(J_GENES[locus], rng), jPIdent="100.0")
    return row


def unaligned_row(locus: str, reads: int, rng: random.Random) -> dict[str, str]:
    """A candidate that aligns to no V, D or J gene and has no high quality support."""
    aa = make_cdr3(locus, rng, stop=False)
    seq = back_translate(aa, rng)
    row = {
        "cdr3Seq": seq,
        "cdr3AA": aa,
        "locus": locus,
        "filter": "NO_VDJ_ALIGNMENT;NO_HIGH_QUAL_SUPPORT",
        "alignmentStatus": "NO_VDJ_ALIGNMENT",
        "minHighQualBaseReads": "0",
        "assignedReads": str(reads),
        "vAlignedReads": str(reads),
        "jAlignedReads": "0",
        "inFrame": "true",
        "containsStop": "false",
        "vNonSplitReads": "0",
        "jNonSplitReads": "0",
        "vPrimerMatches": "0",
        "jPrimerMatches": "0",
        "layoutId": str(rng.randint(1, 900)),
        "fullSeq": dna(20, rng) + seq + dna(20, rng),
    }
    row["support"] = "".join(rng.choice("0123") for _ in row["fullSeq"])
    return row


# Germline reads every cell carries at each locus in DNA (a real run: ~7000 IGH, ~12000 TRA/TRD).
DNA_BASE = {"IGH": 7300, "IGK": 6800, "IGL": 4700, "TRA/TRD": 12100, "TRB": 10100, "TRG": 1300}
# RNA reads at a locus without infiltrate (a real run: a few hundred at most).
RNA_BASE = {"IGH": 146, "IGK": 58, "IGL": 36, "TRA/TRD": 148, "TRB": 332, "TRG": 2}


def clones(
    cell: str,
    shares: Sequence[float],
    total: int,
    shm_pattern: Sequence[str],
    rng: random.Random,
    used: set[str],
) -> list[dict[str, str]]:
    """PASS rows of one cell type: the largest clone first, in the cell type's main locus."""
    loci = T_LOCI if cell == "T" else B_LOCI
    main = "TRB" if cell == "T" else "IGH"
    rows = []
    n_igh = 0
    for i, reads in enumerate(reads_from_shares(shares, total)):
        locus = main if i == 0 else rng.choices(list(loci), weights=list(loci.values()))[0]
        shm = "UNMUTATED"
        if cell == "B":
            shm = shm_pattern[n_igh % len(shm_pattern)] if locus == "IGH" else "MUTATED"
            n_igh += locus == "IGH"
        productive = rng.random() > 0.08
        rows.append(pass_row(locus, reads, shm, productive, rng, used))
    return rows


def noise(pass_rows: list[dict[str, str]], scale: int, rng: random.Random) -> list[dict[str, str]]:
    """Candidates that do not PASS, in the loci the sample has signal in (and a few elsewhere)."""
    rows = []
    for locus in LOCI:
        n = rng.randint(0, 2) + (2 if any(r["locus"] == locus for r in pass_rows) else 0)
        for _ in range(n):
            reads = rng.randint(1, max(2, scale))
            make = partial_row if rng.random() < 0.55 else unaligned_row
            rows.append(make(locus, reads, rng))
    return rows


def write_sample(
    root: Path,
    patient: str,
    kind: str,
    t: tuple[Sequence[float], int] | None,
    b: tuple[Sequence[float], int] | None,
    shm: Sequence[str],
    noise_scale: int,
    seed: int,
) -> None:
    rng = random.Random(seed)
    used: set[str] = set()
    pass_rows: list[dict[str, str]] = []
    if t:
        pass_rows += clones("T", t[0], t[1], shm, rng, used)
    if b:
        pass_rows += clones("B", b[0], b[1], shm, rng, used)
    rows = pass_rows + noise(pass_rows, noise_scale, rng)
    rng.shuffle(rows)
    base = DNA_BASE if kind == "dna" else RNA_BASE
    sample = f"{patient}.tumor_{kind}"
    out = root / patient / "cider"
    out.mkdir(parents=True, exist_ok=True)

    lines = ["\t".join(VDJ_HEADER)]
    lines += ["\t".join(r.get(c, "") for c in VDJ_HEADER) for r in rows]
    # mtime 0 and no file name in the header: the same bytes on every run.
    with (out / f"{sample}.cider.vdj.tsv.gz").open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            gz.write(("\n".join(lines) + "\n").encode())

    stats = ["\t".join(LOCUS_HEADER)]
    for locus in LOCI:
        mine = [r for r in rows if r["locus"] == locus]
        passed = [r for r in mine if r["filter"] == "PASS"]
        assigned = sum(int(r["assignedReads"]) for r in mine)
        jitter = 1 + (rng.random() - 0.5) * 0.2
        total = max(int(base[locus] * jitter), int(assigned * 1.3) + 5)
        used_reads = int(total * rng.uniform(0.6, 0.95))
        stats.append(
            "\t".join(str(v) for v in (locus, used_reads, total, "false", len(mine), len(passed)))
        )
    (out / f"{sample}.cider.locus_stats.tsv").write_text("\n".join(stats) + "\n")


def main() -> None:
    root = HERE
    rna_rng = random.Random(7)
    # PT1: hot and clonal. The first share is the TRB clone with 40% of the T-cell reads.
    clonal = [0.40, 0.22, 0.13, 0.07, 0.05, 0.04, 0.03, 0.02, 0.015, 0.01, 0.01, 0.005]
    mixed = ["UNMUTATED", "MUTATED", "UNMUTATED"]
    write_sample(root, "PT1", "dna", (clonal, 140), ([0.7, 0.3], 6), mixed, 3, 11)
    write_sample(root, "PT1", "rna", (clonal, 1000), ([0.5, 0.3, 0.2], 45), mixed, 12, 12)
    # PT2: hot and diverse.
    write_sample(root, "PT2", "dna", (shares_diverse(15, 0.45, rna_rng), 150), None, mixed, 3, 21)
    write_sample(
        root,
        "PT2",
        "rna",
        (shares_diverse(45, 0.5, rna_rng), 900),
        (shares_diverse(6, 0.6, rna_rng), 60),
        mixed,
        10,
        22,
    )
    # PT3: cold. Noise only, no PASS sequence, DNA or RNA.
    write_sample(root, "PT3", "dna", None, None, mixed, 2, 31)
    write_sample(root, "PT3", "rna", None, None, mixed, 2, 32)
    # PT4: B-cell rich, mostly hypermutated; one T-cell clone in the DNA.
    hyper = ["MUTATED", "MUTATED", "MUTATED", "UNMUTATED", "MUTATED", "MUTATED_BORDERLINE"]
    write_sample(
        root, "PT4", "dna", ([1.0], 12), (shares_diverse(12, 0.9, rna_rng), 220), hyper, 4, 41
    )
    write_sample(
        root,
        "PT4",
        "rna",
        (shares_diverse(8, 0.7, rna_rng), 120),
        (shares_diverse(28, 1.0, rna_rng), 1400),
        hyper,
        14,
        42,
    )


if __name__ == "__main__":
    main()
