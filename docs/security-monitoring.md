# Security monitoring

A daily, light check for known vulnerabilities (CVE / GHSA) in what Depictio ships. It reports; it
does not bump anything by itself. Decisions about upgrades stay in pull requests.

## What runs

| Layer | Tool | When | Where it shows up |
|---|---|---|---|
| `uv.lock`, `pnpm-lock.yaml` | OSV-Scanner | daily | rolling issue |
| Published images (`depictio-api`, `-worker`, `-viewer`, `-cli`, tag `next`) | Trivy (HIGH and CRITICAL with a fix) | daily | rolling issue |
| A PR that touches a lockfile or a `package.json` | `dependency-review-action` | per PR | PR check (blocks HIGH+) |
| Advisories on the dependency graph | GitHub Dependabot alerts and security updates | continuous | Security tab, PRs |

The workflow is `.github/workflows/security-watch.yaml`, the report builder
`.github/scripts/security_watch.py`. The scanners are release binaries verified against the
release checksums; no third-party action runs with a token. `workflow_dispatch` runs it on demand
(`publish` off keeps the result as a workflow artifact).

Dependabot alerts, security updates and secret scanning are repository settings (Settings > Code
security); the workflow does not need them, but they give the fastest signal and the dependency
graph the review action reads.

## Reading the rolling issue

The issue labelled `security-watch` is edited in place every day. It has two halves:

- **Shipped**: the package is in the runtime closure (`uv export` with the server, local, multiqc and
  builder extras; `pnpm audit --prod`) or in a published image. React to these.
- **Dev / test tooling only**: collapsed. Fix when convenient, usually through Dependabot.

A comment is added only when a new HIGH or CRITICAL shipped finding appears, so a notification means
something changed. Severity is the CVSS base score of the advisory (CRITICAL 9+, HIGH 7+). It says
nothing about whether our code reaches the vulnerable function: read the summary before acting.

## Who pulls it in

For each serious shipped finding the report embeds the reverse dependency tree. To get it by hand:

```bash
uv tree --invert --package <name>     # Python: who requires it
pnpm why <name> -r                    # JS: every workspace package that resolves it
osv-scanner scan source -L uv.lock -L pnpm-lock.yaml   # which lock entry, with the fixed version
```

A finding on a transitive package is fixed in the lockfile, without touching a direct pin:

```bash
uv lock --upgrade-package <name>
```

For npm, add a range to `pnpm.overrides` in the root `package.json` and run
`pnpm install --lockfile-only`. Overrides that cross a major version need a real test of the
feature that uses the package (for example `maplibre-gl` through plotly.js maps).

## Accepting a risk

Add it to `osv-scanner.toml` with an `ignoreUntil` date and a reason. An accepted risk without an
expiry is a risk nobody looks at again.

## Known holds

Findings that stay open because the fix crosses a pin we hold on purpose are listed in the rolling
issue, not here, so this page does not go stale. The usual reasons: the `s3fs` / `aiobotocore` /
`boto3` chain moves together (`fsspec`), and a major bump of a front-end build tool (`vite`,
`vitest`) or of a library embedded by plotly.js (`maplibre-gl`).
