"""The upsert stores a recipe's read files on its newest commit only.

A run-scoped write reports the files of the runs it wrote: those of the other
runs come from the previous record. Without one (an older CLI wrote in between,
or the collection predates this), nothing is recorded rather than a part.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import mongomock
import pytest
from bson import ObjectId

from depictio.api.v1.endpoints.deltatables_endpoints import routes
from depictio.models.models import deltatables as models
from depictio.models.models.deltatables import UpsertDeltaTableAggregated


@pytest.fixture
def upsert(monkeypatch):
    db = mongomock.MongoClient().db
    monkeypatch.setattr(routes, "projects_collection", db.projects)
    monkeypatch.setattr(routes, "deltatables_collection", db.deltatables)
    monkeypatch.setattr(routes, "users_collection", db.users)
    monkeypatch.setattr(routes, "assert_dc_project_unlocked", lambda _dc: None)
    monkeypatch.setattr(routes, "_compute_upsert_artifacts", lambda *a, **k: ("hash", []))

    async def no_broadcast(_dc_id):
        return None

    monkeypatch.setattr(routes, "_broadcast_dc_update", no_broadcast)

    user_id, dc_id = ObjectId(), ObjectId()
    db.users.insert_one({"_id": user_id, "email": "o@example.com", "password": "$2b$12$hash"})
    db.projects.insert_one(
        {
            "permissions": {"owners": [{"_id": user_id}]},
            "workflows": [{"data_collections": [{"_id": dc_id, "config": {"type": "table"}}]}],
        }
    )

    def send(**fields) -> list:
        """Upsert with ``fields``; what each stored commit records, oldest first."""
        payload = UpsertDeltaTableAggregated(
            data_collection_id=str(dc_id),
            delta_table_location="s3://bucket/dc",
            update=True,
            **fields,
        )
        user = SimpleNamespace(id=user_id, is_admin=False)
        response = asyncio.run(routes.upsert_deltatable(payload, current_user=user))
        assert response["result"] == "success"
        stored = db.deltatables.find_one({"data_collection_id": dc_id})
        return [
            None
            if a.get("source_files") is None
            else [(e["run_tag"], e["files"], e["total"]) for e in a["source_files"]]
            for a in stored["aggregation"]
        ]

    return send


def _files(run: str, *names: str) -> dict:
    files = [f"/data/{run}/{n}" for n in names]
    return {"ref": "slices", "run_tag": run, "files": files, "total": len(files)}


def _attach(run: str, **fields) -> dict:
    return {
        "write_mode": "replace-runs",
        "run_tags": [run],
        "computed_from_runs": [run],
        **fields,
    }


def test_only_the_newest_commit_keeps_the_list(upsert):
    upsert(write_mode="overwrite", source_files=[_files("a", "1")])
    stored = upsert(write_mode="overwrite", source_files=[_files("a", "2")])
    assert stored == [None, [("a", ["/data/a/2"], 1)]]


def test_a_scoped_write_keeps_the_other_runs_files(upsert):
    upsert(write_mode="overwrite", source_files=[_files("a", "1"), _files("b", "1")])
    stored = upsert(**_attach("c", source_files=[_files("c", "1")]))
    assert [run for run, _, _ in stored[-1]] == ["a", "b", "c"]
    # Attached again, a run's files are the ones read this time.
    stored = upsert(**_attach("b", source_files=[_files("b", "2")]))
    assert stored[-1] == [
        ("a", ["/data/a/1"], 1),
        ("c", ["/data/c/1"], 1),
        ("b", ["/data/b/2"], 1),
    ]


def test_an_attached_run_the_recipe_skipped_loses_its_files(upsert):
    upsert(write_mode="overwrite", source_files=[_files("a", "1"), _files("b", "1")])
    stored = upsert(write_mode="replace-runs", run_tags=["b"], source_files=[])
    assert stored[-1] == [("a", ["/data/a/1"], 1)]


def test_an_older_cli_leaves_the_list_unknown(upsert):
    upsert(write_mode="overwrite", source_files=[_files("a", "1")])
    assert upsert(**_attach("b")) == [None, None]
    # The next scoped write cannot know run b's files: a part would read as all.
    assert upsert(**_attach("c", source_files=[_files("c", "1")])) == [None, None, None]


def test_the_server_holds_the_cap_over_the_merged_runs(upsert, monkeypatch):
    monkeypatch.setattr(models, "MAX_SOURCE_FILES", 3)
    upsert(write_mode="overwrite", source_files=[_files("a", "1", "2")])
    stored = upsert(**_attach("b", source_files=[_files("b", "1", "2")]))
    assert stored[-1] == [("a", ["/data/a/1", "/data/a/2"], 2), ("b", ["/data/b/1"], 2)]


def test_a_document_written_before_this_loads_and_takes_an_upsert(upsert):
    upsert()
    routes.deltatables_collection.update_many({}, {"$unset": {"aggregation.0.source_files": 1}})
    assert upsert(write_mode="overwrite", source_files=[_files("a", "1")]) == [
        None,
        [("a", ["/data/a/1"], 1)],
    ]


def test_an_older_server_drops_a_field_it_does_not_know():
    """The payload model ignores unknown fields, which is what lets a newer CLI
    send ``source_files`` to a server that predates it."""
    assert UpsertDeltaTableAggregated.model_config.get("extra", "ignore") == "ignore"
