"""Ids never reach a report: known ones become names, the rest are dropped."""

from depictio.api.v1.agents.report_text import humanise_ids

NAMES = {
    "be9a4635e64aa2a3": "Driver catalog",
    "6af5d64597aa65c80596a384": "driver_catalog",
}


def test_known_ids_become_names():
    text = "The card be9a4635e64aa2a3 reads collection 6af5d64597aa65c80596a384."
    assert humanise_ids(text, NAMES) == "The card Driver catalog reads collection driver_catalog."


def test_labels_and_quotes_go_with_the_id():
    assert humanise_ids("Card (index `be9a4635e64aa2a3`) is high.", NAMES) == (
        "Card (Driver catalog) is high."
    )


def test_unknown_ids_are_dropped_with_their_label():
    text = (
        "See call_id: 363757684b7b48cc895a58a0dc778e0a and f_28a7ebd7a2 "
        "(thread 6af5ff63b2f49a4b6676f869) or 123e4567-e89b-12d3-a456-426614174000."
    )
    out = humanise_ids(text, NAMES)
    for fragment in ("3637", "f_28a7", "6af5ff", "123e4567"):
        assert fragment not in out
    assert "  " not in out and "()" not in out and " ." not in out


def test_ordinary_text_is_left_alone():
    text = "TP53 and 2024 samples; abcdefabcdefabcd is a word; 0.5 USD."
    assert humanise_ids(text, NAMES) == text


def test_sixteen_hex_inside_a_longer_id_is_not_split():
    out = humanise_ids("x 363757684b7b48cc895a58a0dc778e0a y", {"363757684b7b48cc": "WRONG"})
    assert "WRONG" not in out
