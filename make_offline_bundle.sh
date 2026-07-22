#!/usr/bin/env bash
# make_offline_bundle.sh — prepare everything needed to install the AI Lab Test
# on an AIR-GAPPED Apple Silicon Mac. Run this ONCE on any Mac (or Linux box)
# that has internet, then carry the resulting folder over on a USB drive.
#
#   ./make_offline_bundle.sh [model]        # default model: gemma3:12b
#
# Produces ./offline_bundle/ containing:
#   wheelhouse/        macOS-arm64 Python wheels for all dependencies
#   ollama_models/     the Ollama model store for the chosen model (GGUF blobs
#                      are platform-independent — the same files run on the
#                      DGX (Linux/aarch64) and on macOS/arm64)
#   (you add manually: Ollama.app or the ollama binary, + the project files)

set -euo pipefail
MODEL="${1:-gemma3:12b}"
# IMPORTANT: wheels are ABI-specific. Set PYVER to the Python minor version on
# the TARGET Mac (check there with: python3 -V). Default 3.12; e.g.:
#   PYVER=313 ./make_offline_bundle.sh gemma3:12b
PYVER="${PYVER:-312}"
OUT="./offline_bundle"
mkdir -p "$OUT/wheelhouse"

echo "==> Downloading macOS arm64 wheels for CPython 3.${PYVER#3}…"
# --platform/--only-binary lets this work even when run on Linux (verified).
python3 -m pip download \
  --platform macosx_11_0_arm64 --only-binary=:all: \
  --python-version "$PYVER" \
  -d "$OUT/wheelhouse" \
  pip pymupdf python-docx requests pandas openpyxl

echo "==> Pulling $MODEL into the local Ollama store…"
command -v ollama >/dev/null || { echo "ollama required on this machine"; exit 1; }
ollama pull "$MODEL"

echo "==> Copying model blobs…"
# Default store locations: macOS ~/.ollama/models, Linux /usr/share/ollama/.ollama/models
SRC="${OLLAMA_MODELS:-$HOME/.ollama/models}"
[[ -d "$SRC" ]] || SRC="/usr/share/ollama/.ollama/models"
[[ -d "$SRC" ]] || { echo "Ollama model store not found"; exit 1; }
rsync -a "$SRC/" "$OUT/ollama_models/"

echo "==> Done. Bundle at $OUT/"
echo "    On the target Mac:"
echo "      1. Install Ollama.app (copy it into the bundle yourself from ollama.com/download/mac)"
echo "      2. rsync -a $OUT/ollama_models/ ~/.ollama/models/"
echo "      3. Copy project files + data_xlsx/ + $OUT/wheelhouse into the project folder"
echo "      4. ./setup_macos.sh --offline"
