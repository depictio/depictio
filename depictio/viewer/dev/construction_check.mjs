/**
 * Check for the Construction tab's per-tab story.
 *
 * Run:  cd depictio/viewer && pnpm run check:construction
 *
 * Builds the real trace index over a recorded run trace (the oncoanalyser
 * composition) and asserts what a newcomer is told: per tab, what the AI added,
 * why it added nothing, when the decision model arbitrated and how a component
 * got where it is. Executes the real `tabStories`, `duels` and `howItGotHere`.
 *
 * The fixture is a full RunTrace as JSON. Point CONSTRUCTION_FIXTURE at it; the
 * check skips (exit 0) when the file is not there, since it is not committed.
 */

import { existsSync, readFileSync } from 'node:fs';

import {
  buildTraceIndex,
  duels,
  howItGotHere,
  runNumbers,
  tabStories,
} from '../src/projects/detail/construction/traceModel.ts';

const DEFAULT_FIXTURE =
  '/private/tmp/claude-502/-Users-tweber-Gits-workspaces-depictio-workspace-depictio/bb976e6a-d383-4229-bfe2-54dd9650aa10/scratchpad/oncoanalyser_trace.json';
const path = process.env.CONSTRUCTION_FIXTURE || DEFAULT_FIXTURE;

if (!existsSync(path)) {
  console.log(`SKIP  fixture not found: ${path} (set CONSTRUCTION_FIXTURE)`);
  process.exit(0);
}

let failures = 0;
function check(label, ok, detail) {
  if (!ok) failures++;
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}`);
  if (!ok && detail !== undefined) console.log(`        ${JSON.stringify(detail)}`);
}

const trace = JSON.parse(readFileSync(path, 'utf8'));
const index = buildTraceIndex(trace.steps ?? [], trace.fiches ?? []);
const stories = tabStories(index);
const byTab = new Map(stories.map((s) => [s.tab, s]));
const WINNER = 'ai-genome-genome-view-1';

check('the overview, which holds no figure, is not a story', !stories.some((s) => /parity/.test(s.tab)), stories.map((s) => s.tab));
check('stories follow the dashboard tab order', stories[0]?.tab === 'Quality control' && stories.at(-1)?.tab === 'Other results', stories.map((s) => s.tab));

const genome = byTab.get('Genome');
check('Genome has a story', !!genome);
check('Genome has at least one AI figure', (genome?.ai.length ?? 0) >= 1, genome?.ai);
check('Genome AI figures include the winner', genome?.ai.includes(WINNER), genome?.ai);
check('Genome puts the AI winner first on the dashboard', genome?.onDashboard[0] === WINNER && genome?.lead === WINNER, genome?.onDashboard);
check('a dropped AI figure is not on the dashboard', !genome?.onDashboard.includes('ai-genome-manhattan-1'));
check('the catalog column holds no AI figure', !genome?.catalog.some((t) => genome.ai.includes(t)), genome?.catalog);
check('the catalog column keeps a set-aside figure last', genome?.catalog.at(-1) === 'purple-protein-changes-advanced-viz' || index.byTag.get(genome?.catalog.at(-1))?.status === 'dropped', genome?.catalog);

const duel = genome?.duels.find((d) => d.winnerTag === WINNER);
check('Genome has a duel won by the AI figure', !!duel, genome?.duels);
check('the duel confidence is 81%', Math.abs((duel?.confidence ?? 0) - 0.81) < 0.005, duel?.confidence);
check('the duel was decided by Jev, over the 70% floor', duel?.decided === 'jev' && duel.floor === 0.7, [duel?.decided, duel?.floor]);
check('the duel has 5 candidates, all matched to a fiche', duel?.candidates.length === 5 && duel.candidates.every((c) => c.tag), duel?.candidates);
check('candidates know who proposed them', duel?.candidates.some((c) => c.byAi) && duel.candidates.some((c) => !c.byAi), duel?.candidates.map((c) => [c.title, c.byAi]));
check('duels() lists the same duel', duels(index).some((d) => d.winnerTag === WINNER));

const qc = byTab.get('Quality control');
check('Quality control added nothing', qc?.ai.length === 0, qc?.ai);
check('Quality control says why', typeof qc?.aiWhy === 'string' && qc.aiWhy.length > 20, qc?.aiWhy);
check('the summary repeats the reason', /^The AI added nothing: /.test(qc?.summary ?? ''), qc?.summary);
check('Quality control has no duel', qc?.duels.length === 0);

for (const s of stories) {
  console.log(`      ${s.tab}: ${s.summary} [catalog ${s.catalog.length}, ai ${s.ai.length}, dashboard ${s.onDashboard.length}]`);
}
const how = howItGotHere(index, WINNER);
console.log(`      ${how}`);
check('howItGotHere names Jev and 81%', /Jev/.test(how) && /81%/.test(how), how);
check('howItGotHere names the proposing model and the tab', /Sonnet 5\.5/.test(how) && /Genome tab/.test(how), how);
check('howItGotHere ends with one full stop', /[^.]\.$/.test(how), how);
const rule = howItGotHere(index, 'hmf-bamtools-coverage-profile-figure');
console.log(`      ${rule}`);
check('a rule placement says so, with the tab and the section', /composer's rules in Quality control › Profiles/.test(rule), rule);
check('a set-aside figure says why', /Set aside|set aside/.test(howItGotHere(index, 'purple-drivers-advanced-viz')));
check('unknown tag gives an empty string', howItGotHere(index, 'nope') === '');

const n = runNumbers(trace.steps ?? []);
check('run numbers: 8 steps, 31 texts, cost above 0', n.steps === 8 && n.texts === 31 && n.cost > 0, n);

if (failures > 0) {
  console.log(`\n${failures} check(s) failed`);
  process.exit(1);
}
console.log('\nall construction checks passed');
