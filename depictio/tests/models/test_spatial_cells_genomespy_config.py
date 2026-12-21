"""The GenomeSpy options of ``SpatialCellsConfig`` (#1540): the section yearbook."""

import pytest
from pydantic import ValidationError

from depictio.models.components.advanced_viz.configs import SpatialCellsConfig

MERFISH = {
    "renderer": "genomespy",
    "cell_id_col": "cellId",
    "x_col": "spatialX",
    "y_col": "spatialY",
    "section_col": "section",
    "embedding_x_col": "umapX",
    "embedding_y_col": "umapY",
    "category_cols": ["cellGroup", "subclass", "region"],
    "rank_col": "drawRank",
}


def test_defaults_leave_an_existing_tile_untouched():
    cfg = SpatialCellsConfig()
    assert cfg.renderer == "plotly"
    assert cfg.model_dump(exclude_defaults=True) == {}


def test_the_merfish_yearbook_validates_and_round_trips():
    cfg = SpatialCellsConfig(**MERFISH)
    assert cfg.category_cols == ["cellGroup", "subclass", "region"]
    assert cfg.model_dump(exclude_defaults=True) == MERFISH


def test_a_gallery_without_an_embedding_validates():
    cfg = SpatialCellsConfig(renderer="genomespy", section_col="sample", gallery_columns=2)
    assert cfg.embedding_x_col is None and cfg.gallery_columns == 2


@pytest.mark.parametrize(
    "extra",
    [
        {"section_col": "section"},
        {"embedding_x_col": "u", "embedding_y_col": "v"},
        {"category_cols": ["a"]},
        {"rank_col": "r"},
        {"gallery_columns": 3},
    ],
)
def test_yearbook_options_need_the_genomespy_renderer(extra):
    with pytest.raises(ValidationError, match="renderer: genomespy"):
        SpatialCellsConfig(**extra)


def test_an_embedding_needs_both_axes():
    with pytest.raises(ValidationError, match="both axes"):
        SpatialCellsConfig(renderer="genomespy", embedding_x_col="umapX")


def test_category_cols_are_distinct_and_bounded():
    with pytest.raises(ValidationError, match="twice"):
        SpatialCellsConfig(renderer="genomespy", category_cols=["a", "a"])
    with pytest.raises(ValidationError, match="at most 6"):
        SpatialCellsConfig(renderer="genomespy", category_cols=list("abcdefg"))


@pytest.mark.parametrize("n", [0, 65])
def test_gallery_columns_is_bounded(n):
    with pytest.raises(ValidationError):
        SpatialCellsConfig(renderer="genomespy", gallery_columns=n)


def test_unknown_renderer_and_unknown_field_are_refused():
    with pytest.raises(ValidationError):
        SpatialCellsConfig(renderer="vega")
    with pytest.raises(ValidationError):
        SpatialCellsConfig(renderer="genomespy", sections="section")
