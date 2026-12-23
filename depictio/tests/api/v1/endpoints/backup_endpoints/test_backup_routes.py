import json
import logging
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from depictio.api.v1.endpoints.backup_endpoints import routes as backup_routes
from depictio.api.v1.endpoints.backup_endpoints.routes import (
    _compute_file_sha256,
    _subtract_months,
    backup_endpoint_router,
    claim_auto_backup_slot,
    parse_time_of_day,
    record_last_restore,
    scheduled_slot,
    select_expired_backups,
)
from depictio.models.models.base import PyObjectId
from depictio.models.models.users import User


def _write_backup(backup_dir, backup_id, data, with_sidecar=True, metadata=None):
    """Write a backup file (and optional .sha256 sidecar) the way /create does."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    filename = f"depictio_backup_{backup_id}.json"
    backup_path = backup_dir / filename
    payload = {
        "backup_metadata": metadata
        or {
            "timestamp": "2025-01-01T00:00:00",
            "created_by": "admin@example.com",
            "depictio_version": "1.5.1",
            "total_documents": sum(len(docs) for docs in data.values()),
            "excluded_documents": 0,
            "collections": list(data.keys()),
            "backup_id": backup_id,
        },
        "data": data,
    }
    backup_path.write_text(json.dumps(payload, indent=2, default=str))
    if with_sidecar:
        digest = _compute_file_sha256(str(backup_path))
        (backup_dir / f"{filename}.sha256").write_text(f"{digest}  {filename}\n")
    return backup_path


@pytest.fixture(autouse=True)
def lab_imports():
    """No lab data import, and no MongoDB to read them from."""
    with patch.object(backup_routes, "lab_imports_collection") as collection:
        collection.find.return_value = []
        yield collection


@pytest.fixture
def backup_settings(tmp_path):
    """Point the routes module's settings at a temporary backup directory.

    Backup-related fields are set to real values rather than left as MagicMock
    attributes: retention and the schedule are compared numerically, and a
    MagicMock silently compares truthy in either direction.
    """
    mock_settings = MagicMock()
    mock_settings.backup.backup_path = str(tmp_path / "backups")
    mock_settings.backup.backup_file_retention_days = 30
    mock_settings.backup.backup_retention_weekly_weeks = 0
    mock_settings.backup.backup_retention_monthly_months = 0
    mock_settings.backup.auto_backup_enabled = False
    mock_settings.backup.auto_backup_interval_hours = 24
    mock_settings.backup.auto_backup_time_of_day = None
    with patch("depictio.api.v1.endpoints.backup_endpoints.routes.settings", mock_settings):
        yield mock_settings


@pytest.fixture
def backup_state():
    """Isolate the schedule state document from a real MongoDB.

    The effective schedule is read from Mongo on every retention pass and every
    /schedule call; without this a test that never mentions the scheduler still
    blocks for the full 30s connection timeout.
    """
    mock_collection = MagicMock()
    mock_collection.find_one.return_value = None
    with patch(
        "depictio.api.v1.endpoints.backup_endpoints.routes.initialization_collection",
        mock_collection,
    ):
        yield mock_collection


@pytest.fixture
def backup_dir(backup_settings, backup_state, tmp_path):
    """The temporary backup directory ``backup_settings`` points the routes at."""
    return tmp_path / "backups"


@pytest.fixture
def as_admin(client, admin_user):
    """Authenticate the test client as an admin for the duration of a test."""
    from depictio.api.v1.endpoints.backup_endpoints.routes import get_current_user

    client.app.dependency_overrides[get_current_user] = lambda: admin_user
    yield client
    client.app.dependency_overrides.clear()


@pytest.fixture
def as_regular_user(client, regular_user):
    """Authenticate the test client as a non-admin for the duration of a test."""
    from depictio.api.v1.endpoints.backup_endpoints.routes import get_current_user

    client.app.dependency_overrides[get_current_user] = lambda: regular_user
    yield client
    client.app.dependency_overrides.clear()


@pytest.fixture
def client():
    """Create test client for backup endpoints."""
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(backup_endpoint_router, prefix="/backup")
    return TestClient(app)


@pytest.fixture
def admin_user():
    """Create mock admin user."""
    return User(
        id=PyObjectId("507f1f77bcf86cd799439011"),
        email="admin@example.com",
        password="$2b$12$example.hashed.password.string",
        is_admin=True,
        is_active=True,
        is_verified=True,
    )


@pytest.fixture
def regular_user():
    """Create mock regular user."""
    return User(
        id=PyObjectId("507f1f77bcf86cd799439012"),
        email="user@example.com",
        password="$2b$12$example.hashed.password.string",
        is_admin=False,
        is_active=True,
        is_verified=True,
    )


class TestS3ConfigLogRedaction:
    """S3BackupStrategyManager logs its S3 config dicts at init — the
    credentials in them must never reach the logs."""

    SOURCE_CONFIG = {
        "bucket": "data",
        "endpoint_url": "http://minio:9000",
        "aws_access_key_id": "AKIAEXAMPLEKEY",
        "aws_secret_access_key": "top-secret-value",
        "region_name": "us-east-1",
    }

    def test_redact_s3_config_masks_credentials(self):
        from depictio.api.v1.backup_strategy_manager import _redact_s3_config

        config = dict(self.SOURCE_CONFIG)
        redacted = _redact_s3_config(config)

        assert redacted["aws_access_key_id"] == "***"
        assert redacted["aws_secret_access_key"] == "***"
        # Non-secret fields stay readable.
        assert redacted["endpoint_url"] == "http://minio:9000"
        assert redacted["bucket"] == "data"
        # The caller's dict is not mutated.
        assert config["aws_secret_access_key"] == "top-secret-value"

    def test_init_log_never_contains_credentials(self, caplog):
        from depictio.api.v1.backup_strategy_manager import S3BackupStrategyManager

        # The "depictio" logger defaults to ERROR; capture INFO records from it.
        with caplog.at_level(logging.INFO, logger="depictio"):
            S3BackupStrategyManager(dict(self.SOURCE_CONFIG))

        assert "AKIAEXAMPLEKEY" not in caplog.text
        assert "top-secret-value" not in caplog.text
        # The masked form is logged instead, so operators still see the config.
        assert "'***'" in caplog.text


class TestBackupEndpoints:
    """Test backup API endpoints."""

    def test_create_backup_access_denied_for_non_admin(self, client, regular_user):
        """Test that non-admin users cannot create backups."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import get_current_user

        # Override the dependency
        def override_get_current_user():
            return regular_user

        client.app.dependency_overrides[get_current_user] = override_get_current_user

        try:
            response = client.post("/backup/create", json={"include_s3_data": False})

            assert response.status_code == 403
            assert "Only administrators can create backups" in response.json()["detail"]
        finally:
            # Clean up the override
            client.app.dependency_overrides.clear()

    @patch(
        "depictio.api.v1.endpoints.backup_endpoints.routes.dashboard_version_counters_collection"
    )
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboard_versions_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.users_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.projects_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboards_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.data_collections_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.workflows_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.files_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.deltatables_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.runs_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.groups_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.instance_settings_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.branding_assets_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.comment_threads_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.project_storage_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.user_avatars_collection")
    def test_create_backup_success(
        self,
        mock_user_avatars,
        mock_project_storage,
        mock_comment_threads,
        mock_branding_assets,
        mock_instance_settings,
        mock_groups,
        mock_runs,
        mock_deltatables,
        mock_files,
        mock_workflows,
        mock_data_collections,
        mock_dashboards,
        mock_projects,
        mock_users,
        mock_versions,
        mock_version_counters,
        client,
        admin_user,
        backup_dir,
    ):
        """Test successful backup creation by admin user."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import get_current_user

        # Override the dependency
        def override_get_current_user():
            return admin_user

        client.app.dependency_overrides[get_current_user] = override_get_current_user

        # Mock database collections to return empty results
        mock_users.find.return_value = []
        mock_users.count_documents.return_value = 0
        mock_projects.find.return_value = []
        mock_dashboards.find.return_value = []
        mock_data_collections.find.return_value = []
        mock_workflows.find.return_value = []
        mock_files.find.return_value = []
        mock_deltatables.find.return_value = []
        mock_runs.find.return_value = []
        mock_groups.find.return_value = []
        mock_instance_settings.find.return_value = []
        mock_branding_assets.find.return_value = []
        mock_user_avatars.find.return_value = []
        mock_comment_threads.find.return_value = []
        mock_versions.find.return_value = []
        mock_version_counters.find.return_value = []
        mock_project_storage.find.return_value = []

        try:
            response = client.post("/backup/create", json={"include_s3_data": False})

            assert response.status_code == 200
            response_data = response.json()
            assert response_data["success"] is True
            assert "collections_backed_up" in response_data
            # Per-project storage credentials travel with the project data.
            assert "project_storage_configs" in response_data["collections_backed_up"]
            assert "lab_imports" in response_data["collections_backed_up"]
            assert "lab_connections" not in response_data["collections_backed_up"]
            assert "backup_id" in response_data
            assert response_data["total_documents"] >= 0

        finally:
            # Clean up the override
            client.app.dependency_overrides.clear()

    @patch(
        "depictio.api.v1.endpoints.backup_endpoints.routes.dashboard_version_counters_collection"
    )
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboard_versions_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.users_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.projects_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboards_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.data_collections_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.workflows_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.files_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.deltatables_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.runs_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.groups_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.instance_settings_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.branding_assets_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.comment_threads_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.project_storage_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.user_avatars_collection")
    def test_create_backup_with_temporary_users_exclusion(
        self,
        mock_user_avatars,
        mock_project_storage,
        mock_comment_threads,
        mock_branding_assets,
        mock_instance_settings,
        mock_groups,
        mock_runs,
        mock_deltatables,
        mock_files,
        mock_workflows,
        mock_data_collections,
        mock_dashboards,
        mock_projects,
        mock_users,
        mock_versions,
        mock_version_counters,
        client,
        admin_user,
        backup_dir,
    ):
        """Test that temporary users and their resources are excluded from backup."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import get_current_user

        # Override the dependency
        def override_get_current_user():
            return admin_user

        client.app.dependency_overrides[get_current_user] = override_get_current_user

        # Configure all mocked collections to return empty iterables
        mock_users.find.return_value = [{"_id": "temp_user_123", "is_temporary": True}]
        mock_users.count_documents.return_value = 0
        mock_projects.find.return_value = []
        mock_projects.count_documents.return_value = 0
        mock_dashboards.find.return_value = []
        mock_dashboards.count_documents.return_value = 1  # Simulate excluded dashboard
        mock_data_collections.find.return_value = []
        mock_data_collections.count_documents.return_value = 0
        mock_workflows.find.return_value = []
        mock_workflows.count_documents.return_value = 0
        mock_files.find.return_value = []
        mock_files.count_documents.return_value = 0
        mock_deltatables.find.return_value = []
        mock_deltatables.count_documents.return_value = 0
        mock_runs.find.return_value = []
        mock_runs.count_documents.return_value = 0
        mock_groups.find.return_value = []
        mock_groups.count_documents.return_value = 0
        mock_instance_settings.find.return_value = []
        mock_instance_settings.count_documents.return_value = 0
        mock_branding_assets.find.return_value = []
        mock_branding_assets.count_documents.return_value = 0
        mock_user_avatars.find.return_value = []
        mock_user_avatars.count_documents.return_value = 0
        mock_comment_threads.find.return_value = []
        mock_comment_threads.count_documents.return_value = 0
        for mock_collection in (mock_versions, mock_version_counters):
            mock_collection.find.return_value = []
            mock_collection.count_documents.return_value = 0
        mock_project_storage.find.return_value = []
        mock_project_storage.count_documents.return_value = 0

        try:
            response = client.post("/backup/create", json={"include_s3_data": False})

            assert response.status_code == 200
            response_data = response.json()
            assert response_data["success"] is True
            assert response_data["excluded_documents"] >= 1  # At least the temp user

        finally:
            # Clean up the override
            client.app.dependency_overrides.clear()

    @pytest.mark.asyncio
    @patch(
        "depictio.api.v1.endpoints.backup_endpoints.routes.dashboard_version_counters_collection"
    )
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboard_versions_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.users_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.projects_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboards_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.data_collections_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.workflows_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.files_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.deltatables_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.runs_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.groups_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.instance_settings_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.branding_assets_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.comment_threads_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.project_storage_collection")
    @patch("depictio.api.v1.endpoints.backup_endpoints.routes.user_avatars_collection")
    async def test_backup_metadata_records_real_version(
        self,
        mock_user_avatars,
        mock_project_storage,
        mock_comment_threads,
        mock_branding_assets,
        mock_instance_settings,
        mock_groups,
        mock_runs,
        mock_deltatables,
        mock_files,
        mock_workflows,
        mock_data_collections,
        mock_dashboards,
        mock_projects,
        mock_users,
        mock_versions,
        mock_version_counters,
        admin_user,
    ):
        """Backup metadata must record the actual project version, not a stale literal.

        Guards against regression of the previously hardcoded ``"0.1.0"`` value,
        which made backups impossible to reason about across releases.
        """
        from depictio.api.v1.endpoints.backup_endpoints.routes import _create_mongodb_backup
        from depictio.version import get_version

        for mock_collection in (
            mock_users,
            mock_projects,
            mock_dashboards,
            mock_data_collections,
            mock_workflows,
            mock_files,
            mock_deltatables,
            mock_runs,
            mock_groups,
            mock_instance_settings,
            mock_branding_assets,
            mock_user_avatars,
            mock_comment_threads,
            mock_versions,
            mock_version_counters,
            mock_project_storage,
        ):
            mock_collection.find.return_value = []
            mock_collection.count_documents.return_value = 0

        backup = await _create_mongodb_backup(admin_user)

        recorded_version = backup["backup_metadata"]["depictio_version"]
        assert recorded_version, "depictio_version must not be empty"
        assert recorded_version != "0.1.0", (
            "depictio_version must reflect the real project version, not the old hardcoded literal"
        )
        assert recorded_version == get_version()

    def test_backup_request_model(self):
        """Test BackupRequest model validation."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import BackupRequest

        # Valid request with defaults
        request = BackupRequest()
        assert not request.include_s3_data
        assert request.s3_backup_prefix == "backup"
        assert not request.dry_run

        # Valid request with custom values
        request = BackupRequest(include_s3_data=True, s3_backup_prefix="test_backup", dry_run=True)
        assert request.include_s3_data
        assert request.s3_backup_prefix == "test_backup"
        assert request.dry_run

    def test_backup_response_model(self):
        """Test BackupResponse model validation."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import BackupResponse

        # Valid response
        response = BackupResponse(
            success=True,
            message="Backup created successfully",
            backup_id="backup_123456",
            total_documents=100,
            excluded_documents=5,
            collections_backed_up=["users", "projects"],
            timestamp="2024-01-01T12:00:00",
            filename="backup_123456.json",
        )

        assert response.success is True
        assert response.backup_id == "backup_123456"
        assert response.total_documents == 100
        assert response.excluded_documents == 5
        assert len(response.collections_backed_up) == 2
        assert response.filename == "backup_123456.json"


EMPTY_DATA = {
    "users": [],
    "projects": [],
    "dashboards": [],
    "data_collections": [],
    "workflows": [],
    "files": [],
    "deltatables": [],
    "runs": [],
    "groups": [],
}


class TestBackupDownload:
    """Tests for GET /backup/download/{backup_id}."""

    def test_download_success(self, as_admin, backup_dir):
        _write_backup(backup_dir, "20250101_010101", EMPTY_DATA)

        response = as_admin.get("/backup/download/20250101_010101")

        assert response.status_code == 200
        assert "depictio_backup_20250101_010101.json" in response.headers["content-disposition"]
        payload = response.json()
        assert payload["backup_metadata"]["backup_id"] == "20250101_010101"
        assert set(payload["data"].keys()) == set(EMPTY_DATA.keys())

    def test_download_denied_for_non_admin(self, as_regular_user, backup_dir):
        _write_backup(backup_dir, "20250101_010101", EMPTY_DATA)

        response = as_regular_user.get("/backup/download/20250101_010101")

        assert response.status_code == 403

    def test_download_rejects_malformed_id(self, as_admin, backup_dir):
        response = as_admin.get("/backup/download/not-a-backup-id")

        assert response.status_code == 422

    def test_download_missing_backup(self, as_admin, backup_dir):
        response = as_admin.get("/backup/download/20250101_010101")

        assert response.status_code == 404


class TestBackupUpload:
    """Tests for POST /backup/upload."""

    def _upload(self, client, body: bytes):
        return client.post(
            "/backup/upload", files={"file": ("backup.json", body, "application/json")}
        )

    def test_upload_success_makes_first_class_backup(self, as_admin, backup_dir):
        body = json.dumps(
            {
                "backup_metadata": {
                    "backup_id": "20200101_000000",
                    "created_by": "admin@example.com",
                    "depictio_version": "1.5.0",
                    "total_documents": 0,
                    "collections": list(EMPTY_DATA.keys()),
                },
                "data": EMPTY_DATA,
            }
        ).encode()

        response = self._upload(as_admin, body)

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is True
        assert re.fullmatch(r"\d{8}_\d{6}", result["backup_id"])
        assert result["validation"]["valid"] is True

        # The file and its checksum sidecar exist on disk under the new id.
        stored = backup_dir / f"depictio_backup_{result['backup_id']}.json"
        assert stored.exists()
        assert (backup_dir / f"{stored.name}.sha256").exists()
        # The embedded metadata id was rewritten to the server-side id.
        assert json.loads(stored.read_text())["backup_metadata"]["backup_id"] == result["backup_id"]

        # The uploaded backup is listed like any server-created one.
        listing = as_admin.get("/backup/list").json()
        entry = next(b for b in listing["backups"] if b["backup_id"] == result["backup_id"])
        assert entry["has_checksum"] is True
        assert entry["depictio_version"] == "1.5.0"

    def test_upload_rejects_invalid_json(self, as_admin, backup_dir):
        response = self._upload(as_admin, b"this is not json")

        assert response.status_code == 400
        assert "not valid JSON" in response.json()["detail"]

    def test_upload_rejects_missing_data_section(self, as_admin, backup_dir):
        response = self._upload(as_admin, json.dumps({"backup_metadata": {}}).encode())

        assert response.status_code == 400
        assert "missing 'data' section" in response.json()["detail"]

    def test_upload_rejects_oversized_file(self, as_admin, backup_dir):
        with patch("depictio.api.v1.endpoints.backup_endpoints.routes.MAX_BACKUP_UPLOAD_BYTES", 10):
            response = self._upload(as_admin, json.dumps({"data": EMPTY_DATA}).encode())

        assert response.status_code == 413

    def test_upload_denied_for_non_admin(self, as_regular_user, backup_dir):
        response = self._upload(as_regular_user, json.dumps({"data": {}}).encode())

        assert response.status_code == 403

    def test_upload_reports_validation_errors_but_stores_file(self, as_admin, backup_dir):
        data = dict(EMPTY_DATA)
        data["users"] = [{"email": "not-an-email"}]
        response = self._upload(as_admin, json.dumps({"data": data}).encode())

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is True  # stored anyway; restore gate protects the DB
        assert result["validation"]["valid"] is False
        assert result["validation"]["invalid_documents"] == 1
        assert (backup_dir / f"depictio_backup_{result['backup_id']}.json").exists()


class TestBackupFilesAreOwnerOnly:
    """A backup JSON holds every user record and project, so whatever the
    umask says, the files on disk are readable by their owner alone."""

    def _mode(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_write_backup_file_creates_owner_only_files(self, backup_settings, backup_dir):
        from depictio.api.v1.endpoints.backup_endpoints.routes import _write_backup_file

        filename = _write_backup_file(
            {"backup_metadata": {"backup_id": "20250101_010101"}, "data": {}}, "20250101_010101"
        )

        path = backup_dir / filename
        assert self._mode(path) == 0o600
        assert self._mode(f"{path}.sha256") == 0o600

    def test_an_existing_world_readable_file_is_tightened_on_rewrite(
        self, backup_settings, backup_dir
    ):
        """Rewriting must not keep a mode an earlier, looser write left behind."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import _write_backup_file

        backup_dir.mkdir(parents=True, exist_ok=True)
        stale = backup_dir / "depictio_backup_20250101_010101.json"
        stale.write_text("{}")
        os.chmod(stale, 0o644)

        _write_backup_file({"backup_metadata": {}, "data": {}}, "20250101_010101")

        assert self._mode(stale) == 0o600

    def test_uploaded_backups_are_stored_owner_only(self, as_admin, backup_dir):
        body = json.dumps(
            {
                "backup_metadata": {"backup_id": "20200101_000000"},
                "data": EMPTY_DATA,
            }
        ).encode()

        response = as_admin.post(
            "/backup/upload", files={"file": ("backup.json", body, "application/json")}
        )
        assert response.status_code == 200
        result = response.json()

        stored = backup_dir / f"depictio_backup_{result['backup_id']}.json"
        assert self._mode(stored) == 0o600
        assert self._mode(f"{stored}.sha256") == 0o600


class TestBackupListMetadata:
    """Tests for the enriched /backup/list entries."""

    def test_list_surfaces_version_and_checksum(self, as_admin, backup_dir):
        _write_backup(backup_dir, "20250101_010101", EMPTY_DATA)
        _write_backup(backup_dir, "20250102_010101", EMPTY_DATA, with_sidecar=False)

        listing = as_admin.get("/backup/list").json()

        assert listing["success"] is True
        by_id = {b["backup_id"]: b for b in listing["backups"]}
        assert by_id["20250101_010101"]["has_checksum"] is True
        assert by_id["20250101_010101"]["depictio_version"] == "1.5.1"
        assert by_id["20250102_010101"]["has_checksum"] is False


@patch("depictio.api.v1.endpoints.backup_endpoints.routes.users_collection")
@patch("depictio.api.v1.endpoints.backup_endpoints.routes.projects_collection")
class TestRestoreValidationGate:
    """Tests for the pre-restore Pydantic validation gate."""

    INVALID_USERS_DATA = {
        "users": [{"email": "not-an-email"}],
        "projects": [],
    }

    def test_restore_refuses_invalid_backup(self, mock_projects, mock_users, as_admin, backup_dir):
        _write_backup(backup_dir, "20250101_010101", self.INVALID_USERS_DATA)

        response = as_admin.post(
            "/backup/restore", json={"backup_id": "20250101_010101", "dry_run": False}
        )

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is False
        assert "failed model validation" in result["message"]
        assert result["errors"]  # per-document errors surfaced
        mock_users.delete_many.assert_not_called()
        mock_projects.delete_many.assert_not_called()

    def test_skip_validation_overrides_gate(self, mock_projects, mock_users, as_admin, backup_dir):
        data = {
            "users": [{"_id": "507f1f77bcf86cd799439011", "email": "not-an-email"}],
        }
        _write_backup(backup_dir, "20250101_010101", data)

        response = as_admin.post(
            "/backup/restore",
            json={"backup_id": "20250101_010101", "dry_run": False, "skip_validation": True},
        )

        assert response.status_code == 200
        assert response.json()["success"] is True
        mock_users.delete_many.assert_called_once()
        mock_users.insert_many.assert_called_once()

    def test_gate_scoped_to_selected_collections(
        self, mock_projects, mock_users, as_admin, backup_dir
    ):
        _write_backup(backup_dir, "20250101_010101", self.INVALID_USERS_DATA)

        response = as_admin.post(
            "/backup/restore",
            json={
                "backup_id": "20250101_010101",
                "dry_run": False,
                "collections": ["projects"],
            },
        )

        assert response.status_code == 200
        assert response.json()["success"] is True
        mock_projects.delete_many.assert_called_once()
        mock_users.delete_many.assert_not_called()

    def test_dry_run_skips_validation(self, mock_projects, mock_users, as_admin, backup_dir):
        _write_backup(backup_dir, "20250101_010101", self.INVALID_USERS_DATA)

        with patch(
            "depictio.cli.cli.utils.backup_validation.validate_backup_file"
        ) as mock_validate:
            response = as_admin.post(
                "/backup/restore", json={"backup_id": "20250101_010101", "dry_run": True}
            )

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is True
        assert "DRY RUN" in result["message"]
        mock_validate.assert_not_called()
        mock_users.delete_many.assert_not_called()

    def test_restore_without_sidecar_requires_allow_unverified(
        self, mock_projects, mock_users, as_admin, backup_dir
    ):
        _write_backup(backup_dir, "20250101_010101", {"projects": []}, with_sidecar=False)

        refused = as_admin.post(
            "/backup/restore", json={"backup_id": "20250101_010101", "dry_run": False}
        )
        assert refused.status_code == 409

        allowed = as_admin.post(
            "/backup/restore",
            json={
                "backup_id": "20250101_010101",
                "dry_run": False,
                "allow_unverified": True,
            },
        )
        assert allowed.status_code == 200
        assert allowed.json()["success"] is True


@patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboards_collection")
@patch("depictio.api.v1.endpoints.backup_endpoints.routes.projects_collection")
class TestRestoreObjectIdRehydration:
    """Backups serialize every ObjectId to a string; restore has to undo that.

    Writing the ids back as strings leaves documents Mongo can no longer join:
    the dashboard listing filters on an ObjectId ``project_id``, so a restored
    instance shows no dashboards at all.
    """

    DASHBOARD_OID = "6824cb3b89d2b72169309737"
    PROJECT_OID = "646b0f3c1e4a2d7f8e5b8c9a"
    OWNER_OID = "67658ba033c8b59ad489d7c7"
    DC_OID = "646b0f3c1e4a2d7f8e5b8c9c"

    def _dashboard(self):
        return {
            "_id": self.DASHBOARD_OID,
            "dashboard_id": self.DASHBOARD_OID,
            "project_id": self.PROJECT_OID,
            "title": "Iris",
            "permissions": {
                "owners": [{"_id": self.OWNER_OID, "email": "admin@example.com"}],
                "viewers": ["*"],
            },
            "stored_metadata": [{"index": "0", "dc_id": self.DC_OID}],
        }

    def _restore(self, as_admin, backup_dir, data):
        _write_backup(backup_dir, "20250101_010101", data)
        return as_admin.post(
            "/backup/restore",
            json={
                "backup_id": "20250101_010101",
                "dry_run": False,
                "skip_validation": True,
                "collections": ["dashboards"],
            },
        )

    def test_nested_ids_come_back_as_objectids(
        self, mock_projects, mock_dashboards, as_admin, backup_dir
    ):
        response = self._restore(as_admin, backup_dir, {"dashboards": [self._dashboard()]})

        assert response.status_code == 200
        assert response.json()["success"] is True

        (inserted,), _ = mock_dashboards.insert_many.call_args
        doc = inserted[0]
        assert doc["_id"] == ObjectId(self.DASHBOARD_OID)
        assert doc["project_id"] == ObjectId(self.PROJECT_OID)
        assert doc["permissions"]["owners"][0]["_id"] == ObjectId(self.OWNER_OID)
        assert doc["stored_metadata"][0]["dc_id"] == ObjectId(self.DC_OID)

    def test_non_id_strings_are_left_alone(
        self, mock_projects, mock_dashboards, as_admin, backup_dir
    ):
        self._restore(as_admin, backup_dir, {"dashboards": [self._dashboard()]})

        (inserted,), _ = mock_dashboards.insert_many.call_args
        doc = inserted[0]
        assert doc["title"] == "Iris"
        assert doc["permissions"]["viewers"] == ["*"]
        assert doc["stored_metadata"][0]["index"] == "0"

    def test_failed_insert_rolls_the_collection_back(
        self, mock_projects, mock_dashboards, as_admin, backup_dir
    ):
        """A wipe-and-replace that fails half way must not leave an empty collection."""
        existing = [{"_id": ObjectId(self.DASHBOARD_OID), "title": "before restore"}]
        mock_dashboards.find.return_value = existing
        mock_dashboards.insert_many.side_effect = [Exception("insert failed"), None]

        response = self._restore(as_admin, backup_dir, {"dashboards": [self._dashboard()]})

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is False
        assert result["restored_collections"]["dashboards"]["status"] == "failed"
        # Second call is the rollback, re-inserting exactly what was there before.
        assert mock_dashboards.insert_many.call_args_list[-1].args[0] == existing


@patch("depictio.api.v1.endpoints.backup_endpoints.routes.dashboard_versions_collection")
class TestRestoreDashboardVersions:
    """A version keeps its ids as strings; only its own ``_id`` and dates come back typed.

    ``family_id`` is the string the ledger is queried by, and the content hash
    was computed over stringified tabs, so the generic re-hydration would
    detach a family's whole history from its dashboard.
    """

    FAMILY = "6824cb3b89d2b72169309737"
    OWN_ID = "6824cb3b89d2b72169309799"
    DC = "646b0f3c1e4a2d7f8e5b8c9c"

    def _version(self):
        return {
            "_id": self.OWN_ID,
            "version_id": "v-1",
            "family_id": self.FAMILY,
            "project_id": "646b0f3c1e4a2d7f8e5b8c9a",
            "seq": 1,
            "kind": "explicit",
            "created_at": "2026-03-01 10:00:00",
            "updated_at": "2026-03-01 10:00:00",
            "coalesce_until": "2026-03-01 10:10:00",
            "tabs": [{"dashboard_id": self.FAMILY, "stored_metadata": [{"dc_id": self.DC}]}],
            "data_collections": [
                {
                    "dc_id": self.DC,
                    "delta_version": 3,
                    "delta_commit_timestamp": "2026-02-28 09:00:00",
                }
            ],
        }

    def test_ids_stay_strings_and_dates_come_back_as_dates(
        self, mock_versions, as_admin, backup_dir
    ):
        _write_backup(backup_dir, "20260301_100000", {"dashboard_versions": [self._version()]})

        response = as_admin.post(
            "/backup/restore",
            json={
                "backup_id": "20260301_100000",
                "dry_run": False,
                "skip_validation": True,
                "collections": ["dashboard_versions"],
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["success"] is True
        (inserted,), _ = mock_versions.insert_many.call_args
        doc = inserted[0]
        assert doc["_id"] == ObjectId(self.OWN_ID)
        assert doc["family_id"] == self.FAMILY
        assert doc["tabs"][0]["dashboard_id"] == self.FAMILY
        assert doc["tabs"][0]["stored_metadata"][0]["dc_id"] == self.DC
        assert doc["created_at"] == datetime(2026, 3, 1, 10, tzinfo=timezone.utc)
        assert doc["coalesce_until"] == datetime(2026, 3, 1, 10, 10, tzinfo=timezone.utc)
        stamp = doc["data_collections"][0]
        assert stamp["dc_id"] == self.DC
        assert stamp["delta_commit_timestamp"] == datetime(2026, 2, 28, 9, tzinfo=timezone.utc)


class TestRestoreLabImports:
    """An import finds its owner and its projects by ObjectId, and ages by its dates."""

    def test_the_types_of_an_import_survive_a_round_trip(self):
        doc = {
            "_id": "0123456789abcdef01234567",
            "owner_id": ObjectId(),
            "project_ids": [ObjectId()],
            "scope": {"kind": "study", "id": "aaaaaaaaaaaaaaaaaaaaaaaa"},
            "files": [{"id": "bbbbbbbbbbbbbbbbbbbbbbbb"}],
            "created_at": datetime(2026, 12, 22, 10, tzinfo=timezone.utc),
            "updated_at": datetime(2026, 12, 22, 11, 0, 0, 123000, tzinfo=timezone.utc),
        }
        stored = json.loads(
            json.dumps(backup_routes._convert_complex_objects_to_strings(doc), default=str)
        )
        assert backup_routes._STRING_ID_RESTORERS["lab_imports"](stored) == doc


class TestBackupKeepsOnlyVersionsWorthKeeping:
    """A backup holds explicit, import and restore versions, and pinned or
    named autosaves; plain autosaves stay out, as the full ledger runs to
    about 100x the dashboards collection and the backup is built in memory."""

    _COLLECTIONS = (
        "users_collection",
        "projects_collection",
        "dashboards_collection",
        "data_collections_collection",
        "workflows_collection",
        "files_collection",
        "deltatables_collection",
        "runs_collection",
        "groups_collection",
        "instance_settings_collection",
        "branding_assets_collection",
        "user_avatars_collection",
        "comment_threads_collection",
        "dashboard_versions_collection",
        "dashboard_version_counters_collection",
        "project_storage_collection",
    )

    @pytest.fixture()
    def db(self, monkeypatch):
        import mongomock

        from depictio.api.v1.endpoints.backup_endpoints import routes as backup_routes

        db = mongomock.MongoClient()["backup_test"]
        for name in self._COLLECTIONS:
            monkeypatch.setattr(backup_routes, name, db[name])
        return db

    @staticmethod
    def _version(version_id, kind, family="f1", **extra):
        return {"version_id": version_id, "family_id": family, "kind": kind, "tabs": [], **extra}

    @pytest.mark.asyncio
    async def test_plain_autosaves_are_left_out(self, db, admin_user):
        from depictio.api.v1.endpoints.backup_endpoints.routes import _create_mongodb_backup

        db["dashboard_versions_collection"].insert_many(
            [
                self._version("auto", "auto"),
                self._version("auto-null-label", "auto", label=None),
                self._version("auto-empty-label", "auto", label=""),
                self._version("auto-unpinned", "auto", pinned=False),
                self._version("auto-pinned", "auto", pinned=True),
                self._version("auto-named", "auto", label="Known good"),
                self._version("explicit", "explicit"),
                self._version("import", "import"),
                self._version("restore", "restore"),
            ]
        )
        db["dashboard_version_counters_collection"].insert_one({"family_id": "f1", "seq": 9})

        backup = await _create_mongodb_backup(admin_user.email)

        kept = {v["version_id"] for v in backup["data"]["dashboard_versions"]}
        assert kept == {"auto-pinned", "auto-named", "explicit", "import", "restore"}
        assert backup["backup_metadata"]["excluded_documents"] == 4
        assert len(backup["data"]["dashboard_version_counters"]) == 1, (
            "the counter goes whole, or a restore reallocates a seq the ledger holds"
        )

    @pytest.mark.asyncio
    async def test_a_temporary_users_versions_stay_out_too(self, db, admin_user):
        from depictio.api.v1.endpoints.backup_endpoints.routes import _create_mongodb_backup

        temp_user = ObjectId()
        temp_dashboard = ObjectId()
        db["users_collection"].insert_one({"_id": temp_user, "is_temporary": True})
        db["dashboards_collection"].insert_one(
            {"dashboard_id": temp_dashboard, "permissions": {"owners": [{"_id": temp_user}]}}
        )
        db["dashboard_versions_collection"].insert_many(
            [
                self._version("temp-explicit", "explicit", family=str(temp_dashboard)),
                self._version("kept-explicit", "explicit"),
                self._version("dropped-auto", "auto"),
            ]
        )

        backup = await _create_mongodb_backup(admin_user.email)

        kept = {v["version_id"] for v in backup["data"]["dashboard_versions"]}
        assert kept == {"kept-explicit"}


class TestBackupRetention:
    """`backup_file_retention_days` was declared but never applied — nothing
    pruned the backup directory, so it grew by one full database snapshot per
    backup, forever."""

    def _write(self, backup_dir, backup_id, with_sidecar=True):
        return _write_backup(backup_dir, backup_id, {"projects": []}, with_sidecar=with_sidecar)

    def test_prunes_backups_past_retention(self, backup_settings, backup_dir):
        from depictio.api.v1.endpoints.backup_endpoints.routes import prune_expired_backups

        backup_settings.backup.backup_file_retention_days = 30
        old_id = (datetime.now() - timedelta(days=45)).strftime("%Y%m%d_%H%M%S")
        recent_id = (datetime.now() - timedelta(days=2)).strftime("%Y%m%d_%H%M%S")
        old_path = self._write(backup_dir, old_id)
        recent_path = self._write(backup_dir, recent_id)

        assert prune_expired_backups() == 1
        assert not old_path.exists()
        # The sidecar is worthless without its backup and goes with it.
        assert not (backup_dir / f"{old_path.name}.sha256").exists()
        assert recent_path.exists()

    def test_zero_retention_keeps_everything(self, backup_settings, backup_dir):
        from depictio.api.v1.endpoints.backup_endpoints.routes import prune_expired_backups

        backup_settings.backup.backup_file_retention_days = 0
        old_path = self._write(backup_dir, "20200101_000000")

        assert prune_expired_backups() == 0
        assert old_path.exists()

    def test_unparseable_filenames_are_left_alone(self, backup_settings, backup_dir):
        """Only files whose id parses as a timestamp have a knowable age."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import prune_expired_backups

        backup_settings.backup.backup_file_retention_days = 1
        backup_dir.mkdir(parents=True, exist_ok=True)
        stray = backup_dir / "depictio_backup_manual-copy.json"
        stray.write_text("{}")

        assert prune_expired_backups() == 0
        assert stray.exists()


class TestScheduleTimeOfDay:
    """An anchored schedule fires at a chosen time of day instead of drifting
    forward from whenever the last run happened to land."""

    def test_parses_a_valid_anchor(self):
        assert parse_time_of_day("03:00") == 180
        assert parse_time_of_day("23:59") == 23 * 60 + 59
        assert parse_time_of_day("00:00") == 0

    @pytest.mark.parametrize("value", [None, "", "  ", "24:00", "3:00", "03:60", "nope", 42])
    def test_unusable_anchors_degrade_to_rolling(self, value):
        """A malformed value must leave the schedule rolling, not stop backups."""
        assert parse_time_of_day(value) is None

    def test_daily_slots_land_on_the_anchor(self):
        now = datetime(2026, 8, 28, 14, 30, tzinfo=timezone.utc)
        slot = scheduled_slot(now, 24 * 3600, parse_time_of_day("03:00"))

        assert slot == datetime(2026, 8, 28, 3, 0, tzinfo=timezone.utc)

    def test_before_the_anchor_the_slot_is_yesterdays(self):
        now = datetime(2026, 8, 28, 1, 0, tzinfo=timezone.utc)
        slot = scheduled_slot(now, 24 * 3600, parse_time_of_day("03:00"))

        assert slot == datetime(2026, 8, 27, 3, 0, tzinfo=timezone.utc)

    def test_sub_daily_intervals_step_from_the_anchor(self):
        """A six-hourly schedule anchored at 03:00 runs at 03, 09, 15 and 21."""
        anchor = parse_time_of_day("03:00")
        slots = {
            scheduled_slot(datetime(2026, 8, 28, hour, 30, tzinfo=timezone.utc), 6 * 3600, anchor)
            for hour in range(0, 24)
        }

        assert {s.hour for s in slots} == {3, 9, 15, 21}

    def test_a_late_run_does_not_push_the_next_slot_back(self):
        """The grid is anchored to a fixed epoch, not to the previous run, which
        is what stops a daily backup creeping later every day."""
        anchor = parse_time_of_day("03:00")
        # A run that fired 40 minutes late still leaves tomorrow's slot at 03:00.
        tomorrow = datetime(2026, 8, 29, 3, 5, tzinfo=timezone.utc)

        assert scheduled_slot(tomorrow, 24 * 3600, anchor) == datetime(
            2026, 8, 29, 3, 0, tzinfo=timezone.utc
        )

    def test_an_anchored_claim_compares_against_the_slot(self, backup_state, backup_settings):
        backup_state.find_one_and_update.return_value = {"_id": "auto_backup_state"}

        assert claim_auto_backup_slot(24 * 3600, parse_time_of_day("03:00")) is not None

        query = backup_state.find_one_and_update.call_args.args[0]
        # Strictly-before the slot, rather than the rolling "one interval old".
        assert "$lt" in query["last_run_at"]
        assert query["last_run_at"]["$lt"].hour == 3

    def test_no_anchor_keeps_the_rolling_claim(self, backup_state, backup_settings):
        backup_state.find_one_and_update.return_value = {"_id": "auto_backup_state"}

        assert claim_auto_backup_slot(3600) is not None

        query = backup_state.find_one_and_update.call_args.args[0]
        assert "$lte" in query["last_run_at"]

    def test_the_endpoint_reports_the_anchored_next_run(
        self, backup_state, as_admin, backup_settings
    ):
        backup_settings.backup.auto_backup_enabled = True
        backup_settings.backup.auto_backup_interval_hours = 24
        backup_settings.backup.auto_backup_time_of_day = "03:00"

        body = as_admin.get("/backup/schedule").json()

        assert body["time_of_day"] == "03:00"
        assert datetime.fromisoformat(body["next_run"]).hour == 3

    def test_an_empty_string_clears_the_anchor(self, backup_state, as_admin, backup_settings):
        """Null means "leave it alone", so clearing needs its own value."""
        response = as_admin.put("/backup/schedule", json={"time_of_day": ""})

        assert response.status_code == 200
        stored = backup_state.update_one.call_args.args[1]["$set"]
        assert stored["time_of_day"] == ""

    def test_a_malformed_anchor_is_rejected(self, backup_state, as_admin, backup_settings):
        assert as_admin.put("/backup/schedule", json={"time_of_day": "25:00"}).status_code == 422


class TestGFSRetentionPolicy:
    """Tiered retention, exercised directly over dates: `select_expired_backups`
    takes the clock as an argument and touches no filesystem, so the policy can
    be checked without writing hundreds of files."""

    NOW = datetime(2026, 8, 28, 12, 0, 0)

    def _daily_backups(self, days):
        """One backup a day for the last `days` days, newest first."""
        return [
            (
                self.NOW - timedelta(days=d),
                f"depictio_backup_{(self.NOW - timedelta(days=d)).strftime('%Y%m%d_%H%M%S')}.json",
            )
            for d in range(days)
        ]

    def _kept(self, backups, **policy):
        expired = set(select_expired_backups(backups, self.NOW, **policy))
        return sorted((created for created, name in backups if name not in expired), reverse=True)

    def test_tiers_off_is_a_plain_age_cutoff(self):
        """The default for every existing deployment: unchanged behaviour."""
        backups = self._daily_backups(40)
        kept = self._kept(backups, retention_days=30, weekly_weeks=0, monthly_months=0)

        # Day 0 through day 30 inclusive: a backup exactly at the cutoff is not
        # yet older than the retention window.
        assert len(kept) == 31
        assert min(kept) >= self.NOW - timedelta(days=30)

    def test_weekly_tier_keeps_one_backup_per_week(self):
        backups = self._daily_backups(60)
        kept = self._kept(backups, retention_days=7, weekly_weeks=4, monthly_months=0)

        recent = [d for d in kept if d >= self.NOW - timedelta(days=7)]
        weekly = [d for d in kept if d < self.NOW - timedelta(days=7)]

        assert len(recent) == 8  # day 0 through day 7 inclusive
        # One per ISO week, and no week represented twice.
        weeks = [d.isocalendar()[:2] for d in weekly]
        assert len(weeks) == len(set(weeks))
        assert weekly, "the weekly tier kept nothing"
        assert min(weekly) >= self.NOW - timedelta(days=7) - timedelta(weeks=4)

    def test_monthly_tier_keeps_one_backup_per_month(self):
        backups = self._daily_backups(400)
        kept = self._kept(backups, retention_days=7, weekly_weeks=4, monthly_months=6)

        monthly_start = self.NOW - timedelta(days=7) - timedelta(weeks=4)
        monthly = [d for d in kept if d < monthly_start]
        months = [(d.year, d.month) for d in monthly]

        assert months, "the monthly tier kept nothing"
        assert len(months) == len(set(months))
        # Six months back from the weekly boundary, and nothing older survives.
        assert min(monthly) >= _subtract_months(monthly_start, 6)

    def test_a_year_of_dailies_collapses_to_a_bounded_set(self):
        """The point of the policy: unbounded input, bounded output."""
        backups = self._daily_backups(365)
        kept = self._kept(backups, retention_days=7, weekly_weeks=4, monthly_months=12)

        # 7 daily + at most 5 weekly buckets + at most 12 monthly buckets.
        assert 7 <= len(kept) <= 24
        # The newest backup is never a candidate for deletion.
        assert max(kept) == self.NOW

    def test_a_backup_kept_by_an_earlier_tier_fills_its_bucket(self):
        """A week with a surviving daily backup does not also keep a weekly copy."""
        # Two backups in the same ISO week, one either side of the daily cutoff.
        inside = self.NOW - timedelta(days=6)
        outside = self.NOW - timedelta(days=8)
        assert inside.isocalendar()[:2] == outside.isocalendar()[:2]
        backups = [
            (inside, "depictio_backup_" + inside.strftime("%Y%m%d_%H%M%S") + ".json"),
            (outside, "depictio_backup_" + outside.strftime("%Y%m%d_%H%M%S") + ".json"),
        ]

        expired = select_expired_backups(
            backups, self.NOW, retention_days=7, weekly_weeks=4, monthly_months=0
        )

        assert expired == ["depictio_backup_" + outside.strftime("%Y%m%d_%H%M%S") + ".json"]

    def test_keep_forever_ignores_the_tiers(self):
        backups = self._daily_backups(500)
        assert (
            select_expired_backups(
                backups, self.NOW, retention_days=0, weekly_weeks=1, monthly_months=1
            )
            == []
        )

    def test_subtract_months_clamps_to_the_shorter_month(self):
        assert _subtract_months(datetime(2026, 3, 31), 1) == datetime(2026, 2, 28)
        assert _subtract_months(datetime(2026, 1, 15), 13) == datetime(2024, 12, 15)


class TestLastRestoreMarker:
    """After a restore, the list marks which backup the live data came from."""

    def test_a_successful_restore_records_its_source(self, backup_state):
        record_last_restore("20260828_120000", "admin@example.com")

        update = backup_state.update_one.call_args
        assert update.args[0] == {"_id": "last_restore_state"}
        stored = update.args[1]["$set"]
        assert stored["backup_id"] == "20260828_120000"
        assert stored["restored_by"] == "admin@example.com"

    def test_bookkeeping_failure_does_not_raise(self, backup_state):
        """A completed restore must not surface as an error because the marker
        could not be written."""
        backup_state.update_one.side_effect = RuntimeError("mongo is down")

        record_last_restore("20260828_120000", "admin@example.com")

    def test_list_marks_only_the_restored_backup(self, as_admin, backup_dir, backup_state):
        _write_backup(backup_dir, "20260101_000000", {"projects": []})
        _write_backup(backup_dir, "20260202_000000", {"projects": []})
        backup_state.find_one.return_value = {
            "_id": "last_restore_state",
            "backup_id": "20260101_000000",
            "restored_at": datetime(2026, 3, 1, 9, 0, 0),
            "restored_by": "admin@example.com",
        }

        rows = as_admin.get("/backup/list").json()["backups"]
        by_id = {row["backup_id"]: row for row in rows}

        assert by_id["20260101_000000"]["restored_by"] == "admin@example.com"
        # Naive UTC out of Mongo must be serialized with an offset, or the
        # browser reads it as local time.
        assert by_id["20260101_000000"]["restored_at"].endswith("+00:00")
        assert by_id["20260202_000000"]["restored_at"] is None


class TestBackupScheduleClaim:
    """Every API worker runs the scheduler loop, so the due time is claimed in
    MongoDB — the initialization election has no winner after the first boot."""

    def test_claim_matches_only_a_due_slot(self, backup_state, backup_settings):
        from depictio.api.v1.endpoints.backup_endpoints.routes import claim_auto_backup_slot

        backup_state.find_one_and_update.return_value = {"_id": "auto_backup_state"}
        claimed = claim_auto_backup_slot(3600)

        assert claimed is not None
        query = backup_state.find_one_and_update.call_args.args[0]
        assert query["_id"] == "auto_backup_state"
        # The filter is what makes the claim exclusive: a worker only wins when
        # the recorded run is at least one interval old.
        assert "$lte" in query["last_run_at"]

    def test_losing_worker_gets_nothing(self, backup_state, backup_settings):
        from depictio.api.v1.endpoints.backup_endpoints.routes import claim_auto_backup_slot

        backup_state.find_one_and_update.return_value = None
        assert claim_auto_backup_slot(3600) is None

    def test_unreachable_mongo_declines_rather_than_raising(self, backup_state, backup_settings):
        from depictio.api.v1.endpoints.backup_endpoints.routes import claim_auto_backup_slot

        backup_state.update_one.side_effect = Exception("mongo down")
        assert claim_auto_backup_slot(3600) is None


class TestBackupScheduleEndpoint:
    def test_requires_admin(self, backup_state, as_regular_user, backup_settings):
        assert as_regular_user.get("/backup/schedule").status_code == 403
        assert as_regular_user.put("/backup/schedule", json={"enabled": True}).status_code == 403

    def test_reports_the_environment_defaults(self, backup_state, as_admin, backup_settings):
        result = as_admin.get("/backup/schedule").json()

        assert result["enabled"] is False
        assert result["retention_days"] == 30
        assert result["last_run"] is None
        # Nothing is scheduled, so there is no next run to promise.
        assert result["next_run"] is None
        # Nothing has been saved from the UI, so the env values are in force.
        assert result["is_customized"] is False

    def test_next_run_follows_the_last_run(self, backup_state, as_admin, backup_settings):
        backup_settings.backup.auto_backup_enabled = True
        backup_settings.backup.auto_backup_interval_hours = 6
        # pymongo hands back naive UTC datetimes; the response must still carry
        # an offset or the browser reads it as local time.
        backup_state.find_one.return_value = {"last_run_at": datetime(2026, 1, 1, 12, 0, 0)}

        result = as_admin.get("/backup/schedule").json()

        assert result["enabled"] is True
        assert result["last_run"] == "2026-01-01T12:00:00+00:00"
        assert result["next_run"] == "2026-01-01T18:00:00+00:00"


class TestBackupScheduleUpdate:
    """The schedule is editable from the admin UI; the environment only supplies
    the default, so a saved value has to survive and win."""

    def test_saving_overrides_the_environment_default(
        self, backup_state, as_admin, backup_settings
    ):
        backup_settings.backup.auto_backup_enabled = False
        backup_settings.backup.auto_backup_interval_hours = 24
        # What the endpoint just wrote is what the next read returns.
        backup_state.find_one.return_value = {"enabled": True, "interval_hours": 6}

        result = as_admin.put(
            "/backup/schedule", json={"enabled": True, "interval_hours": 6}
        ).json()

        assert result["enabled"] is True
        assert result["interval_hours"] == 6
        # Retention was not part of the update, so it still comes from settings.
        assert result["retention_days"] == 30
        assert result["is_customized"] is True

    def test_creates_the_state_document_with_a_claimable_due_time(
        self, backup_state, as_admin, backup_settings
    ):
        """Upserting only the schedule fields would leave last_run_at missing,
        and the claim filter never matches a missing field — the scheduler would
        be enabled and silently never fire."""
        as_admin.put("/backup/schedule", json={"enabled": True})

        update = backup_state.update_one.call_args.args[1]
        assert update["$set"] == {"enabled": True}
        assert "last_run_at" in update["$setOnInsert"]
        assert backup_state.update_one.call_args.kwargs["upsert"] is True

    def test_omitted_fields_are_left_alone(self, backup_state, as_admin, backup_settings):
        as_admin.put("/backup/schedule", json={"retention_days": 7})

        assert backup_state.update_one.call_args.args[1]["$set"] == {"retention_days": 7}

    def test_empty_update_is_rejected(self, backup_state, as_admin, backup_settings):
        assert as_admin.put("/backup/schedule", json={}).status_code == 422
        backup_state.update_one.assert_not_called()

    @pytest.mark.parametrize(
        "payload",
        [
            {"interval_hours": 0},  # a snapshot is the whole database
            {"interval_hours": 100000},
            {"retention_days": -1},
        ],
    )
    def test_out_of_range_values_are_rejected(
        self, backup_state, as_admin, backup_settings, payload
    ):
        assert as_admin.put("/backup/schedule", json=payload).status_code == 422
        backup_state.update_one.assert_not_called()

    def test_retention_pruning_follows_the_saved_value(
        self, backup_state, backup_settings, backup_dir
    ):
        """Retention is read through the same override, so changing it in the UI
        changes what the next prune deletes."""
        from depictio.api.v1.endpoints.backup_endpoints.routes import prune_expired_backups

        backup_settings.backup.backup_file_retention_days = 3650
        backup_state.find_one.return_value = {"retention_days": 1}
        old_id = (datetime.now() - timedelta(days=5)).strftime("%Y%m%d_%H%M%S")
        old_path = _write_backup(backup_dir, old_id, {"projects": []})

        assert prune_expired_backups() == 1
        assert not old_path.exists()
