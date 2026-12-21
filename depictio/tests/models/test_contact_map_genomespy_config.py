"""The GenomeSpy options of ``ContactMapConfig`` (#1541)."""

import pytest
from pydantic import ValidationError

from depictio.models.components.advanced_viz.configs import ContactMapConfig, ContactMapTrack
from depictio.models.models.data_collections_types.indexed_file import DCIndexedFileConfig


def test_defaults_leave_an_existing_tile_untouched():
    """No new default changes what a saved contact map serialises to."""
    cfg = ContactMapConfig()
    assert cfg.renderer == "plotly"
    assert cfg.source == "table"
    assert cfg.model_dump(exclude_defaults=True) == {}


def test_a_triangle_map_with_two_matrices_and_tracks_validates():
    cfg = ContactMapConfig(
        renderer="genomespy",
        assembly="hg19",
        sample_col="sample",
        compare={"samples": ["control", "treated"]},
        colour_domain=[0.0, 400.0],
        tracks=[
            {"kind": "genes"},
            {"kind": "bars", "dc_tag": "insulation", "value_col": "score", "label": "Insulation"},
            {"kind": "rect", "dc_tag": "tads", "end_col": "end"},
        ],
    )
    assert cfg.compare is not None and cfg.compare.samples == ["control", "treated"]
    assert [t.kind for t in cfg.tracks] == ["genes", "bars", "rect"]
    assert cfg.model_dump(exclude_defaults=True)["tracks"][0] == {"kind": "genes"}


def test_a_hic_source_needs_the_genomespy_renderer():
    with pytest.raises(ValidationError, match="renderer: genomespy"):
        ContactMapConfig(source="hic")
    assert ContactMapConfig(renderer="genomespy", source="hic", normalization="KR").source == "hic"


@pytest.mark.parametrize(
    "extra",
    [{"compare": {"samples": ["a", "b"]}}, {"tracks": [{"kind": "genes"}]}],
)
def test_compare_and_tracks_need_the_genomespy_renderer(extra):
    with pytest.raises(ValidationError, match="renderer: genomespy"):
        ContactMapConfig(**extra)


def test_compare_needs_two_different_samples():
    with pytest.raises(ValidationError):
        ContactMapConfig(renderer="genomespy", compare={"samples": ["a"]})
    with pytest.raises(ValidationError, match="two different samples"):
        ContactMapConfig(renderer="genomespy", compare={"samples": ["a", "a"]})


@pytest.mark.parametrize("domain", [[1.0], [5.0, 1.0], [0.0, float("inf")], [1.0, 1.0]])
def test_colour_domain_is_two_ordered_finite_numbers(domain):
    with pytest.raises(ValidationError):
        ContactMapConfig(colour_domain=domain)


@pytest.mark.parametrize("value", ["KR; drop", "", "a" * 33, "VC SQRT"])
def test_normalization_is_a_short_identifier(value):
    """It reaches a GenomeSpy expression, so nothing but an identifier gets in."""
    with pytest.raises(ValidationError):
        ContactMapConfig(normalization=value)


def test_a_track_needs_its_binding():
    with pytest.raises(ValidationError, match="dc_tag"):
        ContactMapTrack(kind="rect")
    with pytest.raises(ValidationError, match="value_col"):
        ContactMapTrack(kind="bars", dc_tag="insulation")
    with pytest.raises(ValidationError, match="bundled gene lane"):
        ContactMapTrack(kind="genes", dc_tag="genes")


def test_too_many_tracks_are_refused():
    with pytest.raises(ValidationError):
        ContactMapConfig(renderer="genomespy", tracks=[{"kind": "genes"}] * 7)


def test_unknown_raster_scheme_is_refused():
    with pytest.raises(ValidationError):
        ContactMapConfig(renderer="genomespy", raster_scheme="not-a-scheme")


def test_hic_is_a_self_indexed_indexed_file_format():
    cfg = DCIndexedFileConfig(format="hic")
    assert cfg.effective_index_suffix == ""


def test_window_needs_both_ends_and_a_genomespy_chrom():
    import pytest
    from pydantic import ValidationError

    from depictio.models.components.advanced_viz.configs import ContactMapConfig

    base = {"renderer": "genomespy", "chrom": "chr7"}
    ok = ContactMapConfig(**base, window_start=100, window_end=200)
    assert (ok.window_start, ok.window_end) == (100, 200)
    for extra in (
        {"window_start": 100},
        {"window_end": 200},
        {"window_start": 200, "window_end": 100},
    ):
        with pytest.raises(ValidationError):
            ContactMapConfig(**base, **extra)


def test_link_group_is_opt_in_and_needs_genomespy():
    from depictio.models.components.advanced_viz.configs import GenomeViewConfig

    assert ContactMapConfig(renderer="genomespy").link_group is None
    assert GenomeViewConfig().link_group is None
    assert ContactMapConfig(renderer="genomespy", link_group="chr8").link_group == "chr8"
    assert GenomeViewConfig(link_group="chr8").link_group == "chr8"
    with pytest.raises(ValidationError):
        ContactMapConfig(link_group="chr8")
    with pytest.raises(ValidationError):
        ContactMapConfig(renderer="genomespy", link_group="")


def test_dump_leaves_the_new_fields_out_while_they_hold_their_default():
    """A tile that never opts in serialises as it did before the fields existed,
    so re-saving it does not change its content hash in the version ledger."""
    from depictio.models.components.advanced_viz.configs import (
        GenomeViewConfig,
        SpatialCellsConfig,
    )

    plain = ContactMapConfig().model_dump()
    for name in ("renderer", "source", "tracks", "compare", "link_group", "window_start"):
        assert name not in plain
    assert "link_group" not in GenomeViewConfig().model_dump()
    assert "renderer" not in SpatialCellsConfig().model_dump()
    used = ContactMapConfig(renderer="genomespy", link_group="g").model_dump()
    assert used["renderer"] == "genomespy" and used["link_group"] == "g"
    assert ContactMapConfig.model_validate(used).link_group == "g"


def test_colour_range_is_robust_or_full_and_left_out_when_unset():
    assert "colour_range" not in ContactMapConfig(renderer="genomespy").model_dump()
    assert (
        ContactMapConfig(renderer="genomespy", colour_range="full").model_dump()["colour_range"]
        == "full"
    )
    with pytest.raises(ValidationError):
        ContactMapConfig(renderer="genomespy", colour_range="percentile")
