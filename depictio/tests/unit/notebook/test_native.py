"""Advanced visualisations drawn in the document from their data (``depictio.notebook.native``).

The seeded tiles that are not Plotly in the app are drawn here through a fake API
that answers from the seeds' own TSVs, exactly as the client asks the real one.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import httpx
import polars as pl
import pytest
import yaml

from depictio.api.v1.services.notebook_export.classify import classify
from depictio.notebook import DepictioClient, native
from depictio.notebook.components import component_for
from depictio.notebook.native import pedigree, phylo, protein

REPO = Path(__file__).resolve().parents[4]
SHOWCASE = REPO / "depictio" / "projects" / "init" / "advanced_viz_showcase"
# The Strand-seq example: its `strandseq` tile draws from the bins table here.
TRACKS = REPO / "depictio" / "projects" / "init" / "genome_tracks_examples"
AMPLISEQ = REPO / "depictio" / "projects" / "nf-core" / "ampliseq" / "2.18.0"
# ampliseq's static ids (db_init_reference_datasets.STATIC_IDS) for the phylogeny tiles.
AMPLISEQ_FILES = {
    "646b0f3c1e4a2d7f8e5b8cdb": AMPLISEQ / "qiime2" / "phylogenetic_tree" / "tree.nwk",
    "646b0f3c1e4a2d7f8e5b8cdc": AMPLISEQ / "phylogenetic_tree_metadata_canonical.tsv",
    "646b0f3c1e4a2d7f8e5b8ca9": AMPLISEQ / "taxonomy_rel_abundance.tsv",
    "646b0f3c1e4a2d7f8e5b8caa": AMPLISEQ / "ancombc_results.tsv",
}


def _strip(o):
    if isinstance(o, dict):
        if set(o) == {"$oid"}:
            return o["$oid"]
        return {k: _strip(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_strip(v) for v in o]
    return o


def _files() -> dict[str, tuple[Path, str]]:
    out: dict[str, tuple[Path, str]] = {}
    for project in (SHOWCASE, TRACKS):
        cfg = yaml.safe_load((project / "project.yaml").read_text())
        for wf in cfg["workflows"]:
            for dc in wf["data_collections"]:
                c = dc.get("config") or {}
                fn = ((c.get("scan") or {}).get("scan_parameters") or {}).get("filename")
                if not fn:
                    continue
                # A project keeps its files under data/, in folders or flat.
                found = next((project / "data").rglob(Path(fn).name), None)
                if found is not None:
                    out[str(dc["id"])] = (found, str(c["type"]).lower())
    for dc_id, path in AMPLISEQ_FILES.items():
        out[dc_id] = (path, "table")
    return out


FILES = _files()


class SeedApi:
    """``/advanced_viz/data``, newick and indexed files, from the seeds' files."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        # What `/dashboards/get/<id>` answers: the colours a tab draws in.
        self.dashboard: dict = {}

    def frame(self, dc_id: str) -> pl.DataFrame:
        return pl.read_csv(
            FILES[dc_id][0], separator="\t", infer_schema_length=10000, null_values=["", "NA"]
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.calls.append((path, body))
        if path.endswith("/advanced_viz/data"):
            assert body["wf_id"] and body["columns"], body
            df = self.frame(str(body["dc_id"]))
            for f in body.get("filter_metadata") or []:
                col, val = f.get("column_name"), f.get("value")
                if col in df.columns and isinstance(val, list) and val:
                    df = df.filter(pl.col(col).cast(pl.Utf8).is_in([str(v) for v in val]))
            df = df.select([c for c in body["columns"] if c in df.columns])
            return httpx.Response(200, json={"rows": df.to_dict(as_series=False)})
        if path.endswith("/newick"):
            dc_id = path.split("/")[-2]
            return httpx.Response(200, text=FILES[dc_id][0].read_text())
        if "/files/indexed/" in path:
            dc_id = path.rsplit("/", 1)[-1]
            p = FILES[dc_id][0]
            entry = {"sample": p.name.split(".")[0], "name": p.name, "url": f"/raw/{dc_id}"}
            return httpx.Response(200, json={"files": [entry]})
        if path.startswith("/raw/"):
            return httpx.Response(200, text=FILES[path.rsplit("/", 1)[-1]][0].read_text())
        if "/deltatables/specs/" in path:
            df = self.frame(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json=[{"name": c} for c in df.columns])
        if "/dashboards/get/" in path:
            return httpx.Response(200, json=self.dashboard)
        if "/component_figure/" in path:
            png = "data:image/png;base64,iVBORw0KGgo="
            return httpx.Response(200, json={"status": "ready", "image": png})
        return httpx.Response(404, json={"detail": path})


@pytest.fixture
def api():
    return SeedApi()


@pytest.fixture
def client(api):
    return DepictioClient("http://depictio.test", "t", transport=httpx.MockTransport(api))


@pytest.fixture(autouse=True)
def _fresh():
    native.use_native(True)
    protein._3DMOL["emitted"] = False
    yield
    native.use_native(True)


def _seed_tiles() -> list[tuple[str, dict]]:
    tiles = []
    for path in (
        sorted(SHOWCASE.glob(".db_seeds/*.json"))
        + sorted(TRACKS.glob(".db_seeds/*.json"))
        + sorted(AMPLISEQ.glob(".db_seeds/*.json"))
    ):
        doc = _strip(json.loads(path.read_text()))
        for meta in doc.get("stored_metadata") or []:
            if meta.get("component_type") == "advanced_viz" and classify(meta).native:
                tiles.append((f"{path.stem}:{meta.get('title')}", meta))
    return tiles


SEED_TILES = _seed_tiles()


def test_the_seeds_hold_every_kind_the_document_draws():
    keys = {native.renderer_key(m) for _, m in SEED_TILES}
    assert keys == set(native.registered())


@pytest.mark.parametrize("meta", [m for _, m in SEED_TILES], ids=[i for i, _ in SEED_TILES])
def test_every_seeded_tile_is_drawn_here_from_its_data(client, api, meta):
    comp = component_for(client, "dash", meta, {"filters": []})
    bundle = comp._repr_mimebundle_()
    assert comp.native_error is None, comp.native_error
    assert 'class="dpx-tile dpx-native"' in bundle["text/html"]
    # From the data the renderer reads, never the server's browser.
    assert not any("/component_figure/" in p for p, _ in api.calls)
    if classify(meta).output == "interactive" and native.renderer_key(meta) != "molecule_3d":
        assert comp.figure is not None and len(comp.figure.data) > 0


def test_a_renderer_that_fails_falls_back_on_the_snapshot(client, api, monkeypatch):
    meta = next(m for _, m in SEED_TILES if m["viz_kind"] == "pedigree")

    def boom(tile):
        raise RuntimeError("the pedigree has a loop")

    renderer = native.registered()["pedigree"]
    monkeypatch.setitem(
        native._RENDERERS,
        "pedigree",
        native.NativeRenderer(**{**renderer.__dict__, "render": boom}),
    )
    comp = component_for(client, "dash", meta, {"filters": []})
    html = comp._repr_mimebundle_()["text/html"]
    assert "dpx-snapshot" in html and "the pedigree has a loop" in html
    assert comp.native_error == "the pedigree has a loop"


def test_native_drawing_can_be_turned_off(client, api):
    native.use_native(False)
    meta = next(m for _, m in SEED_TILES if m["viz_kind"] == "pedigree")
    html = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()["text/html"]
    assert "dpx-snapshot" in html


def test_the_state_filters_reach_every_fetch(client, api):
    meta = next(m for _, m in SEED_TILES if m["viz_kind"] == "allele_grid")
    flt = {
        "index": "f",
        "column_name": "sample_id",
        "value": ["DONOR_01"],
        "metadata": {"dc_id": meta["dc_id"]},
    }
    html = component_for(client, "dash", meta, {"filters": [flt]})._repr_mimebundle_()["text/html"]
    assert "DONOR_01" in html and "DONOR_02" not in html
    sent = [b for p, b in api.calls if p.endswith("/advanced_viz/data")]
    assert sent and all(flt in b["filter_metadata"] for b in sent)


def test_a_record_card_with_no_pick_lists_the_records_it_picks_from(client):
    meta = next(
        m
        for _, m in SEED_TILES
        if m["viz_kind"] == "record_card" and not m["config"].get("default_record")
    )
    html = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()["text/html"]
    assert "No record was picked" in html and "<table" in html


def test_a_record_card_with_no_pick_prints_a_typst_table_in_the_pdf(client, monkeypatch):
    """The PDF reads markdown, not the tile's HTML stripped to one run-on line."""
    from depictio.notebook import components

    monkeypatch.setenv(components.STATIC_FIGURES_ENV, "1")
    meta = next(
        m
        for _, m in SEED_TILES
        if m["viz_kind"] == "record_card" and not m["config"].get("default_record")
    )
    bundle = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()
    md = bundle[components.MARKDOWN_MIME]
    assert md.count("#dpx-table(") == 1 and "```{=typst}" in md
    assert "No record was picked when this was exported." in md
    assert "interactive in the [live dashboard](<" in md
    assert " ." not in md and meta["title"] not in md
    # a few key fields, not every column of the data collection
    header = md.split("header: (", 1)[1].split(",)", 1)[0]
    assert header.count('"') // 2 <= 7
    # off the PDF render, the HTML report has no markdown output
    monkeypatch.delenv(components.STATIC_FIGURES_ENV)
    plain = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()
    assert components.MARKDOWN_MIME not in plain and "<table" in plain["text/html"]


def test_a_record_card_follows_the_pick_in_the_state(client):
    meta = next(m for _, m in SEED_TILES if m["config"].get("default_record") == "GENE072")
    pick = {
        "index": "scatter",
        "source": "scatter_selection",
        "column_name": "feature_id",
        "value": ["GENE005"],
        "metadata": {"dc_id": meta["dc_id"]},
    }
    html = component_for(client, "dash", meta, {"filters": [pick]})._repr_mimebundle_()["text/html"]
    assert "GENE005" in html and "GENE072" not in html
    default = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()["text/html"]
    assert "GENE072" in default and "the default record" in default


def test_a_record_card_with_a_pick_prints_a_typst_table_per_block_in_the_pdf(client, monkeypatch):
    """A picked (or default) record is markdown in the PDF, not HTML flattened to one line."""
    from depictio.notebook import components

    monkeypatch.setenv(components.STATIC_FIGURES_ENV, "1")
    meta = next(m for _, m in SEED_TILES if m["config"].get("default_record") == "GENE072")
    bundle = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()
    md = bundle[components.MARKDOWN_MIME]
    assert "```{=typst}" in md and "#table(" in md
    assert "GENE072" in md and "the default record" in md
    monkeypatch.delenv(components.STATIC_FIGURES_ENV)
    plain = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()
    assert components.MARKDOWN_MIME not in plain and "GENE072" in plain["text/html"]


def test_a_ranked_table_prints_a_typst_table_in_the_pdf(client, monkeypatch):
    """Not the tile's HTML flattened to one line of text."""
    from depictio.notebook import components

    metas = [m for _, m in SEED_TILES if m["viz_kind"] == "ranked_table"]
    if not metas:
        pytest.skip("no ranked_table in the seed dashboards")
    monkeypatch.setenv(components.STATIC_FIGURES_ENV, "1")
    bundle = component_for(client, "dash", metas[0], {"filters": []})._repr_mimebundle_()
    md = bundle[components.MARKDOWN_MIME]
    assert "```{=typst}" in md and "#dpx-table(" in md
    monkeypatch.delenv(components.STATIC_FIGURES_ENV)
    plain = component_for(client, "dash", metas[0], {"filters": []})._repr_mimebundle_()
    assert components.MARKDOWN_MIME not in plain


def test_a_ranked_table_whose_headers_repeat_still_prints_in_the_pdf(client, monkeypatch):
    """A column listed again, or named like the title or "#", is its own typst column."""
    from depictio.notebook import components
    from depictio.notebook.native import Tile

    rows = pl.DataFrame(
        {"gene": ["A", "B", "C"], "score": [3.0, 2.0, 1.0], "note": ["x", "y", "z"]}
    )
    monkeypatch.setattr(Tile, "rows", lambda self, columns, **kw: rows)
    meta = {
        "index": "rank-direct",
        "component_type": "advanced_viz",
        "viz_kind": "ranked_table",
        "title": "Ranked",
        "dc_id": "646b0f3c1e4a2d7f8e5b8f71",
        "wf_id": "646b0f3c1e4a2d7f8e5b8d01",
        "config": {
            "viz_kind": "ranked_table",
            "title_col": "gene",
            "score_col": "score",
            "labels": {"gene": "Gene"},
            "columns": [
                {"column": "gene", "label": "Gene"},  # the title column again
                {"column": "score", "label": "Gene"},  # same label, other column
                {"column": "note", "label": "#"},  # named like the rank column
                {"column": "note", "label": "#"},
            ],
            "top_n": 10,
        },
    }
    monkeypatch.setenv(components.STATIC_FIGURES_ENV, "1")
    comp = component_for(client, "dash", meta, {"filters": []})
    bundle = comp._repr_mimebundle_()
    assert comp.native_error is None, comp.native_error
    md = bundle[components.MARKDOWN_MIME]
    assert "#dpx-table(" in md
    for head in ("Gene (2)", "Gene (3)", "# (2)", "# (3)"):
        assert head in md, head


def _residue_halves(entity=None, lo=40, hi=60):
    """The pair a protein tile emits (``residueRangeFilters``), as the state holds it."""
    out = []
    if entity is not None:
        out.append(
            {
                "index": "t1",
                "value": [entity],
                "source": "residue_selection",
                "column_name": "gene",
                "interactive_component_type": "MultiSelect",
            }
        )
    out.append(
        {
            "index": "t1::res",
            "value": [lo, hi],
            "source": "residue_selection",
            "column_name": "position",
            "interactive_component_type": "RangeSlider",
        }
    )
    return out


def test_the_residue_range_is_read_from_the_filters_by_column_name():
    rng = protein.residue_range(_residue_halves("TP53"), "gene", "position")
    assert rng == {"entity": "TP53", "start": 40, "end": 60}
    # a range from any source (a sidebar slider) counts; the narrowest wins
    slider = {"index": "s", "value": [50, 80], "column_name": "position"}
    assert protein.residue_range([*_residue_halves(), slider], None, "position") == {
        "entity": None,
        "start": 50,
        "end": 60,
    }
    # nothing set, an empty intersection, several entities: nowhere to look
    assert protein.residue_range([], "gene", "position") is None
    assert protein.residue_range([*_residue_halves(lo=1, hi=5), slider], None, "position") is None
    several = {"index": "g", "value": ["A", "B"], "column_name": "gene"}
    assert protein.residue_range([several, *_residue_halves()], "gene", "position") is None


def test_the_structure_rings_and_frames_the_residues_the_state_selects(client):
    pytest.importorskip("py3Dmol")
    meta = next(m for _, m in SEED_TILES if m["viz_kind"] == "molecule_3d")
    cfg = meta["config"]
    pos = cfg["position_col"]
    halves = _residue_halves()
    halves[-1]["column_name"] = pos
    comp = component_for(client, "dash", meta, {"filters": halves})
    html = comp._repr_mimebundle_()["text/html"]
    assert "residues 40–60" in html
    # ringed (red sticks) and framed on the range, not on the whole model
    assert html.count("40-60") >= 2
    plain = component_for(client, "dash", meta, {"filters": []})._repr_mimebundle_()["text/html"]
    assert "residues 40–60" not in plain


def _structure(meta, cfg_update=None):
    """A copy of the seeded 3D tile, its config overridden."""
    import copy

    out = copy.deepcopy(meta)
    out["config"].update(cfg_update or {})
    return out


def _structure_html(client, meta, filters):
    return component_for(client, "dash", meta, {"filters": filters})._repr_mimebundle_()[
        "text/html"
    ]


def _range_state(meta, index=None):
    halves = _residue_halves(lo=40, hi=60)
    halves[-1]["column_name"] = meta["config"]["position_col"]
    if index is not None:
        halves[-1]["index"] = f"{index}::res"
    return halves


def test_a_structure_that_does_not_follow_ignores_the_pick_of_another_tile(client):
    pytest.importorskip("py3Dmol")
    base = next(m for _, m in SEED_TILES if m["viz_kind"] == "molecule_3d")
    meta = _structure(base, {"follow_selection": False})
    html = _structure_html(client, meta, _range_state(meta, "another-tile"))
    assert "40-60" not in html and "residues 40–60" not in html
    # its own pick is always drawn (ringed), but the camera stays on the whole model
    own = _structure_html(client, meta, _range_state(meta, meta["index"]))
    assert "residues 40–60" in own and own.count("40-60") == 1
    # following, another tile's pick is ringed and framed
    follows = _structure(base, {"follow_selection": True})
    assert (
        _structure_html(client, follows, _range_state(follows, "another-tile")).count("40-60") >= 2
    )


def test_a_structure_without_highlight_site_frames_the_range_but_draws_no_ring(client):
    pytest.importorskip("py3Dmol")
    base = next(m for _, m in SEED_TILES if m["viz_kind"] == "molecule_3d")
    meta = _structure(base, {"highlight_site": False, "follow_selection": True})
    html = _structure_html(client, meta, _range_state(meta, "another-tile"))
    assert html.count("40-60") == 1  # the zoom only, no red sticks on it


def test_the_ring_stays_on_the_chain_a_pick_names(client):
    pytest.importorskip("py3Dmol")
    base = next(m for _, m in SEED_TILES if m["viz_kind"] == "molecule_3d")
    meta = _structure(base, {"chain_col": "chain"})
    state = _range_state(meta, "another-tile")
    plain = _structure_html(client, meta, state)
    assert '{"resi": "40-60"}' in plain
    chain = {
        "index": "c",
        "value": ["A"],
        "source": "residue_selection",
        "column_name": "chain",
        "metadata": {"dc_id": meta["dc_id"]},
    }
    named = _structure_html(client, meta, [*state, chain])
    # chain A exists in the seeded structure; a chain it does not hold is ignored
    ghost = _structure_html(client, meta, [*state, {**chain, "value": ["Z"]}])
    assert '{"resi": "40-60", "chain": "A"}' in named
    assert '{"resi": "40-60"}' in ghost and '"chain": "Z"' not in ghost


def test_the_chain_of_a_pick_is_read_only_when_the_structure_has_it():
    ca = [{"chain": "A"}, {"chain": "B"}]
    flt = {"column_name": "chain", "value": ["B"]}
    assert protein._picked_chain([flt], "chain", ca) == "B"
    assert protein._picked_chain([{**flt, "value": ["Z"]}], "chain", ca) is None
    assert protein._picked_chain([{**flt, "value": ["A", "B"]}], "chain", ca) is None
    assert protein._picked_chain([{**flt, "column_name": "gene"}], "chain", ca) is None


def test_a_structure_without_py3dmol_is_its_backbone_in_plotly(client, monkeypatch):
    monkeypatch.setattr(protein, "_has_py3dmol", lambda: False)
    meta = next(m for _, m in SEED_TILES if m["viz_kind"] == "molecule_3d")
    comp = component_for(client, "dash", meta, {"filters": []})
    comp._repr_mimebundle_()
    assert comp.figure.data[0].type == "scatter3d"


def test_3dmol_is_inlined_once_per_document(client):
    pytest.importorskip("py3Dmol")
    metas = [m for _, m in SEED_TILES if m["viz_kind"] == "molecule_3d"][:2]
    first, second = (
        component_for(client, "dash", m, {"filters": []})._repr_mimebundle_()["text/html"]
        for m in metas
    )
    assert "$3Dmolpromise=Promise.resolve()" in first and "3dmol.org" not in first.lower()[:2000]
    assert "$3Dmolpromise=Promise.resolve()" not in second
    assert len(second) < len(first) / 3


# ---------------------------------------------------------------------------
# The pieces
# ---------------------------------------------------------------------------


def test_logo_heights_follow_hmmlogo():
    emissions = {"A": 0.7, "C": 0.1, "D": 0.1, "E": 0.1}
    bg = protein._background()
    re_k = sum(p * math.log2(p / bg[a]) for a, p in emissions.items())
    heights, info = protein.column_heights(emissions, "relent_abovebg")
    assert info == pytest.approx(re_k)
    # The whole stack is redistributed over the letters above background.
    assert sum(heights.values()) == pytest.approx(re_k)
    assert heights["D"] == pytest.approx(re_k * 0.1 / (0.7 + 0.1 + 0.1 + 0.1))
    probs, mass = protein.column_heights(emissions, "probability")
    assert probs == emissions and mass == pytest.approx(1.0)


def test_pae_reads_alphafold_json_and_matrices():
    assert protein.parse_pae('[{"predicted_aligned_error": [[0, 1], [2, 0]]}]') == [[0, 1], [2, 0]]
    assert protein.parse_pae("0\t1.5\n2\t0\n") == [[0, 1.5], [2, 0]]
    triples = {"residue1": [1, 1, 2, 2], "residue2": [1, 2, 1, 2], "distance": [0, 3, 4, 0]}
    assert protein.parse_pae(json.dumps(triples)) == [[0, 3], [4, 0]]


def test_pedigree_generations_and_married_in_founders():
    people = [
        {"id": "gf", "father": None, "mother": None},
        {"id": "gm", "father": None, "mother": None},
        {"id": "dad", "father": "gf", "mother": "gm"},
        {"id": "mum", "father": None, "mother": None},
        {"id": "kid", "father": "dad", "mother": "mum"},
    ]
    slots, widths = pedigree.layout_family(people)
    assert {i: g for i, (g, _) in slots.items()} == {"gf": 0, "gm": 0, "dad": 1, "mum": 1, "kid": 2}
    # A couple stands side by side.
    assert abs(slots["dad"][1] - slots["mum"][1]) == 1
    assert widths == {0: 2, 1: 2, 2: 1}


def test_lineages_sit_at_their_core_clades():
    tree = phylo.parse_newick("((a:1,b:1)x:1,((c:1,d:1):1,e:1):1);")
    groups = {"a": "P1", "b": "P1", "c": "P2", "d": "P2", "e": "P1"}
    cores = phylo.core_clades(tree, groups)
    assert cores["P1"][1] == 2 and cores["P2"][1] == 2
    summary = phylo.induced(tree, {cores[g][0]: g for g in cores})
    assert sorted(n.name for n in phylo._leaves(summary)) == ["P1", "P2"]
    assert phylo.format_share(0.0996) == "10%" and phylo.format_share(0.0004) == "<0.1%"


def test_the_tree_of_life_wears_the_dashboards_kingdom_colours(client, api):
    """A tree of life coloured by Kingdom: the tips take the colours the dashboard
    pins for Kingdom (inherited from the main tab and laid over by the tab's own),
    not the palette's next hues. The ampliseq overview colours by phylum now, so
    the tile is set to Kingdom here."""
    seed = next(m for _, m in SEED_TILES if m.get("index") == "ov-tree")
    meta = {**seed, "config": {**seed["config"], "color_col": "Kingdom"}}
    api.dashboard = {
        "inherited_category_colors": {"Kingdom": {"Archaea": "#111111", "Bacteria": "#222222"}},
        "category_colors": {"Kingdom": {"Bacteria": "#1098ad"}},
    }
    comp = component_for(client, "dash", meta, {"filters": []})
    fig = comp.figure
    assert comp.native_error is None, comp.native_error
    colours = {
        c
        for trace in fig.data
        for c in (
            trace.marker.color
            if trace.marker is not None and isinstance(trace.marker.color, (list, tuple))
            else []
        )
    }
    assert "#1098ad" in colours  # Bacteria: the tab's own pin wins
    assert "#222222" not in colours  # ...over the main tab's


def test_the_tree_of_lifes_group_strip_wears_the_group_colours(client, api):
    meta = next(m for _, m in SEED_TILES if m.get("index") == "ov-tree")
    split_col = meta["config"].get("abundance_split_col")
    assert split_col and "{" not in split_col
    api.dashboard = {"category_colors": {split_col: {"Soil": "#e24a33"}}}
    comp = component_for(client, "dash", meta, {"filters": []})
    strip = {
        t.marker.color
        for t in comp.figure.data
        if t.marker is not None and isinstance(t.marker.color, str)
    }
    assert "#e24a33" in strip


def test_the_tree_of_lifes_tip_dot_name_and_strip_do_not_overlap(client, api):
    """Dot, then name and share, then the strip in its own column: the name
    starts past the dot's radius, the strip past the longest name, and the
    rotated headers fit the margins (a pixel rule, whatever the tree's depth)."""
    meta = next(m for _, m in SEED_TILES if m.get("index") == "ov-tree")
    fig = component_for(client, "dash", meta, {"filters": []}).figure
    tips = next(
        t for t in fig.data if t.marker.size is not None and len(set(t.x)) == 1 and len(t.y) > 1
    )
    tip_x = tips.x[0]
    notes = [a for a in fig.layout.annotations if a.textangle in (None, 0)]
    assert notes and len(notes) == len(tips.y)
    ends = []
    for a, size in zip(sorted(notes, key=lambda a: a.y), tips.marker.size, strict=True):
        assert a.xanchor == "left" and a.xshift >= size / 2 + 4
        plain = re.sub(r"<[^>]+>", "", a.text)
        ends.append(a.xshift + phylo.text_px(plain, phylo.LABEL_FONT, bold=True))
    strip = sorted({t.x[0] for t in fig.data if t.marker.opacity == 0.85})
    assert len(strip) >= 2
    # the first strip dot's left edge is past the longest label
    assert strip[0] - tip_x - phylo.STRIP_MAX / 2 > max(ends)
    assert all(b - a >= phylo.STRIP_MAX for a, b in zip(strip, strip[1:], strict=False))
    heads = [a for a in fig.layout.annotations if a.textangle]
    assert heads and fig.layout.margin.t > 0 and fig.layout.margin.r > 0


def test_tip_geometry_keeps_the_strip_past_the_longest_label_at_any_width():
    labels = [("Pseudomonadota", "40%"), ("Nitrospirota", "2.7%")]
    for width in (320, 480, 720, 1000):
        geo = phylo.tip_geometry(labels, [30, 12], ["Soil", "Sediment"], 4, width)
        label_end = max(
            geo["label_shift"][i] + phylo.text_px(g + "  " + p, phylo.LABEL_FONT, bold=True)
            for i, (g, p) in enumerate(labels)
        )
        assert geo["label_shift"][0] > 15 and geo["label_shift"][1] > 6
        assert geo["strip_x"][0] - geo["tip_x"] > label_end
        assert geo["strip_x"][1] - geo["strip_x"][0] >= phylo.STRIP_MAX


def test_pinned_colours_win_and_the_rest_keep_the_palette():
    from depictio.notebook.native.layout import category_colors

    out = category_colors(["b", "a", "c"], pinned={"b": "#123456"})
    assert out["b"] == "#123456"
    assert out["a"] != out["c"] and "#123456" not in (out["a"], out["c"])
