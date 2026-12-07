# Project visibility: Private, Instance, Public

A project's visibility says who may read it. The Permissions page offers three
positions, as a segmented control:

| Position | Who reads it | Stored as |
| --- | --- | --- |
| **Private** | Its members (owners, editors, viewers, their groups) | `is_public: false` |
| **Instance** | Every signed-in account of the instance | `is_public: true`, `anonymous_read: false` |
| **Public** | Anyone, without an account, read-only | `is_public: true`, `anonymous_read: true` |

![Visibility in three positions](images/internal-readonly/internal-readonly_visibility.png)

"Public" used to mean two things: every signed-in account on an instance behind sign-in,
and the whole internet on a public-mode instance. The three positions name both, and let
an instance behind sign-in also offer the second.

Internal read-only access (#1526, see [internal-readonly-access.md](internal-readonly-access.md))
is unchanged and independent: its switch stays on the Permissions page under Private and
Instance, and adds visitors from the internal networks. Under Public it is hidden (Public
already covers them), unless it is still on, so an owner can always turn it off.

## Public on an instance behind sign-in

**Off by default.** The administrator allows it with
`DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED=true` (Helm:
`backend.env.DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED`; set it on the API and the
worker alike, as the rest of `DEPICTIO_AUTH_*`). `/utils/server-info` reports it as
`features.anonymous_public_projects`. While it is off, the Public segment is disabled and
says why.

A visitor without a token then becomes the same read-only principal as an internal
reader, with a *public* scope (a byte of its id, so every check that only sees the id
keeps the scope):

- it reads **only Public projects** (`anonymous_read` and `is_public`), at viewer level:
  never Instance, Private, internal-only or `"*"`-shared ones. Lists (projects,
  dashboards) show those only. An internal reader reads its own projects and the Public
  ones;
- it uses the same default-deny route list (`READ_ROUTES` in
  `depictio/api/v1/internal_access.py`): writes, comments, account, admin, tokens and the
  CLI keep answering 401;
- it **never exports** (the export routes stay 401 for it, whatever
  `..._INTERNAL_ANONYMOUS_EXPORTS_ENABLED` says). The pre-built public offline download
  (#1480) is unchanged and still keyed on `is_public`;
- a request the browser marks as made by a page on another site
  (`Sec-Fetch-Site: cross-site` or `same-site`) never becomes it, as for the internal
  reader;
- there is no network or host requirement: the project is the internet's;
- a request that carries a token, even an invalid one, never becomes it.

The sign-in page offers **Browse public projects** once at least one Public project
exists, and the viewer shows a **Public read-only access** marker with a **Sign in**
button for as long as the visitor browses this way.

Turning the instance switch off closes every Public project at once (the reader's query
needs it). The projects keep their position, and are read by signed-in accounts only
until it is on again.

## Public-mode and single-user instances

- **Public mode** (`DEPICTIO_AUTH_PUBLIC_MODE`): Public is plain `is_public`, as before.
  The instance's anonymous user already reads every public project, so no switch is
  needed and an existing public project reads as Public. **Instance is disabled** (the
  API answers 409): anyone can get a guest account there, so "every signed-in account"
  would mean everyone. The anonymous filters of public mode are untouched.
- **Single-user mode**: Public is disabled. Every visitor is the administrator; there is
  nobody else to open a project to.

## The API

`PUT /depictio/api/v1/projects/{id}/visibility` with
`{"visibility": "private" | "instance" | "public", "acknowledged": bool}`:

- owners, sysadmins and admins of an owner group only (403 otherwise);
- a published (locked) project: only a sysadmin (409 otherwise), like the old toggle;
- moving **up to Public** needs `acknowledged: true` (422), and the instance switch
  behind sign-in (404 while it is off). Moving down is never refused for the switch;
- `instance` on a public-mode instance: 409;
- writes `is_public` and `anonymous_read` together, and cascades `is_public` to the
  project's dashboards and the public offline copies as the old toggle does.

`anonymous_read` is server-owned: create, update and import never set it (an import keeps
the value of the project it replaces). The older `POST /projects/toggle_public_private`
still works; making a project private through it also clears `anonymous_read`.

The viewer asks for confirmation when a project moves up (Private to Instance, anything
to Public); moving to Public also asks for an explicit acknowledgement. Moving down
applies at once.

## Threat model, in addition to internal read-only access

A Public project is posted on the internet. Its readers are not identified, and its
members' email addresses are listed to them as on its Permissions page. The protections
of the internal path that do not depend on the network (default-deny routes, no token
downgrade, the `Sec-Fetch-Site` check, the reader never stored) apply unchanged. Exports
are not offered, so the per-address limits never come into play.
