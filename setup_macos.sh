#!/usr/bin/env bash
# setup_macos.sh — AI Lab Test environment on Apple Silicon (MacBook Pro M4, 24 GB)
# EU Green Alliance · OVGU · UNESCO UNEVOC Centre Magdeburg
#
# Sets up and verifies the full offline stack:
#   Ollama (Metal-accelerated) + Python venv + the SDG lab-test harness.
#
# Usage:
#   ./setup_macos.sh                 # normal setup (uses network once if wheels/model missing)
#   ./setup_macos.sh --offline      # air-gapped: install ONLY from ./wheelhouse and
#                                    # already-imported Ollama models (no network at all)
#
# Prepare the offline bundle beforehand with make_offline_bundle.sh (see MACOS_RUNBOOK.md).

set -euo pipefail

OFFLINE=0
[[ "${1:-}" == "--offline" ]] && OFFLINE=1

MODEL="${SDG_MODEL:-gemma3:12b}"     # override: SDG_MODEL=gemma3:4b ./setup_macos.sh
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWARN\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mFAIL\033[0m %s\n' "$*"; exit 1; }

# ── 0. Platform sanity ────────────────────────────────────────────────────
[[ "$(uname -s)" == "Darwin" ]] || die "This script is for macOS."
[[ "$(uname -m)" == "arm64"  ]] || die "Expected Apple Silicon (arm64), got $(uname -m)."
MEM_GB=$(( $(sysctl -n hw.memsize) / 1024 / 1024 / 1024 ))
say "Apple Silicon detected, ${MEM_GB} GB unified memory."
if (( MEM_GB < 24 )) && [[ "$MODEL" == *12b* ]]; then
  warn "<24 GB RAM: consider SDG_MODEL=gemma3:4b (see sizing table in MACOS_RUNBOOK.md)."
fi

# ── 1. Required files present ─────────────────────────────────────────────
for f in sdg_config.py sdg_pipeline.py sdg_lab_test.py; do
  [[ -f "$f" ]] || die "Missing $f in $ROOT — copy the project files here first."
done
mkdir -p data_xlsx
N_XLSX=$(ls data_xlsx/*.xlsx 2>/dev/null | wc -l | tr -d ' ')
if (( N_XLSX < 4 )); then
  warn "data_xlsx/ contains $N_XLSX of 4 expected .xlsx files — copy them before running."
fi

# ── 2. Python venv + dependencies ─────────────────────────────────────────
command -v python3 >/dev/null || die "python3 not found. Install Xcode CLT: xcode-select --install"
PYV=$(python3 -c 'import sys;print(f"{sys.version_info.major}.{sys.version_info.minor}")')
say "python3 $PYV"
[[ -d venv ]] || python3 -m venv venv
# shellcheck disable=SC1091
source venv/bin/activate

PKGS=(pymupdf python-docx requests pandas openpyxl)
if (( OFFLINE )); then
  [[ -d wheelhouse ]] || die "--offline set but ./wheelhouse missing (run make_offline_bundle.sh on a connected Mac)."
  say "Installing from local wheelhouse (no network)…"
  pip install --no-index --find-links ./wheelhouse --upgrade pip "${PKGS[@]}"
else
  say "Installing Python packages (arm64 wheels)…"
  pip install --upgrade pip -q
  pip install -q "${PKGS[@]}"
fi
python3 -c "import fitz, docx, requests, pandas, openpyxl; print('   python deps OK')"

# ── 3. Ollama ─────────────────────────────────────────────────────────────
if ! command -v ollama >/dev/null; then
  if (( OFFLINE )); then
    die "ollama not installed. Offline path: copy Ollama.app (or the ollama binary) from another Mac — see MACOS_RUNBOOK.md §3."
  fi
  if command -v brew >/dev/null; then
    say "Installing Ollama via Homebrew…"
    brew install ollama
  else
    die "Install Ollama first: https://ollama.com/download/mac (drag Ollama.app to /Applications), then re-run."
  fi
fi

# Start the server if it is not already answering; keep it bound to localhost (default).
if ! curl -s --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null; then
  say "Starting ollama serve in the background…"
  (OLLAMA_MAX_LOADED_MODELS=1 nohup ollama serve >/tmp/ollama.log 2>&1 &)
  for _ in $(seq 1 20); do
    sleep 0.5
    curl -s --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null && break
  done
fi
curl -s --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null \
  || die "Ollama API not reachable on 127.0.0.1:11434 (see /tmp/ollama.log)."
say "Ollama API up on 127.0.0.1:11434 (localhost only)."

# ── 4. Model availability ────────────────────────────────────────────────
if ollama list | awk '{print $1}' | grep -qx "$MODEL"; then
  say "Model $MODEL already present."
else
  if (( OFFLINE )); then
    die "Model $MODEL not found locally. Import it offline first (rsync of ~/.ollama/models from the DGX or another machine — MACOS_RUNBOOK.md §4), then re-run."
  fi
  say "Pulling $MODEL (one-time download)…"
  ollama pull "$MODEL"
fi

# ── 5. Config alignment ───────────────────────────────────────────────────
CFG_MODEL=$(python3 -c "import sdg_config;print(sdg_config.MODEL_NAME)")
CFG_TMO=$(python3 -c "import sdg_config;print(sdg_config.OLLAMA_TIMEOUT)")
[[ "$CFG_MODEL" == "$MODEL" ]] || warn "sdg_config.MODEL_NAME='$CFG_MODEL' ≠ '$MODEL' — edit sdg_config.py (single source of truth)."
(( CFG_TMO >= 120 )) || warn "sdg_config.OLLAMA_TIMEOUT=$CFG_TMO — set 120 on macOS (first call includes Metal model load)."

# ── 6. Smoke tests ────────────────────────────────────────────────────────
say "Warm-up inference (loads the model into unified memory)…"
T0=$(date +%s)
RESP=$(curl -s http://127.0.0.1:11434/api/generate -d "{
  \"model\":\"$MODEL\",\"stream\":false,
  \"prompt\":\"Reply with JSON only: {\\\"ok\\\":true}\",
  \"options\":{\"temperature\":0,\"num_predict\":16}}" | head -c 400)
T1=$(date +%s)
echo "$RESP" | grep -q '"response"' || die "Model generation failed: $RESP"
say "Warm-up OK ($((T1-T0)) s incl. model load)."

say "Harness dry-run (keyword-only, no LLM)…"
python3 sdg_lab_test.py --dry-run --output lab_output_smoke >/dev/null
say "Dry-run OK → lab_output_smoke/"

say "All checks passed. Next (see MACOS_RUNBOOK.md):"
echo "    source venv/bin/activate"
echo "    python3 sdg_lab_test.py --sample 5 --no-prefilter     # ~1–3 min probe"
echo "    caffeinate -i python3 sdg_lab_test.py --no-prefilter  # definitive run"
