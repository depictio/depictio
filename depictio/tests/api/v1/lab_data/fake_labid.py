"""A stand-in LabID: the routes Depictio calls, answering as LabID 26.12 does.

The shapes were read off a running LabID, whose published schema leaves out the
``{"name", "category", "value"}`` envelope and the paging keys. Everything in it
is made up. For a try in a browser::

    python -m depictio.tests.api.v1.lab_data.fake_labid --port 18990
"""

from __future__ import annotations

import gzip
import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

TOKEN = "0123456789abcdef0123456789abcdef01234567"
ROOT = "/g/example/LabID/Data/Other/2026"


def make_id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"fake-labid/{name}"))


STUDY = make_id("study")
EMPTY_STUDY = make_id("empty-study")
PROJECT = make_id("project")


@dataclass
class FakeFile:
    path: str
    content: bytes
    dataset: str
    status: str = "ONLINE"
    checksum: str | None = None
    refused: bool = False

    @property
    def id(self) -> str:
        return make_id(self.path)


@dataclass
class FakeLabID:
    files: list[FakeFile] = field(default_factory=list)
    downloads_on: bool = True
    # Where signed links lead; None: this server, as a proxy sees it (http).
    link_base: str | None = None
    max_page: int = 1000
    downloads: list[str] = field(default_factory=list)
    authorizations: list[str | None] = field(default_factory=list)
    methods: set[str] = field(default_factory=set)
    token: str = TOKEN


def wrap(**values: Any) -> dict[str, Any]:
    return {k: {"name": k, "value": v, "category": "property"} for k, v in values.items()}


def _ref(name: str, model: str) -> dict[str, Any]:
    return {"id": make_id(name), "name": name, "model_name": model, "deleted": False}


def scopes() -> dict[str, list[dict[str, Any]]]:
    def record(scope_id: str, name: str, **more: Any) -> dict[str, Any]:
        named = {"id": scope_id, "name": name, "model_type": "DEFAULT"}
        return wrap(id=scope_id, name=named, description=f"About {name}", **more)

    project = {"id": PROJECT, "name": "Example project"}
    return {
        "core/studies": [
            record(STUDY, "Strand-seq counts", project=project, number_of_datasets=4),
            record(EMPTY_STUDY, "Empty study", project=project, number_of_datasets=0),
        ],
        "core/projects": [record(PROJECT, "Example project")],
        "data_management/datasetcollections": [record(make_id("coll"), "Counts batch 1")],
    }


def build_app(lab: FakeLabID) -> FastAPI:
    app = FastAPI()
    api = "/api/v2"

    @app.middleware("http")
    async def check(request: Request, call_next):
        lab.methods.add(request.method)
        if not request.url.path.endswith("/download/"):
            sent = request.headers.get("authorization")
            lab.authorizations.append(sent)
            if sent != f"Token {lab.token}":
                return JSONResponse({"message": "Invalid token.", "status": "error"}, 401)
        return await call_next(request)

    def page_of(request: Request, records: list[dict[str, Any]]) -> dict[str, Any]:
        size = min(int(request.query_params.get("page_size", 20)), lab.max_page)
        page = int(request.query_params.get("page", 1))
        pages = max(1, -(-len(records) // size))
        return {
            "previous": None,
            "next": None,
            "current": page,
            "total": len(records),
            "total_pages": pages,
            "results": records[(page - 1) * size : page * size],
        }

    @app.get(api + "/data_management/datafilecopies/")
    def copies(request: Request):
        if request.query_params.get("study_id") == EMPTY_STUDY:
            return page_of(request, [])
        records = [
            wrap(
                id=f.id,
                shortname=f.path.rsplit("/", 1)[-1],
                uri=f"{ROOT}/{f.path}",
                status={"value": f.status, "label": f.status},
                removed_date=None,
                filesize=len(f.content),
                checksum=hashlib.md5(f.content).hexdigest() if f.checksum is None else f.checksum,
                modified="2026-12-22T21:55:15.368616+01:00",
                datasets=[_ref(f.dataset, "dataset")],
                download_url="https://x/download/" if lab.downloads_on else "disabled",
            )
            for f in sorted(lab.files, key=lambda f: f.id)
        ]
        return page_of(request, records)

    @app.get(api + "/data_management/datafilecopies/{file_id}/signed-download-url/")
    def signed(file_id: str, request: Request):
        file = next((f for f in lab.files if f.id == file_id), None)
        if file is None:
            return JSONResponse({"message": "Not found.", "status": "error"}, 404)
        if file.refused:
            return JSONResponse({"message": "Datafile is a directory", "status": "error"}, 406)
        base = lab.link_base or f"http://{request.url.netloc}"
        link = f"{base}{api}/data_management/datafilecopies/{file_id}/download/?token=signed"
        return {"url": link, "expiry": 3600, "filename": "f", "size": len(file.content)}

    @app.get(api + "/data_management/datafilecopies/{file_id}/download/")
    def download(file_id: str, request: Request, token: str = ""):
        assert "authorization" not in request.headers, "the token must not follow a signed link"
        if token != "signed":
            return JSONResponse({"message": "Missing token."}, 403)
        lab.downloads.append(file_id)
        content = next(f for f in lab.files if f.id == file_id).content
        return Response(content, media_type="application/octet-stream")

    @app.get(api + "/{app_name}/{model}/")
    def listing(app_name: str, model: str, request: Request):
        search = request.query_params.get("search", "").lower()
        records = scopes()[f"{app_name}/{model}"]
        return page_of(
            request, [r for r in records if search in r["name"]["value"]["name"].lower()]
        )

    @app.get(api + "/{app_name}/{model}/{scope_id}/")
    def detail(app_name: str, model: str, scope_id: str):
        for record in scopes()[f"{app_name}/{model}"]:
            if record["id"]["value"] == scope_id:
                return {"results": record}
        return JSONResponse({"message": "Not found.", "status": "error"}, 404)

    return app


def counts_unit(sample: str, cells: int = 4) -> list[FakeFile]:
    """The two files a unit of Strand-seq counts holds, small and made up."""
    chroms = [f"chr{i}" for i in range(1, 6)]
    rows = [
        f"{chrom}\t{start}\t{start + 200000}\t{sample}\t{sample}_{cell:02d}"
        f"\t{(start // 200000 * 3 + cell) % 17}\t{(start // 200000 + cell * 5) % 13}\tWC"
        for cell in range(cells)
        for chrom in chroms
        for start in range(0, 2_000_000, 200_000)
    ]
    counts = "chrom\tstart\tend\tsample\tcell\tc\tw\tclass\n" + "\n".join(rows) + "\n"
    info = "# made up\nsample\tcell\tmapped\tgood\tpass1\n" + "".join(
        f"{sample}\t{sample}_{cell:02d}\t{100000 + cell * 731}\t{60000 + cell * 517}\t1\n"
        for cell in range(cells)
    )
    folder = f"{sample}/counts"
    return [
        FakeFile(f"{folder}/{sample}.txt.raw.gz", gzip.compress(counts.encode(), mtime=0), sample),
        FakeFile(f"{folder}/{sample}.info_raw", info.encode(), sample),
    ]


def demo_lab(units: int = 2) -> FakeLabID:
    files = [f for i in range(1, units + 1) for f in counts_unit(f"UNIT{i:03d}")]
    return FakeLabID(files=files)


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18990)
    parser.add_argument("--units", type=int, default=12)
    args = parser.parse_args()
    print(f"Token: {TOKEN}")
    uvicorn.run(build_app(demo_lab(args.units)), host="127.0.0.1", port=args.port)
