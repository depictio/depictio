"""A prompt-sized digest of ``depictio/projects/nf-core/RULES.md`` for a generator."""

from __future__ import annotations

MAX_SPEC_CHARS = 2500

_SPEC = """\
# Dashboard authoring rules

Grid: 8 columns, `layout: {x, y, w, h}`; y is section-relative. Never `fit: fixed`.

## Overview (main tab, `main_tab_name: Overview`)
1. Hero: one text w8 h1 (title, one sentence, `[Run parameters](params:)`).
2. Key figures (`card_variant: headline`): 4 cards, each w2 h2 with `caption`, `link: tab:<Tab>`, `description`.
3. Findings: one text w8 (`surface: card`) with live `values:` (3-4 rows: value, claim, tab link), then 4 figures as 2 rows of w4 + w4.
4. How to read: one text, a `###` per tab group, a `-` list of bare `[Tab](tab:Tab)` links.
Declare `category_colors` here once (group column: `"{GROUP_COL}": auto`); child tabs inherit.

## Child tab
- `subtitle` of at most 12 words (the question it answers), `tab_group`, own `tab_icon_color`.
- One unsectioned intro text (w8, 4 to 6 short sentences in two paragraphs): question, method, each open section by name, how to read, what to check first.
- First section `<Topic> at a glance` (icon `mdi:counter`): 4 cards w2 h2 (up to two rows) or 2 cards w4 h2, never 3, never a lone stretched card; every card of the tab sits there, none between figures. Each card has its own icon, a distinct named `icon_color` (the first the tab hue), a secondary chosen by its aggregation (median: box_plot; count: composition; min/max: threshold), a `caption` and a `description`.
- Every other section open; tables go last in a collapsed gray `<Topic> tables` section.
- Section `description`: one sentence, at most 90 characters. No intro text tile in a section.

## Heights (minimum `h`)
card 2, table 6 (w8), figure 4, advanced viz 5 (w3 to w8), MultiQC panel 4, highlight 4, jbrowse 9, text per body length.

## Colours
Sections and figures with no data colour take the tab hue. Group colours come from `category_colors`; no per-figure colour maps, no hardcoded hex.

## Figure descriptions
Lead (a question, then what each mark is), `How to read:`, `Lines and annotations:` (each mark with value and source, or \"no cut-off is drawn\"), `Source:`, `Note:` only if needed. Highlights need a `caption`.

## Prose
No em dashes (use " – " between claim and context). At most 3 sentences per paragraph. Value names: lowercase snake case, at most 12 characters. No dataset values (sample names, genes) in text. Block markdown uses `body: |`, plain prose `body: >`.
"""


def prompt_spec() -> str:
    """Compact markdown digest of the dashboard rules, at most 2500 characters."""
    return _SPEC.strip()
