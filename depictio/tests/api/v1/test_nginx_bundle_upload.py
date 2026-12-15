"""The viewer's nginx must let a project bundle through to the API (#1303).

A push lands on the instance's public URL, which is the viewer's: its nginx
proxies ``/depictio/api/`` to the backend. The server-wide
``client_max_body_size 200m`` would refuse any bundle above 200 MB with a 413,
whatever the ingress allows, and buffering the body would write a multi-GB
bundle to the viewer pod's disk before the API sees the first byte.
"""

from __future__ import annotations

import re
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[3].parent / "docker-images" / "nginx.conf.template"
BUNDLE_UPLOAD = "/depictio/api/v1/migrate/inbound/requests"


def _location_block(text: str, header: str) -> str:
    start = text.index(header)
    depth, i = 0, text.index("{", start)
    begin = i
    while True:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[begin : i + 1]
        i += 1


def test_bundle_upload_is_not_capped_or_buffered_by_the_viewer():
    text = TEMPLATE.read_text()
    block = _location_block(text, f"location = {BUNDLE_UPLOAD}")
    assert re.search(r"client_max_body_size\s+0\s*;", block), "the API enforces MAX_BUNDLE_BYTES"
    assert re.search(r"proxy_request_buffering\s+off\s*;", block)
    assert "proxy_pass http://$upstream" in block
    for directive in ("proxy_read_timeout", "proxy_send_timeout"):
        assert re.search(rf"{directive}\s+3600s\s*;", block), directive


def test_other_api_routes_keep_the_server_wide_cap():
    text = TEMPLATE.read_text()
    assert re.search(r"^\s*client_max_body_size\s+200m\s*;", text, re.M)
    assert "client_max_body_size" not in _location_block(text, "location /depictio/api/ ")


def test_viewer_resolves_the_real_client_address_for_the_api_rate_limits():
    """Behind an ingress every visitor shares the proxy pod's address, so the
    realip module must turn ``$remote_addr`` (sent as ``X-Real-IP``) into the
    visitor's, from private hops only."""
    text = TEMPLATE.read_text()
    server = _location_block(text, "server {")
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.1"):
        assert re.search(rf"^\s*set_real_ip_from\s+{re.escape(cidr)}\s*;", server, re.M), cidr
    assert re.search(r"^\s*real_ip_header\s+X-Forwarded-For\s*;", server, re.M)
    assert re.search(r"^\s*real_ip_recursive\s+on\s*;", server, re.M)
    # Only private ranges are trusted: never a catch-all.
    assert not re.search(r"set_real_ip_from\s+(0\.0\.0\.0/0|all)\s*;", text)
    assert "proxy_set_header X-Real-IP $remote_addr;" in text
