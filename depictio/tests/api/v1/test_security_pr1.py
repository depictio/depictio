"""Regression coverage for the PR1 security hardening pass.

Each test pins one of the previously-found CRITICAL/HIGH issues so a future
edit can't silently reopen it:

* S3 secret key validator (settings_models.Settings)
* Bootstrap admin password validator
* CORS config — '*' + credentials must raise
* /register must not honour client-supplied is_admin
* IDOR file-delete predicate uses the caller's admin flag, not the file's
"""

from __future__ import annotations

import importlib

import pytest

# ---------------------------------------------------------------------------
# Settings-level fail-fast — context=server only
# ---------------------------------------------------------------------------


def _reload_settings_module():
    """Re-import settings_models so env-var changes are picked up fresh."""
    import depictio.api.v1.configs.settings_models as mod

    return importlib.reload(mod)


@pytest.fixture(autouse=True)
def _restore_settings_module():
    """Put the original settings classes back after a reload.

    ``importlib.reload`` rebinds every class in place. Code that captured the old
    ones (``validate_call`` signatures, isinstance checks) then rejects instances
    of the new ones in later tests on the same worker.
    """
    import depictio.api.v1.configs.settings_models as mod

    saved = dict(vars(mod))
    yield
    vars(mod).clear()
    vars(mod).update(saved)


@pytest.mark.parametrize(
    "weak_pw",
    ["", "minio", "minio123", "changeme", "admin", "test_pwd", "short"],
)
def test_server_context_rejects_weak_s3_password(monkeypatch, weak_pw):
    monkeypatch.setenv("DEPICTIO_CONTEXT", "server")
    monkeypatch.setenv("DEPICTIO_S3_ROOT_PASSWORD", weak_pw)
    monkeypatch.setenv("DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD", "x" * 32)
    mod = _reload_settings_module()
    with pytest.raises(Exception, match="DEPICTIO_S3_ROOT_PASSWORD"):
        mod.Settings()


def test_server_context_rejects_weak_legacy_minio_password(monkeypatch):
    """The legacy DEPICTIO_MINIO_ROOT_PASSWORD is still read and still validated."""
    monkeypatch.setenv("DEPICTIO_CONTEXT", "server")
    monkeypatch.delenv("DEPICTIO_S3_ROOT_PASSWORD", raising=False)
    monkeypatch.setenv("DEPICTIO_MINIO_ROOT_PASSWORD", "minio123")
    monkeypatch.setenv("DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD", "x" * 32)
    mod = _reload_settings_module()
    with pytest.raises(Exception, match="DEPICTIO_MINIO_ROOT_PASSWORD"):
        mod.Settings()


def test_server_context_accepts_strong_s3_password(monkeypatch):
    monkeypatch.setenv("DEPICTIO_CONTEXT", "server")
    monkeypatch.setenv("DEPICTIO_S3_ROOT_PASSWORD", "a" * 32)
    monkeypatch.setenv("DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD", "")
    mod = _reload_settings_module()
    s = mod.Settings()
    # SecretStr keeps the real value out of repr/dump output
    assert "a" * 32 not in repr(s.s3)
    assert s.s3.aws_secret_access_key == "a" * 32


def test_client_context_skips_s3_check(monkeypatch):
    monkeypatch.setenv("DEPICTIO_CONTEXT", "client")
    monkeypatch.delenv("DEPICTIO_S3_ROOT_PASSWORD", raising=False)
    monkeypatch.delenv("DEPICTIO_MINIO_ROOT_PASSWORD", raising=False)
    mod = _reload_settings_module()
    mod.Settings()  # no raise


@pytest.mark.parametrize("weak_pw", ["minio123", "short"])
def test_server_context_rejects_weak_bootstrap_admin_password(monkeypatch, weak_pw):
    """minio123 is in _WEAK_PASSWORDS; passwords < 8 chars are rejected."""
    monkeypatch.setenv("DEPICTIO_CONTEXT", "server")
    monkeypatch.setenv("DEPICTIO_AUTH_SINGLE_USER_MODE", "false")
    monkeypatch.setenv("DEPICTIO_S3_ROOT_PASSWORD", "a" * 32)
    monkeypatch.setenv("DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD", weak_pw)
    mod = _reload_settings_module()
    with pytest.raises(Exception, match="DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD"):
        mod.Settings()


def test_server_context_allows_changeme_for_admin(monkeypatch):
    """changeme is intentionally allowed for the bootstrap admin (local dev default)."""
    monkeypatch.setenv("DEPICTIO_CONTEXT", "server")
    monkeypatch.setenv("DEPICTIO_AUTH_SINGLE_USER_MODE", "false")
    monkeypatch.setenv("DEPICTIO_S3_ROOT_PASSWORD", "a" * 32)
    monkeypatch.setenv("DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD", "changeme")
    mod = _reload_settings_module()
    mod.Settings()  # must not raise


# ---------------------------------------------------------------------------
# Mass-assignment guard on /register
# ---------------------------------------------------------------------------


def test_request_user_registration_drops_is_admin():
    """The model must not carry an is_admin field — clients can't self-promote."""
    from depictio.models.models.users import RequestUserRegistration

    req = RequestUserRegistration.model_validate(
        {"email": "u@example.com", "password": "p" * 16, "is_admin": True}
    )
    assert not hasattr(req, "is_admin"), (
        "RequestUserRegistration.is_admin must be removed to prevent self-promotion."
    )


# ---------------------------------------------------------------------------
# IDOR file-delete predicate
# ---------------------------------------------------------------------------


def test_file_delete_query_uses_caller_admin_flag():
    """Non-admin callers can only match files they own; admins match by id only.

    Pure-Python check on the predicate-building branch — we don't need a
    live Mongo, just that the wrong branch isn't taken.
    """
    import ast
    import inspect

    from depictio.api.v1.endpoints.files_endpoints import routes as files_routes

    source = inspect.getsource(files_routes.delete_file)
    tree = ast.parse(source)
    src = ast.unparse(tree)
    # The exploitable predicate from the original bug:
    assert '"permissions.owners.is_admin": True' not in src, (
        "File-delete predicate must NOT key off the file owner's admin flag — "
        "that lets any caller delete files whose owner happens to be admin."
    )
    assert "current_user.is_admin" in src, "File-delete must branch on the *caller's* admin flag."


# ---------------------------------------------------------------------------
# edit_password must await the async old-password check
# ---------------------------------------------------------------------------


def test_edit_password_awaits_old_password_check():
    """``_check_password`` is async — a missing ``await`` makes the call return a
    truthy coroutine, silently bypassing the old-password check. Pin the await.
    """
    import ast
    import inspect

    from depictio.api.v1.endpoints.user_endpoints import routes as user_routes

    tree = ast.parse(inspect.getsource(user_routes.edit_password))

    checked = False
    for node in ast.walk(tree):
        # Find the `not _check_password(...)` predicate and require it be awaited.
        if isinstance(node, ast.Call) and (
            isinstance(node.func, ast.Name) and node.func.id == "_check_password"
        ):
            parents = [a for a in ast.walk(tree) if isinstance(a, ast.Await) and a.value is node]
            assert parents, (
                "edit_password must `await _check_password(...)` — without await the "
                "old-password verification is bypassed entirely."
            )
            checked = True
    assert checked, "Expected edit_password to call _check_password()."


# ---------------------------------------------------------------------------
# PR-B — /advanced_viz/data must gate caller-supplied dc_ids
# ---------------------------------------------------------------------------


def test_advanced_viz_data_calls_dc_access_gate():
    """The data endpoint loads deltatables from caller-supplied ids — pin the
    `_assert_dc_access(...)` gate so it can't be silently dropped."""
    import inspect

    from depictio.api.v1.endpoints.advanced_viz_endpoints import routes as viz_routes

    src = inspect.getsource(viz_routes.fetch_advanced_viz_data)
    assert "_assert_dc_access(" in src, (
        "/advanced_viz/data must assert DC access before loading data — "
        "without it any caller can exfiltrate any data collection by id."
    )


def test_assert_dc_access_denies_non_member():
    """Non-admin callers with no owner/viewer/public match get a 404 (existence-
    hiding); admins skip the membership $or entirely."""
    from unittest.mock import MagicMock, patch

    from bson import ObjectId
    from fastapi import HTTPException

    from depictio.api.v1.endpoints.advanced_viz_endpoints.routes import _assert_dc_access

    dc_id = ObjectId()
    non_admin = MagicMock(is_admin=False, is_anonymous=False, id=ObjectId())
    admin = MagicMock(is_admin=True, is_anonymous=False, id=ObjectId())

    mock_collection = MagicMock()
    # The access query now resolves group membership from the groups
    # collection — stub it so the test never dials a real Mongo.
    mock_groups = MagicMock()
    mock_groups.find.return_value = []
    with (
        patch("depictio.api.v1.db.projects_collection", mock_collection),
        patch("depictio.api.v1.db.groups_collection", mock_groups),
    ):
        # Non-member, non-admin: denied with 404 and the query carries the
        # membership $or clause.
        mock_collection.find_one.return_value = None
        with pytest.raises(HTTPException) as exc_info:
            _assert_dc_access(dc_id, non_admin)
        assert exc_info.value.status_code == 404  # type: ignore[unresolved-attribute]
        assert "$or" in mock_collection.find_one.call_args[0][0]

        # Admin: membership filter skipped, no raise when the project exists.
        mock_collection.find_one.reset_mock()
        mock_collection.find_one.return_value = {"_id": ObjectId()}
        _assert_dc_access(dc_id, admin)
        assert "$or" not in mock_collection.find_one.call_args[0][0]


# ---------------------------------------------------------------------------
# PR-B — compute cache keys must be user-bound
# ---------------------------------------------------------------------------


def test_compute_cache_key_binds_user_id():
    """Identical payloads from different users must produce different job_ids,
    otherwise user B can read user A's cached compute result."""
    from depictio.api.v1.endpoints.advanced_viz_endpoints.routes import _compute_cache_key

    payload = {"dc_id": "abc", "method": "umap", "params": {"n_neighbors": 15}}
    key_a = _compute_cache_key(payload, "user-a")
    key_b = _compute_cache_key(payload, "user-b")
    assert key_a != key_b, "Cache key must bind user_id — payload-only keys are guessable."
    # Stable for the same user (cache still functions as a cache).
    assert key_a == _compute_cache_key(payload, "user-a")


# ---------------------------------------------------------------------------
# PR-B — /serve/image bucket lock + traversal hardening
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_serve_image_rejects_cross_bucket():
    """s3_path pointing at any bucket other than the configured one → 403."""
    from unittest.mock import MagicMock, patch

    from fastapi import HTTPException

    from depictio.api.v1.endpoints.files_endpoints import routes as files_routes

    mock_settings = MagicMock()
    mock_settings.s3.bucket = "depictio-bucket"
    with patch.object(files_routes, "settings", mock_settings):
        with pytest.raises(HTTPException) as exc_info:
            await files_routes.serve_image(s3_path="s3://other-bucket/some/image.png")
        assert exc_info.value.status_code == 403  # type: ignore[unresolved-attribute]


@pytest.mark.parametrize(
    "bad_key",
    [
        "",  # empty
        "../etc/secret.png",  # raw traversal
        "a/../../b.png",  # traversal that survives a naive prefix check
        "/absolute/path.png",  # absolute key
        "a/./b.png",  # non-canonical — rejected post-normalization
        "a//b.png",  # duplicate slash — rejected post-normalization
        "evil.txt",  # unsupported extension
    ],
)
def test_validate_image_path_rejects_traversal(bad_key):
    from depictio.api.v1.endpoints.files_endpoints.routes import _validate_image_path

    assert not _validate_image_path(bad_key)


@pytest.mark.parametrize("good_key", ["dc_id/run/image.png", "shot.JPG", "a/b/c/plot.webp"])
def test_validate_image_path_accepts_canonical_keys(good_key):
    from depictio.api.v1.endpoints.files_endpoints.routes import _validate_image_path

    assert _validate_image_path(good_key)


# ---------------------------------------------------------------------------
# PR-B — update_project_permissions mass-assignment guard
# ---------------------------------------------------------------------------


def test_update_project_permissions_validates_payload():
    """The route must persist schema-validated permissions (with the ≥1-owner
    invariant), never the raw caller-supplied dict."""
    import inspect

    from depictio.api.v1.endpoints.projects_endpoints import routes as project_routes

    src = inspect.getsource(project_routes.add_or_update_permission)
    assert "Permission.model_validate(" in src, (
        "Permissions payload must be validated through the Permission schema."
    )
    assert 'project["permissions"] = validated_permissions.dict()' in src, (
        "Only the validated permissions object may be persisted."
    )
    assert 'project["permissions"] = permission_request.permissions' not in src, (
        "Raw caller-supplied permissions dict must never be written (mass-assignment)."
    )
    assert "not validated_permissions.owners" in src, (
        "A project must keep at least one owner — the emptiness guard is required."
    )


# ---------------------------------------------------------------------------
# PR-B — /register account-enumeration guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_register_collapses_duplicate_email_to_generic_error():
    """Duplicate-email registration must return the same generic 400 as any
    other failure — 'User already exists' leaks which accounts exist."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException

    from depictio.api.v1.endpoints.user_endpoints import routes as user_routes
    from depictio.models.models.users import RequestUserRegistration

    registration = RequestUserRegistration(email="dup@example.com", password="p" * 16)
    mock_settings = MagicMock()
    mock_settings.auth.is_single_user_mode = False
    mock_settings.auth.is_public_mode = False
    mock_settings.auth.registration_disabled = False
    mock_settings.auth.is_password_login_disabled = False

    with (
        patch.object(user_routes, "settings", mock_settings),
        patch.object(user_routes, "enforce_rate_limit"),
        patch.object(
            user_routes,
            "_create_user_in_db",
            AsyncMock(return_value={"success": False, "message": "User already exists"}),
        ),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await user_routes.register(registration, MagicMock())

    assert exc_info.value.status_code == 400  # type: ignore[unresolved-attribute]
    detail = str(exc_info.value.detail)  # type: ignore[unresolved-attribute]
    assert "exist" not in detail.lower(), f"Enumeration leak in register error: {detail!r}"
    assert detail == user_routes._REGISTER_GENERIC_ERROR


@pytest.mark.asyncio
async def test_register_blocked_when_registration_disabled():
    """With DEPICTIO_AUTH_REGISTRATION_DISABLED set, /register must 403 before
    creating any user — only pre-provisioned accounts may log in."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException

    from depictio.api.v1.endpoints.user_endpoints import routes as user_routes
    from depictio.models.models.users import RequestUserRegistration

    registration = RequestUserRegistration(email="new@example.com", password="p" * 16)
    mock_settings = MagicMock()
    mock_settings.auth.is_single_user_mode = False
    mock_settings.auth.is_public_mode = False
    mock_settings.auth.registration_disabled = True

    create_user = AsyncMock()
    with (
        patch.object(user_routes, "settings", mock_settings),
        patch.object(user_routes, "enforce_rate_limit"),
        patch.object(user_routes, "_create_user_in_db", create_user),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await user_routes.register(registration, MagicMock())

    assert exc_info.value.status_code == 403  # type: ignore[unresolved-attribute]
    create_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_login_blocked_when_password_login_disabled():
    """With DEPICTIO_AUTH_PASSWORD_LOGIN_DISABLED set (and Google OAuth
    configured), /login must 403 before checking any credential, so the
    password door is closed rather than merely hidden in the UI."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException

    from depictio.api.v1.endpoints.user_endpoints import routes as user_routes

    mock_settings = MagicMock()
    mock_settings.auth.is_single_user_mode = False
    mock_settings.auth.is_password_login_disabled = True

    login_request = MagicMock(username="someone@example.com", password="hunter2hunter2")
    check_password = AsyncMock(return_value=True)
    with (
        patch.object(user_routes, "settings", mock_settings),
        patch.object(user_routes, "enforce_rate_limit"),
        patch.object(user_routes, "_check_password", check_password),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await user_routes.login(MagicMock(), login_request)

    assert exc_info.value.status_code == 403  # type: ignore[unresolved-attribute]
    # Refused before the credential is even looked at — a valid password must
    # not be a way around the setting.
    check_password.assert_not_awaited()


def test_password_login_disabled_is_ignored_without_sso():
    """The flag alone would leave a deployment with no way in, so the computed
    property only reports it as disabled once an OIDC provider is configured."""
    from depictio.api.v1.configs.settings_models import AuthConfig

    provider = {
        "id": "kc",
        "issuer": "https://idp.example.org/realms/example",
        "client_id": "depictio",
        "client_secret": "secret",
    }
    assert AuthConfig(password_login_disabled=True).is_password_login_disabled is False
    # A provider that is declared but not fully configured is no door either.
    assert (
        AuthConfig(
            password_login_disabled=True, oidc_providers=[{"id": "kc"}]
        ).is_password_login_disabled
        is False
    )
    assert (
        AuthConfig(
            password_login_disabled=True, oidc_providers=[provider]
        ).is_password_login_disabled
        is True
    )
    # The deprecated Google variables map onto a provider: still an SSO door.
    assert AuthConfig(
        password_login_disabled=True,
        google_oauth_enabled=True,
        google_oauth_client_id="id",
        google_oauth_client_secret="secret",
    ).is_password_login_disabled


@pytest.mark.asyncio
async def test_public_temporary_user_requires_the_access_code():
    """A protected public deployment must refuse a session to a caller that
    does not present the shared code, whatever the SPA chose to render."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException

    from depictio.api.v1.endpoints.user_endpoints import routes as user_routes

    mock_settings = MagicMock()
    mock_settings.auth.is_public_mode = True
    mock_settings.auth.verify_public_access_code.return_value = False

    create_temp = AsyncMock()
    with (
        patch.object(user_routes, "settings", mock_settings),
        patch.object(user_routes, "enforce_rate_limit"),
        patch.object(user_routes, "_create_temporary_user", create_temp),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await user_routes.create_temporary_user_public(MagicMock(), {"access_code": "wrong"})

    assert exc_info.value.status_code == 403  # type: ignore[unresolved-attribute]
    create_temp.assert_not_awaited()


def test_public_access_code_gates_only_public_mode():
    """The code is meaningless outside public mode, and an open public
    deployment must keep working with no code at all."""
    from depictio.api.v1.configs.settings_models import AuthConfig

    gated = AuthConfig(public_mode=True, public_access_code="s3cret")
    assert gated.is_public_access_code_required is True
    assert gated.verify_public_access_code("s3cret") is True
    assert gated.verify_public_access_code("nope") is False
    assert gated.verify_public_access_code(None) is False

    # Not public: the code gates nothing, so it must not report as required.
    assert AuthConfig(public_access_code="s3cret").is_public_access_code_required is False
    # Public with no code: unchanged, anyone gets a session.
    assert AuthConfig(public_mode=True).verify_public_access_code(None) is True


@pytest.mark.asyncio
async def test_sso_create_or_get_user_blocks_unknown_when_create_disallowed():
    """With registration disabled, SSO must not provision a new account for
    an unknown email — create_or_get_sso_user(allow_create=False) returns
    (None, False) instead of saving a user (the SSO registration bypass)."""
    from unittest.mock import AsyncMock, patch

    from depictio.api.v1.endpoints.auth_endpoints import utils as sso_utils

    with patch.object(sso_utils.UserBeanie, "find_one", AsyncMock(return_value=None)) as find_one:
        user, created = await sso_utils.create_or_get_sso_user(
            "stranger@example.com", allow_create=False
        )

    find_one.assert_awaited()
    assert user is None
    assert created is False


# ---------------------------------------------------------------------------
# PR-C — backup restore: backup_id format + path containment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_id",
    [
        "../../../../etc/passwd",
        "foo/bar",
        "abc",
        "20250627_12345",  # one digit short
        "20250627_123456.json",
        "",
    ],
)
def test_backup_id_format_rejected(bad_id):
    """backup_id is concatenated into a filename — anything but the canonical
    YYYYMMDD_HHMMSS timestamp must 422 before a path is built."""
    from fastapi import HTTPException

    from depictio.api.v1.endpoints.backup_endpoints.routes import _validate_backup_id

    with pytest.raises(HTTPException) as exc_info:
        _validate_backup_id(bad_id)
    assert exc_info.value.status_code == 422  # type: ignore[unresolved-attribute]


def test_backup_id_canonical_format_accepted(tmp_path):
    from depictio.api.v1.endpoints.backup_endpoints.routes import (
        _resolve_backup_path,
        _validate_backup_id,
    )

    _validate_backup_id("20250627_123456")  # no raise
    resolved = _resolve_backup_path(str(tmp_path), "20250627_123456")
    assert resolved.endswith("depictio_backup_20250627_123456.json")


# ---------------------------------------------------------------------------
# PR-C — migrate /export-project SSRF gate
# ---------------------------------------------------------------------------


def test_export_project_rejects_unlisted_s3_endpoint():
    """Caller-supplied S3 endpoints are rejected unless they match the
    deployment's own S3 endpoint or the operator allowlist (default empty)."""
    from unittest.mock import MagicMock, patch

    from fastapi import HTTPException

    from depictio.api.v1.endpoints.migrate_endpoints import routes as migrate_routes

    mock_settings = MagicMock()
    mock_settings.s3.endpoint_url = "http://s3:9000"
    mock_settings.backup.migration_allowed_s3_endpoints = ["https://allowed.example.com"]

    with patch.object(migrate_routes, "settings", mock_settings):
        # Arbitrary external endpoint → 403 (SSRF/exfiltration gate).
        with pytest.raises(HTTPException) as exc_info:
            migrate_routes._validate_target_s3_endpoint(
                {"endpoint_url": "http://169.254.169.254/latest/meta-data"}
            )
        assert exc_info.value.status_code == 403  # type: ignore[unresolved-attribute]

        # Own S3 endpoint → allowed (self-migration).
        migrate_routes._validate_target_s3_endpoint({"endpoint_url": "http://s3:9000"})

        # Allowlisted endpoint → allowed; near-miss port → 403.
        migrate_routes._validate_target_s3_endpoint({"endpoint_url": "https://allowed.example.com"})
        with pytest.raises(HTTPException) as exc_info:
            migrate_routes._validate_target_s3_endpoint(
                {"endpoint_url": "https://allowed.example.com:9999"}
            )
        assert exc_info.value.status_code == 403  # type: ignore[unresolved-attribute]

        # Missing/malformed endpoint → 400.
        with pytest.raises(HTTPException) as exc_info:
            migrate_routes._validate_target_s3_endpoint({"endpoint_url": ""})
        assert exc_info.value.status_code == 400  # type: ignore[unresolved-attribute]


@pytest.mark.asyncio
async def test_register_blocked_when_password_login_disabled():
    """On an SSO-only instance /register must 403: a password account could
    never sign in. registration_disabled stays off so SSO can still create
    accounts on first login."""
    from unittest.mock import MagicMock, patch

    from fastapi import HTTPException

    from depictio.api.v1.endpoints.user_endpoints import routes as user_routes

    mock_settings = MagicMock()
    mock_settings.auth.is_single_user_mode = False
    mock_settings.auth.is_public_mode = False
    mock_settings.auth.registration_disabled = False
    mock_settings.auth.is_password_login_disabled = True

    registration = MagicMock(email="someone@example.com")
    with (
        patch.object(user_routes, "settings", mock_settings),
        patch.object(user_routes, "enforce_rate_limit"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await user_routes.register(registration, MagicMock())

    assert exc_info.value.status_code == 403  # type: ignore[unresolved-attribute]
