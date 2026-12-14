"""A template variable may be a public https file; anything else outside the run still is not."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from depictio.api.v1.endpoints.projects_endpoints import from_run

URL = "https://raw.githubusercontent.com/org/repo/main/Metadata_full.tsv"


class _Root:
    location = "s3://bucket/run"

    def relative_of(self, value):
        return (
            value.removeprefix("s3://bucket/run/") if value.startswith("s3://bucket/run/") else None
        )


def _accept(allowed: bool):
    return patch.object(from_run, "_remote_url_allowed", return_value=allowed)


def test_https_variable_accepted_when_the_gateway_accepts_it():
    with _accept(True):
        from_run._assert_variables_confined({"METADATA_FILE": URL}, _Root())


def test_https_variable_refused_when_the_gateway_rejects_it():
    with _accept(False), pytest.raises(HTTPException) as exc:
        from_run._assert_variables_confined({"METADATA_FILE": URL}, _Root())
    assert exc.value.status_code == 422


@pytest.mark.parametrize(
    "value", ["/etc/passwd", "s3://other/x.tsv", "input/../../x", "http://h/x.tsv"]
)
def test_other_outside_values_stay_refused(value):
    with _accept(True), pytest.raises(HTTPException):
        from_run._assert_variables_confined({"METADATA_FILE": value}, _Root())


def test_a_collection_scanning_an_https_url_is_not_refused():
    config = {
        "workflows": [
            {
                "data_collections": [
                    {
                        "data_collection_tag": "metadata",
                        "config": {"scan": {"mode": "url", "scan_parameters": {"url": URL}}},
                    }
                ]
            }
        ]
    }
    with _accept(True), patch("depictio.cli.cli.utils.bindings.scan_locations", return_value=[URL]):
        from_run._assert_data_collections_confined(config, _Root())
    with (
        _accept(False),
        patch("depictio.cli.cli.utils.bindings.scan_locations", return_value=[URL]),
        pytest.raises(HTTPException),
    ):
        from_run._assert_data_collections_confined(config, _Root())


def test_remote_url_allowed_follows_the_gateway():
    from depictio.api.v1.remote_fetch import RemoteURLRejected

    with patch("depictio.api.v1.remote_fetch.validate_remote_url", return_value=None):
        assert from_run._remote_url_allowed(URL) is True
    with patch(
        "depictio.api.v1.remote_fetch.validate_remote_url", side_effect=RemoteURLRejected("no")
    ):
        assert from_run._remote_url_allowed(URL) is False
