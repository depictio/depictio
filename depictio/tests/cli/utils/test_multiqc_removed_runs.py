"""A refresh that removes a run drops that run's MultiQC reports (#1574)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from depictio.cli.cli.utils import multiqc_processor as mp

DC = SimpleNamespace(id="507f1f77bcf86cd799439012")


def _report(report_id, location, run_tag=None):
    return {"id": report_id, "original_file_path": location, "run_tag": run_tag}


def _drop(monkeypatch, reports, removed, registered, deleted):
    monkeypatch.setattr(mp, "api_list_multiqc_reports", lambda _dc, _cfg: reports)

    def _delete(report_id, delete_s3, _cfg):
        deleted.append((report_id, delete_s3))
        return MagicMock(status_code=200)

    monkeypatch.setattr(mp, "api_delete_multiqc_report", _delete)
    return mp.drop_reports_of_removed_runs(
        DC, object(), removed, registered, lambda location: location.split("/")[-3]
    )


def test_reports_of_a_removed_run_are_deleted_and_the_others_kept(monkeypatch):
    deleted = []
    reports = [
        _report("a", "/data/run1/multiqc_data/multiqc.parquet", "run1"),
        _report("b", "/data/run2/multiqc_data/multiqc.parquet", "run2"),
    ]
    count = _drop(
        monkeypatch, reports, ["run2"], {"/data/run1/multiqc_data/multiqc.parquet"}, deleted
    )
    assert count == 1
    assert deleted == [("b", False)]


def test_a_report_with_no_run_tag_is_matched_by_its_path(monkeypatch):
    deleted = []
    reports = [_report("old", "/data/run2/multiqc_data/multiqc.parquet", None)]
    assert _drop(monkeypatch, reports, ["run2"], set(), deleted) == 1
    assert deleted == [("old", False)]


def test_a_report_a_registered_file_still_owns_is_kept(monkeypatch):
    # a run replaced by one of the same name: its new file owns the report
    deleted = []
    location = "/data/run2/multiqc_data/multiqc.parquet"
    assert _drop(monkeypatch, [_report("b", location, "run2")], ["run2"], {location}, deleted) == 0
    assert deleted == []


def test_nothing_is_deleted_when_the_listing_fails(monkeypatch):
    deleted = []
    assert _drop(monkeypatch, None, ["run2"], set(), deleted) == 0
    assert deleted == []


def test_no_removed_run_lists_nothing(monkeypatch):
    def _boom(*_args):
        raise AssertionError("must not list reports when no run was removed")

    monkeypatch.setattr(mp, "api_list_multiqc_reports", _boom)
    assert mp.drop_reports_of_removed_runs(DC, object(), [], set(), lambda _l: None) == 0
