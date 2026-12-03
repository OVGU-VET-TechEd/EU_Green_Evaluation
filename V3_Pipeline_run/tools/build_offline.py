"""Build the offline comparison page: V3_Pipeline_run/index.html.

The page in src/dashboard_page.html was written for the Claude "Data" dashboard, whose runtime
supplies `dash` (data, drawings, calcs), `d3` and the theme's CSS tokens. This script wraps it in a
self-contained HTML file that needs no network and no server:

  * every data/<id>.json is embedded (rows only; the files themselves keep their metadata),
  * a small `dash` stand-in feeds those rows to the page's drawings,
  * a `d3` stand-in covers the two helpers the page uses (format, min),
  * the CSS tokens get light and dark values from the dataviz reference palette.

It also writes data/<id>.csv next to each JSON file.

Usage (from anywhere):  python3 V3_Pipeline_run/tools/build_offline.py
Standard library only.
"""
import csv
import datetime as dt
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "dashboard_page.html"
DATA = ROOT / "data"
OUT = ROOT / "index.html"
TITLE = "s4pipe v0.3: Mac vs DGX run comparison"

# Same titles and descriptions as the data sources of the online dashboard. Order = order listed.
DATASETS = [
    ("gold_runs", "Gold-sample runs",
     "One row per run on the 130-unit gold sample: setup, scope and theme counts, failures and timing."),
    ("gold_pairs", "Gold-sample agreement by pair",
     "Agreement and Cohen's kappa between each pair of runs, over the gold units both runs coded."),
    ("gold_confusion", "Scope cross-tab by pair",
     "Gold units per combination of scope codes, for each pair of LLM runs."),
    ("gold_strata", "Green units by keyword stratum",
     "Gold units coded in or partial scope, among units with and without a keyword hit."),
    ("det_files", "Keyword-layer file hashes",
     "sha256 of each baseline and keyword-rule (M2) output file on the Mac and on the DGX."),
    ("steps", "Pipeline steps per machine",
     "The last summary line each pipeline step printed in its log, on each machine."),
    ("he_runs", "HE probe runs", "Scope counts per run on the 10-module HE probe."),
    ("he_pairs", "HE probe agreement by pair",
     "Agreement and Cohen's kappa between each pair of runs on the HE probe units."),
    ("he_gci", "HE probe GCI per programme",
     "GCI per programme and scoring variant from the 10-module probe: a plumbing check, not an estimate."),
]

TOKENS = """
:root {
  color-scheme: light;
  --font-anthropic-sans: system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  --font-anthropic-serif: var(--font-anthropic-sans);
  --color-fg: #191919; --color-fg-muted: #666666; --color-bg: #ffffff; --color-panel: #f9f9f9;
  --color-border-line: #e7e7e7; --color-ok: #006c10; --color-warn: #8a5a00; --color-bad: #dc3c3d;
  --cds-font-size-caption: 0.8125rem; --cds-font-size-body: 1rem; --cds-font-size-heading: 1.125rem;
  --cds-font-size-title: 1.75rem; --cds-font-weight-medium: 600;
  --cds-gap-xs: 4px; --cds-gap-sm: 8px; --cds-gap-md: 12px; --cds-gap-lg: 20px; --cds-gap-xl: 36px;
  --cds-pad-lg: 16px; --cds-radius: 8px;
  --cds-chart-muted: #c2c2c2; --cds-chart-status-critical: #dc3c3d; --cds-chart-grid: #e7e7e7;
  --cds-chart-axis: #c2c2c2; --cds-chart-reference: #666666; --cds-text-secondary: #666666;
  --cds-surface-popover: #ffffff; --cds-border: rgba(11, 11, 11, 0.10);
  --cds-shadow-popover: 0 4px 16px rgba(0, 0, 0, 0.12);
  --series-1: #257de0; --series-2: #f47230; --series-3: #00b894; --series-4: #f2a600;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --color-fg: #efefef; --color-fg-muted: #9c9c9c; --color-bg: #191919; --color-panel: #222222;
    --color-border-line: #303030; --color-ok: #53c556; --color-warn: #f2a600; --color-bad: #eb6263;
    --cds-chart-muted: #474747; --cds-chart-grid: #303030; --cds-chart-axis: #474747;
    --cds-chart-reference: #9c9c9c; --cds-text-secondary: #9c9c9c;
    --cds-surface-popover: #262626; --cds-border: rgba(255, 255, 255, 0.10);
    --cds-shadow-popover: 0 4px 16px rgba(0, 0, 0, 0.5);
    --series-1: #338ced; --series-2: #e76624; --series-3: #00a888; --series-4: #d28e05;
  }
}
body { margin: 0; background: var(--color-bg); color: var(--color-fg); font-family: var(--font-anthropic-sans); }
.s4-page { max-width: 72rem; margin: 0 auto; padding: 24px 16px 48px; }
.s4 a { color: var(--series-1); }
.dash-skeleton { color: transparent; background: var(--color-panel); border-radius: 4px; }
.dash-select { font: inherit; padding: 4px 8px; border: 1px solid var(--color-border-line); border-radius: 6px;
  background-color: var(--color-bg); color: var(--color-fg); }
.s4-sources td { white-space: normal; vertical-align: top; }
.s4-built { color: var(--color-fg-muted); font-size: var(--cds-font-size-caption); margin-top: var(--cds-gap-lg); }
"""

# Stand-ins for the dashboard runtime (`dash`) and the two d3 helpers the page calls.
SHIM = r"""
(() => {
  const DATA = __DATA__;
  const calcs = {}, draws = new Map(), onData = [];
  const ok = (rows) => ({ status: 'ok', data: rows, columns: rows.length ? Object.keys(rows[0]) : [],
                          refreshing: false, truncated: false });
  const dash = {
    colors: ['var(--series-1)', 'var(--series-2)', 'var(--series-3)', 'var(--series-4)'],
    data(id) {
      const c = calcs[id];
      if (c) {
        if (!('value' in c)) c.value = c.fn(...c.inputs.map((i) => dash.data(i).data));
        return ok(c.value);
      }
      return DATA[id] ? ok(DATA[id]) : { status: 'missing', data: [] };
    },
    calc(id, spec) { calcs[id] = { inputs: spec.inputs || [], fn: spec.fn }; },
    loader() {},
    draw(name, fn) { if (fn === undefined) run(name); else draws.set(name, fn); },
    onData(fn) { onData.push(fn); },
    params: () => ({}), setParams() {}, resetParams() {}, setLink() {}, refresh() {},
  };
  function run(name) {
    const fn = draws.get(name);
    if (!fn) return;
    document.querySelectorAll(`[data-draw="${name}"]`).forEach((el) => {
      try { fn(el); } catch (e) { console.error('drawing', name, e); }
    });
  }
  function runAll() {
    onData.forEach((f) => { try { f(); } catch (e) { console.error('onData', e); } });
    for (const name of draws.keys()) run(name);
  }
  window.dash = dash;
  window.__s4boot = () => {
    runAll();
    let w = window.innerWidth, t = null;
    window.addEventListener('resize', () => {
      if (window.innerWidth === w) return;
      w = window.innerWidth;
      clearTimeout(t);
      t = setTimeout(runAll, 120);
    });
  };

  const num = (p, group) => ({ minimumFractionDigits: p, maximumFractionDigits: p, useGrouping: group });
  window.d3 = {
    format(spec) {  // supports the specs the page uses: ".2f", ".1f", ".1%", ".0%", ","
      const m = /^(,)?(?:\.(\d+))?([f%])?$/.exec(spec);
      if (!m) throw new Error('d3.format stand-in: unsupported spec ' + spec);
      const group = !!m[1], p = m[2] == null ? null : +m[2], type = m[3];
      return (v) => {
        v = +v;
        if (type === '%') return (v * 100).toLocaleString('en-US', num(p ?? 0, group)) + '%';
        if (type === 'f') return v.toLocaleString('en-US', num(p ?? 6, group));
        return v.toLocaleString('en-US', { useGrouping: group, maximumFractionDigits: 6 });
      };
    },
    min(xs, f) {
      let m;
      for (const x of xs) {
        const v = f ? f(x) : x;
        if (v != null && !Number.isNaN(+v) && (m === undefined || +v < m)) m = +v;
      }
      return m;
    },
  };
})();
"""


def write_csv(rows: list[dict], path: Path) -> None:
    cols: list[str] = []
    for r in rows:
        cols += [k for k in r if k not in cols]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def sources_html(stamp: dict) -> str:
    rows = "\n".join(
        f'          <tr><td>{html.escape(t)}</td><td>{html.escape(d)}</td>'
        f'<td><a href="data/{i}.json">JSON</a> · <a href="data/{i}.csv">CSV</a></td></tr>'
        for i, t, d in DATASETS)
    return f"""
  <details id="sources" class="s4-sources">
    <summary>Data files and code</summary>
    <p class="s4-note">Every number on this page comes from one of these files. Their rows are embedded in this page, so it opens without a network or server; the links work when the <code>data</code> folder sits next to this file. The JSON files also carry the code that made them.</p>
    <div class="s4-tablewrap">
      <table class="s4-table">
        <thead><tr><th>Data</th><th>What it holds</th><th>Files</th></tr></thead>
        <tbody>
{rows}
        </tbody>
      </table>
    </div>
    <p class="s4-note">Computed by <a href="tools/compare_runs.py">tools/compare_runs.py</a> from s4pipe outputs ({html.escape(stamp['pipeline'])}); this page built by <a href="tools/build_offline.py">tools/build_offline.py</a>.</p>
  </details>
  <p class="s4-built">Page built {stamp['built']} from data of the runs on 2 December 2026.</p>
"""


def main() -> None:
    page = SRC.read_text(encoding="utf-8")
    for line in ('<meta name="dash-one-writer">\n', '<meta name="dash-form" content="freeform">\n'):
        page = page.replace(line, "")

    data, pipeline = {}, ""
    for i, _, _ in DATASETS:
        j = json.loads((DATA / f"{i}.json").read_text(encoding="utf-8"))
        data[i] = j["rows"]
        write_csv(j["rows"], DATA / f"{i}.csv")
        pipeline = pipeline or next((m["value"] for m in j.get("meta", []) if m.get("label") == "Pipeline"), "")

    stamp = {"built": dt.date.today().isoformat(), "pipeline": pipeline or "s4pipe"}
    # The page's outer <div class="s4"> closes right before its first <script>.
    anchor = re.compile(r"\n</div>\s*\n<script>")
    assert len(anchor.findall(page)) == 1, "page layout changed: cannot place the sources section"
    page = anchor.sub(lambda m: "\n" + sources_html(stamp) + "</div>\n\n<script>", page)

    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(TITLE)}</title>
<style>{TOKENS}</style>
</head>
<body>
<noscript><p style="padding:16px">This page draws its tables and charts with JavaScript. The numbers are also in the files under <code>data/</code>.</p></noscript>
<script>{SHIM.replace("__DATA__", blob)}</script>
<main class="s4-page">
{page}
</main>
<script>window.__s4boot();</script>
</body>
</html>
"""
    OUT.write_text(doc, encoding="utf-8")
    print(f"wrote {OUT} ({len(doc.encode()):,} bytes) and {len(DATASETS)} CSV files")


if __name__ == "__main__":
    main()
