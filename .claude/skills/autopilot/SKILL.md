---
name: autopilot
description: depictio's orchestrator. One invocation is one tick. It reads the queue (GitHub issues and PRs plus .autopilot/state.json), checks the budget, dispatches up to 4 tasks in parallel (triage the open issues, solve an S or M issue through the issue-lean workflow, review a PR, drive a PR back to green), verifies, records the state and a journal, and prints an AUTOPILOT status line. Drive it with /goal or /loop to run unattended. Never merges. Use when Thomas says "autopilot", "continue", "weekly sprint", or when a /goal, /loop or scheduled task names it.
argument-hint: "[#N | pr#N | review#N | triage] [--only id,...] [--dry-run] [--max-parallel N] [--budget 30%w | 40%5h | until-exhausted [--window seven_day] [--deadline HH:MM]] [--now <used %>] [--unattended]"
---

# Autopilot: one tick

Ported from spectio-org/spectio `.claude/skills/autopilot/SKILL.md`; the queue is GitHub, not a
pipeline file. Playbook (how to run it, budget, safety): `docs/autopilot.md`.

You coordinate. Workers do the tasks. Keep your own context small: read state, dispatch, verify,
record. Do not build, review or fix inline.

**Arguments.** `#N`, `pr#N`, `review#N` and `triage` are shorthands for `--only issue#N` (etc.).
`#N` takes that issue even if it is not the owner's or not triaged: it is how Thomas hands over
someone else's issue. `--unattended` (implied by a scheduled run) means: never ask in the session.

## 0. Sync and load

1. `git fetch origin main`. Work from `origin/main`; never commit on `main`.
2. **State worktree.** `.autopilot/` is a worktree of the orphan branch `autopilot/state`:
   - present: `git -C .autopilot pull --rebase -q`;
   - missing, branch on the remote: `git fetch origin autopilot/state && git worktree add .autopilot autopilot/state`;
   - missing everywhere (first run): `git worktree add --orphan -b autopilot/state .autopilot`, then write
     `README.md` (copy the "State branch" section of `docs/autopilot.md`), `.gitignore`
     (`usage.json`, `budget.json`, `limit-hit.json`, `runs/`), `state.json` = `{"version": 1, "tasks": {}}`
     and an empty `journal.md`; commit `chore(autopilot): start the state branch` and push it.
3. Load `.autopilot/state.json`. Its shape:
   `{"version": 1, "triage": {"at": <epoch>, "issues": {"<N>": {"size": "S|M|L|split|reserved", "area": "<area>", "reason": "<one line>"}}},
   "tasks": {"issue#N" | "pr#N" | "review#N": {"status", "attempts", "ci_cycles", "branch", "pr", "head", "verdict", "notes", "updated_at"}}}`.
   Statuses: `running`, `pr-open`, `pr-ready`, `needs-thomas`, `blocked`, `done`, `failed`.
4. **Refresh what GitHub changed since the last tick:**
   - a task's PR merged or closed → `done` (merged) or `failed` with a note (closed);
   - `pr-open` whose head CI is green and whose `review#<pr>` verdict is `ready` for that head → `pr-ready`;
   - `needs-thomas` on an owner's issue whose `needs-thomas` label is gone → back to pending (delete the
     status, keep the notes); answers are in the issue comments, read them before working;
   - an answer Thomas gave in this session → the same;
   - `running` older than 6 h with no live worker → `failed`, attempts+1 (a tick that died).

## 1. Pick the batch

Run `python3 tools/autopilot/ready.py --json [--only …] [--max-parallel N]` and use its `batch`.
The rules it applies (`docs/autopilot.md`, "Queue"): triage first and alone, then PRs to drive back to
green, then PR reviews, then S and M issues (bugs first, S before M, oldest first), at most 4 in
flight (`running` counts), never two tasks on the same `area`.

With `--dry-run`, print the batch and the two status lines, and stop.

**Budget (always, before dispatching).**
- If `--budget` was given, start it first: `30%w` → `python3 tools/autopilot/budget.py start --weekly 30`;
  `40%5h` → `--five-hour 40`; `until-exhausted` → `--until-exhausted` with `--window`/`--deadline` as
  given; add `--now <pct>` when given (the used % of that window, read in `/usage`). Do this once per
  run, not every tick: a `/goal` or `/loop` passes `--budget` only on its first tick.
- Then `python3 tools/autopilot/budget.py check --kinds <comma-separated kinds of the batch>`:
  - `go` with `fits: N` → keep the first N tasks;
  - `wait` → dispatch nothing, journal "waiting for the five-hour reset at <wait_until_local>", go to §5;
    an unattended run schedules its next tick at that time with `send_later`;
  - `stop` → dispatch nothing, journal the reason, go to §5.
- With no budget set, `check` answers `go`.

If the batch is empty, go to §5.

## 2. Dispatch

Set each task `running` with `updated_at`, commit and push the state
(`chore(autopilot): start <ids>`), so a parallel session sees the claim. On an issue the owner
opened, also add the label `autopilot:wip`. Then dispatch every task **in one message**:

| kind | How |
|---|---|
| `triage` | Parallel `Explore` subagents, about 15 issues each, returning JSON `[{number, size, area, reason}]`. Give them the grid below and the issue numbers; they read title, labels, body and comments with `gh api`. Merge into `state.triage.issues`, set `triage.at`. Issues labelled `epic` or `backlog` are `L` without reading. |
| `issue` | `Workflow({scriptPath: 'tools/autopilot/lean/issue-lean.js', args: {issue, size, title, slug, base, trailer, public}})`. `slug`: 3 or 4 words from the title; `base`: `origin/main`'s sha; `trailer`: the commit attribution lines of this session; `public`: true when the owner opened the issue. |
| `review` | `code-reviewer` subagent, plus `security-reviewer` in parallel when a changed path matches `SENSITIVE` in `issue-lean.js` (`gh api repos/depictio/depictio/pulls/<N>/files`). Give them the PR description, `BASE` (merge base with `main`) and `HEAD` (the PR head), in a worktree `.claude/worktrees/review-<N>` at that head. Verdict: `ready` (both approve), `needs-work` (findings to fix) or `blocked` (a block, or a question only Thomas can answer). Record `head`, `verdict` and the findings in the task, **nothing on GitHub**. |
| `pr` | One `general-purpose` subagent in a worktree `.claude/worktrees/pr-<N>` on the PR branch: read the failing jobs' logs (`gh api repos/depictio/depictio/actions/jobs/<id>/logs`), the `needs-work` findings of `review#<N>` and the PR's unresolved review threads (`gh api repos/depictio/depictio/pulls/<N>/ccr/review_threads`); fix test-first, run the gate of `issue-lean.js`, commit, push to the PR branch. Never force-push, never rebase, never skip or weaken a test. A failure that is not this PR's (flaky test, runner, network) is reported, not fixed. `ci_cycles`+1. |

**Triage grid** (one grid, also the gate of `issue-lean.js`):
- `S`: the expected behaviour fits in two sentences, at most ~10 files;
- `M`: scoped by the issue, at most ~25 files; built from a mini-plan;
- `L`: bigger, or an epic, or `backlog`;
- `split`: several independent changes in one issue (say which);
- `reserved`: dashboard versioning and snapshots, auth/permissions/visibility, stored formats that
  need a migration, releases/Helm/`.github/workflows`, a breaking REST/CLI/YAML change, a new external
  dependency or service;
- `area`: the top-level part it touches (`viewer`, `api-dashboards`, `api-projects`, `cli`, `models`,
  `catalog`, `nf-core`, `serverless`, `notebook`, `docs`, `ci`, ...), so ready.py never runs two
  tasks on the same files.

## 3. Verify and record

**`issue`, workflow returned `built`:**
1. Push: `git -C <worktree> push -u origin <branch>`.
2. Open a ready PR: `gh api repos/depictio/depictio/pulls -f title=<pr_title> -f head=<branch> -f base=main -F body=@<pr_body>`.
3. Task → `pr-open` with `pr`, `branch`, `head`. Remove `autopilot:wip`.
4. The PR now gets `review#<pr>` and, on a red CI, `pr#<pr>` from the next ticks. It is **finished**
   (`pr-ready`) when its CI is green and the review of its head is `ready`.

**`issue`, `needs-thomas`:** on an owner's issue, comment the question (what was found with
`file:line`, the question, 2 or 3 options, the recommendation, what is done), add `needs-thomas`,
remove `autopilot:wip`. On anyone else's issue, nothing on GitHub: the question goes in the journal
and in the final session message. Task → `needs-thomas`.

**`issue`, `blocked`** (blockers left after one fix round): push the branch, open no PR, task →
`blocked` with the open findings; journal it for Thomas.

**`pr`:** after the push, run `tools/autopilot/lean/waitci.sh <sha>` in the background and record the
result on the next tick. When `ci_cycles` reaches 3 and the CI is still red, or a review still says
`needs-work`, stop: task → `needs-thomas` with the diagnosis (job, error, lead). A review round counts
as a cycle.

**Interrupted by a plan limit** (a usage-limit error, `StopFailure` `rate_limit`,
`.autopilot/limit-hit.json`): the task goes back to pending with the note `limit`; its attempts are
not incremented. **A failure** → `failed`, attempts+1; after 2 attempts → `blocked`.

Record a cost when one is known: `python3 tools/autopilot/budget.py record-cost --usd <x> --kind <kind> --step <id>`.

## 4. Journal and state

Append to `.autopilot/journal.md` one entry per batch: time (UTC), tasks finished / failed / blocked /
needs-thomas with their PR links, triage counts (S / M / L / split / reserved), the budget line, what
waits on Thomas. Then commit `state.json`, `journal.md` and `costs.jsonl` once
(`chore(autopilot): <ids>`) and push `autopilot/state`. On a push conflict, `git -C .autopilot pull
--rebase` and push again: two sessions only ever add tasks and journal entries.

## 5. Report (always, last)

Run `python3 tools/autopilot/ready.py` and print its two lines verbatim, so a `/goal` evaluator can
judge from the conversation:

```
AUTOPILOT  triage=2026-12-23  S=9 M=6  blocked=0  needs-thomas=1  pr-open=3  pr-ready=2  running=0  budget=4.5/30pt 7d (assumed, window 58%)
next ready: review#1630, issue#1616 (+5 queued)        waiting on Thomas: issue#1543
```

An unattended run ends with one push notification line when it stops: PRs ready to merge, PRs
opened, questions waiting (e.g. "3 PRs prêtes, 2 ouvertes, 1 question (#1543)").

Stop scheduling further ticks when: the budget check answered `stop`; nothing is ready; every task
left is `needs-thomas`, `blocked` or waiting on CI; or `--only` is done.

## Never

- merge, enable auto-merge, approve a PR, or push to `main`;
- force-push, rebase someone else's branch, delete a branch, or delete data;
- skip, weaken or delete a test or a check to get green;
- on an issue or PR the owner did not open: comment, label, or write "autopilot", "agent", "tick" or
  "needs-thomas" anywhere public (commits, PR titles and bodies included); cite it from an unrelated
  PR or issue;
- run docker commands (`CLAUDE.md`), or edit `CLAUDE.md`, this skill or the settings during a tick.
