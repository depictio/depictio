"""Login limiter: real client address, failures only, configurable.

Behind an ingress every visitor reaches the API from the same proxy pod, so a
limiter counting every login (successful ones included) per address gave the
whole instance one shared counter: eleven sign-ins in a minute locked everyone
out. These tests pin the three fixes: the address is the visitor's, only wrong
passwords count, and the limit is a setting.
"""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.configs.config import settings as real_settings
from depictio.api.v1.configs.settings_models import AuthConfig
from depictio.api.v1.endpoints.user_endpoints import rate_limit
from depictio.api.v1.endpoints.user_endpoints import routes as user_routes

PROXY = "10.133.101.203"  # the ingress / viewer nginx pod
PROXY_NET = "10.133.0.0/16"


def _req(peer, **headers):
    return SimpleNamespace(
        headers={k.replace("_", "-"): v for k, v in headers.items()},
        client=SimpleNamespace(host=peer) if peer else None,
    )


@pytest.fixture
def trusted(monkeypatch):
    """The ingress and nginx pods are the configured trusted proxies."""
    monkeypatch.setattr(real_settings.auth, "trusted_proxies", [PROXY_NET])
    monkeypatch.setattr(real_settings.auth, "internal_anonymous_trusted_proxies", [])


@pytest.fixture(autouse=True)
def _no_trusted_proxies_by_default(monkeypatch):
    monkeypatch.setattr(real_settings.auth, "trusted_proxies", [])
    monkeypatch.setattr(real_settings.auth, "internal_anonymous_trusted_proxies", [])


# --- _client_ip -------------------------------------------------------------


def test_no_trusted_proxy_means_the_peer_whatever_the_headers_say():
    request = _req(PROXY, x_real_ip="93.184.216.7", x_forwarded_for="8.8.8.8, 93.184.216.7")
    assert rate_limit._client_ip(request) == PROXY


def test_forged_forwarded_for_from_a_private_untrusted_peer_does_not_change_the_key(trusted):
    # An EMBL client (10.x, not a proxy) sends its own X-Forwarded-For / X-Real-IP.
    keys = {
        rate_limit._client_ip(
            _req("10.20.30.40", x_forwarded_for=f"8.8.8.{i}", x_real_ip=f"8.8.8.{i}")
        )
        for i in range(20)
    }
    assert keys == {"10.20.30.40"}


def test_forged_forwarded_for_from_a_public_peer_does_not_change_the_key(trusted):
    request = _req("8.8.8.8", x_real_ip="1.2.3.4", x_forwarded_for="5.6.7.8")
    assert rate_limit._client_ip(request) == "8.8.8.8"


def test_trusted_proxy_forwarded_for_is_honoured(trusted):
    request = _req(PROXY, x_forwarded_for="93.184.216.7")
    assert rate_limit._client_ip(request) == "93.184.216.7"


def test_trusted_proxy_chain_is_walked_from_the_right(trusted):
    # client-written 8.8.8.8, then the real client the ingress saw, then the
    # ingress pod itself (appended by the viewer's nginx)
    request = _req(PROXY, x_forwarded_for="8.8.8.8, 93.184.216.7, 10.133.4.4")
    assert rate_limit._client_ip(request) == "93.184.216.7"


def test_a_private_client_behind_trusted_proxies_is_keyed_by_its_own_address(trusted):
    # forged left entry cannot replace the private client the ingress appended
    request = _req(PROXY, x_forwarded_for="8.8.8.8, 10.20.30.40, 10.133.4.4")
    assert rate_limit._client_ip(request) == "10.20.30.40"


def test_trusted_proxy_x_real_ip_is_used_without_forwarded_for(trusted):
    assert rate_limit._client_ip(_req(PROXY, x_real_ip="93.184.216.7")) == "93.184.216.7"


def test_the_read_only_access_proxies_are_trusted_too(monkeypatch):
    monkeypatch.setattr(real_settings.auth, "internal_anonymous_trusted_proxies", [PROXY_NET])
    assert rate_limit._client_ip(_req(PROXY, x_forwarded_for="93.184.216.7")) == "93.184.216.7"


def test_malformed_forwarded_for_falls_back_to_the_peer(trusted):
    request = _req(PROXY, x_forwarded_for="unknown, 93.184.216.7")
    assert rate_limit._client_ip(request) == PROXY


# --- settings ---------------------------------------------------------------


def test_login_limits_are_settings_with_unchanged_defaults(monkeypatch):
    cfg = AuthConfig()
    assert cfg.login_failures_per_ip_max == 10
    assert cfg.login_window_s == 60
    monkeypatch.setenv("DEPICTIO_AUTH_LOGIN_FAILURES_PER_IP_MAX", "3")
    monkeypatch.setenv("DEPICTIO_AUTH_LOGIN_WINDOW_S", "120")
    cfg = AuthConfig()
    assert (cfg.login_failures_per_ip_max, cfg.login_window_s) == (3, 120)


# --- failure limiter --------------------------------------------------------


class FakeRedis:
    def __init__(self):
        self.data: dict[str, int] = {}

    def incr(self, key):
        self.data[key] = self.data.get(key, 0) + 1
        return self.data[key]

    def decr(self, key):
        self.data[key] = self.data.get(key, 0) - 1
        return self.data[key]

    def expire(self, key, ttl):
        return True

    def get(self, key):
        return self.data.get(key)


@pytest.fixture
def redis(monkeypatch, trusted):
    fake = FakeRedis()
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: fake)
    return fake


def test_a_reserved_attempt_is_counted_and_a_correct_password_gives_it_back(redis):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    kwargs = {"max_per_ip": 3}
    wrong = rate_limit.reserve_failure_slot(request, "login/failures", **kwargs)
    (count,) = redis.data.values()
    assert count == 1  # a wrong password keeps its place
    right = rate_limit.reserve_failure_slot(request, "login/failures", **kwargs)
    assert list(redis.data.values()) == [2]
    right.release()
    assert list(redis.data.values()) == [1]
    right.release()  # idempotent
    assert list(redis.data.values()) == [1]
    del wrong


def test_reservations_are_bounded_when_attempts_arrive_at_once(redis):
    """N concurrent guesses: only max_per_ip of them get to check a password."""
    request = _req(PROXY, x_real_ip="93.184.216.7")
    admitted, refused = [], []
    barrier = threading.Barrier(40)

    def attempt():
        barrier.wait()
        try:
            rate_limit.reserve_failure_slot(request, "login/failures", max_per_ip=5)
            admitted.append(1)
        except HTTPException as exc:
            assert exc.status_code == 429
            refused.append(1)

    threads = [threading.Thread(target=attempt) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert (len(admitted), len(refused)) == (5, 35)
    # refused attempts are not failures: the count stays at the limit
    assert list(redis.data.values()) == [5]


def test_no_instance_wide_bucket_is_written(redis):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(5):
        rate_limit.reserve_failure_slot(request, "login/failures", max_per_ip=50)
    assert not any(key.split(":")[3] == "*" for key in redis.data)
    # another visitor is not limited by the first one's failures
    rate_limit.reserve_failure_slot(
        _req(PROXY, x_real_ip="93.184.216.8"), "login/failures", max_per_ip=5
    )


def test_the_window_is_honoured(redis):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(2):
        rate_limit.reserve_failure_slot(request, "login/failures", max_per_ip=2, window_s=120)
    with pytest.raises(HTTPException) as exc:
        rate_limit.reserve_failure_slot(request, "login/failures", max_per_ip=2, window_s=120)
    assert exc.value.status_code == 429


def test_fail_closed_when_redis_is_down(monkeypatch):
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: None)
    request = _req(PROXY, x_real_ip="93.184.216.7")
    rate_limit.reserve_failure_slot(request, "x", max_per_ip=1)  # open
    with pytest.raises(HTTPException) as exc:
        rate_limit.reserve_failure_slot(request, "x", max_per_ip=1, fail_closed=True)
    assert exc.value.status_code == 503


def test_fail_closed_when_redis_raises(monkeypatch):
    broken = MagicMock()
    broken.incr.side_effect = RuntimeError("boom")
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: broken)
    request = _req(PROXY, x_real_ip="93.184.216.7")
    rate_limit.reserve_failure_slot(request, "x", max_per_ip=1)  # open
    with pytest.raises(HTTPException) as exc:
        rate_limit.reserve_failure_slot(request, "x", max_per_ip=1, fail_closed=True)
    assert exc.value.status_code == 503


def test_release_after_the_window_ended_does_not_leave_a_key_without_ttl(redis):
    expiries: dict[str, int] = {}
    redis.expire = lambda key, ttl: expiries.__setitem__(key, ttl) or True
    slot = rate_limit.reserve_failure_slot(_req(PROXY), "x", max_per_ip=3, window_s=60)
    redis.data.clear()  # the window rolled over: Redis dropped the key
    expiries.clear()
    slot.release()
    assert len(expiries) == 1  # the recreated -1 key was given a TTL


def test_default_failure_limit_keeps_the_overall_cap(redis):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(3):
        rate_limit.record_failure(request, "code")
    other = _req(PROXY, x_real_ip="93.184.216.8")
    with pytest.raises(HTTPException):
        rate_limit.enforce_failure_limit(other, "code", max_per_ip=10, max_overall=3)


# --- login route ------------------------------------------------------------


@pytest.fixture
def login_env(redis, trusted):
    settings = MagicMock()
    settings.auth.is_public_mode = False
    settings.auth.is_single_user_mode = False
    settings.auth.is_password_login_disabled = False
    settings.auth.login_failures_per_ip_max = 3
    settings.auth.login_window_s = 60
    password = AsyncMock(return_value=False)
    user = MagicMock(id=ObjectId(), is_admin=True)
    with (
        patch.object(user_routes, "settings", settings),
        patch.object(user_routes, "_check_password", password),
        patch.object(user_routes, "_async_fetch_user_from_email", AsyncMock(return_value=user)),
        patch.object(user_routes, "_add_token", AsyncMock(return_value=MagicMock())),
        patch.object(user_routes, "record_login", AsyncMock()),
    ):
        yield SimpleNamespace(settings=settings, password=password, redis=redis)


def _form(password="pw"):
    return SimpleNamespace(username="a@example.com", password=password)


@pytest.mark.asyncio
async def test_successful_logins_are_never_limited(login_env):
    login_env.password.return_value = True
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(25):  # well above the limit of 3 failures
        await user_routes.login(request, _form())
    assert set(login_env.redis.data.values()) == {0}  # every place was given back


@pytest.mark.asyncio
async def test_wrong_passwords_are_counted_then_refused_with_429(login_env):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(3):
        with pytest.raises(HTTPException) as exc:
            await user_routes.login(request, _form("bad"))
        assert exc.value.status_code == 401
    login_env.password.reset_mock()
    with pytest.raises(HTTPException) as exc:
        await user_routes.login(request, _form("bad"))
    assert exc.value.status_code == 429
    login_env.password.assert_not_called()  # refused before the credentials are checked


@pytest.mark.asyncio
async def test_one_visitors_failures_do_not_lock_out_another(login_env):
    for _ in range(3):
        with pytest.raises(HTTPException):
            await user_routes.login(_req(PROXY, x_real_ip="93.184.216.7"), _form("bad"))
    login_env.password.return_value = True
    other = _req(PROXY, x_real_ip="93.184.216.8")
    await user_routes.login(other, _form())  # no exception


@pytest.mark.asyncio
async def test_no_instance_wide_failure_cap_for_login(login_env):
    # 40 different visitors each fail once: nobody is locked out
    for i in range(40):
        with pytest.raises(HTTPException) as exc:
            await user_routes.login(_req(PROXY, x_real_ip=f"93.184.216.{i}"), _form("bad"))
        assert exc.value.status_code == 401
    assert not any(key.split(":")[3] == "*" for key in login_env.redis.data)


@pytest.mark.asyncio
async def test_limits_come_from_settings(login_env):
    login_env.settings.auth.login_failures_per_ip_max = 1
    request = _req(PROXY, x_real_ip="93.184.216.7")
    with pytest.raises(HTTPException) as exc:
        await user_routes.login(request, _form("bad"))
    assert exc.value.status_code == 401
    with pytest.raises(HTTPException) as exc:
        await user_routes.login(request, _form("bad"))
    assert exc.value.status_code == 429


@pytest.mark.asyncio
async def test_public_door_is_fail_closed_when_redis_is_down(login_env, monkeypatch):
    login_env.settings.auth.is_public_mode = True
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: None)
    with pytest.raises(HTTPException) as exc:
        await user_routes.login(_req(PROXY, x_real_ip="93.184.216.7"), _form())
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_private_instance_stays_fail_open_when_redis_is_down(login_env, monkeypatch):
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: None)
    login_env.password.return_value = True
    await user_routes.login(_req(PROXY, x_real_ip="93.184.216.7"), _form())


@pytest.mark.asyncio
async def test_limit_hit_is_logged_with_the_headers(login_env):
    login_env.settings.auth.login_failures_per_ip_max = 1
    request = _req(PROXY, x_real_ip="93.184.216.7", x_forwarded_for="93.184.216.7, 10.133.4.4")
    with pytest.raises(HTTPException):
        await user_routes.login(request, _form("bad"))
    messages: list[str] = []
    sink = MagicMock(side_effect=lambda msg, *a, **k: messages.append(str(msg)))
    with patch.object(rate_limit.logger, "warning", sink):
        with pytest.raises(HTTPException):
            await user_routes.login(request, _form("bad"))
    assert (
        "Login limit reached: scope=93.184.216.7 peer=10.133.101.203 "
        "x-real-ip=93.184.216.7 x-forwarded-for=93.184.216.7, 10.133.4.4 (1 failures in 60s)"
    ) in messages


@pytest.mark.asyncio
async def test_a_correct_password_leaves_the_failure_count_unchanged(login_env):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(2):
        with pytest.raises(HTTPException):
            await user_routes.login(request, _form("bad"))
    (before,) = login_env.redis.data.values()
    login_env.password.return_value = True
    await user_routes.login(request, _form())
    assert list(login_env.redis.data.values()) == [before] == [2]


@pytest.mark.asyncio
async def test_concurrent_wrong_guesses_are_bounded_by_the_limit(login_env):
    """The password check is slow: every guess is in flight before any fails."""
    gate = asyncio.Event()

    async def slow_wrong(*_args):
        await gate.wait()
        return False

    login_env.password.side_effect = slow_wrong
    request = _req(PROXY, x_real_ip="93.184.216.7")  # limit is 3
    tasks = [asyncio.create_task(user_routes.login(request, _form("bad"))) for _ in range(20)]
    await asyncio.sleep(0.05)
    gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    statuses = sorted(r.status_code for r in results if isinstance(r, HTTPException))
    assert statuses == [401] * 3 + [429] * 17
    assert login_env.password.await_count == 3  # only 3 guesses reached the check


@pytest.mark.asyncio
async def test_forged_forwarded_for_from_a_private_client_cannot_dodge_the_limit(login_env):
    for i in range(3):
        forged = _req("10.20.30.40", x_forwarded_for=f"8.8.8.{i}", x_real_ip=f"8.8.8.{i}")
        with pytest.raises(HTTPException) as exc:
            await user_routes.login(forged, _form("bad"))
        assert exc.value.status_code == 401
    with pytest.raises(HTTPException) as exc:
        await user_routes.login(_req("10.20.30.40", x_forwarded_for="8.8.8.99"), _form("bad"))
    assert exc.value.status_code == 429


@pytest.mark.asyncio
async def test_an_error_during_the_check_is_not_counted_as_a_failure(login_env):
    login_env.password.side_effect = RuntimeError("mongo down")
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(10):
        with pytest.raises(RuntimeError):
            await user_routes.login(request, _form())
    assert set(login_env.redis.data.values()) == {0}
