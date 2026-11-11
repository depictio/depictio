"""Show a run trace: a table of steps in the terminal, a chain in ``report.html``.

The report is one self-contained HTML file (no network, no build): the run as
a chain of steps, each with a status and its agent calls hung under it (Jev,
LLM); a click opens a step (inputs, outputs, checks, decisions, before/after)
or a call (prompt, answer, what it wrote, cost). Below, the fiche of every
tile, by tab, linked from the calls that wrote it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from rich.console import Console
from rich.table import Table

from depictio.cli.cli.utils.compose_trace import RUN_TRACE_FILE
from depictio.models.models.run_trace import RunTrace

REPORT_FILE = "report.html"

_ICON = {"ok": "[green]✓[/green]", "warn": "[yellow]⚠[/yellow]", "fail": "[red]✗[/red]"}
_ICON.update({"skipped": "[dim]·[/dim]"})


def read_trace(source: str | Path) -> RunTrace | None:
    path = Path(source)
    if path.is_dir():
        path = path / RUN_TRACE_FILE
    if not path.exists():
        return None
    return RunTrace.from_yaml(path.read_text())


def steps_table(trace: RunTrace) -> Table:
    table = Table(title="How the dashboard was built", show_lines=False, title_justify="left")
    for name, kw in (
        ("", {"width": 2}),
        ("Step", {}),
        ("What happened", {"overflow": "fold"}),
        ("Checks", {"justify": "right"}),
        ("Agents", {"justify": "right"}),
        ("Cost", {"justify": "right"}),
    ):
        table.add_column(name, **kw)
    for s in trace.steps:
        passed = sum(c.passed for c in s.checks)
        failed = [c.name for c in s.checks if not c.passed]
        calls = len(s.calls)
        kept = sum(c.outcome in ("kept", "partly_kept") for c in s.calls)
        summary = s.summary + (f"\n[yellow]{'; '.join(failed)}[/yellow]" if failed else "")
        table.add_row(
            _ICON.get(s.status, "?"),
            s.step.replace("_", " "),
            summary,
            f"{passed}/{len(s.checks)}" if s.checks else "",
            f"{kept}/{calls} kept" if calls else "",
            f"{s.cost_usd():.3f} $" if s.cost_usd() else "",
        )
    return table


def print_trace(
    trace: RunTrace, report: Path | None = None, console: Console | None = None
) -> None:
    out = console or Console()
    out.print(steps_table(trace))
    if report is not None:
        out.print(f"Report: [link=file://{report}]{report}[/link]")


def _slot_tags(template_dir: Path) -> dict[str, str]:
    path = template_dir / "slots.yaml"
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError:
        return {}
    return {
        str(s["id"]): str(s["tag"])
        for s in data.get("slots") or []
        if isinstance(s, dict) and s.get("id") and s.get("tag")
    }


def render_report(trace: RunTrace, slot_tags: dict[str, str] | None = None) -> str:
    payload: dict[str, Any] = {
        "trace": trace.model_dump(mode="json"),
        "slotTags": slot_tags or {},
        "status": trace.status(),
        "cost": trace.cost_usd(),
    }
    data = json.dumps(payload, ensure_ascii=False, default=str).replace("</", "<\\/")
    title = str(trace.run.get("pipeline") or trace.run.get("folder") or "run")
    return _PAGE.replace("__TITLE__", _escape(title)).replace("__DATA__", data)


def write_report(template_dir: str | Path) -> Path | None:
    root = Path(template_dir)
    trace = read_trace(root)
    if trace is None:
        return None
    path = root / REPORT_FILE
    path.write_text(render_report(trace, _slot_tags(root)))
    return path


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Run report: __TITLE__</title>
<style>
:root {
  --bg: #f8f9fa; --panel: #ffffff; --ink: #1f2328; --muted: #656d76; --line: #d0d7de;
  --ok: #2b8a3e; --warn: #e67700; --fail: #c92a2a; --skip: #868e96;
  --jev: #7048e8; --llm: #1c7ed6; --sub: #0c8599; --accent: #0b7285; --code: #f1f3f5;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #101214; --panel: #181b1f; --ink: #e6e8eb; --muted: #9aa4ae; --line: #2e343b;
    --ok: #51cf66; --warn: #fcc419; --fail: #ff6b6b; --skip: #868e96;
    --jev: #9775fa; --llm: #4dabf7; --sub: #3bc9db; --accent: #3bc9db; --code: #22262b;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink);
  font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
header, main { max-width: 1280px; margin: 0 auto; padding: 16px; }
h1 { font-size: 20px; margin: 8px 0 2px; }
h2 { font-size: 15px; margin: 24px 0 8px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
.meta { color: var(--muted); font-size: 13px; }
.pill { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 12px; font-weight: 600;
  border: 1px solid currentColor; }
.ok { color: var(--ok); } .warn { color: var(--warn); } .fail { color: var(--fail); } .skipped { color: var(--skip); }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
#chain { overflow-x: auto; padding: 8px 0; }
#chain svg { display: block; }
#chain .node { cursor: pointer; }
#chain .node:hover rect, #chain .node.sel rect { stroke-width: 2.5; }
#chain text { fill: var(--ink); font-size: 12px; }
#chain .sub { fill: var(--muted); font-size: 11px; }
.legend { display: flex; gap: 14px; flex-wrap: wrap; color: var(--muted); font-size: 12px; margin-top: 4px; }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 4px; vertical-align: -1px; }
#detail { margin-top: 12px; min-height: 80px; }
#detail h3 { margin: 0 0 6px; font-size: 16px; }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { text-align: left; vertical-align: top; padding: 4px 8px; border-bottom: 1px solid var(--line); }
th { color: var(--muted); font-weight: 600; }
pre { background: var(--code); border-radius: 6px; padding: 8px 10px; white-space: pre-wrap; word-break: break-word;
  max-height: 360px; overflow: auto; font-size: 12px; margin: 4px 0; }
details > summary { cursor: pointer; color: var(--accent); margin: 6px 0; }
.kv { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; font-size: 13px; }
.kv b { color: var(--muted); font-weight: 600; }
.diff { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.diff div:first-child pre { border-left: 3px solid var(--fail); }
.diff div:last-child pre { border-left: 3px solid var(--ok); }
.tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.tabs button { border: 1px solid var(--line); background: var(--panel); color: var(--ink); border-radius: 999px;
  padding: 3px 12px; cursor: pointer; font: inherit; font-size: 13px; }
.tabs button.on { border-color: var(--accent); color: var(--accent); font-weight: 600; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 8px; }
.fiche { cursor: pointer; border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; background: var(--panel); }
.fiche:hover, .fiche.sel { border-color: var(--accent); }
.fiche .t { font-weight: 600; }
.fiche .k { color: var(--muted); font-size: 12px; }
.st { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; }
.st.lead { color: var(--ok); } .st.kept { color: var(--accent); } .st.folded { color: var(--warn); }
.st.dropped { color: var(--fail); } .st.card, .st.table, .st.text { color: var(--muted); }
a { color: var(--accent); }
.chk { list-style: none; padding: 0; margin: 4px 0; }
.chk li::before { content: "✓ "; color: var(--ok); }
.chk li.no::before { content: "✗ "; color: var(--fail); }
@media (max-width: 640px) { .diff { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<header>
  <div class="meta">Depictio run report</div>
  <h1 id="title"></h1>
  <div class="meta" id="sub"></div>
</header>
<main>
  <h2>The run, step by step</h2>
  <div class="panel">
    <div id="chain"></div>
    <div class="legend">
      <span><i style="background:var(--ok)"></i>ok</span><span><i style="background:var(--warn)"></i>warning</span>
      <span><i style="background:var(--fail)"></i>failed</span>
      <span><i style="background:var(--jev)"></i>Jev decision</span><span><i style="background:var(--llm)"></i>LLM call</span>
      <span>Click a step or a call to see it</span>
    </div>
  </div>
  <div id="detail" class="panel"></div>
  <h2>Component fiches</h2>
  <div class="tabs" id="ftabs"></div>
  <div class="grid" id="fiches"></div>
  <div id="fiche" class="panel" style="margin-top:12px; display:none"></div>
</main>
<script>
const DATA = __DATA__;
const T = DATA.trace, steps = T.steps || [], fiches = T.fiches || [];
const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = (v) => typeof v === "string" ? v : JSON.stringify(v, null, 2);
const color = {ok:"var(--ok)", warn:"var(--warn)", fail:"var(--fail)", skipped:"var(--skip)"};
const agentColor = {jev:"var(--jev)", llm:"var(--llm)", subagent:"var(--sub)"};
const outcomeOk = (o) => o === "kept" || o === "partly_kept";

const run = T.run || {};
$("#title").textContent = [run.pipeline, run.version].filter(Boolean).join(" ") || run.folder || "Run";
const calls = steps.flatMap((s) => s.calls || []);
$("#sub").innerHTML = `<span class="pill ${DATA.status}">${DATA.status}</span> &nbsp;${steps.length} steps · ` +
  `${calls.length} agent calls · ${fiches.length} fiches` + (DATA.cost ? ` · ${DATA.cost.toFixed(3)} $` : "") +
  (run.folder ? `<br>${esc(run.folder)}` : "");

// ---- the chain -----------------------------------------------------------
const SW = 128, SH = 60, GAP = 22, CH = 26, MAXC = 8, NS = "http://www.w3.org/2000/svg";
function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
const shortRole = (r) => String(r || "").replace(/^measure of /, "").replace(/^overview\./, "")
  .replace(/key_figures?\.(\d+)/, "key fig. $1").replace(/^texts of /, "texts: ");
function drawChain() {
  const most = Math.min(MAXC, Math.max(0, ...steps.map((s) => (s.calls || []).length)));
  const W = steps.length * (SW + GAP) + 10, H = SH + 30 + most * (CH + 6) + (steps.some((s) => (s.calls||[]).length > MAXC) ? 24 : 0) + 10;
  const svg = el("svg", {width: W, height: H, viewBox: `0 0 ${W} ${H}`});
  const defs = el("defs", {}, svg);
  const m = el("marker", {id: "arr", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto"}, defs);
  el("path", {d: "M0,0 L10,5 L0,10 z", fill: "var(--muted)"}, m);
  steps.forEach((s, i) => {
    const x = 5 + i * (SW + GAP), y = 5;
    if (i > 0) el("line", {x1: x - GAP + 2, y1: y + SH / 2, x2: x - 3, y2: y + SH / 2, stroke: "var(--muted)", "stroke-width": 1.5, "marker-end": "url(#arr)"}, svg);
    const g = el("g", {class: "node", "data-step": i}, svg);
    el("rect", {x, y, width: SW, height: SH, rx: 9, fill: "var(--panel)", stroke: color[s.status] || "var(--line)", "stroke-width": 1.5}, g);
    el("rect", {x, y, width: 6, height: SH, rx: 3, fill: color[s.status] || "var(--line)"}, g);
    const t = el("text", {x: x + 14, y: y + 22, "font-weight": 600}, g); t.textContent = s.step.replace("_", " ");
    const nChecks = (s.checks || []).length, nFail = (s.checks || []).filter((c) => !c.passed).length;
    const sub = el("text", {x: x + 14, y: y + 42, class: "sub"}, g);
    sub.textContent = [nChecks ? `${nChecks - nFail}/${nChecks} checks` : "", (s.decisions || []).length ? `${s.decisions.length} dec.` : ""].filter(Boolean).join(" · ");
    g.addEventListener("click", () => showStep(i));
    (s.calls || []).slice(0, MAXC).forEach((c, j) => {
      const cy = y + SH + 22 + j * (CH + 6), cx = x + 16;
      el("path", {d: `M${x + 8},${y + SH} V${cy + CH / 2} H${cx}`, fill: "none", stroke: "var(--line)", "stroke-width": 1.2}, svg);
      const cg = el("g", {class: "node", "data-call": `${i}:${j}`}, svg);
      el("rect", {x: cx, y: cy, width: SW - 16, height: CH, rx: 6, fill: "var(--panel)", stroke: agentColor[c.agent] || "var(--line)", "stroke-width": 1.2, "stroke-dasharray": outcomeOk(c.outcome) ? "" : "4 3"}, cg);
      el("circle", {cx: cx + 10, cy: cy + CH / 2, r: 4, fill: outcomeOk(c.outcome) ? "var(--ok)" : c.outcome === "unsure" ? "var(--warn)" : "var(--fail)"}, cg);
      const ct = el("text", {x: cx + 20, y: cy + 17, class: "sub"}, cg);
      ct.textContent = `${c.agent} · ${shortRole(c.role)}`.slice(0, 19);
      cg.addEventListener("click", (e) => { e.stopPropagation(); showCall(i, j); });
    });
    const extra = (s.calls || []).length - MAXC;
    if (extra > 0) {
      const t2 = el("text", {x: x + 18, y: y + SH + 22 + MAXC * (CH + 6) + 14, class: "sub", style: "cursor:pointer"}, svg);
      t2.textContent = `+${extra} more calls`;
      t2.addEventListener("click", () => showStep(i));
    }
  });
  $("#chain").replaceChildren(svg);
}
function select(attr, value) {
  document.querySelectorAll("#chain .node").forEach((n) => n.classList.toggle("sel", n.getAttribute(attr) === value));
}

// ---- details --------------------------------------------------------------
function kv(obj) {
  const rows = Object.entries(obj || {});
  if (!rows.length) return "<span class='meta'>none</span>";
  return `<div class="kv">${rows.map(([k, v]) => `<b>${esc(k)}</b><span>${typeof v === "object" ? `<pre>${esc(fmt(v))}</pre>` : esc(v)}</span>`).join("")}</div>`;
}
function decisionsTable(ds) {
  if (!ds || !ds.length) return "";
  return `<details ${ds.length <= 12 ? "open" : ""}><summary>${ds.length} decisions</summary><table><tr><th>Subject</th><th>Question</th><th>Answer</th><th>By</th><th>Confidence</th><th>Why</th></tr>` +
    ds.map((d) => `<tr><td>${ficheLink(d.subject)}</td><td>${esc(d.question)}</td><td>${esc(fmt(d.answer))}</td><td>${esc(d.by)}${d.needs_review ? " <span class='warn'>⚠ review</span>" : ""}</td><td>${d.confidence != null ? Number(d.confidence).toFixed(2) : ""}</td><td>${esc(d.reason)}</td></tr>`).join("") + "</table></details>";
}
function ficheLink(subject) {
  const tag = fiches.some((f) => f.tag === subject) ? subject : DATA.slotTags[subject];
  return tag && fiches.some((f) => f.tag === tag) ? `<a href="#" data-fiche="${esc(tag)}">${esc(subject)}</a>` : esc(subject);
}
function checksList(cs) {
  if (!cs || !cs.length) return "";
  return `<ul class="chk">${cs.map((c) => `<li class="${c.passed ? "" : "no"}">${esc(c.name)}${c.subject ? ` (${esc(c.subject)})` : ""}${c.detail ? ` <span class="meta">${esc(c.detail)}</span>` : ""}</li>`).join("")}</ul>`;
}
function callRow(c, i, j) {
  return `<tr><td><a href="#" data-call="${i}:${j}">${esc(c.agent)}</a></td><td>${esc(c.role)}</td><td class="${outcomeOk(c.outcome) ? "ok" : "fail"}">${esc(c.outcome)}${c.attempt > 1 ? ` (try ${c.attempt})` : ""}</td><td>${(c.filled || []).length}</td><td>${c.confidence != null ? c.confidence.toFixed(2) : ""}</td><td>${c.cost_usd ? c.cost_usd.toFixed(4) + " $" : ""}</td><td>${c.duration_ms != null ? (c.duration_ms / 1000).toFixed(1) + " s" : ""}</td></tr>`;
}
function showStep(i) {
  const s = steps[i]; select("data-step", String(i));
  const diffs = (s.artefacts || []).filter((a) => a.kind === "diff");
  $("#detail").innerHTML = `<h3>${esc(s.step.replace("_", " "))} <span class="pill ${s.status}">${s.status}</span></h3>
    <div class="meta">${esc(s.summary)}${s.duration_ms != null ? ` · ${(s.duration_ms / 1000).toFixed(1)} s` : ""}</div>
    ${checksList(s.checks)}
    <details><summary>Inputs and outputs</summary><div class="diff"><div>${kv(s.inputs)}</div><div>${kv(s.outputs)}</div></div></details>
    ${(s.calls || []).length ? `<details open><summary>${s.calls.length} agent calls</summary><table><tr><th>Agent</th><th>For</th><th>Outcome</th><th>Wrote</th><th>Conf.</th><th>Cost</th><th>Time</th></tr>${s.calls.map((c, j) => callRow(c, i, j)).join("")}</table></details>` : ""}
    ${diffs.length ? `<details><summary>${diffs.length} values changed (skeleton → AI)</summary>${diffs.map((a) => `<div><b>${ficheLink(a.subject)}</b><div class="diff"><div><pre>${esc(fmt(a.before))}</pre></div><div><pre>${esc(fmt(a.after))}</pre></div></div></div>`).join("")}</details>` : ""}
    ${decisionsTable(s.decisions)}`;
}
function showCall(i, j) {
  const c = steps[i].calls[j]; select("data-call", `${i}:${j}`);
  const wrote = (c.filled || []).map((id) => ficheLink(id)).join(", ");
  $("#detail").innerHTML = `<h3>${esc(c.agent)} · ${esc(c.role)} <span class="pill ${outcomeOk(c.outcome) ? "ok" : "fail"}">${esc(c.outcome)}</span></h3>
    <div class="kv"><b>Step</b><span><a href="#" data-step="${i}">${esc(steps[i].step)}</a></span><b>Model</b><span>${esc(c.model)}</span>
    ${c.reason ? `<b>Why</b><span>${esc(c.reason)}</span>` : ""}
    ${c.confidence != null ? `<b>Confidence</b><span>${c.confidence.toFixed(2)}</span>` : ""}
    <b>Attempt</b><span>${c.attempt}</span>
    ${c.tokens_in != null ? `<b>Tokens</b><span>${c.tokens_in} in, ${c.tokens_out} out</span>` : ""}
    ${c.cost_usd ? `<b>Cost</b><span>${c.cost_usd.toFixed(4)} $</span>` : ""}
    ${c.duration_ms != null ? `<b>Time</b><span>${(c.duration_ms / 1000).toFixed(1)} s</span>` : ""}
    <b>Wrote</b><span>${wrote || "nothing"}</span></div>
    <details><summary>Prompt</summary><pre>${esc(c.prompt)}</pre></details>
    <details open><summary>Answer</summary><pre>${esc(c.response) || "<span class='meta'>no answer</span>"}</pre></details>`;
}

// ---- fiches ---------------------------------------------------------------
const tabs = [...new Set(fiches.map((f) => f.tab))];
let tab = tabs.find((t) => fiches.some((f) => f.tab === t && f.status === "lead")) || tabs[0];
function drawFiches() {
  $("#ftabs").innerHTML = tabs.map((t) => `<button class="${t === tab ? "on" : ""}" data-tab="${esc(t)}">${esc(t)}</button>`).join("");
  const order = {lead: 0, kept: 1, folded: 2, card: 3, table: 4, text: 5, dropped: 6};
  const rows = fiches.filter((f) => f.tab === tab).sort((a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9));
  $("#fiches").innerHTML = rows.map((f) => `<div class="fiche" data-fiche="${esc(f.tag)}"><div class="st ${f.status}">${esc(f.status)}${f.section ? ` · ${esc(f.section)}` : ""}</div>
    <div class="t">${esc(f.title || f.tag)}</div><div class="k">${esc([f.component_type, f.kind, f.tool].filter(Boolean).join(" · "))}</div></div>`).join("");
}
function showFiche(tag) {
  const f = fiches.find((x) => x.tag === tag); if (!f) return;
  if (f.tab !== tab) { tab = f.tab; drawFiches(); }
  document.querySelectorAll(".fiche").forEach((n) => n.classList.toggle("sel", n.dataset.fiche === tag));
  const writers = [];
  steps.forEach((s, i) => (s.calls || []).forEach((c, j) => {
    if ((c.filled || []).some((id) => id === tag || DATA.slotTags[id] === tag)) writers.push(`<a href="#" data-call="${i}:${j}">${esc(c.agent)} · ${esc(c.role)}</a>`);
  }));
  const box = $("#fiche"); box.style.display = "";
  box.innerHTML = `<h3>${esc(f.title || f.tag)} <span class="st ${f.status}">${esc(f.status)}</span></h3>
    <div class="kv"><b>Tab</b><span>${esc(f.tab)}${f.section ? ` › ${esc(f.section)}` : ""}</span>
    <b>Question</b><span>${esc(f.question)}</span>
    ${f.form ? `<b>Reading</b><span>${esc(f.form.replace("_", " "))}</span>` : ""}
    ${f.interest ? `<b>Why here</b><span>${esc(f.interest)}</span>` : ""}
    <b>Component</b><span>${esc([f.component_type, f.kind].filter(Boolean).join(" · "))}</span>
    ${f.tool ? `<b>Tool</b><span>${esc(f.tool)}</span>` : ""}
    ${f.collection ? `<b>Collection</b><span>${esc(f.collection)}${f.recipe ? ` (recipe ${esc(f.recipe)})` : ""}</span>` : ""}
    ${(f.columns || []).length ? `<b>Columns</b><span>${f.columns.map(esc).join(", ")}</span>` : ""}
    ${(f.files || []).length ? `<b>Files</b><span>${f.files.map(esc).join("<br>")}</span>` : ""}
    ${(f.marks || []).length ? `<b>Drawn</b><span>${f.marks.map((m) => `${esc(m.kind)}: ${esc(m.value)} <span class="meta">(source: ${esc(m.source)})</span>`).join("<br>")}</span>` : ""}
    ${(f.alternatives || []).length ? `<b>Set aside</b><span>${f.alternatives.map(esc).join("<br>")}</span>` : ""}
    ${writers.length ? `<b>Written by</b><span>${writers.join("<br>")}</span>` : ""}</div>
    ${checksList(f.checks)}${decisionsTable(f.decisions)}`;
  box.scrollIntoView({behavior: "smooth", block: "nearest"});
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("[data-fiche],[data-call],[data-step],[data-tab]");
  if (!a || a.closest("#chain")) return;
  e.preventDefault();
  if (a.dataset.tab) { tab = a.dataset.tab; drawFiches(); return; }
  if (a.dataset.fiche) { showFiche(a.dataset.fiche); return; }
  if (a.dataset.call) { const [i, j] = a.dataset.call.split(":").map(Number); showCall(i, j); $("#detail").scrollIntoView({behavior: "smooth", block: "nearest"}); return; }
  if (a.dataset.step) showStep(Number(a.dataset.step));
});
drawChain(); drawFiches();
const first = steps.findIndex((s) => s.status !== "ok");
showStep(first >= 0 ? first : 0);
</script>
</body>
</html>
"""
