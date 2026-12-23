# Import from a lab data platform (LabID)

A user can copy files they can read on a lab data platform into Depictio, and build a
project from them. LabID is the first platform supported. Depictio only reads from it.

It is **off by default**.

## Turn it on

```bash
DEPICTIO_LAB_DATA_ENABLED=true
DEPICTIO_LAB_DATA_PLATFORMS='[{"id": "labid", "label": "LabID", "url": "https://labid.example.org"}]'
```

- `url` must be `https://` (plain `http://` is accepted for localhost only).
- `download_hosts` lists other hosts the platform's download links may lead to. A LabID that
  keeps files on S3 needs its S3 endpoint there: `"download_hosts": ["s3.example.org"]`.
- The API pods need network access to these hosts.
- The instance must keep its own data on S3 (`DEPICTIO_STORAGE_BACKEND=s3`).

| Setting (`DEPICTIO_LAB_DATA_…`) | Default | Meaning |
|---|---|---|
| `MAX_FILES` | 5000 | Files listed in a study, at most |
| `MAX_FILE_BYTES` | 1 GiB | Largest file copied |
| `MAX_IMPORT_BYTES` | 20 GiB | Largest import |
| `MAX_USER_BYTES` | 100 GiB | Copied files one user may keep, over all imports |
| `MAX_COPIES` | 4 | Imports copying at once; one per user |
| `CONCURRENCY` | 6 | Downloads at once, per import |
| `ABANDONED_AFTER_DAYS` | 7 | An import no project was made from is deleted after this |
| `INTERRUPTED_AFTER_MINUTES` | 15 | A copy silent for this long is shown as interrupted |

## Use it

1. On **Projects**, open the menu next to **New project** and choose **Import from LabID**.

   ![The menu next to New project](images/lab-data-import/menu.webp)
2. Paste your LabID token. Imports you have not made a project from are listed above it.

   ![Connecting with a token](images/lab-data-import/connect.webp)
3. Choose a study, a project or a collection, tick files, and copy them.

   ![Choosing the files of a study](images/lab-data-import/files.webp)
4. The Project Builder opens on the copy. The project it creates is private.

Later, **Project settings > Data refresh** has **Look for new files**. It copies what is new
or changed. Refresh the data afterwards to use it. Files removed from the platform are kept.

![Pulling new files into a project](images/lab-data-import/pull.webp)

## What to know

- **Token.** Asked once per browser tab. The tab keeps it (`sessionStorage`) for at most 8 hours
  and forgets it when it closes, on sign-out, or when the platform refuses it. The server
  receives it with each request that needs it and holds it in the memory of the API process
  during a copy. It does not store it, log it or give it to the Celery workers, so a restart
  of the API interrupts a copy, and the user continues it.
- **Permissions.** The platform decides what can be copied. The copy then follows Depictio's
  permissions: losing access on the platform does not remove it.
- **Where the copy lives.** `lab-imports/<id>/files/` in the instance's bucket, with the
  folders the files share left out. Only the user who made the import, administrators and
  editors of a project made from it can read it. Only the first two can make another project
  from it, and an editor can pull into it only if they can edit every project that uses it. It is deleted with its last project.
- **Provenance.** The `lab_imports` collection keeps, for each file, its platform id,
  datasets, checksum and date.
- **Refresh.** Refused while a copy runs, so a table never mixes two versions of the files.
- **Not supported:** adding a run to an existing project from an import.
- **Not copied:** folders (OME-Zarr), and files the platform does not have on line.
- A changed file is recognised by its checksum, or by its size when there is no checksum.

## In the code

The page uses LabID's own mark (`viewer/public/logos/labid.png`, from the MIT-licensed LabID UI) and its
glyph for each kind of object: `viewer/src/projects/labData/LabIcons.tsx`.

`depictio/api/v1/services/lab_data/`: `source.py` (what a platform must answer), `labid.py`,
`store.py` (imports and who reads them), `importer.py` (the copy). Another platform is a
class answering `LabDataSource`, plus its entry in `importer._CONNECTORS`.

`remote_fetch.s3_read_target` is the one place that lets a server read this part of its own
bucket, after asking `store.may_read_import`.

To try it without a LabID, run the stand-in the tests use (made-up data):

```bash
python -m depictio.tests.api.v1.lab_data.fake_labid --port 18990
```
