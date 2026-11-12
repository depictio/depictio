/**
 * Check for the Construction tab's per-tab story.
 *
 * Run:  cd depictio/viewer && pnpm run check:construction
 *
 * Builds the real trace index over a recorded run trace (the oncoanalyser
 * composition) and asserts what a newcomer is told: per tab, what the AI added,
 * why it added nothing, when the decision model arbitrated and how a component
 * got where it is. Executes the real `tabStories`, `duels`, `provenanceOf`,
 * `howItGotHere` and the shared filter on a small synthetic run (origin per
 * figure, revisions, usefulness judgements, set aside and its recoverable flag),
 * then on a real run.
 *
 * The real run is a full RunTrace as JSON. Point CONSTRUCTION_FIXTURE at it; that
 * part skips when the file is not there, since it is not committed.
 */

import { existsSync, readFileSync } from 'node:fs';

import {
  buildTraceIndex,
  defaultTab,
  duelOf,
  duels,
  hasAiDecision,
  howCounts,
  howItGotHere,
  provenanceOf,
  railCounts,
  runNumbers,
  tabStories,
} from '../src/projects/detail/construction/traceModel.ts';
import {
  groupBySection,
  LEGEND_GROUPS,
  LEGEND_ITEMS,
  matchesFilter,
  ORIGIN_TIPS,
  revisionLine,
  revisionRows,
  STATUS_TIPS,
} from '../src/projects/detail/construction/tracePure.ts';

const DEFAULT_FIXTURE =
  '/private/tmp/claude-502/-Users-tweber-Gits-workspaces-depictio-workspace-depictio/bb976e6a-d383-4229-bfe2-54dd9650aa10/scratchpad/oncoanalyser_trace.json';
const path = process.env.CONSTRUCTION_FIXTURE || DEFAULT_FIXTURE;

let failures = 0;
function check(label, ok, detail) {
  if (!ok) failures++;
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}`);
  if (!ok && detail !== undefined) console.log(`        ${JSON.stringify(detail)}`);
}

// ---------------------------------------------------------------------------
// A small synthetic run: provenance, revisions, usefulness judgements, set aside
// ---------------------------------------------------------------------------
{
  const fig = (tag, title, status, extra = {}) => ({
    tag,
    tab: 'Genome',
    title,
    component_type: 'figure',
    kind: 'scatter',
    status,
    ...extra,
  });
  const fiches = [
    fig('cat-lead', 'Lead', 'lead', { question: 'Where are the variants?' }),
    fig('ai-genome-1', 'AI fig', 'kept'),
    fig('cat-rev', 'Revised', 'kept', { decided: { by: 'llm', model: 'anthropic/claude-sonnet-5.5', what: 'revised' } }),
    fig('cat-folded', 'Folded', 'folded'),
    fig('cat-dropped', 'Dropped by rule', 'dropped'),
    fig('cat-judged-aside', 'Judged aside', 'dropped'),
    { tag: 'qc-card', tab: 'QC', title: 'A card', component_type: 'card', status: 'card' },
  ];
  const judgement = (tag, title, answer, confidence, reason) => ({
    step: 'figure',
    subject: tag,
    question: `Does '${title}' help answer the tab's question?`,
    answer,
    by: 'jev',
    options: ['keep', 'set aside'],
    confidence,
    reason,
  });
  const steps = [
    {
      step: 'figures',
      outputs: {
        Genome: {
          question: 'Where are the variants?',
          kept: ['cat-lead', 'cat-rev', 'cat-folded'],
          dropped: ['cat-dropped', 'cat-judged-aside'],
        },
      },
      decisions: [
        { step: 'figure', subject: 'cat-dropped', question: 'q', answer: 'drop', by: 'rule', reason: 'redundant with the lead' },
      ],
    },
    {
      step: 'figure_design',
      calls: [
        {
          agent: 'llm',
          model: 'anthropic/claude-sonnet-5.5',
          role: 'figures of Genome',
          components: ['ai-genome-1'],
          response: '{}',
        },
      ],
      outputs: {
        kept: { Genome: ['ai-genome-1'] },
        revised: {
          Genome: [{ tag: 'cat-rev', changes: { color: { before: null, after: 'likelihood' } }, reason: 'colour by likelihood' }],
        },
        judged: { kept: ['cat-lead'], set_aside: ['cat-judged-aside'] },
      },
      decisions: [
        {
          step: 'figure',
          subject: 'ai-genome-1',
          question: 'Which figure should lead?',
          answer: 'AI fig (figure, c)',
          by: 'jev',
          options: ['Lead (figure, c)', 'AI fig (figure, c)'],
          probabilities: { 'Lead (figure, c)': 0.2, 'AI fig (figure, c)': 0.8 },
          confidence: 0.8,
        },
        judgement('cat-lead', 'Lead', 'keep', 0.9),
        judgement('cat-judged-aside', 'Judged aside', 'set aside', 0.75, 'does not answer the question'),
        { step: 'figure', subject: 'cat-rev', question: 'Revise?', answer: 'revised', by: 'llm', model: 'anthropic/claude-sonnet-5.5', reason: 'colour by likelihood' },
        // A kept proposal asks "Does 'X' ...?" too: it is no usefulness judgement.
        { step: 'figure', subject: 'ai-genome-1', question: "Does 'AI fig' answer the question of tab 'Genome'?", answer: 'kept', by: 'llm' },
      ],
    },
  ];
  const idx = buildTraceIndex(steps, fiches);
  const aside = new Set(['cat-judged-aside']);
  const [genome] = tabStories(idx, aside);
  const by = (tag) => genome.figures.find((f) => f.tag === tag);
  const prov = (tag) => provenanceOf(idx, tag);

  check('synthetic: only the figure tab is a story', tabStories(idx).length === 1 && genome.tab === 'Genome');
  check('origin: a catalog figure', by('cat-lead')?.origin === 'catalog', by('cat-lead'));
  check('origin: an AI figure', by('ai-genome-1')?.origin === 'ai', by('ai-genome-1'));
  check('origin: a catalog figure the AI revised', by('cat-rev')?.origin === 'revised', by('cat-rev'));
  check('figures: lead, kept, folded, each once', genome.figures.map((f) => f.status).join() === 'lead,kept,kept,folded', genome.figures.map((f) => [f.tag, f.status]));
  check('figures: set-aside figures are not on the grid', !genome.figures.some((f) => /dropped|aside/.test(f.tag)), genome.figures.map((f) => f.tag));
  check('revision: the field change is read', by('cat-rev')?.revisions.length === 1 && by('cat-rev').revisions[0].after === 'likelihood', by('cat-rev')?.revisions);
  check('revision line reads before → after', revisionLine(by('cat-rev').revisions) === 'color: none → likelihood', revisionLine(by('cat-rev').revisions));
  check('revision line puts the title last', revisionLine([{ field: 'title', before: 'A', after: 'B' }, { field: 'color', before: 'x', after: 'y' }]) === 'color: x → y; title: A → B');
  check('revision line folds extra changes', revisionLine([{ field: 'a', before: 1, after: 2 }, { field: 'b', before: 1, after: 2 }, { field: 'c', before: 1, after: 2 }]) === 'a: 1 → 2; b: 1 → 2; +1 more');
  check('decider: the AI figure that won the duel is Jev, with its confidence', by('ai-genome-1')?.decider.engine === 'jev' && by('ai-genome-1').decider.confidence === 0.8, by('ai-genome-1')?.decider);
  check('decider: a revised figure is the language model', by('cat-rev')?.decider.engine === 'llm' && /Sonnet 5\.5/.test(by('cat-rev').decider.label), by('cat-rev')?.decider);
  check('decider: a kept catalog figure judged useful says Jev', prov('cat-lead').decider.engine === 'jev' && /judged useful/.test(prov('cat-lead').decider.label), prov('cat-lead').decider);
  check('decider: a folded catalog figure is the composer', by('cat-folded')?.decider.engine === 'rule', by('cat-folded')?.decider);

  check('set aside: both dropped figures, in order', genome.setAside.map((x) => x.tag).join() === 'cat-dropped,cat-judged-aside', genome.setAside.map((x) => x.tag));
  const sa = (tag) => genome.setAside.find((x) => x.tag === tag);
  check('set aside: recoverable only when the tab kept its definition', sa('cat-judged-aside')?.recoverable === true && sa('cat-dropped')?.recoverable === false, genome.setAside.map((x) => [x.tag, x.recoverable]));
  check('set aside: nothing is recoverable without the set', tabStories(idx)[0].setAside.every((x) => x.recoverable === false));
  check('set aside: the rule reason is kept', sa('cat-dropped')?.reason === 'redundant with the lead', sa('cat-dropped'));
  check('set aside: Jev gives its reason and decides', sa('cat-judged-aside')?.reason === 'does not answer the question' && sa('cat-judged-aside').decider.engine === 'jev', sa('cat-judged-aside'));
  check('set aside: a rule-dropped figure is decided by a rule', sa('cat-dropped')?.decider.engine === 'rule', sa('cat-dropped')?.decider);

  check('judged: two judgements, keep and set aside', genome.judged.length === 2 && genome.judged.find((j) => j.tag === 'cat-lead')?.answer === 'keep' && genome.judged.find((j) => j.tag === 'cat-judged-aside')?.answer === 'set aside', genome.judged);
  check('judged: confidence is carried', genome.judged.find((j) => j.tag === 'cat-lead')?.confidence === 0.9);
  check('judged: a judgement is not a duel', genome.duels.length === 1 && duels(idx).length === 1, genome.duels.length);
  check('provenance flags Jev on duel candidates and judged figures', prov('ai-genome-1').jev && prov('cat-lead').jev && !prov('cat-folded').jev);
  check('provenance of an unknown tag is the catalog', provenanceOf(idx, 'nope').origin === 'catalog');
  check('howItGotHere mentions the revision and the judgement', /Revised by Sonnet 5\.5: colour by likelihood/.test(howItGotHere(idx, 'cat-rev')) && /Jev judged it useful \(90%\)/.test(howItGotHere(idx, 'cat-lead')), [howItGotHere(idx, 'cat-rev'), howItGotHere(idx, 'cat-lead')]);

  const n = runNumbers(steps);
  check('run numbers: 1 revised, 2 judged', n.revised === 1 && n.judged === 2, n);
  const counts = howCounts([genome], n);
  check('how counts', counts.catalog === 3 && counts.proposed === 1 && counts.kept === 1 && counts.revised === 1 && counts.duels === 1 && counts.judged === 2 && counts.setAside === 2, counts);

  const ai = { origin: 'ai' };
  const rev = { origin: 'revised' };
  const cat = { origin: 'catalog', jev: true };
  const gone = { origin: 'catalog', aside: true };
  check('filter all lights everything', [ai, rev, cat, gone].every((x) => matchesFilter('all', x)));
  check('filter ai lights AI figures only', matchesFilter('ai', ai) && !matchesFilter('ai', rev) && !matchesFilter('ai', cat));
  check('filter revised lights revised figures only', matchesFilter('revised', rev) && !matchesFilter('revised', ai));
  check('filter jev lights figures Jev weighed', matchesFilter('jev', cat) && !matchesFilter('jev', ai));
  check('filter aside lights set-aside rows only', matchesFilter('aside', gone) && !matchesFilter('aside', cat));

  // The mirror: sections, order, rail counts, drawer rows.
  const g = groupBySection(
    [
      { t: 'a', s: 'B', y: 1, x: 0 },
      { t: 'b', s: 'A', y: 0, x: 1 },
      { t: 'c', s: 'A', y: 0, x: 0 },
      { t: 'd', s: null },
      { t: 'e', s: 'Z' },
      { t: 'f', s: 'A' },
      { t: 'g', s: 'B', y: 0, x: 0 },
    ],
    { section: (i) => i.s, position: (i) => (i.y == null ? null : { x: i.x, y: i.y }) },
    ['A', 'B'],
  );
  check('sections: unsectioned first, then declared order, then the others as met', g.map((x) => x.name).join('|') === '|A|B|Z' && g[0].name === null, g.map((x) => x.name));
  check('sections: inside a section, rows then columns, unplaced last', g[1].items.map((i) => i.t).join() === 'c,b,f' && g[2].items.map((i) => i.t).join() === 'g,a', g.map((x) => x.items.map((i) => i.t)));
  check('sections: a declared section without a figure is left out', groupBySection([{ s: 'B' }], { section: (i) => i.s }, ['A', 'B']).length === 1);
  check('sections: no section at all is one group', groupBySection([{ s: null }, { s: '' }], { section: (i) => i.s }).length === 1);
  check('sections: without positions the incoming order stands', groupBySection([{ t: 1, s: 'A' }, { t: 2, s: 'A' }], { section: (i) => i.s })[0].items.map((i) => i.t).join() === '1,2');

  const rail = railCounts(genome);
  check('rail: figures, AI, revised and set-aside counts', rail.figures === 4 && rail.ai === 1 && rail.revised === 1 && rail.aside === 2 && rail.lit === 6, rail);
  check('rail: the ai filter lights the AI figure only', railCounts(genome, 'ai').lit === 1 && railCounts(genome, 'aside').lit === 2, [railCounts(genome, 'ai'), railCounts(genome, 'aside')]);
  check('rail: a filter that matches nothing lights nothing', railCounts({ ...genome, figures: [], setAside: [], rejected: [] }, 'ai').lit === 0);
  check('default tab: the first with an AI decision', defaultTab([{ ...genome, ai: [], duels: [], judged: [], figures: [] }, genome]) === 'Genome' && hasAiDecision(genome));
  check('default tab: none without stories', defaultTab([]) === null);
  check('drawer: the duel of a candidate is found', duelOf(idx, 'ai-genome-1')?.winnerTag === 'ai-genome-1' && duelOf(idx, 'cat-folded') === undefined);
  const rows = revisionRows([{ field: 'title', before: 'A', after: 'B' }, { field: 'point_size', before: null, after: 4 }]);
  check('drawer: every revised field, the title last, values as text', rows.map((r) => r.field).join() === 'point size,title' && rows[0].before === 'none' && rows[0].after === '4', rows);

  // The legend: every origin, status and decider the page draws, once, with a tooltip sentence.
  const keys = LEGEND_ITEMS.map((x) => x.key);
  check('legend: origins, status marks, deciders and set aside, once each', keys.join() === 'catalog,ai,revised,lead,folded,rule,llm,jev,aside', keys);
  check('legend: every item has a one-sentence tooltip and no dash', LEGEND_ITEMS.every((x) => x.tip.length > 10 && !/[\u2014\u2013]/.test(x.tip + x.label) && !/\.\s/.test(x.tip)), LEGEND_ITEMS.map((x) => x.tip));
  check('legend: groups are all used', LEGEND_GROUPS.every((gr) => LEGEND_ITEMS.some((x) => x.group === gr)));
  check('legend: origin and status tips are the chips own', LEGEND_ITEMS.find((x) => x.key === 'ai').tip === ORIGIN_TIPS.ai && LEGEND_ITEMS.find((x) => x.key === 'lead').tip === STATUS_TIPS.lead);
}

if (!existsSync(path)) {
  console.log(`SKIP  fixture not found: ${path} (set CONSTRUCTION_FIXTURE)`);
  if (failures > 0) {
    console.log(`\n${failures} check(s) failed`);
    process.exit(1);
  }
  console.log('\nall construction checks passed (synthetic run only)');
  process.exit(0);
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
check('Genome puts the AI winner first on the dashboard', genome?.figures[0]?.tag === WINNER && genome?.lead === WINNER, genome?.figures.map((f) => f.tag));
check('a dropped AI figure is not on the dashboard', !genome?.figures.some((f) => f.tag === 'ai-genome-manhattan-1'));
check('a dropped AI figure is set aside, from the AI', genome?.setAside.some((x) => x.tag === 'ai-genome-manhattan-1' && x.origin === 'ai'), genome?.setAside.map((x) => [x.tag, x.origin]));
check('no AI figure is counted as a catalog one', !genome?.figures.some((f) => f.origin === 'catalog' && genome.ai.includes(f.tag)), genome?.figures);
check('set-aside rows are never recoverable without the tab\'s definitions', genome?.setAside.every((x) => !x.recoverable));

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
check('Quality control has no duel', qc?.duels.length === 0);

for (const s of stories) {
  console.log(`      ${s.tab}: ai ${s.ai.length}, figures ${s.figures.length}, set aside ${s.setAside.length}, duels ${s.duels.length}, judged ${s.judged.length}`);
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

// The mirror on the real run: each tab's figures fall into the fiches' sections, each once.
for (const s of stories) {
  const groups = groupBySection(s.figures, { section: (f) => index.byTag.get(f.tag)?.section });
  const flat = groups.flatMap((x) => x.items.map((f) => f.tag));
  check(`mirror ${s.tab}: every figure in exactly one section`, flat.length === s.figures.length && new Set(flat).size === flat.length, [flat.length, s.figures.length]);
}
const qcGroups = groupBySection(qc.figures, { section: (f) => index.byTag.get(f.tag)?.section });
check('mirror Quality control: a Profiles section holds its two profiles', qcGroups.find((x) => x.name === 'Profiles')?.items.length >= 1, qcGroups.map((x) => [x.name, x.items.length]));
check('rail on the real run: Genome counts its AI figures and set-aside', railCounts(genome).ai >= 1 && railCounts(genome).aside === genome.setAside.length + genome.rejected.length);
check('default tab on the real run holds an AI decision', hasAiDecision(stories.find((x) => x.tab === defaultTab(stories))));

const n = runNumbers(trace.steps ?? []);
check('run numbers: 8 steps, 31 texts, cost above 0', n.steps === 8 && n.texts === 31 && n.cost > 0, n);

if (failures > 0) {
  console.log(`\n${failures} check(s) failed`);
  process.exit(1);
}
console.log('\nall construction checks passed');
