# V3 pipeline run: Mac vs DGX comparison (s4pipe v0.3)

Comparison of the S4 pipeline (s4pipe 0.3.0, commit `a778c6a`, prompt `codebook_v1_1`) run on 2 December 2026 on two machines:

- a MacBook (24 GB, local Ollama) with `gemma3:12b`, the documented fallback model;
- a DGX Spark with `gemma3:12b` and the study model `qwen3.8:27b` (thinking `medium`).

**Open `index.html`.** It is a single self-contained file: double-click it, no network or server needed. The same page is online at <https://ovgu-vet-teched.github.io/EU_Green_Evaluation/V3_Pipeline_run/>.

Everything here measures agreement between automated runs, not accuracy: no adjudicated human gold labels exist yet. The files hold codes, counts and hashes only, no curriculum text and no model quotes.

## Contents

| Path | What it is |
|---|---|
| `index.html` | The comparison page (data embedded, works offline) |
| `data/*.json` | The nine data files behind the page, each with the code that made it |
| `data/*.csv` | The same rows as CSV |
| `src/dashboard_page.html` | The page source, as written for the Claude dashboard version |
| `tools/compare_runs.py` | Builds `data/*.json` from the s4pipe output folders of both machines |
| `tools/timing_summary.py` | Latency and token summary from the s4pipe audit logs (numbers only) |
| `tools/build_offline.py` | Builds `index.html` and `data/*.csv` from `src/` and `data/` |

## Rebuild

```bash
# 1. in the s4pipe project, after the runs (needs the s4pipe package on PYTHONPATH):
PYTHONPATH=. python compare_runs.py --det mac=output/mac dgx=output/dgx/dgx_qwen \
  --llm "Mac gemma3:12b=output/mac" "DGX gemma3:12b=output/dgx/dgx_gemma" "DGX qwen3.8:27b=output/dgx/dgx_qwen" \
  --m2 output/mac --logs Mac=output/mac/logs DGX=output/dgx/dgx_logs --report output/comparison
# 2. copy output/comparison/datasets/*.json into data/, then:
python3 tools/build_offline.py
```

`build_offline.py` uses the Python standard library only.
