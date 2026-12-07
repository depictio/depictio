# Internal read-only access

An instance behind single sign-on (SSO) can let people on the organisation's internal
network open selected projects without signing in. They can read them, but cannot change
them. Typical uses: a dashboard shown on a lab screen, a link pasted into an internal
wiki, a colleague who has no account.

It is **off by default** and needs three decisions:

1. **The administrator turns it on** for the instance and lists the internal networks
   and the host names internal visitors use.
2. **A project owner opens a project** to it, on the project's Permissions page.
3. **The visitor chooses to browse read-only** on the sign-in page. Signing in stays
   available.

Without all three, nothing changes: a request without a token gets a 401 as before.

![Internal read-only access: decisions and per-request checks](images/internal-readonly/internal-readonly_access.png)

Opening a project to everyone, without an account and from any network, is a different
decision: the **Public** visibility, described in
[project-visibility.md](project-visibility.md). It reuses this reader with a public
scope.

## What an internal reader can and cannot do

An internal reader is a visitor without a token whose request comes from an allowed
network. Such a visitor:

- **sees only the projects whose owner opened them** (`internal_anonymous_read`), plus
  the projects whose visibility is **Public** where the instance allows those
  (`DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED`). They do not see Instance projects
  (every signed-in account), projects shared with everyone (`"*"`), or any other
  project. Lists (projects, dashboards) show those projects only;
- **reads at viewer level**: dashboards, their figures, tables and maps, filter values,
  data collection schemas and images;
- **cannot write anything**: no save, edit, delete, comment, annotation, filter state,
  version or token. These routes keep answering 401;
- **cannot reach account or admin pages**: profile, groups, tokens, admin and the CLI
  configuration all answer 401;
- **may export, only if the administrator also allows it**
  (`..._EXPORTS_ENABLED`). The offline copy and the HTML report then come with the same
  limits as for visitors of a public project (#1480): no figure source code, no Python
  runtime, author code removed from the report. Exports are rate-limited per address and
  fail closed when the limiter (Redis) is down.

The viewer shows an **Internal read-only access** marker at the bottom of every page for
as long as the visitor browses this way. The marker has a **Sign in** button.

## Setup

### 1. Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ENABLED` | `false` | Master switch. Ignored in public and single-user mode. |
| `DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_NETWORKS` | empty | The visitors' networks as CIDRs, comma-separated (`10.20.0.0/16,192.168.40.0/24`). Empty keeps the feature off. |
| `DEPICTIO_AUTH_INTERNAL_ANONYMOUS_TRUSTED_PROXIES` | empty | Every reverse proxy between those visitors and the API, as CIDRs. Only these proxies' `X-Forwarded-For` / `X-Real-IP` headers are believed. Empty: none. |
| `DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_HOSTS` | empty | **Required.** The host names internal visitors use (the `Host` header, port ignored), comma-separated (`depictio.intranet.example.org`). A request addressed to any other name is not admitted. Empty keeps the feature off: it is what stops DNS rebinding (see below). |
| `DEPICTIO_AUTH_INTERNAL_ANONYMOUS_EXPORTS_ENABLED` | `false` | Also allow offline copies and report renders. |

The server refuses to start if a network is malformed, or covers every address (`/0`).
An empty `..._ALLOWED_NETWORKS` or `..._ALLOWED_HOSTS` does not stop it: the feature
stays off (a missing host list is logged as an error).

### 2. Address resolution: get the trusted proxies right

The API decides **by address**, so it must see the visitor's real address.

- When the TCP peer is **not** a trusted proxy, its own address is used, and any
  `X-Forwarded-For` or `X-Real-IP` header is ignored. A client cannot claim an address.
- A peer that is **not** a trusted proxy but sends `X-Forwarded-For`, `X-Real-IP` or
  `Forwarded` is a proxy nobody vouches for: the request is refused, rather than judged
  by the proxy's own address. A browser never sends these headers. So a forgotten
  `..._TRUSTED_PROXIES` fails closed: with the bundled image every request reaches the
  API from the viewer's nginx, and nobody is admitted until that nginx is listed. A
  corporate forward proxy that adds `X-Forwarded-For` must be listed too.
- When the peer **is** a trusted proxy, `X-Forwarded-For` is walked from the right.
  Proxies append the address they saw, so the first hop that is not itself a trusted
  proxy is the visitor. Anything further left could have been written by the client.
  Without `X-Forwarded-For`, `X-Real-IP` is used.
- A malformed hop refuses the request. So does an address that is itself a trusted
  proxy: a proxy is never the visitor.

In the Docker image, the viewer's nginx proxies `/depictio/api` to the backend and
appends to `X-Forwarded-For`. The trusted proxies are therefore the viewer's nginx plus
whatever sits in front of it (an ingress controller, a load balancer).

**Keep the infrastructure out of the allowed networks.** If a load balancer or a node
rewrites the source address (SNAT, e.g. a Kubernetes Service with
`externalTrafficPolicy: Cluster`), every visitor from the internet arrives with a node
address. If that node range is inside an allowed network, every visitor from the
internet is an internal reader. Allow only the visitors' ranges (office, VPN). Keep
client addresses intact on the way in (`externalTrafficPolicy: Local`, or the PROXY
protocol).

### 3. Kubernetes (Helm)

`examples/values-internal-readonly.yaml` in the chart is a complete example. It does two
things:

- it sets the variables above under `backend.env`. Networks, proxies and hosts accept a
  comma-separated string or a YAML list;
- it adds a second Ingress with `extraIngresses`. That Ingress uses an internal ingress
  class (a controller behind an internal load balancer), its own host name and TLS, and
  a source-range allowlist. The public ingress keeps serving SSO users.

```yaml
extraIngresses:
  - name: internal
    ingressClassName: nginx-internal
    annotations:
      nginx.ingress.kubernetes.io/whitelist-source-range: "10.20.0.0/16"
    hosts:
      - host: depictio.intranet.example.org
        paths:
          - path: /
            service: { name: depictio-viewer, port: 80 }
```

Each entry becomes `<release>-<name>-ingress`. A path names a chart Service by its suffix
(`depictio-viewer`, `depictio-backend`).

### 4. Check it

From a machine on an internal network:

```bash
curl -s https://depictio.intranet.example.org/depictio/api/v1/auth/me/optional | jq .internal_readonly
# {"available": true, "exports": false, "scope": "internal"}
```

`available` is true only when this request qualifies **and** at least one project is
open. Run the same request from outside: it must say `false` (or `"scope": "public"`
where the instance allows Public projects: that visitor reads those only). Then open
`/projects/{id}/permissions` as a project owner, and turn on **Internal read-only
access**. The switch asks for an explicit acknowledgement. Turning it off takes effect
at once. Only owners (and administrators) may change it. Create, update and import
never set it. On a published (locked) project, only an administrator may change it.

## Threat model

**What is protected.** The data and dashboards of every project that was not opened.
Every write. The other users' tokens and settings. An opened project is read as a public
project is: its members (owners, editors, viewers) are listed with their email
addresses, as they are on its Permissions page.

**Who is trusted.** Anyone whose request reaches the API from an allowed network,
through the listed proxies. Nothing else about them is known. There is no account, so
there is no audit trail per person and no way to revoke one person's access. To shut
the door, close the project or turn the feature off.

| Threat | Mitigation |
| --- | --- |
| A client outside forges `X-Forwarded-For` / `X-Real-IP` | Headers are read only from trusted proxies, rightmost untrusted hop first. Left-hand entries are the client's own word and are skipped. |
| Infrastructure rewrites source addresses into an allowed range | Documented above. A trusted proxy's own address is never admitted. Allowed networks must exclude node, pod and load-balancer ranges. |
| A proxy missing from `..._TRUSTED_PROXIES` relays everyone from its own (internal) address | A peer that is not trusted and sends a forwarding header is refused, so the bundled nginx left out of the list admits nobody. Only a relay that adds no header at all (an L4 load balancer with SNAT) is judged by its address: see above. |
| A misconfiguration opens everything | `/0` and malformed networks stop the server. An empty network list or an empty host list keeps the feature off. It is ignored in public and single-user mode. |
| The reader reads more than intended | Permissions recognise the reader by its id. It gets the opened projects at viewer level only: never `is_public`, `"*"` or role lists. Code paths that skip the central helpers apply the same rule: dashboard listing, genome browser tracks, signed image URLs. |
| A new route lets the reader in by accident | Routes are default-deny. The reader exists only on routes listed in `depictio/api/v1/internal_access.py`. A test checks that each listed route exists and that none changes project content. |
| A stale or forged token is downgraded to the reader | A request carrying any token never becomes the reader: an invalid token is a 401. No token can resolve to a reader id. |
| A foreign web page reads the instance through an internal browser (DNS rebinding) | `..._ALLOWED_HOSTS` is required: a request for any other name never becomes the reader, so a rebound name gets nothing, whatever routes in front of the API. Without it the feature stays off. |
| A foreign web page reads the instance through an internal browser (cross-origin) | The reader needs no credential, so a relaxed CORS policy (`DEPICTIO_FASTAPI_CORS_ALLOWED_ORIGINS=*` with credentials off) would let any page read it. A request the browser marks `Sec-Fetch-Site: cross-site` or `same-site` therefore never becomes the reader, whatever CORS allows. |
| A foreign web page triggers exports through an internal browser (CSRF) | Exports need the `X-Depictio-Internal-Session` header. A cross-origin request with that header needs a CORS preflight, which the API refuses. |
| Exports exhaust the workers, or one visitor sees another's export | Exports are limited per resolved address, not per header, and fail closed. Jobs belong to the visitor's address plus a random session id from their browser. Another session or address gets a 404. |
| Several people share one address (NAT, VPN) | They share the per-address limits. Their jobs stay separate (session id). The data they can see is the same for all of them by design. |

**Known limitation.** A filter that reaches another data collection through a link
(other than a region link) is resolved by the API on the caller's behalf with the
caller's token. An internal reader has none, so such a link does not narrow the linked
components for it: they show every row. Filters on a component's own collection, and
region links, apply as usual.

**Residual risks.** Anyone on an allowed network can read an opened project. Treat
opening a project like posting its dashboards on the intranet. Address-based trust is
only as good as the network's own boundaries: a VPN that admits contractors admits them
here too.
