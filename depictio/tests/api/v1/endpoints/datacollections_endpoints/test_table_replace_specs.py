"""A replace or append from the UI records the columns of the new table.

Without them the aggregation holds no column specs, and `/deltatables/specs`
(the dashboard builder's schema) keeps serving the columns of the table before.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from bson import ObjectId

from depictio.api.v1.endpoints.datacollections_endpoints import table_manage


@pytest.mark.parametrize("mode", ["replace", "append"])
def test_ui_write_passes_the_collection_for_its_specs(mode):
    dc_dict = {"_id": ObjectId(), "config": {"dc_specific_properties": {"format": "csv"}}}
    with (
        patch.object(table_manage, "_delta_location_for", return_value="s3://b/dc"),
        patch.object(table_manage, "commit_table_frame", return_value=(2, 1)) as commit,
    ):
        table_manage._write_table_upload(
            data_collection_id=str(dc_dict["_id"]),
            decoded_files=[(b"a,b\n1,2\n", "x.csv")],
            current_user=SimpleNamespace(id=ObjectId()),
            mode=mode,
            dc_dict=dc_dict,
        )

    assert commit.call_args.kwargs["dc_for_specs"] is dc_dict
