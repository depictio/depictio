"""GROUP_COL and the annotation columns are detected from a METADATA_FILE that is an https URL."""

from __future__ import annotations

from unittest.mock import patch

from depictio.cli.cli.utils import templates

URL = "https://example.org/Metadata_full.tsv"
TEXT = "sample\thabitat\tcity\ns1\tA\tx\ns2\tB\ty\n"


def test_head_lines_read_from_an_https_url_in_the_cli():
    with (
        patch("depictio.api.v1.remote_fetch.is_server_context", return_value=False),
        patch("depictio.api.v1.remote_fetch.direct_fetch_text", return_value=TEXT),
    ):
        assert templates._read_head_lines(URL, None, 2) == ["sample\thabitat\tcity", "s1\tA\tx"]


def test_head_lines_read_through_the_gateway_on_the_server():
    with (
        patch("depictio.api.v1.remote_fetch.is_server_context", return_value=True),
        patch("depictio.api.v1.remote_fetch.fetch_validated_text", return_value=TEXT) as gateway,
    ):
        assert templates._read_head_lines(URL, None, 5)[0] == "sample\thabitat\tcity"
    gateway.assert_called_once_with(URL)


def test_an_unreadable_https_url_gives_no_lines():
    with (
        patch("depictio.api.v1.remote_fetch.is_server_context", return_value=False),
        patch("depictio.api.v1.remote_fetch.direct_fetch_text", side_effect=OSError("down")),
    ):
        assert templates._read_head_lines(URL, None, 5) is None
