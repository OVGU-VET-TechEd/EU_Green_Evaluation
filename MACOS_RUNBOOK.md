# MACOS_RUNBOOK — AI Lab Test on a MacBook Pro M4 (24 GB unified memory)
SDG Syllabus Analyzer validation harness · EU Green Alliance · OVGU · UNESCO UNEVOC Centre Magdeburg

`sdg_lab_test.py`, `sdg_pipeline.py` and `sdg_config.py` run **unmodified** on macOS — the harness is pure Python + a localhost HTTP call. What changes relative to the DGX Spark is the runtime layer: Ollama uses **Metal** (GPU) instead of CUDA, there is **no SSH tunnel** (everything is already local), and the model must be sized for **24 GB unified memory shared between macOS, the GPU and your apps**. One correction to keep expectations honest: Ollama/llama.cpp runs on the M4's **GPU via Metal, not on the Neural Engine** — the ANE ("Neurocore") is only used by CoreML/MLX-based runtimes, and staying on Ollama keeps 100% API compatibility with your existing pipeline code, which is worth far more here than the ANE would be.

## 1. Model sizing for 24 GB unified memory — the actual "data size restriction"

macOS caps how much unified memory the GPU may wire by default (~65–75% of RAM → **~16–18 GB GPU-usable on a 24 GB machine**). The model weights *plus* the KV cache for the context window must fit inside that, alongside macOS itself (~4–6 GB). Practical guidance for this classification task (short prompts ≤ 1 500 chars, `num_ctx` 4096, ~60-token JSON outputs):

| Model (Ollama tag) | Disk/RAM (Q4) | Fits 24 GB? | Verdict for this task |
|---|---:|---|---|
| `gemma3:12b` | ~8.1 GB | ✅ comfortably | **Recommended.** Best quality/speed balance; leaves ~8 GB headroom |
| `gemma3:4b` | ~3.3 GB | ✅ trivially | Fallback if you work with other heavy apps open; noticeably weaker on implicit SDG framing |
| `mistral:7b` | ~4.4 GB | ✅ | Solid alternative; slightly worse JSON discipline than gemma3 |
| `deepseek-r1:14b` | ~9 GB | ✅ (tight) | Works, but reasoning tokens make each call 3–10× slower for no gain on short structured classification |
| `deepseek-r1:32b` | ~20 GB | ❌ | Exceeds the GPU wired limit → partial CPU offload or OOM. **Do not use on this machine** |

Memory-related restrictions to respect:

- **One model loaded at a time**: `export OLLAMA_MAX_LOADED_MODELS=1` (the setup script sets this). Loading a second model on 24 GB evicts or swaps.
- **Keep `num_ctx` modest.** The Modelfile from `sdg_finetune_prep.py` already sets 4096 — correct here. Don't raise it "for safety": KV cache grows linearly with context and eats the headroom.
- **Close memory-heavy apps** (browsers with many tabs, Docker) for the 12B runs; watch pressure in Activity Monitor → Memory (yellow/red = drop to `gemma3:4b`).
- Only if you must squeeze a larger model temporarily (not needed for this study), the GPU wired limit can be raised until reboot: `sudo sysctl iogpu.wired_limit_mb=20480`. Not recommended as a default.
- **Input-data side is a non-issue**: the four workbooks total < 350 KB; pandas load is trivial. The harness truncates each prompt to 1 500 chars per unit (inherited from `sdg_pipeline.py`), so no unit can blow up the context.

## 2. Standard setup (network available once, offline forever after)

Everything is a one-time download; after step 4 the machine can go fully offline permanently — Ollama performs no phone-home at inference time and the harness makes no network calls beyond `127.0.0.1`.

```bash
mkdir -p ~/sdg && cd ~/sdg
# copy in: sdg_config.py sdg_pipeline.py sdg_lab_test.py requirements.txt setup_macos.sh
mkdir -p data_xlsx    # copy the four .xlsx files here (same names as on the DGX)

chmod +x setup_macos.sh
./setup_macos.sh                      # installs venv+wheels, checks/starts Ollama,
                                      # pulls gemma3:12b, warm-up call, dry-run
# smaller model instead:
SDG_MODEL=gemma3:4b ./setup_macos.sh
```

Then edit `sdg_config.py` (single source of truth — do not fork):

```python
MODEL_NAME     = "gemma3:12b"   # what you actually pulled
OLLAMA_TIMEOUT = 120            # first call includes Metal model load (10–40 s)
```

## 3. Fully offline / air-gapped setup

If the MacBook must never touch the network, prepare a bundle on any connected machine (Mac **or** Linux — the wheel download is cross-platform; verified). Wheels are ABI-specific, so first check the Python version on the target MacBook (`python3 -V`, needs ≥ 3.9, recommended ≥ 3.11) and pass it:

```bash
PYVER=312 ./make_offline_bundle.sh gemma3:12b   # → offline_bundle/{wheelhouse, ollama_models}
```

Carry `offline_bundle/`, `Ollama.app` (downloaded once from ollama.com/download/mac on the connected machine) and the project files over by USB, then on the MacBook:

```bash
cp -R /Volumes/USB/Ollama.app /Applications/ && open /Applications/Ollama.app   # or copy just the CLI binary
rsync -a /Volumes/USB/offline_bundle/ollama_models/ ~/.ollama/models/
cd ~/sdg && ./setup_macos.sh --offline
```

Two facts make this clean: **Ollama model blobs (GGUF) are platform-independent** — the exact files pulled on the DGX (Linux/aarch64, store at `/usr/share/ollama/.ollama/models` or `~/.ollama/models`) run unchanged on macOS/arm64, so you can also just `rsync` the store from the DGX over your existing SSH connection instead of using a bundle machine:

```bash
rsync -a <user>@172.16.23.195:~/.ollama/models/ ~/.ollama/models/
```

And the Python wheelhouse is fetched with `--platform macosx_11_0_arm64 --only-binary=:all:`, so it can even be built on the DGX or any Linux box. Verify air-gap compliance any time: the only sockets the run opens are to `127.0.0.1:11434` (`lsof -i -P | grep -E 'ollama|python'`).

## 4. Running the lab test on the M4

Identical commands to the DGX; use `caffeinate` instead of `tmux` so the Mac doesn't sleep mid-run:

```bash
cd ~/sdg && source venv/bin/activate

python3 sdg_lab_test.py --dry-run                                  # seconds
python3 sdg_lab_test.py --sample 5 --no-prefilter                  # ~1–3 min probe
caffeinate -i python3 sdg_lab_test.py --no-prefilter               # definitive run
caffeinate -i python3 sdg_lab_test.py --no-prefilter --unit paragraph --output lab_output_para
open lab_output/report.html
```

The resume cache (`lab_output/llm_cache.jsonl`) works exactly as on the DGX — if the laptop sleeps or the run is interrupted, re-running the same command replays finished calls for free. Cache keys include the model name, so DGX results (gemma3 on CUDA) and Mac results never mix; note that even with temperature 0, **Metal and CUDA builds are not guaranteed bit-identical**, so treat the M4 as a separate classifier instance and don't merge its outputs with DGX outputs in one reported result — the runs are cheap enough to keep separate.

## 5. Expected runtimes (M4, Metal, temperature 0, warm model)

| Run | LLM calls | gemma3:4b | gemma3:12b |
|---|---:|---|---|
| `--dry-run` | 0 | seconds | seconds |
| Full, module unit, `--no-prefilter` (current 106 modules) | 106 | ~3–6 min | ~7–15 min |
| Full, paragraph unit, `--no-prefilter` | ~484 | ~15–30 min | ~35–70 min |
| Hypothetical 1000-row corpus, module unit | ~1000 | ~30–60 min | ~1–2.5 h |

Add 10–40 s once for the initial model load. Roughly, expect the M4 at ~0.5–1× the DGX Spark's per-call speed for these short generations — completely workable for this corpus size. If the fan spins up and throttling worries you on the 1000-row scenario, `gemma3:4b` with a spot-check against `12b` on a 50-module `--sample` is a defensible compromise.

## 6. DGX ↔ MacBook: what maps to what

| Concern | DGX Spark | MacBook Pro M4 |
|---|---|---|
| Acceleration | CUDA | Metal GPU (not the Neural Engine) |
| Access model | SSH + local port forward | everything already on `127.0.0.1` — no tunnel |
| Ollama binding | `127.0.0.1:11434` | identical (default) — never expose it |
| Model store | `/usr/share/ollama/.ollama/models` (or `~/.ollama`) | `~/.ollama/models` — blobs interchangeable |
| Keep-alive during runs | `tmux` | `caffeinate -i` |
| Max sensible model | up to ~32B q4 | **≤ ~12–14B q4** (24 GB unified) |
| Everything else | `sdg_config.py`, `sdg_pipeline.py`, `sdg_lab_test.py`, outputs, cache | byte-identical |
