# RUNNING_ORDER — SDG AI Lab Test on the MacBook Pro M4
Copy-paste sequence, top to bottom. Assumes you are already in the project root (`~/sdg/`)
and the project files + `data_xlsx/` are in place. Skip any step whose ✅ check already passes.

---

## Step 0 — Verify what's in the root (10 s)

```bash
ls -1 sdg_config.py sdg_pipeline.py sdg_lab_test.py setup_macos.sh data_xlsx/
ls -1 data_xlsx/*.xlsx | wc -l        # must print 4
```

✅ All five entries listed, 4 workbooks present. If `setup_macos.sh` isn't executable yet:

```bash
chmod +x setup_macos.sh make_offline_bundle.sh
```

---

## Step 1 — One-time environment setup (2–15 min, longest part is the model pull)

Normal (network available once):

```bash
./setup_macos.sh
```

Smaller model on a busy machine:

```bash
SDG_MODEL=gemma3:4b ./setup_macos.sh
```

Air-gapped (wheelhouse + model store already copied in, see MACOS_RUNBOOK.md §3):

```bash
./setup_macos.sh --offline
```

✅ Script ends with "All checks passed." — it has already verified Ollama on
`127.0.0.1:11434`, run a warm-up inference, and executed a keyword-only dry run.

---

## Step 2 — Align the config (30 s, one-time)

`sdg_config.py` is the single source of truth. Set the model you actually pulled and a
Mac-appropriate timeout (first call includes Metal model load):

```bash
sed -i '' 's/^MODEL_NAME.*=.*/MODEL_NAME      = "gemma3:12b"/' sdg_config.py
sed -i '' 's/^OLLAMA_TIMEOUT.*=.*/OLLAMA_TIMEOUT     = 120/' sdg_config.py
grep -E '^(MODEL_NAME|OLLAMA_TIMEOUT)' sdg_config.py
```

✅ Prints `MODEL_NAME = "gemma3:12b"` and `OLLAMA_TIMEOUT = 120`.
(If you chose `gemma3:4b` in Step 1, put that name here instead.)

---

## Step 3 — Activate the environment (every new terminal session)

```bash
source venv/bin/activate
```

If Ollama isn't running yet in this session (e.g. after a reboot):

```bash
curl -s --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null \
  || (OLLAMA_MAX_LOADED_MODELS=1 nohup ollama serve >/tmp/ollama.log 2>&1 &) && sleep 2
curl -s http://127.0.0.1:11434/api/tags | head -c 120; echo
```

✅ JSON with your model list appears.

---

## Step 4 — Dry run: ingestion, cleaning, joins, reporting — no LLM (seconds)

```bash
python3 sdg_lab_test.py --dry-run
```

✅ Log shows `matched=78 / 17 / 11` in the join lines, `Loaded 106 modules`, and seven
output files under `lab_output/`. This validates everything except the model.

---

## Step 5 — LLM probe: 5 modules per dataset end-to-end (~1–3 min)

```bash
python3 sdg_lab_test.py --sample 5 --no-prefilter --output lab_output_probe
```

✅ No `llm-failed` warnings in the log; `lab_output_probe/llm_audit.jsonl` contains
`"method": "llm"` entries with JSON verdicts. If it fails → Troubleshooting table in
MACOS_RUNBOOK.md §Ollama.

---

## Step 6 — Definitive validation run (~7–15 min on 12B, ~3–6 min on 4B)

`caffeinate -i` keeps the Mac awake; `--no-prefilter` ensures the model (not the keyword
list) is what gets validated:

```bash
caffeinate -i python3 sdg_lab_test.py --no-prefilter
```

Interrupted? Just re-run the same line — finished calls replay from
`lab_output/llm_cache.jsonl` at zero cost.

✅ Final log line prints Micro P/R/F1 and mean Jaccard.

---

## Step 7 — Look at the results (1 min)

```bash
open lab_output/report.html
open lab_output/results_per_module.csv     # opens in Excel/Numbers for spot-checking
cat  lab_output/results_section.md
```

---

## Step 8 — Sensitivity runs (optional, separate output dirs)

Paragraph-level units (~484 LLM calls, 35–70 min on 12B):

```bash
caffeinate -i python3 sdg_lab_test.py --no-prefilter --unit paragraph --output lab_output_para
```

With the OVGU-MA label realignment (only after the data owner confirms the +11-row offset):

```bash
caffeinate -i python3 sdg_lab_test.py --no-prefilter --ovgu-ma-offset-fix --output lab_output_mafix
```

Keyword-prefilter-on production mode (fast, but evaluates the keyword shortcut too):

```bash
caffeinate -i python3 sdg_lab_test.py --output lab_output_prefilter
```

---

## Step 9 — Optional: custom `sdg-analyst` model, then re-validate (Modelfile workflow)

```bash
python3 sdg_finetune_prep.py extract      # → labeled_data/to_label.csv (fill in Excel)
python3 sdg_finetune_prep.py examples     # after labeling & saving as labeled.csv
python3 sdg_finetune_prep.py modelfile
ollama create sdg-analyst -f SDG_Modelfile
sed -i '' 's/^MODEL_NAME.*=.*/MODEL_NAME      = "sdg-analyst"/' sdg_config.py
caffeinate -i python3 sdg_lab_test.py --no-prefilter --output lab_output_analyst
```

The cache key includes the model name, so `gemma3:12b` and `sdg-analyst` runs never mix —
compare `lab_output/results_section.md` vs `lab_output_analyst/results_section.md` directly.

---

## Reset / re-run cheatsheet

```bash
rm -rf lab_output               # discard results AND the resume cache (fresh LLM run)
rm  lab_output/llm_cache.jsonl  # keep results, force fresh LLM calls next run
python3 sdg_lab_test.py --help  # all flags
deactivate                      # leave the venv
```

## The whole happy path in one block

```bash
chmod +x setup_macos.sh && ./setup_macos.sh
sed -i '' 's/^MODEL_NAME.*=.*/MODEL_NAME      = "gemma3:12b"/' sdg_config.py
sed -i '' 's/^OLLAMA_TIMEOUT.*=.*/OLLAMA_TIMEOUT     = 120/' sdg_config.py
source venv/bin/activate
python3 sdg_lab_test.py --dry-run
python3 sdg_lab_test.py --sample 5 --no-prefilter --output lab_output_probe
caffeinate -i python3 sdg_lab_test.py --no-prefilter
open lab_output/report.html
```
