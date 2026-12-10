"""Unit tests for self-adapting dashboard layout helpers.

Covers the two engine guarantees added for per-run nf-core dashboards:

* ``_recompact_main_grid`` — after components are dropped, the main grid re-flows
  so no half-width card is left alone on a row and horizontal gaps are closed.
* ``_tab_meets_minimum`` — a tab survives only if it keeps at least one filter
  and one non-metadata visualisation component.

All three helpers are pure (no DB), so they are tested directly.
"""

from __future__ import annotations

from depictio.api.v1.endpoints.dashboards_endpoints.routes import (
    _GRID_COLS,
    _component_has_data,
    _family_fans_out_a_filter,
    _recompact_main_grid,
    _tab_has_visualization_components,
    _tab_meets_minimum,
)


def _rows(items):
    """Group repacked items by their y (row) for assertions."""
    by_y: dict[int, list[dict]] = {}
    for it in items:
        by_y.setdefault(it["y"], []).append(it)
    return by_y


# --------------------------------------------------------------------------- #
# _recompact_main_grid
# --------------------------------------------------------------------------- #


def test_recompact_empty_is_noop():
    assert _recompact_main_grid([]) == []


def test_recompact_widens_lone_half_width_card():
    # Two w:4 cards shared a row; the right one was dropped, leaving a lone w:4.
    items = [{"i": "box-a", "x": 0, "y": 1, "w": 4, "h": 2, "static": True}]
    out = _recompact_main_grid(items)
    assert len(out) == 1
    assert out[0]["w"] == _GRID_COLS  # widened to fill the row
    assert out[0]["x"] == 0
    assert out[0]["static"] is True  # non-geometry keys preserved


def test_recompact_packs_survivors_onto_one_row():
    # Two w:4 cards originally on different rows (a w:8 figure between them was
    # dropped) should pack side-by-side rather than each sitting alone.
    items = [
        {"i": "box-a", "x": 0, "y": 0, "w": 4, "h": 2},
        {"i": "box-b", "x": 0, "y": 6, "w": 4, "h": 2},
    ]
    out = _recompact_main_grid(items)
    rows = _rows(out)
    assert len(rows) == 1
    row = sorted(rows[0], key=lambda it: it["x"])
    assert [it["i"] for it in row] == ["box-a", "box-b"]
    assert [it["x"] for it in row] == [0, 4]
    assert all(it["w"] == 4 for it in row)  # not widened — row is full


def test_recompact_full_width_items_stack_in_order():
    items = [
        {"i": "box-text", "x": 0, "y": 0, "w": 8, "h": 1},
        {"i": "box-fig", "x": 0, "y": 1, "w": 8, "h": 6},
        {"i": "box-table", "x": 0, "y": 7, "w": 8, "h": 4},
    ]
    out = _recompact_main_grid(items)
    # Reading order preserved, no gaps, each on its own row.
    assert [it["i"] for it in out] == ["box-text", "box-fig", "box-table"]
    assert [it["y"] for it in out] == [0, 1, 7]
    assert all(it["x"] == 0 for it in out)


def test_recompact_row_height_is_max_of_row():
    # A row of two items with differing heights advances y by the taller one.
    items = [
        {"i": "box-a", "x": 0, "y": 0, "w": 4, "h": 2},
        {"i": "box-b", "x": 4, "y": 0, "w": 4, "h": 5},
        {"i": "box-c", "x": 0, "y": 5, "w": 8, "h": 3},
    ]
    out = _recompact_main_grid(items)
    by_i = {it["i"]: it for it in out}
    assert by_i["box-a"]["y"] == 0 and by_i["box-b"]["y"] == 0
    assert by_i["box-c"]["y"] == 5  # below the h:5 item, not the h:2 one


def test_recompact_clamps_oversized_width():
    items = [{"i": "box-a", "x": 0, "y": 0, "w": 99, "h": 4}]
    out = _recompact_main_grid(items)
    assert out[0]["w"] == _GRID_COLS


# --------------------------------------------------------------------------- #
# _recompact_main_grid — section awareness
# --------------------------------------------------------------------------- #


def test_recompact_without_sections_is_unchanged():
    """A dashboard that declares no section packs as one grid, as it always did."""
    items = [
        {"i": "box-a", "x": 0, "y": 0, "w": 4, "h": 2},
        {"i": "box-b", "x": 0, "y": 2, "w": 4, "h": 2},
    ]
    flat = _recompact_main_grid(items)
    sectionless = _recompact_main_grid(items, {"box-a": None, "box-b": None})
    assert flat == sectionless
    # Both survivors pack onto one row rather than each sitting alone.
    assert len(_rows(flat)) == 1


def test_recompact_never_packs_across_a_section_boundary():
    """Two half-width cards in different sections must not share a row: each
    section draws its own sub-grid, so that row would straddle two headers."""
    items = [
        {"i": "box-a", "x": 0, "y": 0, "w": 4, "h": 2},
        {"i": "box-b", "x": 0, "y": 2, "w": 4, "h": 2},
    ]
    out = _recompact_main_grid(items, {"box-a": "QC", "box-b": "Taxonomy"})
    by_i = {it["i"]: it for it in out}
    assert by_i["box-a"]["y"] != by_i["box-b"]["y"]
    # Alone in its section, each is widened to the full grid.
    assert by_i["box-a"]["w"] == _GRID_COLS
    assert by_i["box-b"]["w"] == _GRID_COLS


def test_recompact_stacks_sections_without_overlap():
    """Sections stack, so the flat array stays valid as one grid — which is what
    the dashboard falls back to if its sections are later removed."""
    items = [
        {"i": "box-a", "x": 0, "y": 0, "w": 8, "h": 3},
        {"i": "box-b", "x": 0, "y": 3, "w": 8, "h": 2},
    ]
    out = _recompact_main_grid(items, {"box-a": "QC", "box-b": "Taxonomy"})
    by_i = {it["i"]: it for it in out}
    assert by_i["box-a"]["y"] == 0
    assert by_i["box-b"]["y"] == 3  # starts below the first section's bottom


def test_recompact_packs_within_a_section():
    """Inside one section the existing shelf-packing still applies."""
    items = [
        {"i": "box-a", "x": 0, "y": 0, "w": 4, "h": 2},
        {"i": "box-b", "x": 0, "y": 2, "w": 4, "h": 2},
        {"i": "box-c", "x": 0, "y": 4, "w": 8, "h": 2},
    ]
    out = _recompact_main_grid(items, {"box-a": "QC", "box-b": "QC", "box-c": "Taxonomy"})
    by_i = {it["i"]: it for it in out}
    assert by_i["box-a"]["y"] == by_i["box-b"]["y"]  # same section → same row
    assert by_i["box-c"]["y"] == 2


def test_recompact_packs_route_alternates_as_one_tile():
    """Items on one slot are alternates: they keep one place in the row."""
    items = [
        {"i": "box-text", "x": 0, "y": 0, "w": 8, "h": 2},
        {"i": "box-comp", "x": 0, "y": 2, "w": 5, "h": 4},
        {"i": "box-comp-sintax", "x": 0, "y": 2, "w": 5, "h": 4},
        {"i": "box-tree", "x": 5, "y": 2, "w": 3, "h": 4},
        {"i": "box-alpha", "x": 0, "y": 6, "w": 4, "h": 4},
        {"i": "box-ord", "x": 4, "y": 6, "w": 4, "h": 4},
    ]
    by_i = {it["i"]: it for it in _recompact_main_grid(items)}
    assert by_i["box-comp"] == {**items[1]}
    assert by_i["box-comp-sintax"] == {**items[2]}
    assert by_i["box-tree"] == {**items[3]}
    assert (by_i["box-alpha"]["w"], by_i["box-ord"]["w"]) == (4, 4)


def test_recompact_leaves_untouched_sections_as_authored():
    """Only a section that lost a component is re-packed; the others just stack."""
    items = [
        {"i": "box-a", "x": 0, "y": 0, "w": 4, "h": 2},  # QC: a lone half-width tile
        {"i": "box-b", "x": 0, "y": 2, "w": 4, "h": 2},  # Taxonomy, lost its row-mate
    ]
    sections = {"box-a": "QC", "box-b": "Taxonomy"}
    by_i = {it["i"]: it for it in _recompact_main_grid(items, sections, {"Taxonomy"})}
    assert by_i["box-a"]["w"] == 4
    assert by_i["box-b"]["w"] == 8
    assert by_i["box-b"]["y"] == 2


# --------------------------------------------------------------------------- #
# _tab_meets_minimum / _tab_has_visualization_components
# --------------------------------------------------------------------------- #


def _tab(*components):
    return {"stored_metadata": list(components)}


def test_tab_meets_minimum_filter_plus_viz():
    dc_meta = {"taxonomy": {"metatype": "Aggregated"}}
    tab = _tab(
        {"component_type": "interactive", "data_collection_tag": "taxonomy"},
        {"component_type": "figure", "data_collection_tag": "taxonomy"},
    )
    assert _tab_meets_minimum(tab, dc_meta) is True


def test_tab_below_minimum_when_no_filter():
    # One lonely plot, no filter (the nanopore Sample-QC case) → dropped.
    dc_meta = {"nextclade": {"metatype": "Aggregated"}}
    tab = _tab({"component_type": "figure", "data_collection_tag": "nextclade"})
    assert _tab_meets_minimum(tab, dc_meta) is False


def test_tab_below_minimum_when_only_metadata_viz():
    # Filter present but the only surviving viz is a metadata table → dropped.
    dc_meta = {"metadata": {"metatype": "Metadata"}}
    tab = _tab(
        {"component_type": "interactive", "data_collection_tag": "metadata"},
        {"component_type": "table", "data_collection_tag": "metadata"},
    )
    assert _tab_has_visualization_components(tab, dc_meta) is False
    assert _tab_meets_minimum(tab, dc_meta) is False


def test_tab_below_minimum_when_no_viz():
    tab = _tab({"component_type": "interactive", "data_collection_tag": "x"})
    assert _tab_meets_minimum(tab, {}) is False


def test_tab_below_minimum_when_viz_but_no_filter():
    # Mandatory minimum: every surviving tab must keep a filter. A tab with viz
    # but no surviving filter is dropped — templates are curated so each tab has
    # a route-surviving filter (e.g. Ordination's Phylum filter on the heatmap DC),
    # so this only fires when the tab's data is genuinely gone.
    dc_meta = {"pcoa": {"metatype": "Aggregated"}, "heatmap": {"metatype": "Aggregated"}}
    tab = _tab(
        {"component_type": "advanced_viz", "data_collection_tag": "pcoa"},
        {"component_type": "advanced_viz", "data_collection_tag": "heatmap"},
    )
    assert _tab_meets_minimum(tab, dc_meta) is False


# --------------------------------------------------------------------------- #
# _component_has_data — MultiQC module/plot-aware hiding
# --------------------------------------------------------------------------- #


def _mqc(module, plot):
    return {
        "component_type": "multiqc",
        "data_collection_tag": "multiqc_data",
        "dc_id": "deadbeef",
        "selected_module": module,
        "selected_plot": plot,
    }


def _mqc_meta(modules, plots, general_stats=True):
    return {
        "multiqc_data": {
            "type": "MultiQC",
            "mqc_modules": modules,
            "mqc_plots": plots,
            "mqc_general_stats": general_stats,
        }
    }


def test_mqc_general_stats_kept_when_the_report_has_the_table():
    # The synthetic module is in no `modules` array, so the module/plot checks
    # cannot speak for it: presence of the table is what decides.
    assert _component_has_data(_mqc("general_stats", "general_stats"), _mqc_meta(set(), {})) is True


def test_mqc_general_stats_kept_when_presence_is_unknown():
    # Reports ingested before `has_general_stats` existed record nothing, and a
    # working tile must not be dropped on that.
    meta = {"multiqc_data": {"type": "MultiQC", "mqc_modules": None, "mqc_plots": None}}
    assert _component_has_data(_mqc("general_stats", "general_stats"), meta) is True


def test_mqc_general_stats_hidden_when_the_report_lacks_the_table():
    # nf-core/chipseq 2.x: the run's `multiqc_config` drops the table, so the
    # tile can only fail at render time and is pruned instead.
    meta = _mqc_meta({"fastqc", "samtools"}, {}, general_stats=False)
    assert _component_has_data(_mqc("general_stats", "general_stats"), meta) is False


def test_mqc_absent_module_hidden():
    meta = _mqc_meta({"fastp", "fastqc"}, {})
    assert _component_has_data(_mqc("ivar_variants", "ivar_variants-section"), meta) is False


def test_mqc_present_module_missing_plot_hidden():
    # Nanopore snpeff: module present, but the pinned plot was not produced.
    meta = _mqc_meta(
        {"snpeff"}, {"snpeff": {"Variants by Genomic Region", "Variants by Effect Types"}}
    )
    assert _component_has_data(_mqc("snpeff", "Variant Effects by Impact"), meta) is False


def test_mqc_present_module_and_plot_kept():
    meta = _mqc_meta(
        {"snpeff"},
        {"snpeff": {"Variant Effects by Impact", "Variants by Genomic Region"}},
    )
    assert _component_has_data(_mqc("snpeff", "Variant Effects by Impact"), meta) is True


def test_mqc_no_ingestion_record_keeps_component():
    # Unknown module/plot set (no record) -> keep so a genuine gap still surfaces.
    assert (
        _component_has_data(_mqc("snpeff", "Variant Effects by Impact"), _mqc_meta(None, None))
        is True
    )


# --------------------------------------------------------------------------- #
# _family_fans_out_a_filter
# --------------------------------------------------------------------------- #


def _doc(filter_sections=None, components=None) -> dict:
    return {"filter_sections": filter_sections or [], "components": components or []}


def test_family_filter_none_declared():
    docs = [
        _doc(
            filter_sections=[{"name": "Sample", "persistent": False}],
            components=[{"component_type": "interactive", "section": "Sample"}],
        )
    ]
    assert _family_fans_out_a_filter(docs) is False


def test_family_filter_persistent_section_with_a_control():
    docs = [
        _doc(
            filter_sections=[{"name": "Variety", "persistent": True}],
            components=[{"component_type": "interactive", "section": "Variety"}],
        ),
        _doc(components=[{"component_type": "figure", "section": "Petals"}]),
    ]
    assert _family_fans_out_a_filter(docs) is True


def test_family_filter_persistent_section_without_members():
    """A declared-but-empty persistent section fans nothing out."""
    docs = [
        _doc(
            filter_sections=[{"name": "Variety", "persistent": True}],
            components=[{"component_type": "figure", "section": "Variety"}],
        )
    ]
    assert _family_fans_out_a_filter(docs) is False


def test_tab_with_no_own_filter_survives_on_a_family_filter():
    """The reason this exists: a tab can rely entirely on a persistent filter
    section declared by another tab, and used to be dropped for looking
    filter-less."""
    tab = _tab({"component_type": "figure", "data_collection_tag": "taxonomy"})
    dc_meta = {"taxonomy": {"metatype": "Aggregate"}}
    assert _tab_meets_minimum(tab, dc_meta) is False
    assert _tab_meets_minimum(tab, dc_meta, family_fans_out_a_filter=True) is True


# ---------------------------------------------------------------------------
# _component_has_data — an optional table queued for ingestion
# ---------------------------------------------------------------------------


def test_an_optional_table_being_ingested_is_kept_without_any_lookup():
    component = {"data_collection_tag": "alpha", "dc_id": "646b0f3c1e4a2d7f8e5b8cc6"}
    meta = {"alpha": {"type": "table", "optional": True, "ingesting": True}}

    assert _component_has_data(component, meta) is True


# ---------------------------------------------------------------------------
# _component_has_data — an optional genomic-tracks collection
# ---------------------------------------------------------------------------

_TRACKS_DC_ID = "646b0f3c1e4a2d7f8e5b8cc7"


class _DeltaTables:
    """Stand-in for the deltatables collection: answers one lookup, with or without a record."""

    def __init__(self, record):
        self._record = record

    def find_one(self, _query):
        return self._record


def _tracks_component():
    return {"data_collection_tag": "tracks", "dc_id": _TRACKS_DC_ID, "component_type": "jbrowse"}


def test_an_optional_tracks_collection_without_a_table_hides_the_genome_browser(monkeypatch):
    import depictio.api.v1.db as db

    monkeypatch.setattr(db, "deltatables_collection", _DeltaTables(None))
    meta = {"tracks": {"type": "genomic_tracks", "optional": True, "ingesting": False}}

    assert _component_has_data(_tracks_component(), meta) is False


def test_an_optional_tracks_collection_with_a_table_keeps_the_genome_browser(monkeypatch):
    import depictio.api.v1.db as db

    monkeypatch.setattr(db, "deltatables_collection", _DeltaTables({"_id": "manifest"}))
    meta = {"tracks": {"type": "genomic_tracks", "optional": True, "ingesting": False}}

    assert _component_has_data(_tracks_component(), meta) is True


def test_a_required_tracks_collection_is_kept_so_the_gap_stays_visible(monkeypatch):
    import depictio.api.v1.db as db

    monkeypatch.setattr(db, "deltatables_collection", _DeltaTables(None))
    meta = {"tracks": {"type": "genomic_tracks", "optional": False, "ingesting": False}}

    assert _component_has_data(_tracks_component(), meta) is True


# ---------------------------------------------------------------------------
# _component_has_data — a collection the project does not hold at all
# ---------------------------------------------------------------------------


def test_a_tag_absent_from_a_populated_project_hides_the_component():
    # A seed dashboard keeps its genome browser (`tracks`, static dc_id) although the
    # project never got that collection: the id is set, the tag is not among the
    # project's collections.
    meta = {"variants_long": {"type": "table", "optional": False, "ingesting": False}}

    assert _component_has_data(_tracks_component(), meta) is False


def test_a_present_non_optional_collection_stays_visible_whatever_its_siblings():
    meta = {
        "variants_long": {"type": "table", "optional": False, "ingesting": False},
        "tracks": {"type": "genomic_tracks", "optional": False, "ingesting": False},
    }

    assert _component_has_data(_tracks_component(), meta) is True


def test_an_empty_dc_meta_drops_nothing():
    # Project unknown or without collections (e.g. the ampliseq-base shell project):
    # the map says nothing, so nothing is hidden on its account.
    assert _component_has_data(_tracks_component(), {}) is True
