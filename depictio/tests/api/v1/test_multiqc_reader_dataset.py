"""A reader may render another dataset of a MultiQC plot, never an unlisted one."""

import pytest
from fastapi import HTTPException

from depictio.api.v1.endpoints.dashboards_endpoints import routes
from depictio.api.v1.endpoints.multiqc_endpoints import utils


@pytest.fixture
def offered(monkeypatch):
    monkeypatch.setattr(
        utils,
        "fetch_multiqc_builder_options_sync",
        lambda dc_id: {"datasets": {"gc_content": ["Percentages", "Counts"]}},
    )


def test_a_listed_dataset_is_rendered(offered):
    assert routes._check_reader_dataset("Counts", "dc1", "gc_content") == "Counts"


@pytest.mark.parametrize("asked", ["Raw", "", 3, None, ["Counts"]])
def test_anything_else_is_refused(offered, asked):
    with pytest.raises(HTTPException) as err:
        routes._check_reader_dataset(asked, "dc1", "gc_content")
    assert err.value.status_code == 400


def test_a_dataset_of_another_plot_is_refused(offered):
    with pytest.raises(HTTPException):
        routes._check_reader_dataset("Counts", "dc1", "per_base_quality")
