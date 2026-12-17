"""
System initialization module for Depictio API.

Handles the orchestration of startup tasks including S3 storage checks,
database initialization, and bucket creation.
"""

from typing import Any

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.configs.settings_models import S3DepictioCLIConfig
from depictio.api.v1.db_init import initialize_db
from depictio.api.v1.endpoints.user_endpoints.core_functions import (
    _create_anonymous_user,
    _demote_anonymous_user_admin,
)
from depictio.api.v1.endpoints.utils_endpoints.core_functions import create_bucket
from depictio.models.storage import check_instance_storage


async def run_initialization(
    checks: list[str] | None = None, s3_config_input: S3DepictioCLIConfig | None = None
) -> dict[str, Any]:
    """
    Orchestrate system initialization in a logical order.

    Performs the following steps:
    1. S3 storage accessibility check
    2. Database initialization (users, groups, agent config)
    3. S3 bucket creation
    4. Anonymous user setup (if unauthenticated mode is enabled)

    Args:
        checks: Optional list of S3 checks to perform.
        s3_config_input: Optional S3 configuration (defaults to internal config).

    Returns:
        Dictionary containing initialization status and configuration.
    """
    logger.info("Starting system initialization...")

    # The instance backend's own section, unless a caller hands an S3 one in.
    storage_cfg: Any = settings if s3_config_input is None else s3_config_input
    if s3_config_input is None:
        s3_config_input = settings.s3

    admin_user = await initialize_db()

    if admin_user:
        logger.info(f"Admin user retrieved: {admin_user.email}")
        try:
            create_bucket(admin_user)
        except Exception as e:
            logger.error(f"Error creating bucket: {e}")
    else:
        logger.warning("No admin user available, skipping bucket creation")

    # Verify storage only once the bucket exists: on a fresh deployment nothing
    # provisions it ahead of the app, so create_bucket() above is what creates
    # it. Checking any earlier fails startup on empty storage. create_bucket()
    # logs and swallows its own errors, so these checks are still what turns
    # genuinely broken storage into a refusal to start.
    #
    # "bucket" (HeadBucket) + "write" (put/delete a test object) are scoped to
    # the configured bucket and are what actually matters for startup. "s3"
    # (ListBuckets) is account-wide and fails outright against a
    # least-privilege, bucket-scoped credential (e.g. EMBL's NetApp S3
    # buckets, which only ever issue per-bucket keys) even when that
    # credential works fine for everything the app actually does.
    check_instance_storage(storage_cfg, checks or ["bucket", "write"])

    from depictio.api.v1.db import initialization_collection

    init_data: dict[str, Any] = {
        "initialization_complete": True,
        "admin_user_id": admin_user.id if admin_user else None,
        "s3_checks": checks,
        "s3_config": s3_config_input.model_dump_json(),
    }

    initialization_collection.insert_one(init_data)

    # Anonymous user record exists only as the `get_user_or_anonymous` fallback
    # identity for unauthed requests in single-user / public mode. No token is
    # provisioned for it — single-user mints a fresh short-lived token for the
    # admin on /auth, and public/demo mints a temporary user.
    if settings.auth.requires_anonymous_user:
        anon = await _create_anonymous_user()
        if anon:
            logger.info(
                f"Anonymous user record ready (single_user={settings.auth.is_single_user_mode}, "
                f"public={settings.auth.is_public_mode}, admin={anon.is_admin})"
            )
    elif not settings.auth.is_demo_mode:
        # This instance no longer uses the anonymous fallback identity. One
        # that used to (e.g. a former single-user deployment) may still hold an
        # anonymous user with admin rights — demote it so the mode switch
        # does not leave an admin account behind.
        await _demote_anonymous_user_admin()

    logger.info("System initialization complete.")
    return init_data
