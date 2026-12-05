"""Helm chart side of internal read-only access (#1526): off by default, the
settings passed through, and the extra ingresses rendered as documented."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
CHART = ROOT / "helm-charts" / "depictio"
EXAMPLE = CHART / "examples" / "values-internal-readonly.yaml"
NAMES = (
    "DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED",
    "DEPICTIO_AUTH_INTERNAL_ANONYMOUS_EXPORTS_ENABLED",
    "DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_NETWORKS",
    "DEPICTIO_AUTH_INTERNAL_ANONYMOUS_TRUSTED_PROXIES",
    "DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_HOSTS",
)


@pytest.fixture(scope="module")
def values() -> dict:
    return yaml.safe_load((CHART / "values.yaml").read_text())


def test_off_by_default_in_the_chart(values):
    env = values["backend"]["env"]
    assert env["DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED"] == "false"
    assert env["DEPICTIO_AUTH_INTERNAL_ANONYMOUS_EXPORTS_ENABLED"] == "false"
    assert "DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_NETWORKS" not in env
    assert values["extraIngresses"] == []


def test_the_backend_configmap_passes_every_setting():
    configmap = (CHART / "templates" / "configmaps.yaml").read_text()
    backend = configmap.split("\n---", 1)[0]
    for name in NAMES:
        assert name in backend, name


def test_the_example_is_valid_and_documented():
    example = yaml.safe_load(EXAMPLE.read_text())
    env = example["backend"]["env"]
    assert env["DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED"] == "true"
    assert env["DEPICTIO_AUTH_INTERNAL_ANONYMOUS_EXPORTS_ENABLED"] == "false"
    (internal,) = example["extraIngresses"]
    assert internal["name"] and internal["ingressClassName"] and internal["hosts"]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_the_example_renders():
    rendered = subprocess.run(
        ["helm", "template", "t", str(CHART), "-f", str(EXAMPLE)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    ingresses = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Ingress"}
    internal = ingresses["t-internal-ingress"]
    assert internal["spec"]["ingressClassName"] == "nginx-internal"
    assert internal["spec"]["rules"][0]["host"] == "depictio.intranet.example.org"
    backend_config = next(
        d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "t-backend-config"
    )
    data = backend_config["data"]
    assert data["DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED"] == "true"
    assert data["DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_NETWORKS"] == (
        "10.20.0.0/16,192.168.40.0/24"
    )
    assert data["DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_HOSTS"] == (
        "depictio.intranet.example.org"
    )
