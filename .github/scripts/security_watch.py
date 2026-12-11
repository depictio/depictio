#!/usr/bin/env python3
"""Turn OSV-Scanner (lockfiles) and Trivy (images) results into one rolling report.

Used by .github/workflows/security-watch.yaml; runnable locally:

    osv-scanner scan source -L uv.lock -L pnpm-lock.yaml --format json --output-file osv.json
    python .github/scripts/security_watch.py --osv osv.json --out report.md

What it adds on top of the raw scanner output:
  * splits findings into "reaches a shipped artifact" and "dev / test tooling only";
  * for the serious shipped findings, embeds the reverse dependency tree
    (`uv tree --invert`, `pnpm why`) so the answer to "who pulls this in?" is in the report;
  * with --publish, updates ONE rolling issue (label `security-watch`) and comments only when
    a new HIGH or CRITICAL shipped finding appears, so the notification is the signal.

Accepted risks belong in osv-scanner.toml (with an `ignoreUntil` date), not here.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

MARKER = "<!-- security-watch -->"
KEYS_RE = re.compile(r"<!-- keys: (\[.*?\]) -->", re.DOTALL)
ISSUE_LABEL = "security-watch"
ISSUE_TITLE = "Security watch: open advisories on shipped dependencies"
# Runtime extras of pyproject.toml: what the published images and wheels install.
PY_RUNTIME_EXTRAS = ("server", "local", "multiqc", "builder")
TRIVY_SEVERITIES = ("CRITICAL", "HIGH")
MAX_TREES = 12


@dataclass
class Finding:
    source: str  # "pypi" | "npm" | "image:<name>"
    package: str
    version: str
    ids: list[str]
    summary: str
    score: float
    fixed: list[str] = field(default_factory=list)
    shipped: bool = True
    tree: str = ""

    @property
    def key(self) -> str:
        return f"{self.source}:{self.package}@{self.version}:{self.ids[0]}"

    @property
    def severity(self) -> str:
        if self.score >= 9.0:
            return "CRITICAL"
        if self.score >= 7.0:
            return "HIGH"
        if self.score >= 4.0:
            return "MEDIUM"
        return "LOW" if self.score > 0 else "UNRATED"


def run(cmd: list[str], cwd: str | None = None) -> str:
    """Stdout of a command, or "" when it fails: enrichment must never break the report."""
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def python_runtime(root: str) -> set[str]:
    cmd = ["uv", "export", "--frozen", "--no-hashes", "--no-dev", "--no-emit-project"]
    for extra in PY_RUNTIME_EXTRAS:
        cmd += ["--extra", extra]
    names = set()
    for line in run(cmd, cwd=root).splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+)==", line)
        if m:
            names.add(norm(m.group(1)))
    return names


def npm_runtime_advisories(root: str) -> set[str]:
    """GHSA ids that `pnpm audit --prod` reports: the production dependency closure."""
    out = run(["pnpm", "audit", "--prod", "--json"], cwd=root)
    try:
        advisories = json.loads(out).get("advisories", {})
    except json.JSONDecodeError:
        return set()
    return {a.get("github_advisory_id", "") for a in advisories.values()} - {""}


def fixed_versions(vuln: dict, package: str) -> list[str]:
    fixed = []
    for affected in vuln.get("affected", []):
        if norm(affected.get("package", {}).get("name", "")) != norm(package):
            continue
        for rng in affected.get("ranges", []):
            fixed += [e["fixed"] for e in rng.get("events", []) if "fixed" in e]
    return sorted(set(fixed))


def read_osv(path: str, py_runtime: set[str], npm_prod: set[str]) -> list[Finding]:
    findings: dict[str, Finding] = {}
    data = json.loads(Path(path).read_text())
    for result in data.get("results", []):
        for pkg in result.get("packages", []):
            meta = pkg["package"]
            eco = "npm" if meta["ecosystem"].lower() == "npm" else "pypi"
            vulns = {v["id"]: v for v in pkg.get("vulnerabilities", [])}
            for group in pkg.get("groups", []):
                ids = group["ids"]
                score = float(group.get("max_severity") or 0)
                vuln = vulns.get(ids[0], {})
                if eco == "pypi":
                    shipped = norm(meta["name"]) in py_runtime
                else:
                    shipped = bool(set(group["aliases"]) & npm_prod)
                f = Finding(
                    source=eco,
                    package=meta["name"],
                    version=meta["version"],
                    ids=ids,
                    summary=(vuln.get("summary") or ids[0])[:110],
                    score=score,
                    fixed=fixed_versions(vuln, meta["name"]),
                    shipped=shipped,
                )
                findings[f.key] = f
    return list(findings.values())


def read_trivy(paths: list[str]) -> list[Finding]:
    findings: dict[str, Finding] = {}
    for path in paths:
        name = Path(path).stem.removeprefix("trivy-")
        data = json.loads(Path(path).read_text())
        for res in data.get("Results", []):
            for v in res.get("Vulnerabilities") or []:
                if v.get("Severity") not in TRIVY_SEVERITIES or not v.get("FixedVersion"):
                    continue  # report only what an upgrade can fix
                score = 9.5 if v["Severity"] == "CRITICAL" else 7.5
                f = Finding(
                    source=f"image:{name}",
                    package=v["PkgName"],
                    version=v["InstalledVersion"],
                    ids=[v["VulnerabilityID"]],
                    summary=(v.get("Title") or v["VulnerabilityID"])[:110],
                    score=score,
                    fixed=[v["FixedVersion"]],
                )
                findings[f.key] = f
    return list(findings.values())


def add_trees(findings: list[Finding], root: str) -> None:
    """Reverse dependency tree for the worst shipped lockfile findings."""
    seen: set[tuple[str, str]] = set()
    for f in sorted(findings, key=lambda x: -x.score):
        if len(seen) >= MAX_TREES:
            break
        if not f.shipped or f.score < 7.0 or f.source.startswith("image:"):
            continue
        if (f.source, f.package) in seen:
            f.tree = next(g.tree for g in findings if (g.source, g.package) == (f.source, f.package) and g.tree)
            continue
        if f.source == "pypi":
            out = run(["uv", "tree", "--frozen", "--invert", "--package", f.package, "--depth", "4"], cwd=root)
        else:
            out = run(["pnpm", "why", f.package, "-r", "--depth", "6"], cwd=root)
        f.tree = "\n".join(out.strip().splitlines()[:30])
        seen.add((f.source, f.package))


def fmt_row(f: Finding, new: set[str]) -> str:
    fixed = ", ".join(f.fixed[:3]) or "no fix yet"
    flag = " **new**" if f.key in new else ""
    return f"| {f.severity}{flag} | `{f.package}` {f.version} | {f.ids[0]} | {f.source} | {fixed} | {f.summary} |"


TABLE_HEAD = "| Severity | Package | Advisory | Where | Fixed in | Summary |\n|---|---|---|---|---|---|"


def render(findings: list[Finding], previous: set[str]) -> tuple[str, list[Finding]]:
    new_keys = {f.key for f in findings} - previous if previous else set()
    shipped = sorted((f for f in findings if f.shipped), key=lambda f: -f.score)
    dev = sorted((f for f in findings if not f.shipped), key=lambda f: -f.score)
    new_serious = [f for f in shipped if f.key in new_keys and f.score >= 7.0]

    def count(items: list[Finding]) -> str:
        sev = {s: sum(1 for f in items if f.severity == s) for s in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNRATED")}
        return ", ".join(f"{n} {s.lower()}" for s, n in sev.items() if n) or "none"

    lines = [
        MARKER,
        "Rolling report from `.github/workflows/security-watch.yaml` (daily). Edited in place; "
        "a comment is added only when a new HIGH or CRITICAL finding reaches a shipped artifact.",
        "",
        f"- **Shipped** (runtime dependencies and published images): {len(shipped)} ({count(shipped)})",
        f"- **Dev / test tooling only**: {len(dev)} ({count(dev)})",
        f"- **New since the previous run**: {len(new_keys)}",
        "",
        "Accepted risks go in `osv-scanner.toml` with an `ignoreUntil` date. See `docs/security-monitoring.md`.",
        "",
        "## Shipped",
        "",
        TABLE_HEAD,
        *[fmt_row(f, new_keys) for f in shipped],
    ]
    if not shipped:
        lines += ["| | none | | | | |"]
    trees = [f for f in shipped if f.tree]
    if trees:
        lines += ["", "## Who pulls it in", ""]
        done: set[tuple[str, str]] = set()
        for f in trees:
            if (f.source, f.package) in done:
                continue
            done.add((f.source, f.package))
            lines += [f"<details><summary><code>{f.package}</code> {f.version} ({f.source})</summary>", "", "```", f.tree, "```", "</details>", ""]
    if dev:
        lines += ["", "<details><summary>Dev / test tooling only</summary>", "", TABLE_HEAD, *[fmt_row(f, new_keys) for f in dev], "", "</details>"]
    lines += ["", f"<!-- keys: {json.dumps(sorted(f.key for f in findings))} -->"]
    return "\n".join(lines) + "\n", new_serious


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def publish(body: str, new_serious: list[Finding]) -> None:
    gh("label", "create", ISSUE_LABEL, "--color", "B60205", "--description", "Daily dependency advisory report", "--force")
    listing = json.loads(gh("issue", "list", "--label", ISSUE_LABEL, "--state", "open", "--json", "number", "--limit", "1"))
    if listing:
        number = str(listing[0]["number"])
        gh("issue", "edit", number, "--body", body)
    else:
        url = gh("issue", "create", "--title", ISSUE_TITLE, "--label", ISSUE_LABEL, "--body", body).strip()
        number = url.rsplit("/", 1)[-1]
    if new_serious:
        rows = "\n".join(f"- {f.severity} `{f.package}` {f.version} ({f.ids[0]}), fixed in {', '.join(f.fixed[:2]) or 'no fix yet'}" for f in new_serious)
        gh("issue", "comment", number, "--body", f"New HIGH or CRITICAL advisories on shipped dependencies:\n\n{rows}")


def previous_keys(issue_body: str | None) -> set[str]:
    if not issue_body:
        return set()
    m = KEYS_RE.search(issue_body)
    return set(json.loads(m.group(1))) if m else set()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--osv", required=True, help="osv-scanner JSON for uv.lock + pnpm-lock.yaml")
    ap.add_argument("--trivy", nargs="*", default=[], help="Trivy JSON files, one per image (trivy-<name>.json)")
    ap.add_argument("--root", default=".", help="repo root, where uv and pnpm run")
    ap.add_argument("--out", default="security-report.md")
    ap.add_argument("--publish", action="store_true", help="update the rolling issue with gh")
    args = ap.parse_args()

    findings = read_osv(args.osv, python_runtime(args.root), npm_runtime_advisories(args.root))
    findings += read_trivy(args.trivy)
    add_trees(findings, args.root)

    prev_body = None
    if args.publish:
        listing = json.loads(gh("issue", "list", "--label", ISSUE_LABEL, "--state", "open", "--json", "body", "--limit", "1"))
        prev_body = listing[0]["body"] if listing else None
    body, new_serious = render(findings, previous_keys(prev_body))
    Path(args.out).write_text(body)
    print(f"{len(findings)} findings, {len(new_serious)} new serious shipped; report in {args.out}")
    if args.publish:
        publish(body, new_serious)
    return 0


if __name__ == "__main__":
    sys.exit(main())
