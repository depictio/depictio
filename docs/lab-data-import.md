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
| `REMEMBER_TOKENS` | false | Users may keep their token in their profile (see below) |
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
3. Choose a study, a project or a collection, tick files, and copy them. Its owner, lab, project,
   dates, ID and LabID annotations are shown above the files, and **Metadata** folds them away.
   **Columns** adds what LabID says of each file's dataset (sample, assay, QC, annotations) to the
   table, and the LabID ID of the dataset (shown first), file, sample and assay. Every column sorts, and the search covers them all, shown or not.

   ![Choosing the files of a study](images/lab-data-import/files.webp)
4. The Project Builder opens on the copy. The project it creates is private. If you are in a
   Depictio group with the same name as the study's lab, you can let that group see it.

### Find a study among many

The search runs on LabID, with your rights. Depictio keeps no index of it.

- **Mine / My lab / All**: what you own (first shown), what your primary LabID group owns, or
  everything you can read.
- A project's **See studies** link, or the project's name on a study, lists the studies of that project.
- Paste the address or the ID of a record in the search box to open it, whatever the tab.
- A green tick marks what you can already open as a Depictio project, with a link to it.

Later, **Project settings > Data refresh** has **Look for new files**. It copies what is new
or changed. Refresh the data afterwards to use it. Files removed from the platform are kept.

![Pulling new files into a project](images/lab-data-import/pull.webp)

Where the instance allows it, **Profile > Connected platforms** keeps the token, so it is not asked again.

![A platform connected in the profile](images/lab-data-import/profile.webp)

## What to know

- **Token.** Asked once per browser tab. The tab keeps it (`sessionStorage`) for at most 8 hours
  and forgets it when it closes, on sign-out, or when the platform refuses it. The server
  receives it with each request that needs it and holds it in the memory of the API process
  during a copy. Unless the user asks to keep it (below), it does not store it, log it or give it to the Celery workers, so a restart
  of the API interrupts a copy, and the user continues it.
- **Token kept in the profile.** Off by default (`DEPICTIO_LAB_DATA_REMEMBER_TOKENS`). With it, a user can
  tick **Keep it in my profile**, or connect in **Profile > Connected platforms**. The token is
  encrypted with the instance's secrets key (`crypto.py`), never sent back to a browser and never
  in a backup. It is erased on **Disconnect**, with the account, when the platform refuses it,
  when a JWT expires, and for everyone at the next start once the setting is off. **A LabID token
  can write as well as read**: LabID does not enforce read-only tokens yet, so anyone holding both the database and the
  secrets key could change LabID in the name of these users. Weigh that before turning it on.
- **Labs and groups.** Depictio does not copy LabID's users or groups. Both can take them from the
  same single sign-on (`claims.groups`), which gives them the same names. That name is what
  matches a study's lab to a Depictio group. Sharing is the user's choice, read-only, and only with a group they are in.
- **Permissions.** The platform decides what can be copied. The copy then follows Depictio's
  permissions: losing access on the platform does not remove it.
- **Where the copy lives.** `lab-imports/<id>/files/` in the instance's bucket, with the
  folders the files share left out. Only the user who made the import, administrators and
  editors of a project made from it can read it. Only the first two can make another project
  from it, and an editor can pull into it only if they can edit every project that uses it. It is deleted with its last project.
- **Provenance.** The `lab_imports` collection keeps, for each file, its platform id,
  datasets, checksum and date.
- **Backups.** An instance backup holds the `lab_imports` records, not the copied files (they stay
  in the bucket) and never the tokens.
- **Refresh.** Refused while a copy runs, so a table never mixes two versions of the files.
- **Not supported:** adding a run to an existing project from an import.
- **Not copied:** folders (OME-Zarr), and files the platform does not have on line.
- A changed file is recognised by its checksum, or by its size when there is no checksum.

## In the code

The page uses LabID's own mark (`viewer/public/logos/labid.png`, from the MIT-licensed LabID UI) and its
glyph for each kind of object: `viewer/src/projects/labData/LabIcons.tsx`.

`depictio/api/v1/services/lab_data/`: `source.py` (what a platform must answer), `labid.py`,
`store.py` (imports and who reads them), `connections.py` (kept tokens), `importer.py` (the copy). Another platform is a
class answering `LabDataSource`, plus its entry in `importer._CONNECTORS`.

`remote_fetch.s3_read_target` is the one place that lets a server read this part of its own
bucket, after asking `store.may_read_import`.

To try it without a LabID, run the stand-in the tests use (made-up data):

```bash
python -m depictio.tests.api.v1.lab_data.fake_labid --port 18990
```
