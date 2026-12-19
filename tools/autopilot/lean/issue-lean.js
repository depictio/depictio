export const meta = {
  name: 'issue-lean',
  description: 'Solve one depictio issue: test-first build in a worktree, one code review (+ security on sensitive paths), one fix round for blockers and majors, PR body',
  whenToUse: 'One `issue` task of the /autopilot skill (docs/autopilot.md). Adapted from spectio-org/spectio tools/autopilot/lean/p3-lean.js.',
  phases: [
    { title: 'Build', detail: 'worker in its own worktree, mini-plan first for an M issue, tests in scope only' },
    { title: 'Review', detail: 'code-reviewer, security-reviewer on sensitive paths, one fix round, verify-only after a blocker' },
    { title: 'PR body', detail: 'Closes #N, what changed, Assumed, Verification, Not verified locally' },
  ],
}

// args: {issue, size: 'S'|'M', title, slug, base, trailer, public: bool, security: 'always'|'never'|undefined}
// The orchestrator pushes the branch and opens the PR: this workflow never writes to GitHub.
const A = args
const branch = `autopilot/${A.issue}-${A.slug}`
const wt = `.claude/worktrees/issue-${A.issue}`
const trailer = `End every commit message with exactly these lines:\n${A.trailer}`
const gate = `Run only the checks in scope: \`ruff format\` and \`ruff check\` on the changed Python files; \`uv run --extra dev ty check depictio/models/\` when depictio/models/ changed; \`uv run --extra dev pytest -x -n auto <the test files you touched or that cover the change>\`; \`cd depictio/viewer && pnpm exec tsc --noEmit\` and the \`pnpm run check:*\` contract of the area when depictio/viewer or packages/ changed; then \`pre-commit run --files <changed files>\`. The full suite, Docker and Playwright run in CI: do not run them, and never run docker commands.`
const privacy = A.public ? '' : `This issue was not opened by the owner: write nothing on GitHub, and never write "autopilot", "agent", "tick" or "needs-thomas" in commits or files.`
const SENSITIVE = [
  /^depictio\/api\/v1\/endpoints\/(auth|user)_endpoints\//,
  /^depictio\/api\/v1\/endpoints\/dashboards_endpoints\/(versioning|routes)\.py$/,
  /^depictio\/api\/v1\/endpoints\/projects_endpoints\/publish_lock\.py$/,
  /^depictio\/api\/v1\/(services\/)?(internal_access|permissions|rate_limit|oidc|sso_sync)\.py$/,
  /^depictio\/serverless\//, /^depictio\/notebook\/qmd_safe\.py$/,
  /^depictio\/models\/storage\//, /\.db_seeds\//,
  /^\.github\//, /^helm-charts?\//, /(^|\/)(pyproject\.toml|uv\.lock|package\.json|pnpm-lock\.yaml|Dockerfile[^/]*)$/,
  /auth|token|secret|password|permission|visibility|migration|sandbox/i,
]
const FINDINGS = {
  type: 'object',
  properties: {
    verdict: { type: 'string', enum: ['approve', 'changes', 'block'] },
    findings: { type: 'array', items: { type: 'object', properties: {
      id: { type: 'string' }, severity: { type: 'string', enum: ['blocker', 'major', 'minor'] },
      summary: { type: 'string' }, where: { type: 'string' }, fix: { type: 'string' },
      defect: { type: 'boolean', description: "true for a wrong result in this change's own work, not style" },
    }, required: ['id', 'severity', 'summary', 'defect'] } },
    report: { type: 'string', description: 'the review text, short' },
  },
  required: ['verdict', 'findings', 'report'],
}
const BUILD = {
  type: 'object',
  properties: {
    status: { type: 'string', enum: ['built', 'needs-thomas'] },
    question: { type: 'string', description: 'when needs-thomas: what was found (file:line), the question, 2-3 options, the recommendation' },
    head: { type: 'string' }, tests: { type: 'string', description: 'the one command that tests the change' },
    changed_paths: { type: 'array', items: { type: 'string' } },
    plan: { type: 'string', description: 'M issues: the mini-plan (files, approach, assumptions)' },
    assumed: { type: 'array', items: { type: 'string' } },
    report: { type: 'string', description: 'what was built, commands run and their results; at most 20 lines' },
  },
  required: ['status', 'head', 'tests', 'changed_paths', 'report'],
}
const VERIFY = {
  type: 'object',
  properties: {
    resolved: { type: 'array', items: { type: 'string' } },
    unresolved: { type: 'array', items: { type: 'object', properties: { id: { type: 'string' }, why: { type: 'string' } }, required: ['id', 'why'] } },
  },
  required: ['resolved', 'unresolved'],
}

phase('Build')
let build = await agent(
  `Solve depictio issue #${A.issue} (${A.size}): ${A.title}
Read it first, body and comments: \`gh api repos/depictio/depictio/issues/${A.issue}\` and \`.../issues/${A.issue}/comments\`.
Create a git worktree: \`git worktree add ${wt} -b ${branch} ${A.base}\` (from the repository root) and work only there.
${A.size === 'M' ? 'This is a medium issue: write a mini-plan first (files, approach, assumptions, at most 15 lines) and return it as `plan`; then build it.' : ''}
Gate before coding: if the expected behaviour cannot be stated in two sentences, if it needs a design choice with no obvious reversible default, if it touches a reserved area (dashboard versioning and snapshots, auth/permissions/visibility, stored formats needing a migration, releases/Helm/.github/workflows, a breaking REST/CLI/YAML change, a new external dependency), or if it would change more than ~${A.size === 'M' ? 25 : 10} files: stop, commit nothing, and return status "needs-thomas" with the question.
A small reversible ambiguity does not block: pick the obvious option and list it in \`assumed\`.
Follow CLAUDE.md (the map of the codebase and its rules). Test first: write the failing test under depictio/tests/{unit,api,cli,models}, run it and show it fail for the right reason, then the smallest change that passes. Match the surrounding code; no refactor nobody asked for. User-visible behaviour gets a line in the relevant docs/ page.
${gate}
${privacy}
Never push, never bypass hooks, no model identifier in commits or files. ${trailer}`,
  { label: `build #${A.issue}`, agentType: 'general-purpose', schema: BUILD })

if (build.status === 'needs-thomas') return { status: 'needs-thomas', issue: A.issue, branch, worktree: wt, question: build.question, build }

const sec = A.security === 'always' || (A.security !== 'never' && build.changed_paths.some(p => SENSITIVE.some(r => r.test(p))))
const prompt = (kind) => `${kind} the change for depictio issue #${A.issue} in the worktree ${wt} (branch ${branch}), diff ${A.base}..HEAD. Issue: ${A.title} (read it with gh api if needed).
${build.plan ? `Mini-plan:\n${build.plan}\n` : ''}Worker's report (unverified claims):\n${build.report}
One pass only: report every blocker and major you find now; there is no second full review. Minors are listed, not chased.
Number findings ${kind === 'Review' ? 'CR' : 'SEC'}-${A.issue}-NN. Keep the report short.`
phase('Review')
const verdicts = (await parallel([
  () => agent(prompt('Review'), { label: 'code-reviewer', phase: 'Review', agentType: 'code-reviewer', schema: FINDINGS }),
  ...(sec ? [() => agent(prompt('Security-review'), { label: 'security-reviewer', phase: 'Review', agentType: 'security-reviewer', schema: FINDINGS })] : []),
])).filter(Boolean)
if (!verdicts.length) throw new Error('no reviewer returned')

// One fix round, only when a blocker or major was found; defect minors ride along in it.
// A verify-only check runs after a blocker or any security finding; tests and CI check the rest.
const all = verdicts.flatMap(v => v.findings)
const toFix = all.some(f => f.severity !== 'minor') ? all.filter(f => f.severity !== 'minor' || f.defect) : []
let check = null
if (toFix.length) {
  const before = build.head
  build = { ...build, ...(await agent(
    `In the worktree ${wt} (branch ${branch}), fix these review findings for issue #${A.issue}, minimally, test-first for code, then commit:\n${toFix.map(f => `- ${f.id} (${f.severity}) ${f.summary} ${f.where || ''} Fix: ${f.fix || ''}`).join('\n')}
If a finding is wrong, say why instead of changing anything. ${gate} ${privacy} ${trailer}`,
    { label: 'fix', phase: 'Review', agentType: 'general-purpose', schema: BUILD })) }
  if (toFix.some(f => f.severity === 'blocker' || f.id.startsWith('SEC-'))) check = await agent(
    `In ${wt}, check ONLY whether each of these findings is resolved by the diff ${before}..HEAD (or rightly rejected by the worker: ${build.report.slice(0, 1500)}). Do not review anything else and do not report new findings.\n${toFix.map(f => `- ${f.id}: ${f.summary}`).join('\n')}`,
    { label: 'verify fixes', phase: 'Review', agentType: 'code-reviewer', schema: VERIFY, effort: 'low' })
  const openBad = (check?.unresolved || []).filter(u => toFix.find(f => f.id === u.id && f.severity !== 'minor'))
  if (openBad.length) return { status: 'blocked', issue: A.issue, branch, worktree: wt, reason: 'blockers or majors unresolved after one fix round', open: openBad, verdicts, build }
}

phase('PR body')
const rec = verdicts.map(v => `${v.verdict}: ${v.findings.map(f => `${f.id} ${f.severity} ${f.summary}`).join(' | ') || 'no findings'}`).join(' || ')
const body = await agent(`Write the PR body for depictio issue #${A.issue} to \`pr-body.md\` at the root of the worktree ${wt} (uncommitted). Read \`git log --format=%B ${A.base}..HEAD\` and \`git diff --stat ${A.base}..HEAD\` there.
Sections: first line \`Closes #${A.issue}\`; ${build.plan ? '## Plan (the mini-plan below); ' : ''}## What changed and why (short); ## Assumed (only if any: ${JSON.stringify(build.assumed || [])}); ## Review (one line per reviewer: ${rec}${check ? `; fixes verified: ${check.resolved.join(', ') || 'none'}` : ''}); ## Verification (the commands and results from the worker's report); ## Not verified locally (Docker, the Playwright e2e suite, anything else). End with a blank line and "🤖 Generated with [Claude Code](https://claude.com/claude-code)".
${build.plan ? `Mini-plan:\n${build.plan}\n` : ''}Worker report:\n${build.report}
${privacy} No model identifier. Return the PR title: a conventional commit, e.g. \`fix(viewer): keep KPI colours in the dashboard\`.`,
  { label: 'pr-body', phase: 'PR body', agentType: 'general-purpose', effort: 'low',
    schema: { type: 'object', properties: { title: { type: 'string' } }, required: ['title'] } })

return { status: 'built', issue: A.issue, branch, worktree: wt, head: build.head, tests: build.tests,
  pr_title: body.title, pr_body: `${wt}/pr-body.md`,
  security: sec ? 'ran' : 'skipped', fixed: check ? check.resolved : toFix.map(f => f.id), verified: !!check,
  minors: all.filter(f => f.severity === 'minor' && !toFix.includes(f)).map(f => `${f.id} ${f.summary}`) }
