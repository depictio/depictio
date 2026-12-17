"""Redis-backed per-IP rate limiter for public/auth endpoints.

The previous implementation used an in-process ``dict`` of timestamps. That is
useless across gunicorn workers (each worker has its own dict) and resets on
restart. This module reimplements the limiter on Redis using a fixed-window
``INCR`` + ``EXPIRE`` counter keyed by ``(client_ip, endpoint)``.

Design notes:
- Redis is already a stack dependency (DataFrame cache, celery broker, events
  pub/sub). We reuse the same ``CacheConfig`` connection settings rather than
  introducing a new accessor or setting.
- FAIL-OPEN: if Redis is unreachable we log a warning and ALLOW the request, so
  a Redis outage degrades to "no rate limiting" instead of locking every user
  out of login/registration. This is a deliberate availability-over-strictness
  trade-off for an auth path.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from fastapi import HTTPException, Request
from pydantic import EmailStr, TypeAdapter, ValidationError

from depictio.api.v1.configs.logging_init import logger
from depictio.api.v1.services.redis_client import get_shared_redis_client

# Fixed-window parameters. Kept conservative — these endpoints are
# human-driven (login / register / temp-user mint), not high-throughput.
_RATE_WINDOW_SECS = 60
_RATE_MAX_CALLS = 10


def _get_redis_client() -> Any:
    """Return the shared Redis client, or ``None`` (fail open) if unavailable."""
    return get_shared_redis_client()


def _client_ip(request: Request) -> str:
    """The visitor's address, as far as this server can trust it.

    The TCP peer, unless it is one of the configured trusted proxies
    (``DEPICTIO_AUTH_TRUSTED_PROXIES``): only then are ``X-Forwarded-For`` /
    ``X-Real-IP`` believed, and ``X-Forwarded-For`` is walked from the right past
    the trusted hops (``internal_access.resolve_client_ip``, the rule the
    read-only access already uses). Being on a private address is *not* a reason
    to believe a header: an internal client can send any ``X-Forwarded-For``,
    and a proxy appends to it rather than replacing it. With no trusted proxy
    configured the peer is the key, so every visitor behind a proxy shares the
    proxy's address (set the list to tell them apart). A forwarded header that
    is not an address falls back to the peer.
    """
    from depictio.api.v1.internal_access import resolve_client_ip

    peer = request.client.host if request.client else None
    return resolve_client_ip(request) or peer or "unknown"


def _window_key(endpoint: str, scope: str, window_s: int = _RATE_WINDOW_SECS) -> str:
    window_id = int(time.time()) // window_s
    return f"depictio:ratelimit:{endpoint}:{scope}:{window_id}"


_LIMITER_UNAVAILABLE = "Sign-in is temporarily unavailable; please retry in a moment."
_RATE_LIMITED = "Too many authentication requests; please wait before retrying."


def _limiter_down(error: Exception | None, *, fail_closed: bool, detail: str | None = None) -> None:
    """Redis is unreachable: let the request through, or refuse it (503)."""
    if fail_closed:
        logger.error(f"Auth rate limiter unavailable ({error}); refusing request (fail-closed).")
        raise HTTPException(status_code=503, detail=detail or _LIMITER_UNAVAILABLE)
    logger.warning(f"Auth rate limiter Redis error ({error}); allowing request (fail-open).")


def enforce_rate_limit(
    request: Request,
    endpoint: str,
    *,
    max_calls: int = _RATE_MAX_CALLS,
    fail_closed: bool = False,
    window_s: int = _RATE_WINDOW_SECS,
    scope: str | None = None,
    detail: str | None = None,
    unavailable_detail: str | None = None,
) -> None:
    """Rate-limit ``endpoint`` using a Redis fixed window.

    Allows up to ``max_calls`` calls per ``window_s`` window per
    ``(scope, endpoint)`` and raises HTTP 429 when exceeded. The scope defaults
    to the client IP, which suits the auth endpoints this was written for; a
    caller can pass its own key instead, such as ``"user:<id>"`` to limit a
    signed-in user whatever address they come from. ``detail`` and
    ``unavailable_detail`` override the 429 and 503 messages for callers whose
    users are not trying to authenticate.

    FAIL-OPEN by default: any Redis error (unreachable, timeout) allows the
    request through so an outage cannot lock everyone out of auth. With
    ``fail_closed`` it is a 503 instead: for a door the whole internet can
    reach (password sign-in on a public instance), unlimited guessing during an
    outage is worse than a sign-in that waits for Redis.
    """
    scope_key = _client_ip(request) if scope is None else scope
    client = _get_redis_client()
    if client is None:
        _limiter_down(None, fail_closed=fail_closed, detail=unavailable_detail)
        return

    # Bucket the window so the key naturally rolls over; INCR then EXPIRE makes
    # the first hit in a window set the TTL.
    key = _window_key(endpoint, scope_key, window_s)

    try:
        count = client.incr(key)
        if count == 1:
            # First hit in this window — set expiry so the counter self-cleans.
            client.expire(key, window_s)
    except Exception as e:
        # Redis error during the check itself: open, unless asked to close.
        _limiter_down(e, fail_closed=fail_closed, detail=unavailable_detail)
        return

    if int(count) > max_calls:
        logger.warning(
            f"Rate limit exceeded for {endpoint} from {scope_key} "
            f"({count} calls in {window_s}s window)."
        )
        raise HTTPException(status_code=429, detail=detail or _RATE_LIMITED)


# ---------------------------------------------------------------------------
# Failure-only limits, for a shared secret such as the public access code.
#
# Counting every call would lock out a room of people behind one NAT who all
# type the right code at once; counting only wrong answers slows a guesser
# down without that. The instance-wide bucket also slows a guesser spread over
# many addresses. Same fixed windows and the same fail-open rule as above.
# ---------------------------------------------------------------------------


def _failure_counts(client: Any, endpoint: str, client_ip: str) -> tuple[int, int]:
    per_ip = client.get(_window_key(endpoint, client_ip))
    overall = client.get(_window_key(endpoint, "*"))
    return int(per_ip or 0), int(overall or 0)


def enforce_failure_limit(
    request: Request, endpoint: str, *, max_per_ip: int, max_overall: int
) -> None:
    """Refuse with 429 while this IP, or the whole instance, has failed too often."""
    client = _get_redis_client()
    if client is None:
        return
    client_ip = _client_ip(request)
    try:
        per_ip, overall = _failure_counts(client, endpoint, client_ip)
    except Exception as e:
        logger.warning(f"Auth rate limiter Redis error ({e}); allowing request (fail-open).")
        return
    if per_ip >= max_per_ip or overall >= max_overall:
        logger.warning(
            f"Failure limit reached for {endpoint} from {client_ip} "
            f"({per_ip} from this address, {overall} in all, in {_RATE_WINDOW_SECS}s)."
        )
        raise HTTPException(
            status_code=429,
            detail="Too many failed attempts; please wait a minute before retrying.",
        )


def record_failure(request: Request, endpoint: str) -> None:
    """Count one failed attempt for this IP and for the whole instance."""
    client = _get_redis_client()
    if client is None:
        return
    try:
        for scope in (_client_ip(request), "*"):
            key = _window_key(endpoint, scope)
            if client.incr(key) == 1:
                client.expire(key, _RATE_WINDOW_SECS)
    except Exception as e:
        logger.warning(f"Auth rate limiter Redis error ({e}); failure not counted.")


# ---------------------------------------------------------------------------
# Wrong-password limit with a reservation, for password sign-in.
#
# Checking the count, verifying the password (slow), then counting a failure
# lets N concurrent guesses all see "under the limit" before any of them is
# counted. So the attempt takes its place first, atomically (one INCR), and is
# refused when that place is over the limit; a correct password gives the place
# back (DECR), a wrong one keeps it. At most ``max_per_ip`` attempts per address
# and window can therefore be in flight or failed, however many arrive at once.
# ---------------------------------------------------------------------------


class FailureSlot:
    """One reserved attempt. Keep it for a wrong password, ``release()`` it otherwise."""

    def __init__(self, client: Any = None, key: str | None = None, window_s: int = 0) -> None:
        self._client = client
        self._key = key
        self._window_s = window_s

    def release(self) -> None:
        """Give the place back: the attempt was not a wrong password."""
        client, key = self._client, self._key
        self._client = self._key = None
        if client is None or key is None:
            return
        try:
            if int(client.decr(key)) < 0:
                # The window ended while the attempt ran and Redis recreated the
                # key at -1 without a TTL: let it go (nothing reads that window).
                client.expire(key, self._window_s)
        except Exception as e:
            logger.warning(f"Auth rate limiter Redis error ({e}); attempt stays counted.")


def reserve_failure_slot(
    request: Request,
    endpoint: str,
    *,
    max_per_ip: int,
    window_s: int = _RATE_WINDOW_SECS,
    fail_closed: bool = False,
    log_as: str | None = None,
) -> FailureSlot:
    """Take one attempt from this address's budget, or refuse with 429.

    There is no instance-wide cap: for a door anyone can fail on purpose, a shared
    cap would let one visitor lock everybody out. ``fail_closed`` turns a Redis
    outage into a 503 instead of letting the request through. ``log_as`` is the
    lead-in of the log line, which then also shows the peer and the proxy headers
    (which address the limit was keyed on).
    """
    client = _get_redis_client()
    if client is None:
        _limiter_down(None, fail_closed=fail_closed)
        return FailureSlot()
    client_ip = _client_ip(request)
    key = _window_key(endpoint, client_ip, window_s)
    try:
        count = int(client.incr(key))
        if count == 1:
            client.expire(key, window_s)
    except Exception as e:
        _limiter_down(e, fail_closed=fail_closed)
        return FailureSlot()
    slot = FailureSlot(client, key, window_s)
    if count > max_per_ip:
        slot.release()  # a refused attempt is not a failure; it must not stretch the lock
        peer = request.client.host if request.client else None
        logger.warning(
            f"{log_as or 'Failure limit reached'}: scope={client_ip} peer={peer} "
            f"x-real-ip={request.headers.get('x-real-ip')} "
            f"x-forwarded-for={request.headers.get('x-forwarded-for')} "
            f"({max_per_ip} failures in {window_s}s)"
        )
        raise HTTPException(
            status_code=429,
            detail="Too many failed attempts; please wait a minute before retrying.",
        )
    return slot


# ---------------------------------------------------------------------------
# Per-account lockout, for password sign-in on a public instance.
#
# The per-IP limit above does not stop a guesser spread over many addresses
# from working on one known email (the admin's). This counts wrong passwords
# per account, whatever the address: after ``_LOCKOUT_MAX_FAILURES`` within
# ``_LOCKOUT_WINDOW_SECS`` that account's password sign-in is refused until the
# window ends. Someone can therefore lock an admin out for a window by failing
# on purpose; single sign-on is not affected. The email is hashed so keys never
# hold an address.
# ---------------------------------------------------------------------------

_LOCKOUT_WINDOW_SECS = 15 * 60
_LOCKOUT_MAX_FAILURES = 5


_EMAIL = TypeAdapter(EmailStr)


def _lockout_key(email: str) -> str:
    # Normalised as the account lookup normalises it (`EmailStr`: Unicode NFKC,
    # IDNA domain), or every spelling that reaches the same account, such as a
    # fullwidth domain, would get a counter of its own. A string that is no
    # email reaches no account; its own bucket is harmless.
    try:
        normalised = str(_EMAIL.validate_python(email.strip()))
    except ValidationError:
        normalised = email.strip()
    digest = hashlib.sha256(normalised.lower().encode()).hexdigest()
    return f"depictio:lockout:login:{digest}"


def enforce_account_lockout(email: str, *, fail_closed: bool = False) -> None:
    """Refuse (401, as a wrong password would) while this account is locked."""
    client = _get_redis_client()
    if client is None:
        _limiter_down(None, fail_closed=fail_closed)
        return
    try:
        failures = int(client.get(_lockout_key(email)) or 0)
    except Exception as e:
        _limiter_down(e, fail_closed=fail_closed)
        return
    if failures >= _LOCKOUT_MAX_FAILURES:
        logger.warning("Password sign-in refused: account locked after repeated failures.")
        # Same answer as a wrong password: a distinct one would confirm that the
        # email has an account.
        raise HTTPException(status_code=401, detail="Invalid credentials")


def record_account_failure(email: str) -> None:
    """Count one wrong password for this account."""
    client = _get_redis_client()
    if client is None:
        return
    try:
        key = _lockout_key(email)
        # The window is set before the count: INCR keeps a TTL, so no crash or
        # error between two calls can leave a counter that never expires (an
        # account locked for good).
        client.set(key, 0, ex=_LOCKOUT_WINDOW_SECS, nx=True)
        client.incr(key)
    except Exception as e:
        logger.warning(f"Auth rate limiter Redis error ({e}); failure not counted.")


def clear_account_failures(email: str) -> None:
    """A successful sign-in starts the count again."""
    client = _get_redis_client()
    if client is None:
        return
    try:
        client.delete(_lockout_key(email))
    except Exception as e:
        logger.warning(f"Auth rate limiter Redis error ({e}); failures not cleared.")
