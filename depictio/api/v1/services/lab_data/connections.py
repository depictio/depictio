"""The platform tokens users chose to keep in their profile, encrypted.

Off unless ``DEPICTIO_LAB_DATA_REMEMBER_TOKENS``: a LabID token can write as well
as read, so an instance that keeps them holds more than the import needs. A
token is never sent back to a browser, logged or included in a backup.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import Any

from bson import ObjectId

from depictio.api.v1 import db
from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.configs.settings_models import LabDataPlatform
from depictio.api.v1.crypto import InvalidToken, decrypt_secret, encrypt_secret
from depictio.models.timestamps import utc_now_naive

from . import store
from .source import LabAccount


def available() -> bool:
    return settings.lab_data.remember_tokens and store.available()


def ensure_indexes() -> None:
    collection = db.lab_connections_collection
    db.safe_create_index(collection, [("expires_at", 1)], name="expiry", expireAfterSeconds=0)


def _key(user_id: Any, platform_id: str) -> dict[str, Any]:
    return {"_id": f"{user_id}:{platform_id}"}


def _expiry(token: str) -> datetime | None:
    """When a JWT ends, as it says itself; None for a token that does not say."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return datetime.fromtimestamp(claims["exp"], UTC).replace(tzinfo=None)
    except (IndexError, KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def save(user_id: Any, platform: LabDataPlatform, token: str, account: LabAccount) -> None:
    doc = {
        "owner_id": ObjectId(str(user_id)),
        "platform_id": platform.id,
        # The token is only for the address it was given for.
        "url": platform.url,
        "username": account.username,
        "token_enc": encrypt_secret(token),
        "connected_at": utc_now_naive(),
        "expires_at": _expiry(token),
    }
    db.lab_connections_collection.replace_one(
        _key(user_id, platform.id), {**_key(user_id, platform.id), **doc}, upsert=True
    )


def find(user_id: Any, platform: LabDataPlatform) -> dict[str, Any] | None:
    """The user's connection, unless it ended or was made for another address."""
    if not available():
        return None
    doc = db.lab_connections_collection.find_one(_key(user_id, platform.id))
    if doc is None or doc["url"] != platform.url:
        return None
    ended = doc["expires_at"] is not None and doc["expires_at"] <= utc_now_naive()
    return None if ended else doc


def token_of(user_id: Any, platform: LabDataPlatform) -> str | None:
    doc = find(user_id, platform)
    if doc is None:
        return None
    try:
        return decrypt_secret(doc["token_enc"])
    except InvalidToken:  # the instance's secrets key was replaced
        forget(user_id, platform.id)
        return None


def forget(user_id: Any, platform_id: str) -> None:
    db.lab_connections_collection.delete_one(_key(user_id, platform_id))


def forget_user(user_id: Any) -> None:
    """With a deleted account. Never raises: :func:`clean_up` finishes the job."""
    try:
        db.lab_connections_collection.delete_many({"owner_id": ObjectId(str(user_id))})
    except Exception as exc:
        logger.warning(f"Lab connections of a deleted user not removed ({type(exc).__name__}).")


def clean_up() -> None:
    """Drop the tokens of deleted users, and all of them where none is kept any more."""
    collection = db.lab_connections_collection
    if not settings.lab_data.remember_tokens:
        collection.delete_many({})
        return
    owners = collection.distinct("owner_id")
    known = {user["_id"] for user in db.users_collection.find({"_id": {"$in": owners}}, {"_id": 1})}
    collection.delete_many({"owner_id": {"$in": [uid for uid in owners if uid not in known]}})
