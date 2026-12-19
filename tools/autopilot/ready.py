#!/usr/bin/env python3
"""Pick the next batch of the depictio autopilot (docs/autopilot.md).

The shape follows spectio-org/spectio tools/autopilot/ready.py (a deterministic picker the
skill only reads); the queue is depictio's own: GitHub issues and pull requests, plus the
state the ticks keep in .autopilot/state.json (the `autopilot/state` branch, checked out there).

Kinds, in the order a batch takes them:
  triage   classify the owner's open issues S / M / L / split / reserved. Alone in its batch,
           ready when there is no triage yet, it is older than TRIAGE_MAX_AGE_S, or an open
           issue of the owner is not in it.
  pr       drive an open, non-draft PR of the owner back to green: a failed check run on its
           head, or a `needs-work` review of that head; fewer than MAX_CI_CYCLES cycles so far.
  review   review an open, non-draft PR of the owner whose head was never reviewed.
  issue    solve an issue the triage sized S or M, with no open PR and no autopilot/<N>-*
           branch, not labelled needs-thomas / epic / backlog, not parked in the state.

Usage:
  ready.py [--json] [--only issue#12,pr#34,review#34,triage] [--max-parallel N] [--owner LOGIN]
  ready.py --fixture github.json   # tests: read GitHub from a file instead of `gh api`
Exit 0 always; the batch may be empty.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(
    os.environ.get("DEPICTIO_AUTOPILOT_ROOT", pathlib.Path(__file__).resolve().parents[2])
)
STATE = ROOT / ".autopilot" / "state.json"
REPO = os.environ.get("DEPICTIO_AUTOPILOT_REPO", "depictio/depictio")
OWNER = os.environ.get("DEPICTIO_AUTOPILOT_OWNER", "weber8thomas")

MAX_PARALLEL = 4
MAX_CI_CYCLES = 3
TRIAGE_MAX_AGE_S = 7 * 24 * 3600
SKIP_LABELS = {"epic", "backlog", "needs-thomas", "autopilot:wip", "wontfix", "duplicate"}
SOLVABLE = {"S", "M"}
PARKED = {"running", "pr-open", "pr-ready", "needs-thomas", "blocked"}
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", re.I)


def now() -> float:
    return float(os.environ.get("DEPICTIO_BUDGET_NOW", time.time()))


# ---------- GitHub ----------


def gh_pages(path: str) -> list:
    out: list = []
    for page in range(1, 20):
        sep = "&" if "?" in path else "?"
        r = subprocess.run(
            ["gh", "api", f"{path}{sep}per_page=100&page={page}"],
            capture_output=True,
            text=True,
            check=True,
        )
        items = json.loads(r.stdout)
        out.extend(items)
        if len(items) < 100:
            break
    return out


def gh_checks(sha: str) -> list:
    r = subprocess.run(
        ["gh", "api", f"repos/{REPO}/commits/{sha}/check-runs?per_page=100"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [
        {"name": c["name"], "status": c["status"], "conclusion": c["conclusion"]}
        for c in json.loads(r.stdout).get("check_runs", [])
    ]


def load_github(fixture: str | None) -> dict:
    """{issues, pulls, branches, checks: {sha: [...]}} with only the fields used below."""
    if fixture:
        return json.loads(pathlib.Path(fixture).read_text())
    issues = [
        {
            "number": i["number"],
            "title": i["title"],
            "author": i["user"]["login"],
            "labels": [lb["name"] for lb in i["labels"]],
        }
        for i in gh_pages(f"repos/{REPO}/issues?state=open")
        if "pull_request" not in i
    ]
    pulls = [
        {
            "number": p["number"],
            "title": p["title"],
            "author": p["user"]["login"],
            "draft": p["draft"],
            "head_ref": p["head"]["ref"],
            "head_sha": p["head"]["sha"],
            "body": p.get("body") or "",
        }
        for p in gh_pages(f"repos/{REPO}/pulls?state=open")
    ]
    branches = [b["name"] for b in gh_pages(f"repos/{REPO}/branches")]
    checks = {
        p["head_sha"]: gh_checks(p["head_sha"])
        for p in pulls
        if p["author"] == OWNER and not p["draft"]
    }
    return {"issues": issues, "pulls": pulls, "branches": branches, "checks": checks}


# ---------- picking ----------


def ci_state(checks: list) -> str:
    if not checks:
        return "none"
    if any(c["status"] != "completed" for c in checks):
        return "pending"
    if any(c["conclusion"] not in ("success", "skipped", "neutral") for c in checks):
        return "red"
    return "green"


def claimed_issues(gh: dict) -> set[int]:
    """Issues an open PR closes, or an autopilot/<N>-* branch holds."""
    nums = {int(n) for p in gh["pulls"] for n in CLOSES.findall(p["body"])}
    for ref in gh["branches"] + [p["head_ref"] for p in gh["pulls"]]:
        m = re.match(r"autopilot/(\d+)-", ref)
        if m:
            nums.add(int(m.group(1)))
    return nums


def candidates(gh: dict, state: dict) -> list[dict]:
    tasks = state.get("tasks", {})
    triage = state.get("triage") or {}
    sized = triage.get("issues", {})
    own_issues = [i for i in gh["issues"] if i["author"] == OWNER]
    out: list[dict] = []

    stale = now() - triage.get("at", 0) > TRIAGE_MAX_AGE_S
    unseen = [i["number"] for i in own_issues if str(i["number"]) not in sized]
    if not triage or stale or unseen:
        out.append(
            {
                "id": "triage",
                "kind": "triage",
                "why": "no triage"
                if not triage
                else ("stale" if stale else f"{len(unseen)} new issue(s)"),
            }
        )

    own_prs = [p for p in gh["pulls"] if p["author"] == OWNER and not p["draft"]]
    for p in own_prs:
        task = tasks.get(f"pr#{p['number']}", {})
        review = tasks.get(f"review#{p['number']}", {})
        red = ci_state(gh["checks"].get(p["head_sha"], [])) == "red"
        needs_work = review.get("head") == p["head_sha"] and review.get("verdict") == "needs-work"
        if (red or needs_work) and task.get("status") not in PARKED:
            if task.get("ci_cycles", 0) < MAX_CI_CYCLES:
                out.append(
                    {
                        "id": f"pr#{p['number']}",
                        "kind": "pr",
                        "target": p["number"],
                        "branch": p["head_ref"],
                        "title": p["title"],
                        "area": f"pr{p['number']}",
                    }
                )
    for p in own_prs:
        task = tasks.get(f"review#{p['number']}", {})
        if task.get("head") != p["head_sha"] and task.get("status") != "running":
            out.append(
                {
                    "id": f"review#{p['number']}",
                    "kind": "review",
                    "target": p["number"],
                    "head": p["head_sha"],
                    "title": p["title"],
                    "area": f"review{p['number']}",
                }
            )

    claimed = claimed_issues(gh)
    issues = []
    for i in own_issues:
        info = sized.get(str(i["number"]), {})
        task = tasks.get(f"issue#{i['number']}", {})
        if (
            info.get("size") in SOLVABLE
            and i["number"] not in claimed
            and not SKIP_LABELS & set(i["labels"])
            and task.get("status") not in PARKED
        ):
            issues.append(
                {
                    "id": f"issue#{i['number']}",
                    "kind": "issue",
                    "target": i["number"],
                    "size": info["size"],
                    "area": info.get("area") or f"issue{i['number']}",
                    "title": i["title"],
                    "bug": "bug" in i["labels"],
                    "public": True,
                }
            )
    # bugs first, then S before M, then oldest first
    issues.sort(key=lambda c: (not c["bug"], c["size"] != "S", c["target"]))
    return out + issues


def handed_over(gh: dict, state: dict, only: list[str], cands: list[dict]) -> list[dict]:
    """`--only issue#N` takes any open issue, even someone else's or an untriaged one."""
    have = {c["id"] for c in cands}
    sized = (state.get("triage") or {}).get("issues", {})
    out = []
    for i in gh["issues"]:
        cid = f"issue#{i['number']}"
        if cid in only and cid not in have:
            info = sized.get(str(i["number"]), {})
            out.append(
                {
                    "id": cid,
                    "kind": "issue",
                    "target": i["number"],
                    "size": info.get("size") if info.get("size") in SOLVABLE else "M",
                    "area": info.get("area") or f"issue{i['number']}",
                    "title": i["title"],
                    "bug": "bug" in i["labels"],
                    "public": i["author"] == OWNER,
                }
            )
    return out


def pick(cands: list[dict], state: dict, only: list[str] | None, max_parallel: int) -> list[dict]:
    if only:
        cands = [c for c in cands if c["id"] in only]
    running = sum(1 for t in state.get("tasks", {}).values() if t.get("status") == "running")
    room = max(0, max_parallel - running)
    if cands and cands[0]["kind"] == "triage":
        return cands[:1] if room else []  # single writer: alone in its batch
    batch, areas = [], set()
    for c in cands:
        if len(batch) >= room:
            break
        if c["area"] in areas:  # two tasks on the same area run one after the other
            continue
        areas.add(c["area"])
        batch.append(c)
    return batch


def summary(state: dict, cands: list[dict], batch: list[dict]) -> dict:
    tasks = state.get("tasks", {})
    count = {s: sum(1 for t in tasks.values() if t.get("status") == s) for s in sorted(PARKED)}
    triage = state.get("triage") or {}
    when = time.strftime("%Y-%m-%d", time.gmtime(triage["at"])) if triage.get("at") else "none"
    sizes = [v.get("size") for v in triage.get("issues", {}).values()]
    try:
        sys.path.insert(0, str(pathlib.Path(__file__).parent))
        import budget  # noqa: PLC0415

        bline = budget.status_line(budget.load(budget.BUDGET, None))
    except Exception as exc:  # the picker must not fail on the budget line
        bline = f"budget=? ({exc.__class__.__name__})"
    line = (
        f"AUTOPILOT  triage={when}  S={sizes.count('S')} M={sizes.count('M')}  "
        + "  ".join(f"{k}={v}" for k, v in count.items())
        + f"  {bline}"
    )
    waiting = [k for k, t in tasks.items() if t.get("status") == "needs-thomas"]
    nxt = ", ".join(c["id"] for c in batch) or "nothing"
    later = len(cands) - len(batch)
    second = f"next ready: {nxt}" + (f" (+{later} queued)" if later > 0 else "")
    second += f"        waiting on Thomas: {', '.join(waiting) or 'nothing'}"
    return {"status_line": line, "next_line": second}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--json", action="store_true")
    p.add_argument("--only", type=lambda x: [k.strip() for k in x.split(",") if k.strip()])
    p.add_argument("--max-parallel", type=int, default=MAX_PARALLEL)
    p.add_argument("--fixture")
    a = p.parse_args(argv)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    gh = load_github(a.fixture)
    cands = candidates(gh, state)
    if a.only:
        cands += handed_over(gh, state, a.only, cands)
    batch = pick(cands, state, a.only, a.max_parallel)
    s = summary(state, cands, batch)
    if a.json:
        print(json.dumps({"batch": batch, "queued": len(cands) - len(batch), **s}, indent=2))
    else:
        print(s["status_line"])
        print(s["next_line"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
