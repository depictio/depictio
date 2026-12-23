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
# Another lab's, with the same name.
OTHER_PROJECT = make_id("other-project")
OTHER_STUDY = make_id("other-study")
ME = {"id": 1, "username": "ada", "full_name": "Ada Example"}
COLLEAGUE = {"id": 2, "username": "grace", "full_name": "Grace Sample"}
STRANGER = {"id": 3, "username": "alan", "full_name": "Alan Specimen"}
MY_LAB = {"id": 1, "name": "Example lab"}
OTHER_LAB = {"id": 2, "name": "Other lab"}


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


def annotate(name: str, value: Any) -> dict[str, Any]:
    type_id = make_id(f"annotation/{name}")
    entry = {"id": make_id(f"value/{name}"), "name": name, "annotation_type_id": type_id}
    return {type_id: {**entry, "category": "annotationtype", "value": value}}


def scopes() -> dict[str, list[dict[str, Any]]]:
    def record(
        scope_id: str, name: str, owner: dict = ME, lab: dict = MY_LAB, **more: Any
    ) -> dict[str, Any]:
        named = {"id": scope_id, "name": name, "model_type": "DEFAULT"}
        return wrap(
            id=scope_id,
            name=named,
            description=f"About {name}",
            owner=owner,
            owned_by=lab,
            created="2026-11-03T09:12:00.000000+01:00",
            modified="2026-12-21T17:40:00.000000+01:00",
            **more,
        )

    project = {"id": PROJECT, "name": "Example project"}
    elsewhere = {"id": OTHER_PROJECT, "name": "Example project"}
    described = {
        **wrap(
            design=[{"id": "1", "name": "cell type comparison design"}],
            pubmed_id="",
            contributors=[{"first_name": "Grace", "middle_name": "", "last_name": "Sample"}],
        ),
        **annotate("Organism", {"value": "Homo sapiens", "label": "Homo sapiens"}),
        **annotate("Bin size", {"number": "200", "unit": {"id": "2", "name": "kb"}}),
        **annotate("Comment", ""),
    }
    return {
        "core/studies": [
            {
                **record(STUDY, "Strand-seq counts", project=project, number_of_datasets=4),
                **described,
            },
            record(EMPTY_STUDY, "Empty study", COLLEAGUE, project=project, number_of_datasets=0),
            record(
                OTHER_STUDY,
                "Imaging pilot",
                STRANGER,
                OTHER_LAB,
                project=elsewhere,
                number_of_datasets=2,
            ),
        ],
        "core/projects": [
            record(
                PROJECT,
                "Example project",
                studies=[
                    {"id": STUDY, "name": "Strand-seq counts", "deleted": False},
                    {"id": EMPTY_STUDY, "name": "Empty study", "deleted": False},
                    {"id": make_id("gone"), "name": "Removed", "deleted": True},
                ],
            ),
            record(OTHER_PROJECT, "Example project", STRANGER, OTHER_LAB, studies=[]),
        ],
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
                readtype="",
                contenttype="TSV" if ".txt" in f.path else "TXT",
                checksum=hashlib.md5(f.content).hexdigest() if f.checksum is None else f.checksum,
                modified="2026-12-22T21:55:15.368616+01:00",
                datasets=[_ref(f.dataset, "dataset")],
                download_url="https://x/download/" if lab.downloads_on else "disabled",
            )
            for f in sorted(lab.files, key=lambda f: f.id)
        ]
        return page_of(request, records)

    @app.get(api + "/data_management/datasets/")
    def datasets(request: Request):
        if request.query_params.get("study_id") == EMPTY_STUDY:
            return page_of(request, [])
        names = sorted({f.dataset for f in lab.files})
        records = [
            {
                **wrap(
                    id=make_id(name),
                    name={"id": make_id(name), "name": name, "model_type": "DEFAULT"},
                    description="",
                    qc={"value": "PASS", "label": "Pass"} if i % 5 else {"value": "", "label": ""},
                    dataset_type={"value": "RAW", "label": "Raw"},
                    assay=_ref(f"Strand-seq run {i // 6 + 1}", "assay"),
                    parent_samples=[_ref(f"Sample {chr(65 + i % 3)}", "sample")],
                    workflow={},
                    owner=ME if i % 2 else COLLEAGUE,
                    owned_by=MY_LAB,
                    created=f"2026-11-{i % 28 + 1:02d}T10:00:00.000000+01:00",
                ),
                **annotate(
                    "Cell line", {"value": f"LINE-{i % 4 + 1}", "label": f"LINE-{i % 4 + 1}"}
                ),
                **annotate("Passage", i % 9 + 3),
            }
            for i, name in enumerate(names)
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

    @app.get(api + "/users/me/")
    def me():
        return wrap(**ME, primary_group=MY_LAB, groups=[MY_LAB])

    @app.get(api + "/{app_name}/{model}/")
    def listing(app_name: str, model: str, request: Request):
        asked = request.query_params

        def kept(record: dict[str, Any]) -> bool:
            value = {key: entry["value"] for key, entry in record.items()}
            return (
                asked.get("query", "").lower() in value["name"]["name"].lower()
                and asked.get("owner") in (None, value["owner"]["username"])
                and ("owned_by" not in asked or value["owned_by"]["name"] in asked["owned_by"])
                and asked.get("project") in (None, (value.get("project") or {}).get("name"))
            )

        return page_of(request, [r for r in scopes()[f"{app_name}/{model}"] if kept(r)])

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
