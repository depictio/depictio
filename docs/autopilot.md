# Autopilot

The autopilot works through depictio's GitHub queue without being driven step by step: it
triages the open issues, solves the small and medium ones, reviews the open pull requests and
drives them back to green. It never merges. Thomas merges.

The design is ported from the spectio autopilot (`spectio-org/spectio`,
`docs/playbooks/autopilot.md`). Spectio's queue is a pipeline file; depictio's is GitHub.

## Layers

| Layer | Mechanism | Role |
|---|---|---|
| One tick | the `/autopilot` skill (`.claude/skills/autopilot/SKILL.md`) | read the state, pick the batch, check the budget, dispatch, verify, record, print the status line |
| The queue | `tools/autopilot/ready.py` | deterministic: which tasks are ready, in which order, how many at once |
| One issue | the `Workflow` script `tools/autopilot/lean/issue-lean.js` | test-first build in a worktree, review, one fix round, PR body |
| Reviews | the agents `code-reviewer` and `security-reviewer` (`.claude/agents/`) | read-only, fresh context, `approve` / `changes` / `block` |
| Budget | `tools/autopilot/budget.py` (+ `statusline.py`) | how much of the plan's usage window a run may spend |
| Tick after tick | `/goal` (or `/loop`, prompt in `.claude/loop.md`) | keeps going until nothing is ready or the budget stops it |
| Unattended | a scheduled task in a cloud session | the weekly sprint, below |

## Tasks

| Task | Invocation | Does |
|---|---|---|
| triage | `/autopilot triage` | classifies the owner's open issues `S` / `M` / `L` / `split` / `reserved`, with an area and a one-line reason. Writes only the state |
| issue | `/autopilot #N` | solves one issue: a mini-plan first for an `M`, test first, a ready PR with `Closes #N` |
| review | `/autopilot review#N` | reviews a PR: `ready`, `needs-work` (findings) or `blocked`. Kept in the state, nothing posted |
| pr | `/autopilot pr#N` | drives a PR back to green: failed checks, `needs-work` findings, unresolved review threads |

`--dry-run` shows the batch without doing anything. Without an argument, a tick takes the next
ready batch.

## Queue

`ready.py` builds the queue from GitHub and the state, in this order:

1. **triage**, alone, when there is none, it is older than 7 days, or an issue is not in it yet;
2. **pr**: an open, non-draft PR of the owner whose head has a failed check run, or a `needs-work`
   review; at most 3 cycles per PR, then a question for Thomas;
3. **review**: an open, non-draft PR of the owner whose head was never reviewed;
4. **issue**: an issue of the owner sized `S` or `M`, with no open PR closing it, no
   `autopilot/<N>-*` branch, not labelled `epic`, `backlog` or `needs-thomas`. Bugs first, then
   `S` before `M`, then the oldest.

At most 4 tasks run at once, never two on the same area. `/autopilot #N` takes any open issue,
someone else's included.

A PR the autopilot opened is **finished** when its CI is green and the review of its head says
`ready`. Then it waits for Thomas.

## How to run it

**One tick:** `/autopilot`, `/autopilot --dry-run`, `/autopilot #1616`.

**Until done, watching** (local or cloud session, auto mode):

```text
/goal Run /autopilot --budget 20%w tick after tick until the AUTOPILOT lines show nothing ready or the budget says stop. Stop after 40 turns.
```

`/goal` (no argument) shows progress, `/goal clear` stops.

**The weekly sprint.** A scheduled task opens a cloud session every Wednesday at 05:41
(Europe/Paris), shortly before the weekly usage window resets, and spends what is left of it:

```text
/goal Run /autopilot --unattended --budget until-exhausted --window seven_day --deadline <reset time> tick after tick (triage first, then PRs, then reviews, then issues) until the AUTOPILOT lines show nothing ready or the budget says stop. Stop after 60 turns.
```

It ends with a push notification: PRs ready to merge, PRs opened, questions waiting.

## Budget

`budget.py` is spectio's governor (`tools/autopilot/budget.py --help`):

| You say | Command |
|---|---|
| "use 30 % of my week" | `--budget 30%w` |
| "use 40 % of this 5-hour window" | `--budget 40%5h` |
| "eat the rest of my week, stop at 09:00" | `--budget until-exhausted --window seven_day --deadline 09:00` |

Before every batch, `budget.py check --kinds <kinds>` answers `go` (and how many tasks fit),
`wait` (the 5-hour window is full: wait for its reset) or `stop`. A task stopped by a plan limit
does not use up a retry.

**Where the numbers come from**, best first:

- **live**: Claude Code shows plan usage only to the status line. `statusline.py` writes it to
  `.autopilot/usage.json`; install it with the settings below;
- **estimated**: the last live reading plus the USD recorded since, times a calibrated ratio;
- **assumed** (depictio addition): no ratio yet, so each task the governor let through counts at its
  prior cost (`PRIOR_POINTS`: issue 2, pr 1, review 0.5, triage 0.5 points of the week);
- **manual**: `--now <pct>`, the used percentage you read in `/usage`.

Whether the status line runs in a cloud session is not known yet. If it does not, a
scheduled run works on assumed readings, so give it `--now` or a deadline.

## Settings to add yourself

An agent may not change its own permissions. `tools/autopilot/claude-settings.json` holds what to
merge into `.claude/settings.json` (all sessions) or `.claude/settings.local.json` (this machine):
`Workflow` allowed without a prompt, pushes limited to `autopilot/*`, force-push and push to `main`
denied, the status line tap, and the `StopFailure` hook that records a plan limit.

## State branch

`.autopilot/` is a git worktree of the orphan branch `autopilot/state`, so every session (local,
cloud, scheduled) resumes where the last one stopped. It is ignored in the main tree.

- `state.json`: the triage (`size`, `area`, `reason` per issue) and one record per task
  (`issue#N`, `pr#N`, `review#N`): `status`, `attempts`, `ci_cycles`, `branch`, `pr`, `head`, `verdict`, `notes`;
- `journal.md`: one entry per batch;
- `costs.jsonl`: recorded costs per task;
- local only: `usage.json`, `budget.json`, `limit-hit.json`.

To retry a task, delete its record or set it back from `blocked`. A question Thomas answers on an
issue (and removes `needs-thomas`) makes the issue ready again.

## Safety

- Never merges, approves, enables auto-merge or pushes to `main`; never force-pushes or deletes a branch.
- Never weakens, skips or deletes a test to get green.
- On someone else's issue: no comment, no label, no "autopilot" in anything public; the PR reads
  like a normal contribution.
- Reserved areas (dashboard versioning, auth and visibility, stored formats, releases and CI,
  breaking API changes, new dependencies) are never solved alone: they become questions.

## Tests

```bash
python3 -m unittest tools/autopilot/test_budget.py tools/autopilot/test_ready.py
```
