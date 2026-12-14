"""The catalog preview page is loaded by an ``<iframe>``, which sends no token.

On an instance that requires sign-in (neither public nor single-user mode) the
route answered every preview with ``401 Invalid token``.
"""

from unittest.mock import PropertyMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from depictio.api.v1.configs.config import settings
from depictio.api.v1.endpoints.catalog_endpoints.routes import catalog_endpoint_router
from depictio.models.components.advanced_viz.catalog import load_catalog_entries

OUTPUT_ID = load_catalog_entries()[0].outputs[0].id


@pytest.fixture
def signed_out():
    """A client with no token, on an instance that requires sign-in."""
    app = FastAPI()
    app.include_router(catalog_endpoint_router, prefix="/catalog")
    auth = type(settings.auth)
    with (
        patch.object(auth, "is_public_mode", new_callable=PropertyMock, return_value=False),
        patch.object(auth, "is_single_user_mode", new_callable=PropertyMock, return_value=False),
        patch("depictio.catalog.payload.render_html", return_value="<html>preview</html>"),
    ):
        yield TestClient(app)


def test_the_preview_page_loads_without_a_token(signed_out):
    response = signed_out.get(f"/catalog/output/{OUTPUT_ID}/preview-html")

    assert response.status_code == 200
    assert "script-src" in response.headers["content-security-policy"]


@pytest.mark.parametrize(
    "path",
    [
        f"/catalog/output/{OUTPUT_ID}/preview-payload",
        "/catalog/project/646b0f3c1e4a2d7f8e5b8c9a/compose",
    ],
)
def test_the_other_catalog_routes_still_require_one(signed_out, path):
    assert signed_out.get(path).status_code == 401
