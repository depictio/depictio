"""The colours an ampliseq import gives the habitats, the kingdoms and the phyla.

The template declares `category_colors` once, on the main tab; the import turns
its `auto` entries into one colour per value of the run's data
(`_resolve_auto_category_colors`). Two things are pinned here, for both shipped
versions of the template:

- the habitats take the palette's own colours (the ones the showcases show), so a
  group is never one of the two greens a darker-twin fallback used to give it;
- no two columns draw the same colour: a composition bar split by habitat and
  stacked by phylum, or a sunburst from kingdom to phylum, never reads a colour
  as two things.

The column reads (Delta tables) are replaced by the values below; the components
are the ones the shipped seeds hold, which decide which columns meet.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

# The CLI-only install has no API stack: skip the module there, like the other
# tests that read the dashboard routes.
pytest.importorskip("fastapi")
dash_routes = importlib.import_module("depictio.api.v1.endpoints.dashboards_endpoints.routes")

AMPLISEQ = Path(__file__).resolve().parents[2] / "projects" / "nf-core" / "ampliseq"
VERSIONS = ("2.18.0", "3.1.0")

DATA = {
    "Kingdom": ["Bacteria", "Archaea", "Eukaryota"],
    # Largest first: what `auto:rel_abundance` hands the palette to.
    "Phylum": [
        "Pseudomonadota",
        "Acidobacteriota",
        "Bacteroidota",
        "Desulfobacterota",
        "Verrucomicrobiota",
        "Actinomycetota",
        "Chloroflexota",
        "Nitrospirota",
        "Thermoproteota",
        "Unclassified",
    ],
    "habitat": ["Groundwater", "Riverwater", "Sediment", "Soil"],
    "site": ["Lake", "River"],
}

HABITAT_COLOURS = {
    "Groundwater": "#F68B33",
    "Riverwater": "#37ADA1",
    "Sediment": "#F288C0",
    "Soil": "#6495ED",
}


def _template_colours(version: str, group: str = "habitat") -> dict:
    base = yaml.safe_load((AMPLISEQ / version / "dashboards" / "base.yaml").read_text())
    spec = base["main_dashboard"]["category_colors"]
    return json.loads(json.dumps(spec).replace("{GROUP_COL}", group))


def _seed_components(version: str, group: str = "habitat") -> list[dict]:
    components: list[dict] = []
    for seed in sorted((AMPLISEQ / version / ".db_seeds").glob("dashboard_*.json")):
        text = seed.read_text().replace('"habitat"', json.dumps(group))
        components += json.loads(text).get("stored_metadata") or []
    return components


def _resolve(
    version: str, previous: dict | None = None, group: str = "habitat"
) -> dict[str, dict[str, str]]:
    probe = {"category_colors": _template_colours(version, group), "stored_metadata": []}
    with (
        patch.object(dash_routes, "_category_column_dc", return_value="dc"),
        patch.object(
            dash_routes, "_ranked_column_values", side_effect=lambda dc, col, by: DATA[col]
        ),
        patch.object(dash_routes, "_distinct_column_values", side_effect=lambda dc, col: DATA[col]),
    ):
        dash_routes._resolve_auto_category_colors(
            probe, "project", previous, components=_seed_components(version, group)
        )
    return probe["category_colors"]


def _drawn(colours: dict[str, dict[str, str]]) -> list[tuple[str, str]]:
    """`(column.value, colour)` for what the dashboard draws: greys of Other / Unclassified aside."""
    return [
        (f"{column}.{value}", colour.lower())
        for column, mapping in colours.items()
        for value, colour in mapping.items()
        if value not in ("Other", "Unclassified")
        and (column != "Phylum" or value in DATA["Phylum"][:8])
    ]


@pytest.mark.parametrize("version", VERSIONS)
def test_the_group_column_resolves_first(version: str) -> None:
    """Its pins are what Kingdom and Phylum avoid, so it leads the mapping."""
    assert list(_template_colours(version))[0] == "habitat"


@pytest.mark.parametrize("version", VERSIONS)
def test_habitats_take_the_palette_colours(version: str) -> None:
    assert _resolve(version)["habitat"] == HABITAT_COLOURS


@pytest.mark.parametrize("version", VERSIONS)
def test_a_reimport_replaces_the_habitat_colours_an_earlier_import_gave(version: str) -> None:
    """The pins win over the colours the dashboard being replaced carried."""
    earlier = {
        "habitat": {
            "Groundwater": "#3A9530",
            "Riverwater": "#007A70",
            "Sediment": "#BB578E",
            "Soil": "#3664B7",
        }
    }
    assert _resolve(version, earlier)["habitat"] == HABITAT_COLOURS


@pytest.mark.parametrize("version", VERSIONS)
def test_no_colour_is_drawn_for_two_values_of_two_columns(version: str) -> None:
    drawn = _drawn(_resolve(version))
    assert len(drawn) == 3 + 8 + 4
    by_colour: dict[str, list[str]] = {}
    for name, colour in drawn:
        by_colour.setdefault(colour, []).append(name)
    assert {c: names for c, names in by_colour.items() if len(names) > 1} == {}


@pytest.mark.parametrize("version", VERSIONS)
def test_a_phylum_does_not_take_a_habitat_or_kingdom_colour(version: str) -> None:
    colours = _resolve(version)
    taken = {c.lower() for column in ("habitat", "Kingdom") for c in colours[column].values()}
    phyla = {c.lower() for v, c in colours["Phylum"].items() if v in DATA["Phylum"][:8]}
    assert phyla.isdisjoint(taken)


@pytest.mark.parametrize("version", VERSIONS)
def test_another_group_column_is_coloured_from_what_is_left(version: str) -> None:
    """A run grouped by another column still gets its values coloured, none a phylum's."""
    colours = _resolve(version, group="site")
    assert set(colours["site"]) >= {"Lake", "River"}
    taken = {
        c.lower()
        for column in ("Kingdom", "Phylum")
        for v, c in colours[column].items()
        if v not in ("Other", "Unclassified")
    }
    assert not taken & {c.lower() for v, c in colours["site"].items() if v in DATA["site"]}
