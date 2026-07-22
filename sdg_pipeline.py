#!/usr/bin/env python3
"""
sdg_pipeline.py — SDG Syllabus Content Analyzer
EU Green Alliance · OVGU · UNESCO UNEVOC Center Magdeburg

Reads pre/post syllabi (PDF or DOCX), classifies each text unit for
SDG content using Ollama/Gemma4, and outputs a pre/post comparison CSV.

Directory layout expected:
    data/
      pre/   ← syllabi BEFORE curriculum revision  (.pdf or .docx)
      post/  ← syllabi AFTER curriculum revision   (same filenames)
    sdg_output/   ← created automatically

Usage:
    python sdg_pipeline.py                   # default: paragraph-level LLM
    python sdg_pipeline.py --unit sentence   # sentence-level
    python sdg_pipeline.py --unit section    # section-level
    python sdg_pipeline.py --dry-run         # keyword filter only, no LLM
    python sdg_pipeline.py --post-only       # analyze post/ folder alone

Requirements:
    pip install pymupdf python-docx requests
"""

import argparse
import csv
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ── Dependency check ──────────────────────────────────────────────────────
_missing = []
try:
    import fitz          # PyMuPDF
except ImportError:
    _missing.append("pymupdf")
try:
    from docx import Document as DocxDoc
except ImportError:
    _missing.append("python-docx")

if _missing:
    print(f"Missing packages: pip install {' '.join(_missing)}")
    sys.exit(1)

import requests

from sdg_config import (
    ALL_SDG_KEYWORDS, CONFIDENCE_THRESHOLD, MEASUREMENT_UNIT,
    MIN_UNIT_LENGTH, MODEL_NAME, OLLAMA_BASE_URL, OLLAMA_TEMPERATURE,
    OLLAMA_TIMEOUT, PRE_DIR, POST_DIR, OUTPUT_DIR, SDG_KEYWORDS,
    USE_KEYWORD_PREFILTER, PREFILTER_CONFIDENCE
)

# ── Logging ───────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger(__name__)


# ═════════════════════════════════════════════════════════════════════════════
# DATA STRUCTURES
# ═════════════════════════════════════════════════════════════════════════════

@dataclass
class Unit:
    """One measurable unit of text (sentence, paragraph, or section)."""
    text:    str
    index:   int
    source:  str        # filename
    section: str = ""   # nearest heading / section title
    kind:    str = ""   # sentence | paragraph | section


@dataclass
class Result:
    """A classified Unit with LLM or keyword output."""
    text:       str
    index:      int
    source:     str
    section:    str
    kind:       str
    is_sdg:     bool        = False
    sdg_goals:  list[int]   = field(default_factory=list)
    confidence: float       = 0.0
    method:     str         = ""   # keyword | llm | llm-failed | dry-run
    reason:     str         = ""


@dataclass
class Score:
    """Aggregated SDG score for a single syllabus file."""
    filename:  str
    total:     int
    sdg_count: int
    pct:       float              # SDG% = sdg_count / total * 100
    goals:     dict[int, int]     = field(default_factory=dict)
    results:   list[Result]       = field(default_factory=list)


# ═════════════════════════════════════════════════════════════════════════════
# B — BUILD CORPUS: TEXT EXTRACTION
# ═════════════════════════════════════════════════════════════════════════════

def _extract_pdf(path: Path) -> list[tuple[str, str]]:
    """
    Return (text_block, section_title) tuples from a PDF.
    Uses PyMuPDF block-level extraction with heuristic heading detection.
    """
    blocks: list[tuple[str, str]] = []
    section = "Preamble"
    doc = fitz.open(str(path))

    for page in doc:
        for b in page.get_text("blocks", sort=True):
            # b: (x0, y0, x1, y1, text, block_no, block_type)
            if b[6] != 0:           # skip image blocks
                continue
            text = b[4].strip()
            if not text:
                continue
            lines = [l.strip() for l in text.split("\n") if l.strip()]
            # Heuristic: short single-line uppercase-starting text = heading
            if len(lines) == 1 and len(text) < 100 and text[0].isupper():
                section = text
            else:
                blocks.append((text, section))
    doc.close()
    return blocks


def _extract_docx(path: Path) -> list[tuple[str, str]]:
    """
    Return (paragraph_text, section_title) tuples from a DOCX.
    Uses python-docx paragraph styles to detect headings.
    """
    doc = DocxDoc(str(path))
    blocks: list[tuple[str, str]] = []
    section = "Preamble"
    buf: list[str] = []

    def flush():
        if buf:
            blocks.append(("\n".join(buf), section))
            buf.clear()

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            flush()
            continue
        style = para.style.name.lower()
        if "heading" in style or style == "title":
            flush()
            section = text
        else:
            buf.append(text)

    flush()
    return blocks


def load_file(path: Path) -> list[tuple[str, str]]:
    """Route to the correct extractor based on file extension."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix in (".docx", ".doc"):
        return _extract_docx(path)
    log.warning(f"Skipping unsupported format: {path.name}")
    return []


# ═════════════════════════════════════════════════════════════════════════════
# B — BUILD CORPUS: SEGMENTATION
# ═════════════════════════════════════════════════════════════════════════════

def _split_sentences(text: str) -> list[str]:
    """
    Simple sentence splitter — no NLTK dependency.
    Splits on . ! ? followed by whitespace and an uppercase letter.
    """
    return [
        s.strip()
        for s in re.split(r'(?<=[.!?])\s+(?=[A-ZÜÄÖА-Я])', text)
        if s.strip()
    ]


def segment(
    blocks: list[tuple[str, str]],
    kind: str,
    source: str
) -> list[Unit]:
    """
    Convert raw text blocks into Unit objects for classification.

    kind: "sentence" | "paragraph" | "section"
    """
    units: list[Unit] = []
    idx = 0

    if kind == "section":
        # Aggregate all blocks under the same section heading
        sections: dict[str, list[str]] = {}
        for text, sec in blocks:
            sections.setdefault(sec, []).append(text)
        for sec, texts in sections.items():
            combined = " ".join(texts).strip()
            if len(combined) >= MIN_UNIT_LENGTH:
                units.append(Unit(combined, idx, source, sec, "section"))
                idx += 1

    elif kind == "paragraph":
        for text, sec in blocks:
            # Split on two or more newlines for sub-paragraphs
            paras = [p.strip() for p in re.split(r'\n{2,}', text) if p.strip()]
            if not paras:
                paras = [text.strip()]
            for para in paras:
                if len(para) >= MIN_UNIT_LENGTH:
                    units.append(Unit(para, idx, source, sec, "paragraph"))
                    idx += 1

    elif kind == "sentence":
        for text, sec in blocks:
            for sent in _split_sentences(text):
                if len(sent) >= MIN_UNIT_LENGTH:
                    units.append(Unit(sent, idx, source, sec, "sentence"))
                    idx += 1

    return units


# ═════════════════════════════════════════════════════════════════════════════
# M — MAP SDG CONTENT: CLASSIFICATION
# ═════════════════════════════════════════════════════════════════════════════

def classify_keyword(unit: Unit) -> Optional[Result]:
    """
    Fast path: check for SDG keyword matches.
    Returns a Result if found; returns None if the LLM should decide.
    """
    text_lower = unit.text.lower()
    matched_goals: list[int] = []
    matched_terms: list[str] = []

    for goal, keywords in SDG_KEYWORDS.items():
        for kw in keywords:
            if kw in text_lower:
                if goal not in matched_goals:
                    matched_goals.append(goal)
                matched_terms.append(kw)
                break   # one match per goal is enough

    if matched_terms:
        specific_goals = [g for g in matched_goals if g != 0]
        return Result(
            text=unit.text, index=unit.index, source=unit.source,
            section=unit.section, kind=unit.kind,
            is_sdg=True,
            sdg_goals=specific_goals,
            confidence=PREFILTER_CONFIDENCE,
            method="keyword",
            reason=f"Matched: {', '.join(matched_terms[:3])}"
        )
    return None


# LLM system prompt — keep this stable across runs for reproducibility
_LLM_SYSTEM = (
    "You are an expert analyst for the 17 UN Sustainable Development Goals (SDGs).\n"
    "Classify text units from university syllabi for SDG content.\n\n"
    "Reply ONLY with valid JSON — no preamble, no markdown fences.\n"
    'Format: {"is_sdg":true,"sdg_goals":[4,13],"confidence":0.85,"reason":"max 15 words"}\n\n'
    "Rules:\n"
    "- is_sdg: true if ANY SDG is addressed, even implicitly\n"
    "- sdg_goals: list of SDG numbers 1–17 (empty list if none)\n"
    "- confidence: 0.0 to 1.0 — your certainty\n"
    "- reason: one sentence, max 15 words\n\n"
    "TVET-specific signals that count as SDG content:\n"
    "- Learning outcomes on sustainability, ethical responsibility, global challenges\n"
    "- Curriculum on energy transition, circular economy, digital equity\n"
    "- Assessments linked to real-world SDG problems"
)


def classify_llm(unit: Unit, retries: int = 2) -> Result:
    """
    Classify a unit using Ollama/Gemma4.
    Falls back gracefully if the API is unavailable.
    """
    prompt = (
        f"University syllabus text unit to classify:\n\n"
        f"{unit.text[:1500]}\n\n"
        f"Respond with JSON only."
    )

    for attempt in range(retries + 1):
        try:
            resp = requests.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json={
                    "model": MODEL_NAME,
                    "prompt": prompt,
                    "system": _LLM_SYSTEM,
                    "stream": False,
                    "options": {"temperature": OLLAMA_TEMPERATURE}
                },
                timeout=OLLAMA_TIMEOUT
            )
            resp.raise_for_status()
            raw = resp.json().get("response", "").strip()

            # Strip markdown code fences if the model adds them
            clean = re.sub(r"```(?:json)?|```", "", raw).strip()
            d = json.loads(clean)

            return Result(
                text=unit.text, index=unit.index, source=unit.source,
                section=unit.section, kind=unit.kind,
                is_sdg=bool(d.get("is_sdg", False)),
                sdg_goals=[int(g) for g in d.get("sdg_goals", []) if str(g).isdigit()],
                confidence=float(d.get("confidence", 0.5)),
                method="llm",
                reason=d.get("reason", "")[:120]
            )

        except (requests.RequestException, json.JSONDecodeError, KeyError, ValueError) as e:
            if attempt < retries:
                log.warning(f"  LLM retry {attempt + 1}/{retries}: {e}")
                time.sleep(1.5)
            else:
                log.error(f"  LLM failed after {retries + 1} attempts: {e}")
                return Result(
                    text=unit.text, index=unit.index, source=unit.source,
                    section=unit.section, kind=unit.kind,
                    method="llm-failed", reason=str(e)[:80]
                )


def run_classification(units: list[Unit], dry_run: bool = False) -> list[Result]:
    """
    Classify all units. Uses keyword pre-filter where enabled.
    dry_run=True skips LLM — useful for testing the pipeline end-to-end.
    """
    results: list[Result] = []
    kw_count = llm_count = 0

    for i, unit in enumerate(units):
        if i > 0 and i % 30 == 0:
            log.info(f"  Progress: {i}/{len(units)} "
                     f"(keyword={kw_count}, llm={llm_count})")

        # Fast path: keyword pre-filter
        if USE_KEYWORD_PREFILTER:
            kw_result = classify_keyword(unit)
            if kw_result:
                results.append(kw_result)
                kw_count += 1
                continue

        # Slow path: LLM
        if dry_run:
            results.append(Result(
                text=unit.text, index=unit.index, source=unit.source,
                section=unit.section, kind=unit.kind,
                method="dry-run", reason="LLM skipped"
            ))
        else:
            results.append(classify_llm(unit))
            llm_count += 1

    log.info(f"  Classification done: keyword={kw_count} llm={llm_count} "
             f"total={len(results)}")
    return results


# ═════════════════════════════════════════════════════════════════════════════
# A — ANALYZE DELTA: SCORING
# ═════════════════════════════════════════════════════════════════════════════

def compute_score(filename: str, results: list[Result]) -> Score:
    """
    Compute SDG% for a syllabus.
    Only units meeting CONFIDENCE_THRESHOLD count toward the score.
    """
    above = [r for r in results if r.is_sdg and r.confidence >= CONFIDENCE_THRESHOLD]

    goal_counts: dict[int, int] = {}
    for r in above:
        for g in r.sdg_goals:
            goal_counts[g] = goal_counts.get(g, 0) + 1

    n = len(results)
    return Score(
        filename=filename,
        total=n,
        sdg_count=len(above),
        pct=round(len(above) / n * 100, 2) if n > 0 else 0.0,
        goals=dict(sorted(goal_counts.items())),
        results=results
    )


# ═════════════════════════════════════════════════════════════════════════════
# D — DELIVER: REPORTING
# ═════════════════════════════════════════════════════════════════════════════

def write_units_csv(scores: list[Score], path: Path, phase: str) -> None:
    """
    Unit-level detail CSV — the primary evidence file for manual validation.
    Open in Excel to spot-check LLM decisions.
    """
    fields = [
        "phase", "filename", "unit_index", "unit_type", "section_title",
        "is_sdg", "sdg_goals", "confidence", "method", "reason",
        "text_excerpt"
    ]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig = Excel-safe BOM
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for sc in scores:
            for r in sc.results:
                w.writerow({
                    "phase":        phase,
                    "filename":     sc.filename,
                    "unit_index":   r.index,
                    "unit_type":    r.kind,
                    "section_title": r.section,
                    "is_sdg":       1 if r.is_sdg else 0,
                    "sdg_goals":    ";".join(str(g) for g in r.sdg_goals),
                    "confidence":   round(r.confidence, 3),
                    "method":       r.method,
                    "reason":       r.reason,
                    "text_excerpt": r.text[:250].replace("\n", " ")
                })


def write_summary_csv(
    pre: dict[str, Score],
    post: dict[str, Score],
    path: Path
) -> None:
    """
    Syllabus-level comparison CSV — one row per syllabus.
    Primary output for the EU Green Alliance reporting.
    """
    fields = [
        "filename",
        "pre_units", "pre_sdg_units", "pre_sdg_pct",
        "post_units", "post_sdg_units", "post_sdg_pct",
        "delta_pp", "delta_relative_pct",
        "meets_10pp_target", "note"
    ]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for name in sorted(set(pre) | set(post)):
            p = pre.get(name)
            q = post.get(name)
            if p and q:
                dpp  = round(q.pct - p.pct, 2)
                drel = round(
                    (q.pct - p.pct) / p.pct * 100
                    if p.pct > 0 else 0.0,
                    2
                )
                w.writerow({
                    "filename":          name,
                    "pre_units":         p.total,
                    "pre_sdg_units":     p.sdg_count,
                    "pre_sdg_pct":       p.pct,
                    "post_units":        q.total,
                    "post_sdg_units":    q.sdg_count,
                    "post_sdg_pct":      q.pct,
                    "delta_pp":          dpp,
                    "delta_relative_pct": drel,
                    "meets_10pp_target": "YES" if dpp >= 10.0 else "NO",
                    "note": ""
                })
            elif p:
                w.writerow({"filename": name, "pre_units": p.total,
                            "pre_sdg_units": p.sdg_count, "pre_sdg_pct": p.pct,
                            "post_units": "—", "post_sdg_units": "—", "post_sdg_pct": "—",
                            "delta_pp": "—", "delta_relative_pct": "—",
                            "meets_10pp_target": "N/A", "note": "missing post file"})
            else:
                w.writerow({"filename": name, "pre_units": "—",
                            "pre_sdg_units": "—", "pre_sdg_pct": "—",
                            "post_units": q.total, "post_sdg_units": q.sdg_count,
                            "post_sdg_pct": q.pct,
                            "delta_pp": "—", "delta_relative_pct": "—",
                            "meets_10pp_target": "N/A", "note": "missing pre file"})


def print_summary(pre: dict[str, Score], post: dict[str, Score]) -> None:
    """Print a formatted comparison table to the console."""
    print("\n" + "═" * 70)
    print(f"  {'SYLLABUS':<34} {'PRE%':>6} {'POST%':>6} {'Δ pp':>7} {'10pp?':>6}")
    print("─" * 70)
    met = total = 0
    for name in sorted(set(pre) | set(post)):
        p = pre.get(name)
        q = post.get(name)
        if p and q:
            dpp  = round(q.pct - p.pct, 2)
            tick = "✓" if dpp >= 10.0 else "✗"
            if dpp >= 10.0:
                met += 1
            total += 1
            short = name[:34]
            print(f"  {short:<34} {p.pct:>6.1f} {q.pct:>6.1f} {dpp:>+7.1f} {tick:>6}")
        elif p:
            print(f"  {name[:34]:<34} {p.pct:>6.1f} {'—':>6} {'—':>7} {'?':>6}  (no post)")
        else:
            print(f"  {name[:34]:<34} {'—':>6} {q.pct:>6.1f} {'—':>7} {'?':>6}  (no pre)")
    print("═" * 70)
    if total:
        print(f"  {met}/{total} syllabi meet the 10 pp target  "
              f"({round(met/total*100)}%)")
    print()


# ═════════════════════════════════════════════════════════════════════════════
# MAIN ENTRY POINT
# ═════════════════════════════════════════════════════════════════════════════

def analyze_directory(
    directory: Path,
    unit_kind: str,
    phase: str,
    dry_run: bool
) -> dict[str, Score]:
    """Process all PDF/DOCX files in a directory and return {filename: Score}."""
    files = sorted(
        list(directory.glob("*.pdf")) +
        list(directory.glob("*.docx")) +
        list(directory.glob("*.doc"))
    )
    if not files:
        log.warning(f"No files found in {directory} — "
                    f"place your syllabi in {directory}/")
        return {}

    scores: dict[str, Score] = {}
    for path in files:
        log.info(f"[{phase.upper()}] {path.name}")
        blocks  = load_file(path)
        units   = segment(blocks, unit_kind, path.name)
        log.info(f"  {len(units)} {unit_kind}s extracted")

        if not units:
            log.warning(f"  No units extracted — check file is readable")
            continue

        results = run_classification(units, dry_run=dry_run)
        sc      = compute_score(path.name, results)
        log.info(f"  SDG score: {sc.sdg_count}/{sc.total} = {sc.pct}%  "
                 f"Goals: {list(sc.goals.keys())}")
        scores[path.name] = sc

    return scores


def main() -> None:
    parser = argparse.ArgumentParser(
        description="SDG Syllabus Content Analyzer — EU Green Alliance"
    )
    parser.add_argument(
        "--unit", choices=["sentence", "paragraph", "section"],
        default=MEASUREMENT_UNIT,
        help=f"Unit of analysis (default: {MEASUREMENT_UNIT})"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Use keyword filter only — skips LLM for quick testing"
    )
    parser.add_argument(
        "--post-only", action="store_true",
        help="Analyze post/ folder only (no comparison)"
    )
    args = parser.parse_args()

    # Create required directories
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    PRE_DIR.mkdir(parents=True, exist_ok=True)
    POST_DIR.mkdir(parents=True, exist_ok=True)

    log.info("─" * 50)
    log.info(f"Unit of analysis : {args.unit}")
    log.info(f"Model            : {MODEL_NAME} @ {OLLAMA_BASE_URL}")
    log.info(f"Dry-run mode     : {args.dry_run}")
    log.info(f"Pre dir          : {PRE_DIR}")
    log.info(f"Post dir         : {POST_DIR}")
    log.info(f"Output           : {OUTPUT_DIR}")
    log.info("─" * 50)

    if not args.post_only:
        pre_scores = analyze_directory(PRE_DIR, args.unit, "pre", args.dry_run)
    else:
        pre_scores = {}

    post_scores = analyze_directory(POST_DIR, args.unit, "post", args.dry_run)

    # Write output files
    if pre_scores:
        write_units_csv(list(pre_scores.values()), OUTPUT_DIR / "units_pre.csv", "pre")
    if post_scores:
        write_units_csv(list(post_scores.values()), OUTPUT_DIR / "units_post.csv", "post")
    if pre_scores and post_scores:
        write_summary_csv(pre_scores, post_scores, OUTPUT_DIR / "summary.csv")
        print_summary(pre_scores, post_scores)
        log.info(f"Summary written: {OUTPUT_DIR / 'summary.csv'}")
    elif post_scores:
        log.info("Post-only mode: see units_post.csv for results")

    log.info("Done. Open sdg_output/ in VS Code or Excel.")


if __name__ == "__main__":
    main()
