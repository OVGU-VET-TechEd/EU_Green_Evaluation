# RUNBOOK — AI Lab Test on the DGX Spark
SDG Syllabus Analyzer validation harness · EU Green Alliance · OVGU · UNESCO UNEVOC Centre Magdeburg

Everything below runs offline on the DGX Spark (aarch64, DGX OS / Ubuntu, CUDA-native Ollama). Ollama stays bound to `127.0.0.1:11434`; access from your workstation goes through SSH local port forwarding. No external ports are opened; no cloud APIs are called.

## 0. What goes where

```
/opt/ragstack/sdg/                      ← project root on the DGX (any path works; adjust below)
├── sdg_config.py                       ← existing, unchanged (single source of truth)
├── sdg_pipeline.py                     ← existing, unchanged (imported, not forked)
├── sdg_finetune_prep.py                ← existing, unchanged
├── sdg_lab_test.py                     ← NEW: the validation harness
├── requirements.txt                    ← existing
├── data_xlsx/                          ← NEW: the four spreadsheets
│   ├── ATU_sdg_list__3_.xlsx
│   ├── ATU_Pilot.xlsx
│   ├── OVGU_Pilot.xlsx
│   └── OVGUmapping_BASS_and_MAPACS.xlsx
└── lab_output/                         ← created by the harness
    ├── results_per_module.csv          ← per-CKEY evidence table
    ├── per_goal_metrics.csv            ← P/R/F1, κ, α per SDG
    ├── per_programme.csv               ← coverage + Wilson CIs (+ programme_deltas.csv when ≥2 terms)
    ├── llm_audit.jsonl                 ← raw classifier output per unit (auditability)
    ├── llm_cache.jsonl                 ← resume cache (safe to delete)
    ├── join_diagnostics.json           ← join completeness per source pair
    ├── results_section.md              ← auto-generated Results tables
    └── report.html                     ← self-contained report with SVG charts
```

If the files live in the GitLab repo (`code.ovgu.de/hanieman/nvidia_testrag`), commit `sdg_lab_test.py` and `data_xlsx/` there and pull on the DGX; the pinned-commit clone workflow you already use applies unchanged.

## 1. Upload the material

From your workstation (filenames with spaces/parentheses: quote them; the harness's default expects the underscore name `ATU_sdg_list__3_.xlsx` — either rename on upload as shown, or pass `--atu-raw "ATU_sdg_list (3).xlsx"`):

```bash
ssh <user>@172.16.23.195 'mkdir -p /opt/ragstack/sdg/data_xlsx'
scp sdg_lab_test.py <user>@172.16.23.195:/opt/ragstack/sdg/
scp "ATU_sdg_list (3).xlsx" <user>@172.16.23.195:/opt/ragstack/sdg/data_xlsx/ATU_sdg_list__3_.xlsx
scp ATU_Pilot.xlsx OVGU_Pilot.xlsx OVGUmapping_BASS_and_MAPACS.xlsx \
    <user>@172.16.23.195:/opt/ragstack/sdg/data_xlsx/
```

## 2. One-time environment setup on the DGX

```bash
ssh <user>@172.16.23.195
cd /opt/ragstack/sdg
source ../venv/bin/activate            # or: python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt        # pymupdf, python-docx, requests (existing)
pip install pandas openpyxl            # NEW — required because input is now .xlsx;
                                       # both ship aarch64 wheels and run fully offline
ollama pull gemma3:latest              # or whatever MODEL_NAME is set to in sdg_config.py
curl -s http://127.0.0.1:11434/api/tags | head -c 200   # sanity: Ollama answers locally
```

Note: `pymupdf`/`python-docx` remain required even though this test reads no PDFs — `sdg_lab_test.py` imports `sdg_pipeline.py`, which checks for them at import time. They are already in `requirements.txt`.

Model choice: `gemma3` (12B if VRAM allows, else 4B) is a good default for this JSON-classification task — fast, strong instruction following, aarch64+CUDA native under Ollama. `mistral:7b` is a viable fallback; `deepseek-r1` models are slower per call (reasoning tokens) and gain little for short structured classification. Whatever you choose, set it once in `sdg_config.py` (`MODEL_NAME`) — the harness reads it from there.

## 3. SSH tunnel (from your workstation, for monitoring / manual Ollama queries)

```bash
ssh -N -L 11434:127.0.0.1:11434 <user>@172.16.23.195
# then locally: curl http://localhost:11434/api/tags
```

The harness itself runs **on** the DGX and talks to `http://localhost:11434` directly (from `sdg_config.py`) — the tunnel is only for you to watch or poke the model from outside. Nothing binds to external interfaces.

## 4. Run order (cheap → definitive)

Run inside `tmux` so an SSH drop doesn't kill a long run (`tmux new -s sdglab`).

```bash
# A. Keyword-only smoke test — seconds, validates ingestion/cleaning/join/reporting
python sdg_lab_test.py --dry-run

# B. Small LLM probe — verifies the Ollama path end-to-end, ~1–2 min
python sdg_lab_test.py --sample 5 --no-prefilter

# C. Definitive validation run — full LLM on every module, prefilter off
python sdg_lab_test.py --no-prefilter

# D. Sensitivity analyses
python sdg_lab_test.py --no-prefilter --unit paragraph --output lab_output_para
python sdg_lab_test.py --no-prefilter --ovgu-ma-offset-fix --output lab_output_mafix
```

Why `--no-prefilter` for validation: generic SDG-4 keywords ("education", "learning", …) match ~68% of modules at module level, so with the prefilter on, most modules never reach the LLM and you would be validating the keyword list, not the model. For production batch runs, keep the prefilter on as configured.

Interrupted run? Just re-run the same command — completed LLM calls are replayed from `lab_output/llm_cache.jsonl` (keyed by dataset+CKEY+unit+model+text hash). `--no-cache` forces fresh calls.

## 5. Expected runtimes (DGX Spark, temperature 0, ~60-token outputs)

| Run | LLM calls | Estimate |
|---|---:|---|
| `--dry-run` (any size) | 0 | seconds |
| Full, module unit, `--no-prefilter` (current data) | 106 | ~4–10 min (gemma3 4B ≈ 2–3 s/call; 12B ≈ 4–6 s/call) |
| Full, paragraph unit, `--no-prefilter` (current data) | ~484 | ~20–50 min |
| Hypothetical 1000-row file, module unit, no prefilter | ~1000 | ~35 min–1.7 h |
| Same, prefilter on | ~300–350 | ~10–35 min |

First call after `ollama pull` includes model load (~10–60 s); subsequent calls are warm. Watch GPU with `nvidia-smi -l 5` in a second pane.

## 6. Retrieve results to your workstation

```bash
scp -r <user>@172.16.23.195:/opt/ragstack/sdg/lab_output ./
# open lab_output/report.html in a browser; results_section.md goes into the paper appendix
```

## 7. Reading the outputs

- `results_per_module.csv` — one row per CKEY: cleaned-text excerpt, repair count, keyword goals, LLM prediction (goals, confidences), legacy reference (labels, SI, AASHE, RKs), and agreement columns (`goals_intersection`, `pred_only`, `ref_only`, `goals_agree_exact`). This is the file to spot-check in Excel.
- `per_goal_metrics.csv` / `results_section.md` — the numbers for the paper. Remember: **method agreement, not accuracy** (the reference is itself keyword-derived).
- `report.html` — charts, self-contained, no internet needed to view.
- Anything with `method=llm-failed` in the audit file means Ollama was unreachable or returned unparseable output for that unit; such units are excluded from metrics and flagged in the log. Fix connectivity and re-run (the cache skips the successes).

## 8. Integration with the existing project

- `sdg_lab_test.py` imports `Unit`, `Result`, `classify_keyword`, `classify_llm`, `segment` from `sdg_pipeline.py` and all settings from `sdg_config.py`. Changing the model, threshold, or keyword dictionary in `sdg_config.py` changes the lab test identically — no duplicated configuration.
- The custom `sdg-analyst` Modelfile workflow (`sdg_finetune_prep.py`) composes cleanly: after `ollama create sdg-analyst -f SDG_Modelfile` and setting `MODEL_NAME = "sdg-analyst"`, re-run step C to measure whether few-shot adaptation improves agreement — the cache key includes the model name, so old and new runs never mix.
- When multi-term data arrives, drop the new spreadsheets into `data_xlsx/` (same schema, `Term` populated) — `programme_deltas.csv` and the ≥10 pp target check activate automatically.
