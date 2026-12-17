"""Indexes of the ``comment_threads`` collection."""

from __future__ import annotations

from pymongo import ASCENDING

from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.db import comment_threads_collection, safe_create_index


def ensure_comment_indexes() -> None:
    """Create the comment-thread indexes. Idempotent.

    Never raises: a missing index slows listing down, it must not break boot.
    """
    try:
        safe_create_index(
            comment_threads_collection,
            [("anchor.dashboard_id", ASCENDING), ("anchor.component_index", ASCENDING)],
        )
        safe_create_index(comment_threads_collection, "parent_dashboard_id")
        safe_create_index(comment_threads_collection, "project_id")
        safe_create_index(comment_threads_collection, "dedupe_key", sparse=True)
        safe_create_index(comment_threads_collection, "run_id", sparse=True)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(f"comments: failed to ensure comment_threads indexes: {exc}")
