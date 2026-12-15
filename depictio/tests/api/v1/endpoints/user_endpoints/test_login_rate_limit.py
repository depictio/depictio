"""Login limiter: real client address, failures only, configurable.

Behind an ingress every visitor reaches the API from the same proxy pod, so a
limiter counting every login (successful ones included) per address gave the
whole instance one shared counter: eleven sign-ins in a minute locked everyone
out. These tests pin the three fixes: the address is the visitor's, only wrong
passwords count, and the limit is a setting.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId
from fastapi import HTTPException

from depictio.api.v1.configs.settings_models import AuthConfig
from depictio.api.v1.endpoints.user_endpoints import rate_limit
from depictio.api.v1.endpoints.user_endpoints import routes as user_routes

PROXY = "10.133.101.203"


def _req(peer, **headers):
    return SimpleNamespace(
        headers={k.replace("_", "-"): v for k, v in headers.items()},
        client=SimpleNamespace(host=peer) if peer else None,
    )


# --- _client_ip -------------------------------------------------------------


def test_private_peer_uses_x_real_ip():
    assert rate_limit._client_ip(_req(PROXY, x_real_ip="93.184.216.7")) == "93.184.216.7"


def test_private_x_real_ip_falls_back_to_rightmost_public_forwarded_for():
    request = _req(
        PROXY,
        x_real_ip="10.133.101.203",
        x_forwarded_for="93.184.215.9, 93.184.216.7, 10.1.2.3",
    )
    assert rate_limit._client_ip(request) == "93.184.216.7"


def test_private_x_real_ip_without_forwarded_for_is_kept():
    assert rate_limit._client_ip(_req(PROXY, x_real_ip="10.1.1.1")) == "10.1.1.1"


def test_private_x_real_ip_and_only_private_forwarded_for_is_kept():
    request = _req(PROXY, x_real_ip="10.1.1.1", x_forwarded_for="10.2.2.2, 192.168.0.4")
    assert rate_limit._client_ip(request) == "10.1.1.1"


def test_no_x_real_ip_uses_forwarded_for_from_a_private_peer():
    request = _req(PROXY, x_forwarded_for="93.184.216.7, 10.1.2.3")
    assert rate_limit._client_ip(request) == "93.184.216.7"


def test_public_peer_ignores_both_headers():
    request = _req("8.8.8.8", x_real_ip="1.2.3.4", x_forwarded_for="5.6.7.8")
    assert rate_limit._client_ip(request) == "8.8.8.8"


def test_junk_forwarded_for_entries_are_skipped():
    request = _req(PROXY, x_real_ip="10.0.0.1", x_forwarded_for="unknown, 93.184.216.7")
    assert rate_limit._client_ip(request) == "93.184.216.7"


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

    def expire(self, key, ttl):
        return True

    def get(self, key):
        return self.data.get(key)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: fake)
    return fake


def test_no_overall_cap_when_disabled(redis):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(50):
        rate_limit.record_failure(request, "login/failures", overall=False)
    assert not any(key.split(":")[3] == "*" for key in redis.data)
    # another visitor is not locked out by the 50 failures of the first
    other = _req(PROXY, x_real_ip="93.184.216.8")
    rate_limit.enforce_failure_limit(other, "login/failures", max_per_ip=10, max_overall=None)


def test_window_is_honoured_by_count_and_check(redis):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    rate_limit.record_failure(request, "login/failures", overall=False, window_s=120)
    rate_limit.record_failure(request, "login/failures", overall=False, window_s=120)
    with pytest.raises(HTTPException) as exc:
        rate_limit.enforce_failure_limit(
            request, "login/failures", max_per_ip=2, max_overall=None, window_s=120
        )
    assert exc.value.status_code == 429


def test_fail_closed_when_redis_is_down(monkeypatch):
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: None)
    request = _req(PROXY, x_real_ip="93.184.216.7")
    rate_limit.enforce_failure_limit(request, "x", max_per_ip=1, max_overall=None)  # open
    with pytest.raises(HTTPException) as exc:
        rate_limit.enforce_failure_limit(
            request, "x", max_per_ip=1, max_overall=None, fail_closed=True
        )
    assert exc.value.status_code == 503


def test_fail_closed_when_redis_raises(monkeypatch):
    broken = MagicMock()
    broken.get.side_effect = RuntimeError("boom")
    monkeypatch.setattr(rate_limit, "_get_redis_client", lambda: broken)
    request = _req(PROXY, x_real_ip="93.184.216.7")
    rate_limit.enforce_failure_limit(request, "x", max_per_ip=1, max_overall=None)  # open
    with pytest.raises(HTTPException) as exc:
        rate_limit.enforce_failure_limit(
            request, "x", max_per_ip=1, max_overall=None, fail_closed=True
        )
    assert exc.value.status_code == 503


def test_default_failure_limit_keeps_the_overall_cap(redis):
    request = _req(PROXY, x_real_ip="93.184.216.7")
    for _ in range(3):
        rate_limit.record_failure(request, "code")
    other = _req(PROXY, x_real_ip="93.184.216.8")
    with pytest.raises(HTTPException):
        rate_limit.enforce_failure_limit(other, "code", max_per_ip=10, max_overall=3)


# --- login route ------------------------------------------------------------


@pytest.fixture
def login_env(redis):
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
    assert login_env.redis.data == {}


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
    request = _req(PROXY, x_real_ip="93.184.216.7", x_forwarded_for="93.184.216.7, 10.1.2.3")
    with pytest.raises(HTTPException):
        await user_routes.login(request, _form("bad"))
    messages: list[str] = []
    sink = MagicMock(side_effect=lambda msg, *a, **k: messages.append(str(msg)))
    with patch.object(rate_limit.logger, "warning", sink):
        with pytest.raises(HTTPException):
            await user_routes.login(request, _form("bad"))
    assert (
        "Login limit reached: scope=93.184.216.7 peer=10.133.101.203 "
        "x-real-ip=93.184.216.7 x-forwarded-for=93.184.216.7, 10.1.2.3 (1 failures in 60s)"
    ) in messages
