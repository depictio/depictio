"""Serving depictio under a path prefix, behind a proxy.

JupyterHub and code-server publish a port of the user's container at
``/user/<name>/proxy/<port>/``. The server keeps answering at the root; only what it
hands the browser carries the prefix: the asset URLs of ``index.html`` and a
``depictio-base`` meta tag the app reads for its own paths.

Standard library only: the CLI imports it on an install without the server.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from urllib.parse import urlparse

BASE_META_NAME = "depictio-base"


def normalize_base_url(base_url: str) -> str:
    """``""`` for no base, else ``/a/b``: leading slash, no trailing one."""
    stripped = base_url.strip().strip("/")
    return f"/{stripped}" if stripped else ""


def resolve_proxy(
    base_url_opt: str | None, port: int, environ: Mapping[str, str]
) -> tuple[str, str | None]:
    """``(base path, public URL of the root or None)`` that ``port`` is published under.

    Priority: ``base_url_opt`` (``""`` means no proxy) > ``$VSCODE_PROXY_URI`` (code-server's
    ``https://host/user/u/codeserver/proxy/{{port}}/`` or a subdomain form; ignored without
    ``{{port}}``, and in its relative ``./proxy/{{port}}`` form) > GitHub Codespaces
    (``https://<name>-<port>.<domain>/``, empty base) > ``$JUPYTERHUB_SERVICE_PREFIX/proxy/<port>``
    (path only) > none (laptop, local devcontainer).
    """
    if base_url_opt is not None:
        return normalize_base_url(base_url_opt), None
    template = environ.get("VSCODE_PROXY_URI", "")
    if "{{port}}" in template:
        url = template.replace("{{port}}", str(port)).rstrip("/")
        parsed = urlparse(url)
        if parsed.netloc:
            return normalize_base_url(parsed.path), url
    codespace = environ.get("CODESPACE_NAME")
    domain = environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN")
    if codespace and domain:
        return "", f"https://{codespace}-{port}.{domain}"
    prefix = environ.get("JUPYTERHUB_SERVICE_PREFIX")
    return (normalize_base_url(f"{prefix.rstrip('/')}/proxy/{port}") if prefix else ""), None


def rebase_index(index_html: str, base: str) -> str:
    """``index.html`` of the viewer, served under ``base``."""
    if not base:
        return index_html
    safe = html.escape(base, quote=True)
    rebased = re.sub(r'((?:src|href)=")(/dashboard/)', rf"\g<1>{safe}\g<2>", index_html)
    return rebased.replace(
        "<head>", f'<head>\n    <meta name="{BASE_META_NAME}" content="{safe}">', 1
    )


class StripBase:
    """ASGI middleware dropping ``base`` from the request path.

    A JupyterHub proxy strips the prefix itself; others forward it, and the app's own
    URLs carry it when a browser reaches the port directly (SSH tunnel, headless
    screenshots).
    """

    def __init__(self, app, base: str) -> None:
        self.app = app
        self.base = base

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            path = scope["path"]
            if path == self.base or path.startswith(f"{self.base}/"):
                stripped = path[len(self.base) :] or "/"
                scope = {**scope, "path": stripped}
                if "raw_path" in scope:
                    scope["raw_path"] = stripped.encode()
        await self.app(scope, receive, send)
