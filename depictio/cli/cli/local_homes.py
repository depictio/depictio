"""Find, describe and prune `depictio local` homes (`depictio local list` / `prune`).

Every function takes the homes root explicitly, so tests run on a temporary folder.
A home is a ``local*`` folder directly under the root that ``is_local_home`` accepts;
nothing outside the root is ever looked at or deleted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from depictio.cli.cli.local_stack import (
    DEFAULT_LOCAL_HOME,
    SPECS_MARKER,
    LocalStackError,
    Paths,
    State,
    is_local_home,
    live_pids,
)

# What `up` touches on every run: the newest of these is when the home was last used.
_USAGE_MARKERS = ("ports.json", "state.json", "logs")

_AGE = re.compile(r"^\s*(\d+)\s*([dh])\s*$", re.IGNORECASE)


def default_homes_root() -> Path:
    """The folder holding the default home and its ``local-<name>`` siblings."""
    return Path(DEFAULT_LOCAL_HOME).expanduser().resolve().parent


@dataclass
class HomeInfo:
    path: str
    api_port: int | None
    # None when state.json is unreadable: neither listed as stopped nor pruned.
    running: bool | None
    size_bytes: int
    last_used: float
    # The code the home last ran (State.code_path); "" when not recorded.
    code_path: str = ""
    # Whether it runs with `up --reload` (State.reload); False when not recorded.
    reload: bool = False


def parse_age(value: str) -> float:
    """``14d`` or ``12h`` in seconds."""
    match = _AGE.match(value or "")
    if not match:
        raise ValueError(f"{value!r} is not an age such as 14d or 12h")
    count, unit = int(match.group(1)), match.group(2).lower()
    return count * (86400 if unit == "d" else 3600)


def discover_homes(root: Path) -> list[Path]:
    """The local homes directly under ``root``, sorted by name."""
    if not root.is_dir():
        return []
    return sorted(
        p for p in root.glob("local*") if p.is_dir() and not p.is_symlink() and is_local_home(p)
    )


def _api_port(home: Path) -> int | None:
    try:
        port = json.loads((home / "ports.json").read_text()).get("api")
    except (OSError, ValueError, AttributeError):
        return None
    return port if isinstance(port, int) else None


def _state_value(home: Path, key: str, kind: type, default):
    """``key`` of the home's state.json, ``default`` when missing or of another kind."""
    try:
        value = json.loads((home / "state.json").read_text()).get(key)
    except (OSError, ValueError, AttributeError):
        return default
    return value if isinstance(value, kind) else default


def _code_path(home: Path) -> str:
    return _state_value(home, "code_path", str, "")


def _running(home: Path) -> bool | None:
    try:
        return bool(live_pids(State.load(Paths(home))))
    except LocalStackError:
        return None


def _size(home: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(home):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def _last_used(home: Path) -> float:
    times = []
    for name in _USAGE_MARKERS:
        try:
            times.append((home / name).stat().st_mtime)
        except OSError:
            pass
    return max(times) if times else home.stat().st_mtime


def describe_home(home: Path) -> HomeInfo:
    return HomeInfo(
        path=str(home),
        api_port=_api_port(home),
        running=_running(home),
        size_bytes=_size(home),
        last_used=_last_used(home),
        code_path=_code_path(home),
        reload=_state_value(home, "reload", bool, False),
    )


def list_homes(root: Path) -> list[HomeInfo]:
    return [describe_home(home) for home in discover_homes(root)]


def prune_candidates(root: Path, older_than: float, now: float | None = None) -> list[HomeInfo]:
    """Homes under ``root`` that are stopped (known stopped, not unreadable) and
    unused for more than ``older_than`` seconds."""
    cutoff = (time.time() if now is None else now) - older_than
    return [h for h in list_homes(root) if h.running is False and h.last_used < cutoff]


def remove_home(root: Path, info: HomeInfo) -> None:
    """Delete one candidate, re-checking it is a stopped home directly under ``root``."""
    home = Path(info.path)
    if home.resolve().parent != root.resolve() or home.is_symlink():
        raise LocalStackError(f"{home} is not directly under {root}: not deleted")
    if not is_local_home(home) or _running(home) is not False:
        raise LocalStackError(f"{home} is running or no longer a local home: not deleted")
    shutil.rmtree(home)


def _legacy_env(home: Path) -> Path | None:
    """``<home>/env``, the services env a home had before every home shared one."""
    env = home / "env"
    return env if (env / SPECS_MARKER).is_file() and not env.is_symlink() else None


def legacy_env_candidates(root: Path) -> list[tuple[Path, int]]:
    """The legacy ``<home>/env`` folders of the stopped homes under ``root``, with
    their size. A running home (started by an older depictio) may run from its own."""
    found = []
    for home in discover_homes(root):
        env = _legacy_env(home)
        if env is not None and _running(home) is False:
            found.append((env, _size(env)))
    return found


def remove_legacy_env(root: Path, env: Path) -> None:
    """Delete one legacy env, re-checking its home is a stopped home under ``root``."""
    home = env.parent
    if home.resolve().parent != root.resolve() or home.is_symlink():
        raise LocalStackError(f"{env} is not in a home directly under {root}: not deleted")
    if _legacy_env(home) != env or not is_local_home(home) or _running(home) is not False:
        raise LocalStackError(f"{env}: its home is running or it is no services env: not deleted")
    shutil.rmtree(env)


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def as_json(homes: list[HomeInfo]) -> str:
    return json.dumps([asdict(h) for h in homes], indent=2)
