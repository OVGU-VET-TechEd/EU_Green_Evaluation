#!/usr/bin/env python3
"""
sdg_finetune_prep.py — Adapt Gemma4 to your own syllabus data
EU Green Alliance · OVGU · UNESCO UNEVOC Center Magdeburg

Three steps, run in order:

  1. extract   → Pull paragraphs from your syllabi into a CSV for manual labeling
  2. examples  → Convert labeled CSV into structured few-shot examples
  3. modelfile → Generate an Ollama Modelfile with baked-in SDG expertise

Usage:
    python sdg_finetune_prep.py extract    # Step 1: sample paragraphs for labeling
    python sdg_finetune_prep.py examples   # Step 2: build few-shot from labeled CSV
    python sdg_finetune_prep.py modelfile  # Step 3: create Ollama Modelfile

After step 3:
    ollama create sdg-analyst -f SDG_Modelfile
    # Then update MODEL_NAME = "sdg-analyst" in sdg_config.py
"""

import csv
import json
import sys
from pathlib import Path

from sdg_config import MEASUREMENT_UNIT, PRE_DIR, POST_DIR, MODEL_NAME
from sdg_pipeline import load_file, segment

# ── Paths ─────────────────────────────────────────────────────────────────
LABEL_DIR    = Path("./labeled_data")
TO_LABEL_CSV = LABEL_DIR / "to_label.csv"       # ← YOU fill this in Excel
LABELED_CSV  = LABEL_DIR / "labeled.csv"         # ← rename when done
FEWSHOT_JSON = LABEL_DIR / "fewshot_examples.json"
MODELFILE    = Path("./SDG_Modelfile")


# ═════════════════════════════════════════════════════════════════════════════
# STEP 1 — EXTRACT paragraphs for manual labeling
# ═════════════════════════════════════════════════════════════════════════════

def extract_for_labeling(max_per_file: int = 25) -> None:
    """
    Sample paragraphs from all syllabi and write them to to_label.csv.

    You then open to_label.csv in Excel and fill in:
      is_sdg   → 1 (yes) or 0 (no)
      sdg_goals → goal numbers separated by semicolons, e.g. "4;13"  (or blank)
      notes    → optional free-text note about your labeling decision

    Aim for: ~20-30 positive (SDG) and ~20-30 negative (non-SDG) examples.
    Diversity matters more than quantity — pick from different files and sections.
    """
    LABEL_DIR.mkdir(exist_ok=True)
    rows = []

    for phase_dir in [PRE_DIR, POST_DIR]:
        for path in sorted(
            list(phase_dir.glob("*.pdf")) +
            list(phase_dir.glob("*.docx"))
        ):
            blocks = load_file(path)
            units  = segment(blocks, MEASUREMENT_UNIT, path.name)

            if not units:
                continue

            # Sample evenly across document — avoid clustering at start/end
            step    = max(1, len(units) // max_per_file)
            sampled = units[::step][:max_per_file]

            for u in sampled:
                rows.append({
                    "file":      path.name,
                    "phase":     phase_dir.name,
                    "index":     u.index,
                    "section":   u.section,
                    "text":      u.text[:600],
                    "is_sdg":    "",      # ← FILL: 1 or 0
                    "sdg_goals": "",      # ← FILL: e.g. "4;13" or ""
                    "notes":     ""       # ← optional: your reasoning
                })

    if not rows:
        print("No files found. Place syllabi in data/pre/ or data/post/")
        return

    with open(TO_LABEL_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print(f"✓ Extracted {len(rows)} paragraphs → {TO_LABEL_CSV}")
    print()
    print("Next steps:")
    print(f"  1. Open {TO_LABEL_CSV} in Excel")
    print("  2. Fill in 'is_sdg' (1 or 0) and 'sdg_goals' columns")
    print(f"  3. Save as {LABELED_CSV}")
    print("  4. Run: python sdg_finetune_prep.py examples")


# ═════════════════════════════════════════════════════════════════════════════
# STEP 2 — BUILD few-shot examples from labeled CSV
# ═════════════════════════════════════════════════════════════════════════════

def build_fewshot_examples() -> None:
    """
    Read your labeled CSV and generate structured few-shot examples.
    These will be embedded directly in the Gemma4 system prompt,
    showing it what SDG content looks like in YOUR partner syllabi.
    """
    # Accept either labeled.csv or the original to_label.csv if already filled
    src = LABELED_CSV if LABELED_CSV.exists() else TO_LABEL_CSV
    if not src.exists():
        print(f"No labeled CSV found. Run 'extract' first.")
        return

    examples = []
    skipped  = 0

    with open(src, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            raw_sdg = row.get("is_sdg", "").strip()
            if raw_sdg not in ("0", "1"):
                skipped += 1
                continue  # unlabeled row — skip

            is_sdg  = raw_sdg == "1"
            goals_raw = row.get("sdg_goals", "").strip()
            goals = [
                int(g.strip())
                for g in goals_raw.split(";")
                if g.strip().isdigit()
            ] if goals_raw else []
            note = row.get("notes", "").strip()[:80] or (
                "labeled SDG" if is_sdg else "labeled not-SDG"
            )

            examples.append({
                "text": row["text"][:400],
                "label": {
                    "is_sdg":     is_sdg,
                    "sdg_goals":  goals,
                    "confidence": 0.95,
                    "reason":     note
                }
            })

    if not examples:
        print("No labeled rows found — fill 'is_sdg' column in the CSV first.")
        return

    with open(FEWSHOT_JSON, "w", encoding="utf-8") as f:
        json.dump(examples, f, indent=2, ensure_ascii=False)

    n_pos = sum(1 for e in examples if e["label"]["is_sdg"])
    n_neg = len(examples) - n_pos
    print(f"✓ Saved {len(examples)} examples to {FEWSHOT_JSON}")
    print(f"  SDG-positive: {n_pos}  |  SDG-negative: {n_neg}")
    if skipped:
        print(f"  Skipped {skipped} unlabeled rows")
    print()
    print("Next: python sdg_finetune_prep.py modelfile")


# ═════════════════════════════════════════════════════════════════════════════
# STEP 3 — CREATE Ollama Modelfile
# ═════════════════════════════════════════════════════════════════════════════

_SYSTEM_BASE = """\
You are SDG-Analyst, a specialized assistant for the EU Green Alliance research project
at Otto-von-Guericke University Magdeburg / UNESCO UNEVOC Centre.

Your task: classify university syllabus text units for content related to the
17 UN Sustainable Development Goals (SDGs). Your output is used in an empirical
pre/post study measuring curriculum development across partner universities.

Reply ONLY with valid JSON — no markdown, no explanation outside the JSON.
Format: {{"is_sdg":true,"sdg_goals":[4,13],"confidence":0.85,"reason":"≤15 word reason"}}

Definitions:
- is_sdg: true if the unit addresses ANY SDG, explicitly or implicitly
- sdg_goals: list of goal numbers 1–17 (empty list [] if is_sdg is false)
- confidence: 0.0–1.0 reflecting your certainty
- reason: one plain sentence, max 15 words

SDG reference (abbreviated):
SDG 1=No Poverty | SDG 2=Zero Hunger | SDG 3=Good Health | SDG 4=Quality Education
SDG 5=Gender Equality | SDG 6=Clean Water | SDG 7=Affordable Energy | SDG 8=Decent Work
SDG 9=Innovation | SDG 10=Reduced Inequalities | SDG 11=Sustainable Cities
SDG 12=Responsible Consumption | SDG 13=Climate Action | SDG 14=Life Below Water
SDG 15=Life on Land | SDG 16=Peace & Justice | SDG 17=Partnerships

TVET/higher education signals that indicate SDG content:
- Learning outcomes referencing sustainability, global challenges, ethical responsibility
- Curriculum content on energy transition, circular economy, digital equity, climate
- Assessment tasks linked to real-world sustainability problems
- Module goals addressing social justice, inclusion, health systems, governance
"""


def make_modelfile(max_examples: int = 20) -> None:
    """
    Generate an Ollama Modelfile that bakes your labeled examples into the model.

    After running this:
        ollama create sdg-analyst -f SDG_Modelfile
        # Update sdg_config.py: MODEL_NAME = "sdg-analyst"
        python sdg_pipeline.py
    """
    system_content = _SYSTEM_BASE

    # Inject few-shot examples if available
    if FEWSHOT_JSON.exists():
        with open(FEWSHOT_JSON, encoding="utf-8") as f:
            examples = json.load(f)[:max_examples]

        if examples:
            system_content += "\nLabeled examples from partner syllabi:\n"
            pos = [e for e in examples if e["label"]["is_sdg"]]
            neg = [e for e in examples if not e["label"]["is_sdg"]]

            # Interleave positive and negative for balanced exposure
            balanced = []
            for p, n in zip(pos, neg):
                balanced.extend([p, n])
            remaining = pos[len(neg):] + neg[len(pos):]
            balanced.extend(remaining)

            for ex in balanced[:max_examples]:
                label = "SDG-RELATED" if ex["label"]["is_sdg"] else "NOT-SDG"
                system_content += (
                    f"\nExample ({label}):\n"
                    f"Text: {ex['text'][:300]}\n"
                    f"JSON: {json.dumps(ex['label'], ensure_ascii=False)}\n"
                )
        print(f"  Including {min(len(examples), max_examples)} labeled examples")
    else:
        print("  No labeled examples found — creating base Modelfile without examples")
        print("  (Run 'extract' then 'examples' to add domain-specific training)")

    # Escape curly braces in system content for Modelfile format
    # (Ollama Modelfile uses {{ and }} for literal braces)
    system_escaped = system_content.replace("{", "{{").replace("}", "}}")
    # But keep our actual JSON example braces — they've already been included as strings

    modelfile_text = f'''FROM {MODEL_NAME}

SYSTEM """
{system_content.strip()}
"""

PARAMETER temperature 0
PARAMETER num_ctx 4096
PARAMETER num_predict 256
'''

    MODELFILE.write_text(modelfile_text, encoding="utf-8")

    print(f"\n✓ Modelfile written to: {MODELFILE}")
    print()
    print("Create your custom Ollama model:")
    print(f"    ollama create sdg-analyst -f {MODELFILE}")
    print()
    print("Test it:")
    print('    ollama run sdg-analyst "Classify: Students analyze renewable energy policies."')
    print()
    print("Then update sdg_config.py:")
    print('    MODEL_NAME = "sdg-analyst"')
    print()
    print("Run the full pipeline:")
    print("    python sdg_pipeline.py")


# ═════════════════════════════════════════════════════════════════════════════
# CLI
# ═════════════════════════════════════════════════════════════════════════════

COMMANDS = {
    "extract":   (extract_for_labeling,   "Sample paragraphs from syllabi for manual labeling"),
    "examples":  (build_fewshot_examples, "Build few-shot examples from labeled CSV"),
    "modelfile": (make_modelfile,         "Generate Ollama Modelfile with SDG expertise"),
}

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd not in COMMANDS:
        print(__doc__)
        print("\nAvailable commands:")
        for k, (_, desc) in COMMANDS.items():
            print(f"  {k:<12} {desc}")
        sys.exit(0 if cmd == "" else 1)

    fn, _ = COMMANDS[cmd]
    fn()
