"""End-to-end tests for the canonical-schema advanced-viz recipes.

Each test writes a minimal synthetic input file into a temp data_dir, runs
the recipe via ``execute_recipe``, and asserts:

  1. The recipe's own ``OUTPUT_SCHEMA`` is met (this is enforced by the
     recipe engine — checkpoint 4 in depictio/recipes/__init__.py:288).
  2. The result is non-empty.
  3. The canonical viz binding validates against the produced schema via
     ``advanced_viz.schemas.validate_binding``.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import polars as pl
import pytest

from depictio.models.components.advanced_viz.configs import (
    EmbeddingConfig,
    ManhattanConfig,
    StackedBarConfig,
    VolcanoConfig,
)
from depictio.models.components.advanced_viz.schemas import validate_binding
from depictio.recipes import execute_recipe


def _polars_schema_name(df: pl.DataFrame) -> dict[str, str]:
    """Stringify a polars DataFrame schema in the form used by validate_binding."""
    return {name: str(dtype) for name, dtype in df.schema.items()}


# ---------------------------------------------------------------------------
# ampliseq: stacked_taxonomy
# ---------------------------------------------------------------------------


def _write_rel_tables(data_dir: Path) -> None:
    tables = data_dir / "qiime2" / "rel_abundance_tables"
    tables.mkdir(parents=True)
    lineages = {
        2: ("k__Bacteria;p__Firmicutes", "k__Bacteria;p__Bacteroidetes"),
        3: ("k__Bacteria;p__Firmicutes;c__Bacilli", "k__Bacteria;p__Bacteroidetes;c__Bacteroidia"),
        4: (
            "k__Bacteria;p__Firmicutes;c__Bacilli;o__Lactobacillales",
            "k__Bacteria;p__Bacteroidetes;c__Bacteroidia;o__Bacteroidales",
        ),
        5: (
            "k__Bacteria;p__Firmicutes;c__Bacilli;o__Lactobacillales;f__Lactobacillaceae",
            "k__Bacteria;p__Bacteroidetes;c__Bacteroidia;o__Bacteroidales;f__Bacteroidaceae",
        ),
        6: (
            "k__Bacteria;p__Firmicutes;c__Bacilli;o__Lactobacillales;f__Lactobacillaceae;"
            "g__Lactobacillus",
            "k__Bacteria;p__Bacteroidetes;c__Bacteroidia;o__Bacteroidales;f__Bacteroidaceae;"
            "g__Bacteroides",
        ),
    }
    for level, (first, second) in lineages.items():
        (tables / f"rel-table-{level}.tsv").write_text(
            "# Constructed from biom file\n"
            "#OTU ID\tS1\tS2\n"
            f"{first}\t0.55\t0.40\n"
            f"{second}\t0.30\t0.50\n"
        )


def test_ampliseq_stacked_taxonomy_canonical(tmp_path: Path) -> None:
    # The recipe fans in QIIME2 rel-table-{2..6}.tsv (one wide table per rank,
    # taxa × samples), read from the run directory. Each carries the
    # "# Constructed from biom file" banner QIIME2's biom export writes, which is
    # why the sources skip a row.
    #
    # All five levels are written because the recipe engine rejects a required
    # source that is missing *or* that loads zero rows, so a run cannot present
    # QIIME2's collapse levels one at a time. Kingdom is not among them: the
    # recipe derives it by summing the Phylum rows.
    _write_rel_tables(tmp_path)

    result = execute_recipe("qiime2/stacked_taxonomy_canonical.py", tmp_path)

    assert not result.is_empty()
    assert set(["sample_id", "taxon", "rank", "abundance"]).issubset(result.columns)
    # Every collapse level, plus the Kingdom the recipe derives by summing Phylum.
    assert set(result["rank"].unique().to_list()) == {
        "Kingdom",
        "Phylum",
        "Class",
        "Order",
        "Family",
        "Genus",
    }

    cfg = StackedBarConfig(
        sample_id_col="sample_id",
        taxon_col="taxon",
        rank_col="rank",
        abundance_col="abundance",
    )
    errors = validate_binding(cfg, _polars_schema_name(result))
    assert errors == [], f"binding errors: {errors}"


def test_ampliseq_stacked_taxonomy_joins_categorical_metadata(tmp_path: Path) -> None:
    # Annotation strips colour bars by a per-sample column read from this DC.
    # A run grouped by something other than the reference dataset's `habitat`
    # (TREC: `locality`) used to get no metadata at all, so every bar came out
    # in one colour. Every low-cardinality categorical column is joined now;
    # numeric and high-cardinality columns are not.
    _write_rel_tables(tmp_path)
    metadata = pl.DataFrame(
        {
            "ID": ["S1", "S2"],
            "locality": ["Naples", "Athens"],
            "season": ["spring", "spring"],
            "depth_m": [1.0, 5.0],  # numeric: not a strip
        }
    )

    result = execute_recipe(
        "qiime2/stacked_taxonomy_canonical.py", tmp_path, extra_sources={"metadata": metadata}
    )

    assert {"locality", "season"}.issubset(result.columns)
    assert not {"depth_m", "ID"} & set(result.columns)
    per_sample = dict(result.select("sample_id", "locality").unique().iter_rows())
    assert per_sample == {"S1": "Naples", "S2": "Athens"}
    # Bars come out grouped by the first categorical column: Athens first.
    assert result["sample_id"][0] == "S2"


# ---------------------------------------------------------------------------
# ampliseq: embedding (PCoA)
# ---------------------------------------------------------------------------


def test_ampliseq_embedding_pcoa(tmp_path: Path) -> None:
    # The recipe consumes the derived `taxonomy_heatmap` DC (wide matrix:
    # Phylum/Kingdom row-ids + per-sample columns) via a dc_ref source — injected
    # here as `extra_sources`. 3 taxa x 4 samples of dummy relative abundances.
    rng = np.random.default_rng(seed=0)
    samples = ["S1", "S2", "S3", "S4"]
    matrix = rng.uniform(0, 1, size=(3, 4))
    heatmap = pl.DataFrame(
        {
            "Phylum": ["Firmicutes", "Bacteroidetes", "Proteobacteria"],
            "Kingdom": ["Bacteria"] * 3,
            **{s: matrix[:, i].tolist() for i, s in enumerate(samples)},
        }
    )

    result = execute_recipe(
        "qiime2/embedding_pcoa.py", tmp_path, extra_sources={"taxonomy_heatmap": heatmap}
    )

    assert not result.is_empty()
    assert set(["sample_id", "dim_1", "dim_2"]).issubset(result.columns)
    assert sorted(result["sample_id"].to_list()) == sorted(samples)

    cfg = EmbeddingConfig(
        sample_id_col="sample_id",
        dim_1_col="dim_1",
        dim_2_col="dim_2",
    )
    errors = validate_binding(cfg, _polars_schema_name(result))
    assert errors == [], f"binding errors: {errors}"


# ---------------------------------------------------------------------------
# Negative-path: binding validator catches missing + wrong-dtype columns
# ---------------------------------------------------------------------------


def test_validate_binding_missing_column() -> None:
    cfg = VolcanoConfig(
        feature_id_col="feature_id",
        effect_size_col="lfc",  # not in schema below
        significance_col="significance",
    )
    schema = {"feature_id": "String", "significance": "Float64"}
    errors = validate_binding(cfg, schema)
    assert any(e.role == "effect_size" and "not in DC" in e.reason for e in errors)


def test_validate_binding_wrong_dtype() -> None:
    cfg = VolcanoConfig(
        feature_id_col="feature_id",
        effect_size_col="lfc",
        significance_col="significance",
    )
    schema = {"feature_id": "String", "lfc": "Int64", "significance": "Float64"}
    errors = validate_binding(cfg, schema)
    assert any(e.role == "effect_size" and "Int64" in e.reason for e in errors)


def test_validate_binding_ok() -> None:
    cfg = VolcanoConfig(
        feature_id_col="feature_id",
        effect_size_col="lfc",
        significance_col="q_val",
    )
    schema = {"feature_id": "Utf8", "lfc": "Float64", "q_val": "Float64"}
    assert validate_binding(cfg, schema) == []


@pytest.mark.parametrize(
    ("kind", "cfg"),
    [
        (
            "embedding",
            EmbeddingConfig(sample_id_col="s", dim_1_col="d1", dim_2_col="d2"),
        ),
        (
            "manhattan",
            ManhattanConfig(chr_col="chr", pos_col="pos", score_col="sc"),
        ),
        (
            "stacked_bar",
            StackedBarConfig(
                sample_id_col="s",
                taxon_col="t",
                rank_col="r",
                abundance_col="a",
            ),
        ),
    ],
)
def test_validate_binding_per_kind_happy_path(kind, cfg) -> None:
    """Each kind is happy when DC has correctly-named, correctly-typed columns."""
    if kind == "embedding":
        schema = {"s": "String", "d1": "Float64", "d2": "Float64"}
    elif kind == "manhattan":
        schema = {"chr": "String", "pos": "Int64", "sc": "Float64"}
    else:  # stacked_bar
        schema = {"s": "String", "t": "String", "r": "String", "a": "Float64"}
    assert validate_binding(cfg, schema) == []


# ---------------------------------------------------------------------------
# ampliseq: upset — taxon attributes must survive the pivot
# ---------------------------------------------------------------------------


def test_ampliseq_upset_carries_taxon_attributes(tmp_path: Path) -> None:
    """Rank columns come across; per-sample and metadata columns do not.

    The presence matrix is `taxon` + one binary column per group. Without the
    taxon attributes a dashboard filter on `Phylum` has no column to bite on
    and the UpSet silently ignores it.
    """
    rel_abundance = pl.DataFrame(
        {
            "sample": ["S1", "S2", "S3", "S1", "S2", "S3"],
            "taxonomy": ["Bacteria;Firmicutes"] * 3 + ["Bacteria;Bacteroidota"] * 3,
            "rel_abundance": [0.5, 0.4, 0.0, 0.0, 0.3, 0.6],
            "Kingdom": ["Bacteria"] * 6,
            "Phylum": ["Firmicutes"] * 3 + ["Bacteroidota"] * 3,
        }
    )
    metadata = pl.DataFrame({"ID": ["S1", "S2", "S3"], "locality": ["Athens", "Athens", "Naples"]})

    result = execute_recipe(
        "nf-core/ampliseq/upset_canonical.py",
        tmp_path,
        extra_sources={"rel_abundance": rel_abundance, "metadata": metadata},
    )

    assert result.columns[0] == "taxon"
    # Sets: one per locality. Attributes: the taxonomic ranks, nothing else.
    assert {"Athens", "Naples"}.issubset(result.columns)
    assert {"Kingdom", "Phylum"}.issubset(result.columns)
    # `sample` varies within a taxon, `locality` is the pivot itself — neither
    # is a taxon attribute.
    assert "sample" not in result.columns
    assert "locality" not in result.columns
    firmicutes = result.filter(pl.col("taxon") == "Bacteria;Firmicutes")
    assert firmicutes["Phylum"].to_list() == ["Firmicutes"]
    assert firmicutes["Athens"].to_list() == [1]
    assert firmicutes["Naples"].to_list() == [0]


# ---------------------------------------------------------------------------
# ampliseq: the grouping column is the dashboard's GROUP_COL
# ---------------------------------------------------------------------------
# The PCoA colours by `{GROUP_COL}` and the UpSet names its sets after it, so the
# recipes must carry the column the CLI resolved, not the first metadata column:
# on the ampliseq megatest that is `name`, unique per sample, while GROUP_COL is
# `habitat`, and the PCoA came out one flat colour.

_GROUP_METADATA = pl.DataFrame(
    {
        "ID": ["S1", "S2", "S3", "S4"],
        "name": ["a", "b", "c", "d"],
        "habitat": ["River", "River", "Soil", "Soil"],
        "season": ["dry", "wet", "dry", "wet"],
    }
)


def _pcoa_inputs() -> dict[str, pl.DataFrame]:
    rng = np.random.default_rng(seed=0)
    matrix = rng.uniform(0, 1, size=(3, 4))
    heatmap = pl.DataFrame(
        {
            "Phylum": ["Firmicutes", "Bacteroidetes", "Proteobacteria"],
            "Kingdom": ["Bacteria"] * 3,
            **{s: matrix[:, i].tolist() for i, s in enumerate(["S1", "S2", "S3", "S4"])},
        }
    )
    return {"taxonomy_heatmap": heatmap, "metadata": _GROUP_METADATA}


def _upset_inputs() -> dict[str, pl.DataFrame]:
    rel = pl.DataFrame(
        {
            "sample": ["S1", "S2", "S3", "S4"],
            "taxonomy": ["Bacteria;Firmicutes"] * 4,
            "rel_abundance": [0.5, 0.4, 0.3, 0.2],
            "Kingdom": ["Bacteria"] * 4,
            "Phylum": ["Firmicutes"] * 4,
        }
    )
    return {"rel_abundance": rel, "metadata": _GROUP_METADATA}


def test_ampliseq_pcoa_skips_a_column_unique_per_sample(tmp_path: Path) -> None:
    result = execute_recipe("qiime2/embedding_pcoa.py", tmp_path, extra_sources=_pcoa_inputs())
    assert "habitat" in result.columns
    assert "name" not in result.columns


def test_ampliseq_pcoa_carries_the_resolved_group_col(tmp_path: Path) -> None:
    result = execute_recipe(
        "qiime2/embedding_pcoa.py",
        tmp_path,
        extra_sources=_pcoa_inputs(),
        params={"group_col": "season"},
    )
    assert "season" in result.columns
    assert "habitat" not in result.columns


def test_ampliseq_upset_sets_follow_the_group_col(tmp_path: Path) -> None:
    guessed = execute_recipe(
        "nf-core/ampliseq/upset_canonical.py", tmp_path, extra_sources=_upset_inputs()
    )
    assert {"River", "Soil"}.issubset(guessed.columns)
    named = execute_recipe(
        "nf-core/ampliseq/upset_canonical.py",
        tmp_path,
        extra_sources=_upset_inputs(),
        params={"group_col": "season"},
    )
    assert {"dry", "wet"}.issubset(named.columns)
