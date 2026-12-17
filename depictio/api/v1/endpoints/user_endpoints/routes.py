import asyncio
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta
from typing import Annotated, Any

from beanie import PydanticObjectId
from bson import ObjectId
from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, Field

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.configs.settings_models import (
    local_data_roots_enabled,
    remote_browse_enabled,
)
from depictio.api.v1.db import users_collection
from depictio.api.v1.endpoints.user_endpoints.agent_config_utils import (
    _generate_agent_config,
    cli_config_to_payload,
)
from depictio.api.v1.endpoints.user_endpoints.core_functions import (
    _add_token,
    _async_fetch_user_from_email,
    _async_fetch_user_from_id,
    _async_fetch_user_from_token,
    _check_if_token_is_valid,
    _check_password,
    _cleanup_expired_temporary_users,
    _create_magic_link_ticket,
    _create_temporary_user,
    _create_temporary_user_session,
    _create_user_in_db,
    _default_admin,
    _delete_token,
    _edit_password,
    _get_anonymous_user_session,
    _hash_password,
    _list_tokens,
    _provision_user,
    _purge_expired_tokens,
    _redeem_magic_link_ticket,
    _set_default_admin_credentials,
    _token_fingerprint,
)
from depictio.api.v1.endpoints.user_endpoints.rate_limit import (
    clear_account_failures,
    enforce_account_lockout,
    enforce_failure_limit,
    enforce_rate_limit,
    record_account_failure,
    record_failure,
    reserve_failure_slot,
)
from depictio.api.v1.endpoints.user_endpoints.utils import (
    create_access_token,
)
from depictio.api.v1.internal_access import reader_for_request
from depictio.api.v1.permissions import is_internal_reader_id
from depictio.api.v1.services import avatars as avatar_service
from depictio.api.v1.services.usage_stats import record_login
from depictio.models.models.users import (
    RequestAdminCreateUser,
    RequestAdminCredentials,
    RequestEditPassword,
    RequestUserRegistration,
    TokenBeanie,
    TokenData,
    User,
    UserBase,
    UserBaseUI,
    UserBeanie,
)

auth_endpoint_router = APIRouter()


# OAuth2 scheme — strict (raises 401 if Authorization header is missing)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/depictio/api/v1/auth/login")

# Optional OAuth2 scheme for anonymous-tolerant endpoints. ``auto_error=False``
# lets missing/invalid Authorization headers reach the dependent function so
# its single-user / public-mode anonymous fallback can run instead of FastAPI
# returning 401 before the function executes.
oauth2_scheme_optional = OAuth2PasswordBearer(
    tokenUrl="/depictio/api/v1/auth/login",
    auto_error=False,
)


def _is_valid_internal_api_key(api_key: str | None) -> bool:
    """Constant-time comparison of the presented API key against the configured one.

    Uses ``hmac.compare_digest`` to avoid leaking the key via timing. Guards for
    ``None``/missing configured key first, since ``compare_digest`` requires both
    operands to be ``str``/``bytes``.
    """
    expected = settings.auth.internal_api_key
    if not api_key or not expected:
        return False
    return hmac.compare_digest(api_key, expected)


# Routes a user flagged ``must_change_password`` may still reach: their own
# identity (so the UI can render the change-password form), the password
# change itself, and logout. Everything else answers 403 until the person
# replaces the password someone else chose for them.
_MUST_CHANGE_PASSWORD_EXEMPT_PATHS = (
    "/auth/me",
    "/auth/me/optional",
    "/auth/edit_password",
    "/auth/logout",
)

_MUST_CHANGE_PASSWORD_ERROR = "Change your password first."


def _must_change_password_exempt(request: Request | None) -> bool:
    """True when the request targets a route exempt from the password-change gate.

    Matched on the concrete URL path (the suffixes are plain, unparameterized
    routes). ``scope["route"].path`` is unreliable across FastAPI internals:
    depending on how the router was assembled it can be the bare "/me" or the
    full "/depictio/api/v1/auth/me", so it is only a fallback.
    """
    if request is None:
        return False
    path = getattr(getattr(request, "url", None), "path", None)
    if not path:
        route = getattr(request, "scope", {}).get("route")
        path = getattr(route, "path", None)
    if not path:
        return False
    return any(path.endswith(suffix) for suffix in _MUST_CHANGE_PASSWORD_EXEMPT_PATHS)


async def _request_proves_public_access_code(request: Request | None) -> bool:
    """Check the request's access code exactly like ``create_temporary_user``.

    The code travels in the JSON body field ``access_code``, the same way
    POST /auth/public/create_temporary_user reads it. A request with no body
    (any GET, an empty POST) or a non-JSON body proves nothing.
    """
    if request is None:
        return False
    candidate = None
    try:
        body = await request.body()
    except Exception:  # noqa: BLE001 - an unreadable body proves nothing
        return False
    if body:
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            candidate = payload.get("access_code")
    return bool(settings.auth.verify_public_access_code(candidate))


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    request: Request = None,  # type: ignore[assignment]
) -> User:
    """Get the currently authenticated user from the JWT token.

    Args:
        token: JWT access token from the Authorization header.
        request: The incoming request, used to exempt the routes a user
            flagged ``must_change_password`` still needs.

    Returns:
        The authenticated User object.

    Raises:
        HTTPException: 401 if token is invalid or user not found.
        HTTPException: 403 if the user must change their password first.
    """
    if token is None:
        raise HTTPException(status_code=401, detail="Invalid token")

    user = await _async_fetch_user_from_token(token)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    # The internal reader (#1526) is never stored and is never issued a
    # token; an account carrying its id prefix must not authenticate as it.
    if is_internal_reader_id(getattr(user, "id", None)):
        raise HTTPException(status_code=401, detail="Invalid token")

    # Enforced here, once, for every authenticated route rather than per
    # endpoint. Login still succeeds so the UI can show the change form.
    if getattr(user, "must_change_password", False) and not _must_change_password_exempt(request):
        raise HTTPException(status_code=403, detail=_MUST_CHANGE_PASSWORD_ERROR)

    return user


async def get_user_or_anonymous(
    token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
    request: Request = None,  # type: ignore[assignment]
) -> User:
    """Get the authenticated user or anonymous user if unauthenticated mode is enabled.

    Attempts to authenticate with the provided token first. If no token or invalid token,
    and unauthenticated mode is enabled, returns the anonymous user.

    Args:
        request: The incoming request, used for the public access-code check.
        token: Optional JWT access token from the Authorization header.

    Returns:
        The authenticated User object or anonymous user.

    Raises:
        HTTPException: 401 if token is invalid and unauthenticated mode is disabled.
    """
    # First try to authenticate with token if provided
    if token is not None:
        try:
            return await get_current_user(token, request)
        except HTTPException as exc:
            # The password-change gate is not a fallback candidate: a user
            # flagged ``must_change_password`` must not slip into the
            # anonymous identity (an admin in single-user mode).
            if exc.status_code == 403:
                raise
            # Token is invalid, fall through to anonymous user logic if in unauthenticated mode
            pass

    # If no token provided or token is invalid, check if public/single-user mode allows anonymous access
    if settings.auth.is_public_mode or settings.auth.is_single_user_mode:
        # A code-gated public deployment must not hand the anonymous identity
        # to a request that has not proved the shared code — the same check
        # POST /auth/public/create_temporary_user applies.
        if settings.auth.is_public_access_code_required and not (
            await _request_proves_public_access_code(request)
        ):
            raise HTTPException(status_code=401, detail="Invalid token")
        anon = await UserBeanie.find_one({"email": settings.auth.anonymous_user_email})
        if anon:
            return anon
    elif token is None:
        # Internal read-only access (#1526): a request with no token at all,
        # from an allowed network, on a read route listed in
        # `internal_access`. A request that sent a token, even an expired one,
        # is answered 401 so the client renews it rather than silently
        # becoming the reader.
        reader = reader_for_request(request)
        if reader is not None:
            return reader

    # No token and not in unauthenticated mode, or anonymous user not found
    raise HTTPException(status_code=401, detail="Invalid token")


#: Rate-limit bucket of wrong passwords on `/login`.
_LOGIN_FAILURES = "login/failures"


@auth_endpoint_router.post("/login", response_model=TokenBeanie)
async def login(
    request: Request,
    login_request: OAuth2PasswordRequestForm = Depends(),
) -> TokenBeanie:
    """Authenticate user and return access token.

    Validates user credentials and returns a JWT token for API access.
    In unauthenticated mode, returns the anonymous user's token.

    Args:
        request: Incoming request (used for per-IP rate limiting).
        login_request: OAuth2 form containing username (email) and password.

    Returns:
        TokenBeanie with access token and metadata.

    Raises:
        HTTPException: 401 if credentials are invalid.
        HTTPException: 429 if too many requests from the same IP.
    """
    # A public instance's password door faces the whole internet and, there,
    # only exists so its admins can get in (no registration, guests get
    # temporary accounts). Single-user mode has no password to guess.
    public_door = settings.auth.is_public_mode and not settings.auth.is_single_user_mode

    if settings.auth.is_single_user_mode:
        admin = await _default_admin()
        if not admin:
            raise HTTPException(status_code=500, detail="Admin user not found in single-user mode")
        token_name = f"{admin.email}_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        token_data = TokenData(name=token_name, token_lifetime="short-lived", sub=admin.id)
        token = await _add_token(token_data)
        if token is None:
            raise HTTPException(status_code=500, detail="Failed to create session token")
        token.logged_in = True
        await record_login(admin, "single_user", request)
        return token

    # Instances that source every account from one identity provider can close
    # this door (`DEPICTIO_AUTH_PASSWORD_LOGIN_DISABLED`). Checked after the
    # single-user branch above, which has no password to refuse, and read
    # through the computed property so it only bites when Google OAuth is
    # actually configured.
    if settings.auth.is_password_login_disabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password sign-in is disabled on this instance. Use single sign-on.",
        )

    if public_door:
        enforce_account_lockout(login_request.username, fail_closed=True)

    # Redis-backed per-IP limit on WRONG passwords, to slow credential stuffing
    # / brute force. The attempt takes its place before the (slow) password
    # check, so concurrent guesses cannot all slip under the limit; a correct
    # password gives it back (a room signing in at once must not lock itself
    # out). No instance-wide cap (one visitor failing on purpose must not lock
    # everybody out; the per-account lockout covers a guesser spread over many
    # addresses). Fail-open if Redis is down, except on a public instance.
    slot = reserve_failure_slot(
        request,
        _LOGIN_FAILURES,
        max_per_ip=settings.auth.login_failures_per_ip_max,
        window_s=settings.auth.login_window_s,
        fail_closed=public_door,
        log_as="Login limit reached",
    )
    try:
        password_valid = await _check_password(login_request.username, login_request.password)
    except BaseException:
        slot.release()  # an error is not a wrong password
        raise
    if not password_valid:
        # the slot stays taken: it is this address's failure
        if public_door:
            record_account_failure(login_request.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    slot.release()

    token_name = f"{login_request.username}_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    user = await _async_fetch_user_from_email(login_request.username)
    if public_door:
        clear_account_failures(login_request.username)
        if not user.is_admin:
            # Admins only, answered as a wrong password would be: a distinct
            # refusal would tell a guesser the password was right. SSO is
            # unaffected.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
            )
    token_data = TokenData(name=token_name, token_lifetime="short-lived", sub=user.id)
    token = await _add_token(token_data)
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token with the same name already exists",
        )
    token.logged_in = True
    await record_login(user, "password", request)
    return token


@auth_endpoint_router.post("/create_token", include_in_schema=True, deprecated=True)
async def create_token(
    token_data: TokenData,
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> TokenBeanie:
    """Create a new API token for a user.

    Deprecated: api-key-gated provisioning endpoint with no remaining callers
    (clients use the user-scoped /auth/me/tokens). Scheduled for removal.

    Internal endpoint that requires API key authentication.

    Args:
        token_data: Token configuration including name, lifetime, and user ID.
        api_key: Internal API key for authentication.

    Returns:
        Created TokenBeanie with access token and metadata.

    Raises:
        HTTPException: 403 if API key is invalid.
        HTTPException: 400 if token with same name already exists.
    """
    logger.warning("DEPRECATED endpoint auth/create_token called; scheduled for removal.")
    if not _is_valid_internal_api_key(api_key):
        raise HTTPException(status_code=403, detail="Invalid API key")

    token = await _add_token(token_data)
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token with the same name already exists",
        )

    return token


async def _rearm_temporary_user_expiry(user: UserBeanie | None) -> None:
    """Slide a temporary (public/demo) user's TTL on each token refresh.

    Public/demo visitors are minted a temporary user whose ``expiration_time``
    governs when ``_cleanup_expired_temporary_users`` deletes them. Re-arming the
    TTL whenever an active session refreshes its access token keeps a still-browsing
    visitor authorized for the duration of their session, so they never lapse back
    to the ``anonymous`` fallback identity mid-session. Abandoned sessions stop
    refreshing and lapse after the window (bounded by the 7-day refresh token).
    Non-temporary users are left untouched.
    """
    if user is None or not getattr(user, "is_temporary", False):
        return
    user.expiration_time = datetime.now() + timedelta(
        hours=settings.auth.temporary_user_expiry_hours,
        minutes=settings.auth.temporary_user_expiry_minutes,
    )
    await user.save()


# ── Pipeline provisioning + passwordless magic-link login ──────────────────────


class _ProvisionUserRequest(BaseModel):
    """Body for POST /auth/provision_user."""

    email: EmailStr


class _ExchangeMagicLinkRequest(BaseModel):
    """Body for POST /auth/magic/exchange — the opaque ticket from the URL."""

    ticket: str


def _require_provisioning_key(api_key: str) -> None:
    """Gate provisioning endpoints on the dedicated provisioning secret.

    The endpoints are disabled (503) when no key is configured, so an instance
    never silently exposes account creation; a wrong key is rejected (403).
    """
    configured = settings.auth.provisioning_api_key
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="User provisioning is not enabled on this instance",
        )
    # Constant time: a byte-by-byte `!=` leaks how much of the key matched.
    if not hmac.compare_digest(str(api_key or "").encode(), str(configured).encode()):
        raise HTTPException(status_code=403, detail="Invalid provisioning API key")


def _require_magic_link_enabled() -> None:
    """Disable provisioning + magic-link login in single-user mode.

    Single-user mode is a personal, self-hosted instance with one admin and
    authentication effectively bypassed (the anonymous user is granted admin),
    so per-user provisioning and passwordless magic-link login are meaningless
    there — the whole flow is gated off.
    """
    if settings.auth.is_single_user_mode:
        raise HTTPException(
            status_code=403,
            detail="Provisioning and magic-link login are disabled in single-user mode",
        )


@auth_endpoint_router.post("/provision_user", include_in_schema=True)
async def provision_user_endpoint(
    request: _ProvisionUserRequest,
    api_key: str = Header(..., description="Provisioning API key"),
) -> dict:
    """Create-or-get a passwordless user and return a long-lived run token.

    Called by pipelines (gated by the provisioning API key) so the CLI can act
    as ``email`` for the rest of a run. Idempotent: re-running for the same
    email returns a fresh token for the existing user.
    """
    _require_magic_link_enabled()
    _require_provisioning_key(api_key)
    result = await _provision_user(request.email)
    user = result["user"]
    token = result["token"]
    return {
        "user_id": str(user.id),
        "email": user.email,
        "is_admin": user.is_admin,
        "created": result["created"],
        "token": {
            "access_token": token.access_token,
            "refresh_token": token.refresh_token,
            "expire_datetime": token.expire_datetime.strftime("%Y-%m-%d %H:%M:%S"),
            "refresh_expire_datetime": token.refresh_expire_datetime.strftime("%Y-%m-%d %H:%M:%S"),
            "name": token.name,
            "token_lifetime": token.token_lifetime,
            "token_type": token.token_type,
        },
    }


@auth_endpoint_router.post("/me/magic_link", include_in_schema=True)
async def create_my_magic_link(
    current_user: UserBeanie = Depends(get_current_user),
) -> dict:
    """Mint a short-lived, single-use magic-link login ticket for the caller.

    Bearer-authed: the CLI calls this *as the provisioned user* at the end of a
    run (once the dashboard exists) so the link's lifetime starts when it is
    handed out, not when the long pipeline began.
    """
    _require_magic_link_enabled()
    ticket = await _create_magic_link_ticket(
        current_user.id,  # type: ignore[invalid-argument-type]
        expiry_minutes=settings.auth.magic_link_expiry_minutes,
    )
    base = f"{settings.viewer.external_url}/auth/magic"
    return {
        "ticket": ticket.ticket,
        "expire_datetime": ticket.expire_datetime.isoformat(),
        # The secret rides in the URL fragment so it stays out of server/proxy
        # access logs and Referer headers. The viewer reads it from the hash.
        "login_url": f"{base}#ticket={ticket.ticket}",
    }


@auth_endpoint_router.post("/magic/exchange", include_in_schema=True)
async def exchange_magic_link(request: _ExchangeMagicLinkRequest) -> dict:
    """Redeem a magic-link ticket for a browser session (public, single-use)."""
    _require_magic_link_enabled()
    return await _redeem_magic_link_ticket(request.ticket)


#: How long a just-rotated refresh token still answers a second presentation
#: (two tabs refreshing at once). Past it, the same token means reuse.
_REFRESH_GRACE_SECONDS = 30


def _sha256_hex(value: str) -> str:
    """Hex sha256 of a token, for storing and matching refresh-token hashes."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _refresh_session(refresh_token: str) -> dict:
    """Refresh a session, rotating its tokens. Shared by both refresh routes.

    On a successful refresh the refresh token itself is rotated: the document
    keeps only the *hash* of the token that was retired, plus when it was
    rotated. Presenting that retired token again is either a second tab racing
    the same refresh (inside the grace window — it gets the current pair back,
    no new rotation) or reuse of a consumed token, which means it leaked: the
    whole token document (the session) is deleted and the request gets 401.

    Args:
        refresh_token: The refresh token presented by the client.

    Returns:
        Dict with the new access_token, refresh_token and their expiry
        timestamps.

    Raises:
        HTTPException: 401 if the refresh token is invalid, expired or reused.
        HTTPException: 403 if the user must change their password first.
    """
    now = datetime.now()
    token_doc = await TokenBeanie.find_one(
        {"refresh_token": refresh_token, "refresh_expire_datetime": {"$gt": now}}
    )

    within_grace = False
    if token_doc is None:
        # Not the current refresh token: either the one retired moments ago,
        # or a consumed one replayed.
        rotated = await TokenBeanie.find_one(
            {"previous_refresh_token_hash": _sha256_hex(refresh_token)}
        )
        if rotated is None:
            raise HTTPException(401, "Invalid refresh token")
        if (
            rotated.previous_refresh_rotated_at is not None
            and now - rotated.previous_refresh_rotated_at
            <= timedelta(seconds=_REFRESH_GRACE_SECONDS)
            and rotated.refresh_expire_datetime > now
        ):
            token_doc = rotated
            within_grace = True
        else:
            logger.warning(
                "Refresh-token reuse detected [%s]; revoking the whole session",
                _token_fingerprint(refresh_token),
            )
            await rotated.delete()
            raise HTTPException(401, "Invalid refresh token")

    user = await UserBeanie.find_one({"_id": token_doc.user_id})
    # A person the admin signed in with a shared password refreshes nothing
    # until they have chosen their own (mirrors the get_current_user gate).
    if getattr(user, "must_change_password", False):
        raise HTTPException(status_code=403, detail=_MUST_CHANGE_PASSWORD_ERROR)

    if within_grace:
        # A racing tab gets back the pair the first refresh minted, unchanged.
        return {
            "access_token": token_doc.access_token,
            "expire_datetime": token_doc.expire_datetime,
            "refresh_token": token_doc.refresh_token,
            "refresh_expire_datetime": token_doc.refresh_expire_datetime,
            "token_type": "bearer",
        }

    token_data = TokenData(name=token_doc.name, sub=user.id)
    new_access_token, expire_datetime = await create_access_token(token_data, expiry_hours=1)
    # A fresh opaque refresh secret. Refresh tokens are only ever compared as
    # strings (never decoded), so a random value both stays unique across
    # same-second rotations — a JWT minted in the same second as the one it
    # retires would be byte-identical — and leaks no claims.
    new_refresh_token = secrets.token_urlsafe(48)
    # The new refresh token inherits the session's expiry: rotation must not
    # turn a 7-day sign-in into a session that never ends.
    expire_refresh = token_doc.refresh_expire_datetime

    # Keep only the hash of the token being retired — its plaintext dies here.
    token_doc.previous_refresh_token_hash = _sha256_hex(refresh_token)
    token_doc.previous_refresh_rotated_at = now
    token_doc.access_token = new_access_token
    token_doc.expire_datetime = expire_datetime
    token_doc.refresh_token = new_refresh_token
    token_doc.refresh_expire_datetime = expire_refresh
    await token_doc.save()

    # Keep an active public/demo visitor authorized for the duration of their session.
    await _rearm_temporary_user_expiry(user)

    return {
        "access_token": new_access_token,
        "expire_datetime": expire_datetime,
        "refresh_token": new_refresh_token,
        "refresh_expire_datetime": expire_refresh,
        "token_type": "bearer",
    }


@auth_endpoint_router.post("/refresh", include_in_schema=True)
async def refresh_token_browser(request: dict) -> dict:
    """Browser-safe refresh: uses the refresh token as the only credential.

    Mirrors ``/auth/refresh_token`` but without the internal-api-key
    requirement so SPAs (the React viewer) can call it directly. The refresh
    token itself is treated as the authenticating secret, and is rotated on
    every successful refresh — the response carries the new pair.

    Args:
        request: Dict containing 'refresh_token' key.

    Returns:
        Dict with the new access_token and refresh_token (plus their expiry
        timestamps).

    Raises:
        HTTPException: 400 if no refresh_token was sent.
        HTTPException: 401 if refresh token is invalid, expired or reused.
        HTTPException: 403 if the user must change their password first.
    """
    refresh_token = request.get("refresh_token")
    if not refresh_token:
        raise HTTPException(status_code=400, detail="Missing refresh_token")
    return await _refresh_session(refresh_token)


@auth_endpoint_router.post("/refresh_token", include_in_schema=True, deprecated=True)
async def refresh_token_endpoint(
    request: dict,
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> dict:
    """Refresh an access token using a valid refresh token.

    Deprecated: api-key-gated mirror of /auth/refresh (which clients use)
    with no remaining callers. Scheduled for removal.

    Args:
        request: Dict containing 'refresh_token' key.
        api_key: Internal API key for authentication.

    Returns:
        Dict with the new access_token and refresh_token (plus their expiry
        timestamps), exactly like /auth/refresh.

    Raises:
        HTTPException: 403 if API key is invalid.
        HTTPException: 401 if refresh token is invalid, expired or reused.
    """
    logger.warning("DEPRECATED endpoint auth/refresh_token called; scheduled for removal.")
    if not _is_valid_internal_api_key(api_key):
        raise HTTPException(status_code=403, detail="Invalid API key")

    refresh_token = request.get("refresh_token")
    if not refresh_token:
        raise HTTPException(status_code=400, detail="Missing refresh_token")
    return await _refresh_session(refresh_token)


@auth_endpoint_router.post("/logout", include_in_schema=True)
async def logout(
    token: Annotated[str, Depends(oauth2_scheme)],
    current_user: UserBeanie = Depends(get_current_user),
) -> dict:
    """Revoke the caller's session server-side.

    Deletes the token document the bearer access token resolves to, so the
    session's refresh token dies with it: a copy of the browser's localStorage
    (or a stolen refresh token) can no longer revive the session. Clients
    call this best-effort while signing out and clear their local copy
    regardless of the outcome.

    Raises:
        HTTPException: 401 if the bearer token does not authenticate.
    """
    token_doc = await TokenBeanie.find_one({"access_token": token})
    if token_doc is not None:
        await token_doc.delete()
    return {"success": True}


@auth_endpoint_router.get("/fetch_user/from_token", include_in_schema=True)
async def api_fetch_user_from_token(
    token: str,
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> User:
    """Fetch user by access token.

    Args:
        token: JWT access token to look up.
        api_key: Internal API key for authentication.

    Returns:
        User object associated with the token.

    Raises:
        HTTPException: 403 if API key is invalid.
        HTTPException: 404 if user not found for the token.
    """
    if not _is_valid_internal_api_key(api_key):
        raise HTTPException(status_code=403, detail="Invalid API key")

    user = await _async_fetch_user_from_token(token)
    if not user:
        raise HTTPException(status_code=404, detail="User not found for the provided token")

    return user


@auth_endpoint_router.get("/fetch_user/from_email", include_in_schema=True)
async def api_fetch_user_from_email(
    email: EmailStr,
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> User:
    """Fetch user by email address.

    Args:
        email: Email address to look up.
        api_key: Internal API key for authentication.

    Returns:
        User object with the matching email.

    Raises:
        HTTPException: 403 if API key is invalid.
        HTTPException: 404 if user not found for the email.
    """
    if not _is_valid_internal_api_key(api_key):
        raise HTTPException(status_code=403, detail="Invalid API key")

    user = await _async_fetch_user_from_email(email)
    if not user:
        raise HTTPException(status_code=404, detail="User not found for the provided email")

    return user


@auth_endpoint_router.get("/fetch_user/from_id", include_in_schema=True, deprecated=True)
async def api_fetch_user_from_id(
    user_id: PydanticObjectId,
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> User:
    """Fetch user by ID.

    Deprecated: api-key-gated lookup with no remaining callers (internal code
    uses the _async_fetch_user_from_id helper directly). Scheduled for removal.

    Args:
        user_id: MongoDB ObjectId of the user to fetch.
        api_key: Internal API key for authentication.

    Returns:
        User object with the matching ID.

    Raises:
        HTTPException: 403 if API key is invalid.
        HTTPException: 404 if user not found for the ID.
    """
    logger.warning("DEPRECATED endpoint auth/fetch_user/from_id called; scheduled for removal.")
    if not _is_valid_internal_api_key(api_key):
        raise HTTPException(status_code=403, detail="Invalid API key")

    user = await _async_fetch_user_from_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found for the provided ID")

    return user


def _avatar_payload(user_id: Any) -> dict:
    """The profile-picture keys the SPA reads next to the user's identity.

    ``avatar_updated_at`` is null when the user has no picture, and otherwise
    the naive-UTC ISO stamp the SPA uses to decide whether to fetch the bytes
    and to bust its cache. Added to the response dict rather than to the shared
    ``User`` model: the picture lives in its own collection.
    """
    try:
        doc = avatar_service.get_avatar_meta(user_id) or {}
    except Exception as exc:  # noqa: BLE001 - /auth/me/optional is the SPA boot call
        logger.warning(f"Could not read the profile picture metadata of {user_id}: {exc}")
        doc = {}
    return {
        "avatar_updated_at": avatar_service.avatar_updated_at_iso(doc),
        "avatar_source": doc.get("source"),
        "avatar_provider": doc.get("provider"),
    }


@auth_endpoint_router.get("/me", include_in_schema=True)
async def get_current_user_info(current_user: User = Depends(get_user_or_anonymous)) -> User:
    """Get current user information for the React profile page.

    Uses ``get_user_or_anonymous`` so single-user / public mode works without a
    persisted token: the React /profile route resolves to the anonymous user
    (admin in single-user mode) instead of rendering "No authenticated user."

    Args:
        current_user: User resolved from Bearer token, or the anonymous user
            in single-user / public mode when no valid token is supplied.

    Returns:
        User: Current user information.
    """
    logger.debug(f"Returning current user info for: {current_user.email}")
    return current_user


@auth_endpoint_router.get("/me/optional", include_in_schema=True)
async def get_current_user_info_optional(
    token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    """Get current user identity + server auth mode for the React viewer.

    Unlike ``/me``, this endpoint does NOT 401 when the Authorization header is
    missing or invalid. It always returns 200 with an ``auth_mode`` field so the
    React UI can render the right profile badge variant ("Single user mode",
    "Anonymous", or the actual user). The ``user`` field is ``null`` when no
    valid token is supplied.

    Backward compatible: existing callers that read ``auth_mode`` and ``user``
    keep working. The React /auth page additionally consumes ``is_public_mode``,
    ``is_single_user_mode``, and ``sso_providers`` to decide which UI to
    render with a single round-trip on page load.

    Args:
        token: Optional JWT access token from the Authorization header.

    Returns:
        Dict with ``auth_mode`` ('single_user' | 'unauthenticated' | 'standard'),
        ``user`` (minimal user identity or ``null``), plus mode flags.
    """
    auth_mode: str = "standard"
    if settings.auth.is_single_user_mode:
        auth_mode = "single_user"
    elif getattr(settings.auth, "unauthenticated_mode", False):
        auth_mode = "unauthenticated"

    user_payload: dict | None = None
    if token:
        try:
            user = await _async_fetch_user_from_token(token)
        except Exception as exc:  # noqa: BLE001 - tolerate any auth failure
            logger.debug(f"/me/optional: token resolution failed ({exc}); returning anonymous")
            user = None
        if user:
            user_payload = {
                "id": str(user.id),
                "email": user.email,
                "is_admin": getattr(user, "is_admin", False),
                # A public-mode guest: the SPA offers it a way to sign in.
                "is_temporary": bool(getattr(user, "is_temporary", False)),
                "must_change_password": bool(getattr(user, "must_change_password", False)),
                "credentials_claimed": bool(getattr(user, "credentials_claimed", False)),
                # Sync pymongo read: off the event loop, or every request this
                # worker holds waits behind it (the SPA used to send a dozen).
                **(await asyncio.to_thread(_avatar_payload, user.id)),
            }

    # Single-user mode: the data endpoints (`get_user_or_anonymous`) auto-resolve
    # to the admin even without a token. Mirror that here so the React
    # `/dashboards` page knows who owns the seed dashboards — otherwise
    # everything not flagged public/example lands in "Accessed" because the
    # client thinks it's anonymous.
    if user_payload is None and settings.auth.is_single_user_mode:
        admin_user = await _default_admin()
        if admin_user:
            user_payload = {
                "id": str(admin_user.id),
                "email": admin_user.email,
                "is_admin": True,
                "credentials_claimed": bool(getattr(admin_user, "credentials_claimed", False)),
                **(await asyncio.to_thread(_avatar_payload, admin_user.id)),
            }

    # DEPICTIO_DEV_MODE is consumed by the React viewer to suppress the
    # walkthrough (and any other onboarding hints) during local development —
    # devs hot-reload the page constantly and don't need the tour popping back
    # up every time the auth-builder definition bumps its version. The env var
    # already gates dev-only behavior elsewhere, so we surface it here rather
    # than adding a parallel knob.
    is_dev_mode = os.getenv("DEPICTIO_DEV_MODE", "false").lower() in ("true", "1", "yes")
    # DEPICTIO_WALKTHROUGH_DISABLED is the explicit kill switch for the
    # walkthrough independent of dev mode — useful for deployments that just
    # don't want any onboarding overlay (e.g. embedded iframes, staging envs
    # used for screenshot capture, internal demos with their own narration).
    walkthrough_disabled = os.getenv("DEPICTIO_WALKTHROUGH_DISABLED", "false").lower() in (
        "true",
        "1",
        "yes",
    )

    return {
        "auth_mode": auth_mode,
        "user": user_payload,
        "is_public_mode": settings.auth.is_public_mode,
        "is_single_user_mode": settings.auth.is_single_user_mode,
        "is_demo_mode": getattr(settings.auth, "is_demo_mode", False),
        "registration_disabled": getattr(settings.auth, "registration_disabled", False),
        # Effective, not the raw flag: the SPA must not hide the password form
        # on an instance where no OIDC provider is configured.
        "password_login_disabled": getattr(settings.auth, "is_password_login_disabled", False),
        # Whether a public instance's guests are offered an "Admin sign-in" link
        # to the password form. Never in demo or single-user mode.
        "public_admin_sign_in": bool(
            settings.auth.is_public_mode
            and not settings.auth.is_single_user_mode
            and not getattr(settings.auth, "is_demo_mode", False)
            and getattr(settings.auth, "public_admin_sign_in", False)
        ),
        # Whether public mode asks for the shared code — never the code itself.
        "public_access_code_required": getattr(
            settings.auth, "is_public_access_code_required", False
        ),
        "is_dev_mode": is_dev_mode,
        "walkthrough_disabled": walkthrough_disabled,
        # Whether the realtime WebSocket exists at all: without it the viewer
        # would retry a handshake the server answers with 403, forever.
        "events_enabled": settings.events.enabled,
        "unauthenticated_mode": getattr(settings.auth, "unauthenticated_mode", False),
        # Sign-in buttons, one per enabled OIDC provider (id + label only; the
        # same list as GET /auth/oidc/providers, here to save a round-trip).
        "sso_providers": [
            {"id": p.id, "label": p.display_label} for p in settings.auth.enabled_oidc_providers
        ],
        "temporary_user_expiry_hours": settings.auth.temporary_user_expiry_hours,
        "temporary_user_expiry_minutes": settings.auth.temporary_user_expiry_minutes,
        # Viewer feature flags ride along here rather than on an endpoint of
        # their own, keeping the SPA's whole chrome decision to one page-load
        # round-trip. Readers coerce with `Boolean(...)`, so an older backend
        # that omits the key degrades to the feature being off.
        "inspector_enabled": getattr(settings.viewer, "inspector_enabled", False),
        "dashboards_default_view": getattr(settings.viewer, "dashboards_default_view", "table"),
        # Whether a run folder may be a folder on this server's disk (`depictio
        # local`). Only the flag: this endpoint answers without a token, so the
        # allowed folders themselves are never sent here.
        "local_data_roots_enabled": local_data_roots_enabled(),
        # Whether an administrator listed S3 locations to browse for a run
        # folder. Only the flag, for the same reason: the bucket names are
        # listed by GET /projects/s3_dirs, to a signed-in user.
        "remote_browse_enabled": remote_browse_enabled(),
        # Whether non-admin users are kept from writing figure code.
        "code_figures_locked": bool(getattr(settings.viewer, "code_figures_locked", False)),
        # Whether the component export API (`/export/...`) answers, which puts an
        # "Export / embed" action on every tile. And whether any site may frame
        # an embed: the allowlist itself is not sent, only that it is non-empty,
        # so the dialog can warn that an iframe snippet would be refused.
        "embed_enabled": bool(getattr(settings.fastapi, "embed_enabled", False)),
        "embed_framing_enabled": bool(getattr(settings.fastapi, "embed_allowed_origins", None)),
        # Anonymous read-only access: whether THIS client, as it reaches the
        # server, may browse without signing in, and in which scope:
        # "internal" (an allowed internal network, #1526) or "public" (the
        # instance opens "Public" projects to everyone). Answered per request
        # (the address decides), never the networks.
        "internal_readonly": _internal_readonly_offer(request),
    }


def _internal_readonly_offer(request: Request | None) -> dict:
    """``{"available", "exports", "scope"}`` for this client (see
    ``internal_access.readonly_offer``)."""
    from depictio.api.v1 import internal_access

    return internal_access.readonly_offer(request)


def _require_avatar_editor(user: Any) -> None:
    """403 unless ``user`` is a real, persistent account on a mode that allows it.

    Anonymous and temporary users have no lasting identity to attach a picture
    to (a temporary account expires and its data is purged), and a demo
    instance is shared and read-only by design.
    """
    if settings.auth.is_demo_mode:
        raise HTTPException(
            status_code=403, detail="Profile pictures cannot be changed in demo mode."
        )
    if getattr(user, "is_anonymous", False):
        raise HTTPException(status_code=403, detail="Sign in to set a profile picture.")
    if getattr(user, "is_temporary", False):
        raise HTTPException(
            status_code=403,
            detail="Temporary accounts cannot have a profile picture. Create an account to set one.",
        )


@auth_endpoint_router.get("/me/avatar", include_in_schema=True)
async def get_my_avatar(current_user: UserBeanie = Depends(get_current_user)) -> Response:
    """The current user's profile picture as image bytes, 404 when there is none.

    ``private`` so a shared proxy never serves one user's picture to another;
    the SPA keys its own copy on ``avatar_updated_at`` instead of relying on it.
    """
    doc = avatar_service.get_avatar(current_user.id)
    if not doc:
        raise HTTPException(status_code=404, detail="No profile picture.")
    return Response(
        content=avatar_service.avatar_bytes(doc),
        media_type=doc.get("content_type") or "image/webp",
        headers={"Cache-Control": "private, max-age=300"},
    )


@auth_endpoint_router.put("/me/avatar", include_in_schema=True)
async def put_my_avatar(
    file: UploadFile = File(...),
    current_user: UserBeanie = Depends(get_current_user),
) -> dict:
    """Replace the current user's profile picture with an upload.

    The image is decoded and re-encoded (cropped square, 256 px, WebP) before
    anything is stored, so the bytes served later are never the uploaded ones.
    413 over 5 MB, 415 when the file is not a decodable image.
    """
    _require_avatar_editor(current_user)

    # Refuse on the declared size first; the read below caps what is buffered.
    declared = file.size
    if declared is not None and declared > avatar_service.MAX_INPUT_BYTES:
        raise HTTPException(status_code=413, detail=avatar_service.AvatarTooLarge().args[0])
    raw = await file.read(avatar_service.MAX_INPUT_BYTES + 1)
    try:
        # Decoding is CPU-bound and the store blocks: keep both off the event loop.
        doc = await asyncio.to_thread(avatar_service.set_uploaded_avatar, current_user.id, raw)
    except avatar_service.AvatarError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))

    return {
        "source": doc["source"],
        "provider": doc["provider"],
        "updated_at": avatar_service.avatar_updated_at_iso(doc),
    }


@auth_endpoint_router.delete("/me/avatar", include_in_schema=True)
async def delete_my_avatar(current_user: UserBeanie = Depends(get_current_user)) -> dict:
    """Remove the current user's profile picture (idempotent).

    The next login through an identity provider that supplies a picture may set
    one again; see ``services/avatars.py``.
    """
    _require_avatar_editor(current_user)
    removed = avatar_service.delete_avatar(current_user.id)
    return {"success": True, "removed": removed}


@auth_endpoint_router.get("/get_anonymous_user_session", include_in_schema=True, deprecated=True)
async def api_get_anonymous_user_session(
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> dict:
    """Get the anonymous user session data for unauthenticated mode.

    Deprecated: api-key-gated variant with no remaining callers (clients use
    /auth/public/get_anonymous_user_session). Scheduled for removal.
    """
    logger.warning(
        "DEPRECATED endpoint auth/get_anonymous_user_session called; scheduled for removal."
    )
    logger.debug("Fetching anonymous user session")

    if not _is_valid_internal_api_key(api_key):
        logger.error("Invalid API key")
        raise HTTPException(
            status_code=403,
            detail="Invalid API key",
        )

    if not settings.auth.is_single_user_mode:
        raise HTTPException(
            status_code=403,
            detail="Anonymous user session only available in single-user mode; "
            "public/demo mode mints a temporary user instead.",
        )

    session_data = await _get_anonymous_user_session()
    return session_data


@auth_endpoint_router.post("/create_temporary_user", include_in_schema=True, deprecated=True)
async def create_temporary_user_endpoint(
    expiry_hours: int = 24,
    expiry_minutes: int = 0,
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> dict:
    """Create a temporary user with automatic expiration.

    Deprecated: api-key-gated variant with no remaining callers (clients use
    /auth/public/create_temporary_user). Scheduled for removal.

    Args:
        expiry_hours: Number of hours until the user expires (default: 24)
        api_key: Internal API key for authentication

    Returns:
        Session data for the temporary user
    """
    logger.warning("DEPRECATED endpoint auth/create_temporary_user called; scheduled for removal.")
    logger.debug(f"Creating temporary user with expiry: {expiry_hours} hours")

    if not _is_valid_internal_api_key(api_key):
        logger.error("Invalid API key")
        raise HTTPException(
            status_code=403,
            detail="Invalid API key",
        )

    if not settings.auth.is_public_mode:
        raise HTTPException(
            status_code=403,
            detail="Temporary users only available in public mode",
        )

    # Create temporary user
    temp_user = await _create_temporary_user(
        expiry_hours=expiry_hours,
        expiry_minutes=expiry_minutes,
    )

    # Create session for the temporary user
    session_data = await _create_temporary_user_session(temp_user)

    logger.info(f"Created temporary user session: {temp_user.email}")
    return session_data


@auth_endpoint_router.post(
    "/cleanup_expired_temporary_users", include_in_schema=True, deprecated=True
)
async def cleanup_expired_temporary_users_endpoint(
    api_key: str = Header(..., description="Internal API key for authentication"),
) -> dict:
    """Clean up expired temporary users and their tokens.

    Deprecated: no remaining callers. Scheduled for removal.

    Args:
        api_key: Internal API key for authentication

    Returns:
        Cleanup results
    """
    logger.warning(
        "DEPRECATED endpoint auth/cleanup_expired_temporary_users called; scheduled for removal."
    )
    logger.debug("Cleaning up expired temporary users")

    if not _is_valid_internal_api_key(api_key):
        logger.error("Invalid API key")
        raise HTTPException(
            status_code=403,
            detail="Invalid API key",
        )

    cleanup_results = await _cleanup_expired_temporary_users()
    return cleanup_results


# ---------------------------------------------------------------------------
# Public-facing auth endpoints (no internal API key required).
#
# These mirror /create_temporary_user and /get_anonymous_user_session but are
# callable by the React /auth SPA, which can't carry the internal API key.
# Gated by mode flag so they 404 in standard mode (i.e. the only mode where
# user accounts exist), with a Redis-backed per-IP rate limiter (see
# ``rate_limit.enforce_rate_limit``) to discourage abuse. The limiter is
# fail-open: a Redis outage degrades to "no rate limiting" rather than locking
# everyone out of auth.
# ---------------------------------------------------------------------------


#: Per address and per minute. A classroom behind one NAT signs in at once.
_GUEST_SESSIONS_PER_MINUTE = 60
#: Wrong access codes per minute, per address and for the whole instance.
_ACCESS_CODE_FAILURES_PER_IP = 10
_ACCESS_CODE_FAILURES_OVERALL = 100


@auth_endpoint_router.post("/public/create_temporary_user", include_in_schema=True)
async def create_temporary_user_public(request: Request, body: dict | None = Body(None)) -> dict:
    """Create a temporary user for the React /auth SPA in public mode.

    Public-facing variant of ``/create_temporary_user`` (no API key). Disabled
    outside public mode and rate-limited per IP. Expiry is taken from settings
    so the SPA doesn't need to (and shouldn't be able to) override it.

    When ``DEPICTIO_AUTH_PUBLIC_ACCESS_CODE`` is set, the request must carry it
    as ``access_code``. That is what separates a link-shareable deployment from
    a world-open one: without it, public mode hands a session to anyone who
    loads the page. The check is server-side because the SPA hiding a form
    would stop nobody from calling this endpoint directly.
    """
    if not settings.auth.is_public_mode:
        raise HTTPException(
            status_code=404,
            detail="Temporary users only available in public mode",
        )

    # Sessions are minted for anyone who passes, so the overall cap is wide
    # enough for a room behind one NAT. Guessing the code is what is slowed
    # down: wrong codes are counted per address and for the whole instance,
    # and checked before the code is compared.
    enforce_rate_limit(
        request, "public/create_temporary_user", max_calls=_GUEST_SESSIONS_PER_MINUTE
    )
    if settings.auth.is_public_access_code_required:
        enforce_failure_limit(
            request,
            "public/access_code_failures",
            max_per_ip=_ACCESS_CODE_FAILURES_PER_IP,
            max_overall=_ACCESS_CODE_FAILURES_OVERALL,
        )

    if not settings.auth.verify_public_access_code((body or {}).get("access_code")):
        record_failure(request, "public/access_code_failures")
        logger.warning("Public access code rejected for temporary-user request")
        raise HTTPException(status_code=403, detail="Invalid access code.")

    temp_user = await _create_temporary_user(
        expiry_hours=settings.auth.temporary_user_expiry_hours,
        expiry_minutes=settings.auth.temporary_user_expiry_minutes,
    )
    session_data = await _create_temporary_user_session(temp_user)
    await record_login(temp_user, "temporary", request)
    logger.info(f"Created temporary user via public endpoint: {temp_user.email}")
    return session_data


@auth_endpoint_router.get("/public/get_anonymous_user_session", include_in_schema=True)
async def get_anonymous_user_session_public(request: Request) -> dict:
    """Anonymous-user session for the React /auth SPA in single-user mode.

    Public-facing variant of ``/get_anonymous_user_session`` (no API key).
    Disabled outside single-user mode and rate-limited per IP. Public/demo
    mode mints a temporary user via ``/auth/public/create_temporary_user``.
    """
    if not settings.auth.is_single_user_mode:
        raise HTTPException(
            status_code=404,
            detail="Anonymous user session only available in single-user mode",
        )

    enforce_rate_limit(request, "public/get_anonymous_user_session")

    return await _get_anonymous_user_session()


# Generic error surfaced for ANY registration failure (duplicate email, invalid
# input, etc.). Kept deliberately vague so an attacker cannot enumerate which
# emails already have accounts — the real reason is logged internally.
_REGISTER_GENERIC_ERROR = (
    "Registration could not be completed. Please check your details and try again."
)


@auth_endpoint_router.post("/register")
async def register(
    registration: RequestUserRegistration,
    request: Request,
) -> dict[str, Any]:
    """
    Endpoint to register a new user.

    Args:
        registration: User registration data containing email and password.
        request: Incoming request (used for per-IP rate limiting). FastAPI
            injects this by type regardless of parameter order; kept second so
            ``register(model)`` positional calls (tests) still bind correctly.

    Returns:
        Dictionary with user data, success status and message.

    Raises:
        HTTPException: 400 with a GENERIC message on any failure (e.g. duplicate
            email) to avoid account enumeration. The real reason is logged.
    """
    logger.info(f"Registering user with email: {registration.email}")
    # Disable registration in single-user mode (no need for accounts)
    # and in public mode (use temporary users instead). Checked before rate
    # limiting since these modes have no registration path to abuse.
    if settings.auth.is_single_user_mode or settings.auth.is_public_mode:
        raise HTTPException(
            status_code=403,
            detail="User registration disabled in single-user mode and public mode",
        )

    # Explicitly disabled on this instance (e.g. private, login-required deployment
    # where only pre-provisioned accounts may sign in). Independent of auth mode.
    if settings.auth.registration_disabled:
        raise HTTPException(
            status_code=403,
            detail="User registration is disabled on this instance.",
        )

    # A password account on an SSO-only instance could never sign in (/login
    # refuses it), so the form would only fill the user table with dead rows.
    # SSO provisions accounts itself on first login, which is why this is not
    # `registration_disabled`: that flag stops SSO from creating them too.
    if settings.auth.is_password_login_disabled:
        raise HTTPException(
            status_code=403,
            detail="Registration is disabled on this instance. Use single sign-on.",
        )

    # Redis-backed per-IP rate limit to slow automated enumeration / spam
    # registration. Fail-open if Redis is down.
    enforce_rate_limit(request, "register")
    try:
        # SECURITY: never honour client-supplied ``is_admin`` on /register.
        # Promotion to admin is an admin-only action (see /turn_sysadmin).
        result = await _create_user_in_db(registration.email, registration.password, is_admin=False)
    except HTTPException:
        # Re-raise HTTP exceptions but DON'T leak the detail to the client —
        # collapse to the generic error. Log the real reason internally.
        logger.warning(f"Registration HTTPException for {registration.email}", exc_info=True)
        raise HTTPException(status_code=400, detail=_REGISTER_GENERIC_ERROR)
    except Exception as e:
        logger.error(f"Error creating user {registration.email}: {e}")
        raise HTTPException(status_code=400, detail=_REGISTER_GENERIC_ERROR)

    # SECURITY: ``_create_user_in_db`` returns ``success=False`` with a
    # "User already exists" message on duplicate email. Surfacing that verbatim
    # leaks which emails are registered (account enumeration). Collapse any
    # non-success outcome to the same generic error; log the real reason.
    if not result or not result.get("success"):
        internal_reason = result.get("message") if result else "unknown"
        logger.warning(f"Registration rejected for {registration.email}: {internal_reason}")
        raise HTTPException(status_code=400, detail=_REGISTER_GENERIC_ERROR)

    # SECURITY: the helper returns the created ``UserBeanie`` under ``user``.
    # Serialize it to a JSON-mode dict before it reaches the response — the
    # ``User`` model serializer drops the bcrypt hash there — so the hash never
    # travels back to the client that just chose the password.
    created_user = result.get("user")
    if isinstance(created_user, UserBeanie):
        result["user"] = created_user.model_dump(mode="json")

    return result


@auth_endpoint_router.post("/admin/create_user")
async def admin_create_user(
    payload: RequestAdminCreateUser,
    current_user=Depends(get_current_user),
) -> dict[str, Any]:
    """Create an account with an initial password. Admin-only.

    The admin chooses the password and hands it over; by default the person is
    asked to replace it at their first sign-in (``must_change_password``).
    Unlike ``/register`` this is not gated by ``registration_disabled`` or
    ``password_login_disabled``: an admin pre-creating accounts is how a closed
    instance gets its users, and on an SSO-only instance the account is matched
    by email at the first SSO sign-in, the password never being used.

    A duplicate email is a 409 here: the caller is an admin, so there is no
    enumeration to hide.
    """
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required.")
    if settings.auth.is_single_user_mode or settings.auth.is_public_mode:
        raise HTTPException(
            status_code=403,
            detail="Accounts are not managed in single-user mode and public mode.",
        )

    email = str(payload.email).strip().lower()
    result = await _create_user_in_db(
        email, payload.password, is_admin=payload.is_admin, claim_pending_owner=True
    )
    if not result or not result.get("success"):
        if result and result.get("message") == "User already exists":
            raise HTTPException(
                status_code=409, detail="An account with this email already exists."
            )
        logger.error(f"Admin create_user failed for {email}: {result}")
        raise HTTPException(status_code=500, detail="Failed to create the account.")

    user = result["user"]
    if not isinstance(user, UserBeanie):
        raise HTTPException(status_code=500, detail="Failed to create the account.")
    user.must_change_password = payload.must_change_password
    if payload.display_name and payload.display_name.strip():
        user.display_name = payload.display_name.strip()
    await user.save()

    logger.info(f"Admin {current_user.email} created the account {email} (admin={user.is_admin})")
    return {
        "success": True,
        "user_id": str(user.id),
        "email": user.email,
        "is_admin": user.is_admin,
        "must_change_password": user.must_change_password,
    }


@auth_endpoint_router.get("/get_all_users", include_in_schema=False, deprecated=True)
async def get_all_users(current_user=Depends(get_current_user)):
    """
    Get all users in the system for user management purposes.

    Deprecated: duplicate of /auth/list (which clients use). Scheduled for
    removal; no remaining callers.

    Args:
        current_user: Currently authenticated user (must be admin)

    Returns:
        List of all users with basic information (id, email, is_admin)

    Raises:
        HTTPException: If user is not authenticated or not an admin
    """
    logger.warning("DEPRECATED endpoint auth/get_all_users called; scheduled for removal.")
    if not current_user:
        raise HTTPException(status_code=401, detail="Current user not found.")
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required.")

    # Use Beanie model to fetch users - works with both real DB and mocked DB
    users = await UserBeanie.find_all().to_list()

    # Convert to safe format with minimal fields for security
    users_list = [
        {
            "id": str(user.id),
            "email": user.email,
            "is_admin": user.is_admin if hasattr(user, "is_admin") and user.is_admin else False,
        }
        for user in users
    ]

    logger.debug(f"Returning {len(users_list)} users")
    return users_list


# NOTE: group-management endpoints (get_all_groups, get_group, get_group_with_users,
# delete_group, update_group_in_users, get_users_group) were removed because the
# product is user-only and none had any remaining callers in the repo. Groups still
# exist as a data concept (seeded at init, attached to users) — only the HTTP routes
# were dropped.


@auth_endpoint_router.post("/me/admin_credentials", include_in_schema=True)
async def set_admin_credentials(
    request: Request,
    payload: RequestAdminCredentials,
    current_user: UserBeanie = Depends(get_user_or_anonymous),
) -> dict:
    """Single-user mode: choose the default admin's email and password.

    Single-user mode signs everyone in as the default admin, seeded as
    ``admin@example.com`` with a random password nobody knows. That is fine
    until the instance goes public, where the password form is the admin's
    only way in. This names the credentials that form will accept, on the same
    account (its id, and so everything it owns, is kept).

    The first claim needs no current password; later changes do.
    """
    if not settings.auth.is_single_user_mode:
        raise HTTPException(
            status_code=403,
            detail="Admin credentials are set here only in single-user mode; "
            "use the password change once signed in.",
        )
    if not current_user or not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required.")
    enforce_rate_limit(request, "admin_credentials")

    admin = await _set_default_admin_credentials(
        email=str(payload.email),
        new_password=payload.new_password,
        current_password=payload.current_password,
    )
    return {"success": True, "email": admin.email, "credentials_claimed": True}


@auth_endpoint_router.post("/edit_password", include_in_schema=True)
async def edit_password(
    request: RequestEditPassword, current_user: UserBeanie = Depends(get_current_user)
) -> dict:
    """
    Endpoint to handle user password updates.
    """
    logger.debug(f"Editing password for user: {current_user.email}")

    # Validate password change request. ``_check_password`` is async — without
    # ``await`` it returns a truthy coroutine and the old-password check is
    # silently bypassed (CVE-class auth bug). Login awaits it correctly.
    if not await _check_password(current_user.email, request.old_password):
        raise HTTPException(status_code=400, detail="Old password is incorrect")

    # Hash the new password
    hashed_password = _hash_password(request.new_password)

    if current_user.password == hashed_password:
        raise HTTPException(
            status_code=400,
            detail="New password cannot be the same as the old password",
        )

    # Call the core function to update the password
    success = await _edit_password(current_user.id, hashed_password)

    if success:
        return {"success": True, "message": "Password updated successfully"}
    else:
        return {"success": False, "message": "Failed to update password"}


@auth_endpoint_router.post("/delete_token", include_in_schema=True, deprecated=True)
async def delete_token(
    token_id: PydanticObjectId,
    api_key: str = Header(..., description="Internal API key for authentication"),
):
    """Delete a token via the internal API key.

    Deprecated: clients use the user-scoped DELETE /auth/me/tokens/{id}.
    Scheduled for removal; no remaining callers.
    """
    logger.warning("DEPRECATED endpoint auth/delete_token called; scheduled for removal.")
    if not _is_valid_internal_api_key(api_key):
        raise HTTPException(
            status_code=403,
            detail="Invalid API key",
        )

    result = await _delete_token(token_id)

    return {"success": result, "message": "Token deleted successfully"}


# ---------------------------------------------------------------------------
# Bearer-authed, user-scoped token endpoints for the React /profile and
# /cli-agents SPA. These mirror /create_token and /delete_token but use
# the caller's Bearer token instead of the internal API key — safe to call
# from a browser. Only operate on the current user's tokens.
# ---------------------------------------------------------------------------


class _CreateMeTokenRequest(BaseModel):
    """Body for POST /auth/me/tokens — only the human-readable name is required."""

    name: str


@auth_endpoint_router.post("/me/tokens", include_in_schema=True)
async def create_my_token(
    request: _CreateMeTokenRequest,
    current_user: UserBeanie = Depends(get_current_user),
) -> TokenBeanie:
    """Create a long-lived CLI token for the current authenticated user.

    Replaces the internal-API-key-gated /create_token for browser callers.
    Always issues a long-lived bearer token scoped to ``current_user``.
    """
    if settings.auth.is_public_mode and not current_user.is_admin:
        raise HTTPException(
            status_code=403,
            detail="CLI token creation is disabled in public mode for non-admin users",
        )

    name = (request.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Token name is required")

    existing = await TokenBeanie.find_one(
        {"user_id": current_user.id, "name": name, "token_lifetime": "long-lived"}
    )
    if existing is not None:
        raise HTTPException(
            status_code=400,
            detail="Token with the same name already exists",
        )

    token_data = TokenData(
        name=name,
        token_lifetime="long-lived",
        token_type="bearer",
        sub=current_user.id,  # type: ignore[invalid-argument-type]
    )
    token = await _add_token(token_data)
    if token is None:
        raise HTTPException(
            status_code=400,
            detail="Token with the same name already exists",
        )
    return token


@auth_endpoint_router.delete("/me/tokens/{token_id}", include_in_schema=True)
async def delete_my_token(
    token_id: PydanticObjectId,
    current_user: UserBeanie = Depends(get_current_user),
) -> dict:
    """Delete one of the current user's tokens.

    Replaces the internal-API-key-gated /delete_token for browser callers.
    Refuses to delete tokens that don't belong to the caller.
    """
    token = await TokenBeanie.get(token_id)
    if token is None:
        raise HTTPException(status_code=404, detail="Token not found")
    if token.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Token does not belong to current user")

    result = await _delete_token(token_id)
    return {"success": result, "message": "Token deleted successfully"}


# @auth_endpoint_router.post("/delete_token")
# async def delete_token(request: dict, current_user=Depends(get_current_user)):
#     if not request:
#         raise HTTPException(status_code=400, detail="No request provided")

#     if not current_user:
#         raise HTTPException(status_code=401, detail="Current user not found.")

#     logger.debug(f"Request: {request}")

#     token_id = request["token_id"]
#     user_id = current_user.id
#     logger.debug(f"Token ID: {token_id}")

#     # Ensure user_id is an ObjectId
#     if isinstance(user_id, str):
#         user_id = ObjectId(user_id)
#     elif isinstance(user_id, dict) and "$oid" in user_id:
#         user_id = ObjectId(user_id["$oid"])
#     elif isinstance(user_id, ObjectId):
#         # Already an ObjectId, no conversion needed
#         pass
#     else:
#         # Convert to string first, then to ObjectId
#         user_id = ObjectId(str(user_id))

#     # Log the _id and the query structure
#     logger.debug(f"User _id (ObjectId): {user_id}")
#     query = {"_id": user_id}

#     # Get existing tokens from the user and remove the token to be deleted
#     user_data = users_collection.find_one(query)
#     if not user_data:
#         raise HTTPException(status_code=404, detail="User not found")

#     tokens = user_data.get("tokens", [])
#     logger.debug(f"Tokens: {tokens}")
#     tokens = [e for e in tokens if str(e["_id"]) != str(token_id)]
#     logger.debug(f"Tokens after deletion: {tokens}")

#     # Update the user with the new tokens
#     update = {"$set": {"tokens": tokens}}
#     logger.debug(f"Query: {query}")

#     # Update the user collection
#     result = users_collection.update_one(query, update)
#     logger.debug(f"Update result: {result.modified_count} document(s) updated")

#     # Return success status
#     return {"success": result.modified_count > 0}


@auth_endpoint_router.post("/purge_expired_tokens", include_in_schema=True)
async def purge_expired_tokens_endpoint(
    current_user: UserBase = Depends(get_current_user),
):
    result = await _purge_expired_tokens(current_user)

    if result["success"]:
        return {"success": True}
    else:
        raise HTTPException(status_code=500, detail="Failed to purge expired tokens")


@auth_endpoint_router.post("/check_token_validity", include_in_schema=True)
async def check_token_validity_endpoint(
    access_token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None,
):
    """Check validity of the *presented* bearer token.

    SECURITY: the token is derived from the ``Authorization`` header, NOT from
    the request body. Previously this accepted a ``TokenBase`` in the body,
    which let any unauthenticated caller probe the validity of arbitrary tokens
    (and learn refresh state). Now a caller can only ask about the credential it
    already holds. Missing/unknown tokens return the same ``logout`` outcome as
    an expired one (no distinction leaked).
    """
    logout_response = {"success": False, "can_refresh": False, "action": "logout"}

    if not access_token:
        return logout_response

    token_doc = await TokenBeanie.find_one({"access_token": access_token})
    if not token_doc:
        return logout_response

    # Reuse the shared validity logic with the looked-up token document.
    # ``TokenBeanie`` is a ``TokenBase`` subclass, so it satisfies the signature
    # directly — no need to reconstruct.
    validation_result = await _check_if_token_is_valid(token_doc)

    return {
        "success": validation_result["access_valid"],
        "can_refresh": validation_result["can_refresh"],
        "action": validation_result["action"],
    }


@auth_endpoint_router.post("/generate_agent_config", include_in_schema=True)
async def generate_agent_config_endpoint(
    token: TokenBeanie, current_user: UserBase = Depends(get_current_user)
) -> dict:
    """Generate a CLI/agent config for the authenticated user.

    Serialized via ``cli_config_to_payload`` instead of ``response_model=CLIConfig``:
    the response model would re-mask the ``SecretStr`` S3 secret as ``'**********'``,
    which silently breaks the CLI's direct-to-S3 Delta writes.
    """
    # The agent config carries the S3 ROOT secret (deliberate, see
    # cli_config_to_payload). In single-user mode the admin is the only
    # legitimate account, so any other authenticated principal (e.g. a stale
    # account from before the mode switch) must not be able to pull it.
    if (
        settings.auth.is_public_mode
        or settings.auth.is_demo_mode
        or settings.auth.is_single_user_mode
    ) and not current_user.is_admin:
        raise HTTPException(
            status_code=403,
            detail="CLI config generation is disabled for non-admin users in this mode",
        )
    depictio_agent_config = await _generate_agent_config(user=current_user, token=token)

    return cli_config_to_payload(depictio_agent_config)


class TokenMetadata(BaseModel):
    """Metadata-only view of a token for GET /auth/list_tokens.

    SECURITY: access_token and refresh_token must never travel back in a
    listing response. Callers (UI management page, CLI) only read id/name/
    lifetime/expiry fields. ``_id`` keeps the key both callers already read.
    """

    model_config = {"populate_by_name": True}

    id: str = Field(alias="_id")
    name: str | None = None
    token_type: str = "bearer"
    token_lifetime: str = "short-lived"
    expire_datetime: str
    refresh_expire_datetime: str
    user_id: str
    created_at: str
    logged_in: bool = False


@auth_endpoint_router.get(
    "/list_tokens", response_model=list[TokenMetadata], include_in_schema=True
)
async def list_tokens_(
    current_user: UserBase = Depends(get_current_user),
    token_lifetime: str | None = None,
):
    """List the current user's tokens. Metadata only: never token values."""
    cli_configs = await _list_tokens(
        user_id=current_user.id,
        token_lifetime=token_lifetime,
    )
    return [TokenMetadata.model_validate(t.model_dump()) for t in cli_configs]


@auth_endpoint_router.get("/list", response_model=list[UserBaseUI], include_in_schema=True)
async def list_users(current_user: UserBase = Depends(get_user_or_anonymous)):
    """List all users for the React admin Users tab. Admin-only.

    Uses ``get_user_or_anonymous`` for parity with the admin projects list —
    the anonymous user in single-user mode is admin, so no token is required
    there — but the inline admin gate below blocks non-admin callers in
    multi-user/public deployments (user listing = account enumeration).
    """
    if not current_user.is_admin:
        logger.warning(f"Non-admin user {current_user.id} denied access to user list")
        raise HTTPException(status_code=403, detail="Current user is not an admin.")
    users = await UserBeanie.find_all().to_list()
    logger.debug(f"Users: {users}")
    users = [user.turn_to_userbaseui() for user in users]
    return users


@auth_endpoint_router.delete("/delete/{user_id}", include_in_schema=True)
def delete_user(user_id: str, current_user=Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Current user not found.")
    # Check if the current user is an admin
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required.")

    # Ensure user_id is an ObjectId
    if isinstance(user_id, str):
        user_id = ObjectId(user_id)  # type: ignore[invalid-assignment]
    elif isinstance(user_id, dict) and "$oid" in user_id:
        user_id = ObjectId(user_id["$oid"])  # type: ignore[invalid-assignment]
    elif isinstance(user_id, ObjectId):
        # Already an ObjectId, no conversion needed
        pass
    else:
        # Convert to string first, then to ObjectId
        user_id = ObjectId(str(user_id))  # type: ignore[invalid-assignment]

    # Delete the user from the database
    result = users_collection.delete_one({"_id": user_id})
    if result.deleted_count == 1:
        from depictio.api.v1.endpoints.dashboards_endpoints.annotation_cascade import (
            delete_annotations_for_user,
        )

        delete_annotations_for_user(user_id)
        # The picture lives in its own collection; without this it would
        # outlive the account it belongs to.
        try:
            avatar_service.delete_avatar(user_id)
        except Exception as exc:  # noqa: BLE001 - the user is already gone
            logger.warning(f"Could not delete the profile picture of {user_id}: {exc}")
        return {"success": True}
    else:
        return {"success": False}


@auth_endpoint_router.post("/turn_sysadmin/{user_id}/{is_admin}", include_in_schema=True)
async def turn_sysadmin(user_id: str, is_admin: bool, current_user=Depends(get_current_user)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    # Authenticated-but-not-admin is a 403, not a 401 — the caller IS
    # authenticated, they just lack permission.
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required.")

    # Ensure user_id is an ObjectId
    if isinstance(user_id, str):
        user_id = ObjectId(user_id)  # type: ignore[invalid-assignment]
    elif isinstance(user_id, dict) and "$oid" in user_id:
        user_id = ObjectId(user_id["$oid"])  # type: ignore[invalid-assignment]
    elif isinstance(user_id, ObjectId):
        # Already an ObjectId, no conversion needed
        pass
    else:
        # Convert to string first, then to ObjectId
        user_id = ObjectId(str(user_id))  # type: ignore[invalid-assignment]

    # Demotion guard rails: admins cannot demote themselves, and the system
    # refuses to remove the last remaining non-anonymous admin (otherwise the
    # cluster locks itself out of any admin-gated routes until the bootstrap
    # re-runs).
    if not is_admin:
        if user_id == current_user.id:
            raise HTTPException(status_code=400, detail="Admins cannot demote themselves.")
        remaining_admins = await UserBeanie.find(
            {
                "is_admin": True,
                "is_anonymous": {"$ne": True},
                "_id": {"$ne": user_id},
            }
        ).count()
        if remaining_admins == 0:
            raise HTTPException(
                status_code=400,
                detail="Cannot demote the last remaining admin.",
            )

    # Update the user in the database
    result = users_collection.update_one({"_id": user_id}, {"$set": {"is_admin": is_admin}})
    if result.modified_count == 1:
        return {"success": True}
    else:
        return {"success": False}
