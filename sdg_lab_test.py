#!/usr/bin/env python3
"""
sdg_lab_test.py — "AI Lab Test": validation harness for the SDG Syllabus Analyzer
EU Green Alliance · OVGU · UNESCO UNEVOC Center Magdeburg

Runs the EXISTING classification logic from sdg_pipeline.py (keyword prefilter +
Ollama LLM, configured via sdg_config.py) against real spreadsheet module
databases instead of PDF/DOCX files, then validates the predictions against the
legacy keyword-derived reference labels ("Most Likely SDG Associations") and
produces an academic-grade evaluation report.

Datasets (place in ./data_xlsx/, filenames configurable via CLI):
    ATU  raw text : ATU_sdg_list__3_.xlsx        sheet "sdg_list (3)"
    ATU  reference: ATU_Pilot.xlsx               sheet "Sheet1"
    OVGU raw text : OVGUmapping_BASS_and_MAPACS.xlsx   (2 sheets, header row 2)
    OVGU reference: OVGU_Pilot.xlsx                    (2 sheets)

Design decisions (see METHODS_RESULTS_LIMITATIONS.md for the full rationale):
  * sdg_pipeline.py is imported, NOT forked — Unit/Result dataclasses,
    classify_keyword(), classify_llm() and segment() are reused verbatim.
    Only the loading layer (spreadsheet rows → Units) is new.
  * The reference labels are themselves keyword-derived ("Unique RKs Found"),
    so all metrics are METHOD AGREEMENT, not accuracy against ground truth.
  * OVGU text comes from the mapping workbook (the MA pilot sheet has empty
    text columns); labels come from the pilot workbook; joined on normalized
    CKEY (trailing whitespace exists in the real files: 'WPM12 ', 'PM5 ').

Usage (run on the DGX Spark; Ollama on 127.0.0.1:11434 via SSH tunnel/local):
    python sdg_lab_test.py --dry-run                 # keyword-only, no LLM, seconds
    python sdg_lab_test.py --sample 10               # LLM on 10 modules per dataset
    python sdg_lab_test.py --no-prefilter            # force LLM for every unit (recommended for validation)
    python sdg_lab_test.py --dataset atu             # ATU only
    python sdg_lab_test.py --unit paragraph          # paragraph-level units within fields
    python sdg_lab_test.py --no-cache                # ignore the resume cache

Dependencies: everything in requirements.txt PLUS pandas + openpyxl.
    pip install pandas openpyxl
  Why the addition: the input is now .xlsx, and pandas/openpyxl is the only
  offline, aarch64-wheel-available, maintained way to read it. Both install
  from local wheels with no network calls at runtime.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html as html_mod
import json
import logging
import math
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

# ── Dependency check (mirrors sdg_pipeline.py style) ──────────────────────
_missing = []
try:
    import pandas as pd
except ImportError:
    _missing.append("pandas")
try:
    import openpyxl  # noqa: F401  (pandas engine for .xlsx)
except ImportError:
    _missing.append("openpyxl")
if _missing:
    print(f"Missing packages: pip install {' '.join(_missing)}")
    sys.exit(1)

# ── Reuse the existing pipeline — single source of truth, no fork ─────────
from sdg_config import (
    ALL_SDG_KEYWORDS, CONFIDENCE_THRESHOLD, MEASUREMENT_UNIT, MIN_UNIT_LENGTH,
    MODEL_NAME, OLLAMA_BASE_URL, SDG_KEYWORDS, USE_KEYWORD_PREFILTER,
)
from sdg_pipeline import (  # noqa: E402  (import after dep check, as upstream does)
    Unit, Result, classify_keyword, classify_llm, segment,
)

log = logging.getLogger("sdg_lab_test")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)

ALL_GOALS = list(range(1, 18))          # SDG 1..17 (goal 0 = generic, excluded)


# ═════════════════════════════════════════════════════════════════════════════
# DATA STRUCTURES  (extends, does not replace, the pipeline's Unit/Result/Score)
# ═════════════════════════════════════════════════════════════════════════════

@dataclass
class ModuleRecord:
    """One course/module: cleaned text + legacy reference data + predictions."""
    dataset:    str                 # "ATU" | "OVGU"
    programme:  str                 # e.g. GA_OIHMG_H08 / "BA Social Sciences"
    term:       str                 # academic year as string, "" if absent
    ckey:       str                 # normalized join key
    ckey_raw:   str                 # as found in the file (for the audit trail)
    title:      str = ""
    fields:     dict[str, str] = field(default_factory=dict)   # cleaned text per source column
    raw_len:    int = 0
    clean_len:  int = 0
    repairs:    int = 0             # number of mojibake repairs applied
    # legacy reference (from *_Pilot.xlsx) — None if the module has no reference row
    ref_goals:      Optional[set[int]] = None    # "Most Likely SDG Associations"
    ref_secondary:  Optional[set[int]] = None    # "Other possible SDGs ..."/"possible SDGs to consider"
    ref_si:         Optional[float]    = None    # Sustainability Importance score
    ref_aashe:      str                = ""      # AASHE Categorisation
    ref_rk_count:   Optional[int]      = None    # Number of Unique RKs Found
    ref_rks:        str                = ""      # Unique RKs Found (comma list)
    # pipeline outputs
    results:    list[Result] = field(default_factory=list)     # per unit
    pred_goals: set[int]     = field(default_factory=set)      # union over units ≥ threshold
    pred_is_sdg: bool        = False
    pred_conf_max:  float    = 0.0
    pred_conf_mean: float    = 0.0
    sdg_unit_share: float    = 0.0    # SDG-tagged units / total units (module-internal)
    n_units:    int = 0


# ═════════════════════════════════════════════════════════════════════════════
# 1 — TEXT CLEANING  (documented repair pipeline; identical for both sources)
# ═════════════════════════════════════════════════════════════════════════════
#
# Observed corruption classes in the real files (see DATA_QUALITY_NOTE.md):
#   C1  HTML entities                 "L&oacute;n"           → "Lón"
#   C2  openpyxl control escapes      "â_x0080__x0099_"      → bytes 0xE2 0x80 0x99
#       (ATU_sdg_list only: Excel stored raw UTF-8 bytes as chars; openpyxl
#        escapes the control range as _xNNNN_)
#   C3  UTF-8 read as cp1252/latin-1  "Ã¢Â\x80Â\x99" / "Ã©"  → "’" / "é"
#       (both pilot files: Oracle CONVERT(...,'AL32UTF8','WE8ISO8859P1') output)
#   C4  Non-breaking spaces (U+00A0) and stray control chars
#
# Strategy: C1 → C2 → iterative C3 round-trip (cp1252 first, latin-1 fallback,
# up to 3 passes for double/triple encoding; strings that are already clean
# fail the strict encode and are left untouched) → C4 normalization.

_XESC = re.compile(r"_x([0-9A-Fa-f]{4})_")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_WS   = re.compile(r"[ \t\xa0]+")

def clean_text(s: str) -> tuple[str, int]:
    """Repair mojibake/entities. Returns (cleaned_text, n_repairs_applied)."""
    if not isinstance(s, str) or not s:
        return "", 0
    repairs = 0
    before = s

    # C1 — HTML entities
    s2 = html_mod.unescape(s)
    if s2 != s:
        repairs += 1
    s = s2

    # C2 — openpyxl _xNNNN_ escapes back to real characters
    s2 = _XESC.sub(lambda m: chr(int(m.group(1), 16)), s)
    if s2 != s:
        repairs += 1
    s = s2

    # C3 — undo "UTF-8 bytes decoded as cp1252/latin-1", iteratively.
    # A strict encode fails on genuinely clean text (e.g. real '’' has no
    # cp1252/latin-1 mapping problem the other way, but a failed round-trip
    # simply leaves the string unchanged) — that property protects clean data.
    for _ in range(3):
        fixed = None
        for enc in ("cp1252", "latin-1"):
            try:
                cand = s.encode(enc, errors="strict").decode("utf-8", errors="strict")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            # accept only if it actually removed mojibake markers
            if cand != s:
                fixed = cand
            break
        if fixed is None:
            break
        s = fixed
        repairs += 1

    # C4 — control chars → space, NBSP → space, collapse runs, trim lines
    s2 = _CTRL.sub(" ", s)
    s2 = _WS.sub(" ", s2)
    s2 = re.sub(r" *\n *", "\n", s2).strip()
    if s2 != _WS.sub(" ", before).strip():
        repairs += 1
    return s2, repairs


def normalize_ckey(v) -> str:
    """Join-key normalization: string, strip, collapse inner runs, uppercase."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    return re.sub(r"\s+", " ", str(v)).strip().upper()


def parse_goal_list(v) -> Optional[set[int]]:
    """'14,15,17,2' / '4;13' → {2,14,15,17}; None/NaN → None (no reference)."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    nums = {int(x) for x in re.findall(r"\d+", str(v))}
    return {n for n in nums if 1 <= n <= 17}


# ═════════════════════════════════════════════════════════════════════════════
# 2 — DATA INGESTION & JOIN
# ═════════════════════════════════════════════════════════════════════════════

# Text columns per source, in reading order (missing columns are skipped)
ATU_RAW_TEXT_COLS  = ["Description", "Syllabus", "Module Aims", "Total Outcome"]
_PILOT_TEXT_HINTS  = ["DESCRIPTION.Overview", "SYLLABUS", "MODULEAIMS", "Aims",
                      "TOTALOUTCOME"]

def _find_col(df: pd.DataFrame, hint: str) -> Optional[str]:
    """Match a column by substring (real headers embed Oracle CONVERT(...) noise)."""
    for c in df.columns:
        if hint.lower() in str(c).lower():
            return c
    return None


def load_atu(paths: dict[str, Path]) -> tuple[list[ModuleRecord], dict]:
    """ATU: text from ATU_sdg_list, reference from ATU_Pilot, join on CKEY."""
    raw = pd.read_excel(paths["atu_raw"], sheet_name=0)
    pil = pd.read_excel(paths["atu_pilot"], sheet_name=0)

    raw["_k"] = raw["CKEY"].map(normalize_ckey)
    pil["_k"] = pil["CKEY"].map(normalize_ckey)
    raw = raw[raw["_k"] != ""]
    pil = pil[pil["_k"] != ""]

    diag = _join_diag("ATU", raw, pil)
    pil_by_key = {r["_k"]: r for _, r in pil.iterrows()}

    records: list[ModuleRecord] = []
    for _, row in raw.iterrows():
        rec = ModuleRecord(
            dataset="ATU",
            programme=str(row.get("Programme", "") or ""),
            term=str(int(row["Term"])) if pd.notna(row.get("Term")) else "",
            ckey=row["_k"], ckey_raw=str(row["CKEY"]),
            title=clean_text(str(row.get("Title", "") or ""))[0],
        )
        _attach_text(rec, row, ATU_RAW_TEXT_COLS)
        p = pil_by_key.get(rec.ckey)
        if p is not None:
            _attach_reference(rec, p,
                              primary_col="Most Likely SDG Associations",
                              secondary_col="Other possible SDGs to consider?")
        records.append(rec)
    return records, diag


OVGU_SHEET_PROGRAMME = {
    # mapping-workbook sheet → (programme label, pilot-workbook sheet)
    "B.A. Social Sciences":            ("BA Social Sciences", "BA in Social Sciences"),
    "M.A. Peace and Conflict Studies": ("MA Peace & Conflict Studies",
                                        "MA in Peace & Conflict Studies"),
}

def load_ovgu(paths: dict[str, Path],
              ma_offset_fix: bool = False) -> tuple[list[ModuleRecord], dict]:
    """
    OVGU: text from OVGUmapping (header on row 2; row 1 is a title banner),
    reference from OVGU_Pilot. The MA pilot sheet has EMPTY text columns, which
    is exactly why text must come from the mapping workbook.

    ma_offset_fix: the MA pilot sheet contains a suspected +11-row vertical
    misalignment — PM1–PM5 have RK/AASHE values but empty SDG columns, while
    5 orphan rows (index 11–15, no CKEY) carry SDG labels; the pattern (PM4 =
    'No sustainability' ↔ orphan row 14 = empty) matches an exact +11 shift.
    Default False = conservative (PM1–PM5 stay unlabeled). Enable only after
    confirming with the data owner. See DATA_QUALITY_NOTE.md §5.
    """
    records: list[ModuleRecord] = []
    diags = []
    for map_sheet, (prog, pilot_sheet) in OVGU_SHEET_PROGRAMME.items():
        raw = pd.read_excel(paths["ovgu_raw"], sheet_name=map_sheet, header=1)
        raw = raw.dropna(how="all")
        pil = pd.read_excel(paths["ovgu_pilot"], sheet_name=pilot_sheet)
        if ma_offset_fix and pilot_sheet.startswith("MA"):
            # shift the two SDG columns up by 11 rows to re-align with CKEYs
            for col in ["Most Likely SDG Associations", "possible SDGs to consider"]:
                pil[col] = pil[col].shift(-11).where(
                    pil[col].isna(), pil[col])  # only fill rows that are empty
            log.warning("OVGU/MA: applied +11-row SDG label realignment "
                        "(--ovgu-ma-offset-fix). Verify against the source data.")
        pil = pil.dropna(how="all")            # MA sheet contains 5 empty rows

        raw["_k"] = raw["CKEY"].map(normalize_ckey)
        pil["_k"] = pil["CKEY"].map(normalize_ckey)
        raw = raw[raw["_k"] != ""]
        pil = pil[pil["_k"] != ""]

        diags.append(_join_diag(f"OVGU/{prog}", raw, pil))
        pil_by_key = {r["_k"]: r for _, r in pil.iterrows()}

        text_cols = [c for c in
                     [_find_col(raw, "DESCRIPTION.Overview"),
                      _find_col(raw, "SYLLABUS"),
                      _find_col(raw, "MODULEAIMS"),
                      _find_col(raw, "TOTALOUTCOME")]
                     if c]
        for _, row in raw.iterrows():
            rec = ModuleRecord(
                dataset="OVGU", programme=prog, term="",
                ckey=row["_k"], ckey_raw=str(row["CKEY"]),
                title=clean_text(str(row.get("Title", "") or ""))[0],
            )
            _attach_text(rec, row, text_cols)
            p = pil_by_key.get(rec.ckey)
            if p is not None:
                _attach_reference(rec, p,
                                  primary_col="Most Likely SDG Associations",
                                  secondary_col="possible SDGs to consider")
            records.append(rec)
    # merge sheet-level diagnostics
    diag = {"pairs": diags}
    return records, diag


def _attach_text(rec: ModuleRecord, row, cols: list[str]) -> None:
    for c in cols:
        v = row.get(c)
        if v is None or (isinstance(v, float) and math.isnan(v)):
            continue
        raw = str(v)
        cleaned, nrep = clean_text(raw)
        if cleaned:
            # short, stable field label for the audit trail
            label = re.sub(r"CONVERT\(|,'AL32UTF8'.*", "", str(c)).strip() or str(c)
            rec.fields[label] = cleaned
            rec.raw_len   += len(raw)
            rec.clean_len += len(cleaned)
            rec.repairs   += nrep


def _attach_reference(rec: ModuleRecord, p, primary_col: str, secondary_col: str) -> None:
    rec.ref_goals     = parse_goal_list(p.get(primary_col))
    rec.ref_secondary = parse_goal_list(p.get(secondary_col))
    si = p.get("Sustainability Importance (SI) Score")
    rec.ref_si    = float(si) if pd.notna(si) else None
    rec.ref_aashe = str(p.get("AASHE Categorisation") or "").strip()
    rk = p.get("Number of Unique RKs Found")
    rec.ref_rk_count = int(rk) if pd.notna(rk) else None
    rec.ref_rks = str(p.get("Unique RKs Found") or "")


def _join_diag(name: str, raw: pd.DataFrame, pil: pd.DataFrame) -> dict:
    rk, pk = set(raw["_k"]), set(pil["_k"])
    d = {
        "pair": name,
        "raw_rows": len(raw), "pilot_rows": len(pil),
        "raw_unique_ckey": len(rk), "pilot_unique_ckey": len(pk),
        "raw_dup_ckey": int(raw["_k"].duplicated().sum()),
        "pilot_dup_ckey": int(pil["_k"].duplicated().sum()),
        "matched": len(rk & pk),
        "raw_only": sorted(rk - pk), "pilot_only": sorted(pk - rk),
    }
    log.info(f"[join {name}] raw={d['raw_rows']} pilot={d['pilot_rows']} "
             f"matched={d['matched']} raw_only={len(d['raw_only'])} "
             f"pilot_only={len(d['pilot_only'])} dupes(raw/pilot)="
             f"{d['raw_dup_ckey']}/{d['pilot_dup_ckey']}")
    return d


# ═════════════════════════════════════════════════════════════════════════════
# 3 — SEGMENTATION + CLASSIFICATION  (delegates to sdg_pipeline)
# ═════════════════════════════════════════════════════════════════════════════

def build_units(rec: ModuleRecord, unit_kind: str) -> list[Unit]:
    """
    Spreadsheet analogue of the pipeline's loading layer.

    unit_kind == "module":     one Unit = all cleaned fields concatenated
                               (matches the granularity of the reference labels)
    unit_kind in pipeline set: reuse sdg_pipeline.segment() on blocks of
                               (field_text, field_name) — the field name plays
                               the role of the section heading.
    """
    blocks = [(text, label) for label, text in rec.fields.items()]
    if not blocks:
        return []
    if unit_kind == "module":
        combined = "\n\n".join(t for t, _ in blocks).strip()
        if len(combined) < MIN_UNIT_LENGTH:
            return []
        return [Unit(text=combined, index=0, source=rec.ckey,
                     section="whole-module", kind="module")]
    return segment(blocks, unit_kind, rec.ckey)


def _cache_key(dataset: str, ckey: str, unit: Unit) -> str:
    h = hashlib.sha256(unit.text.encode("utf-8")).hexdigest()[:16]
    return f"{dataset}|{ckey}|{unit.index}|{MODEL_NAME}|{h}"


def classify_records(records: list[ModuleRecord], unit_kind: str, *,
                     dry_run: bool, use_prefilter: bool,
                     cache_path: Path, use_cache: bool) -> None:
    """
    Classify every module's units, reusing classify_keyword()/classify_llm()
    from sdg_pipeline.py unchanged. Adds a resume cache (JSONL) so an
    interrupted 1000-row LLM run can restart without repeating calls.
    """
    cache: dict[str, dict] = {}
    if use_cache and cache_path.exists():
        for line in cache_path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
                cache[d["key"]] = d["result"]
            except (json.JSONDecodeError, KeyError):
                continue
        log.info(f"Resume cache loaded: {len(cache)} classified units "
                 f"({cache_path})")
    cache_f = open(cache_path, "a", encoding="utf-8") if use_cache else None

    kw = llm = cached = failed = 0
    total_units = 0
    t0 = time.time()

    for i, rec in enumerate(records):
        units = build_units(rec, unit_kind)
        rec.n_units = len(units)
        total_units += len(units)
        for unit in units:
            # keyword prefilter — same fast path as sdg_pipeline.run_classification
            kw_res = classify_keyword(unit) if use_prefilter else None
            if kw_res is not None:
                rec.results.append(kw_res)
                kw += 1
                continue
            if dry_run:
                # still record keyword *misses* for the audit trail
                rec.results.append(Result(
                    text=unit.text, index=unit.index, source=unit.source,
                    section=unit.section, kind=unit.kind,
                    method="dry-run", reason="LLM skipped (--dry-run)"))
                continue
            key = _cache_key(rec.dataset, rec.ckey, unit)
            if key in cache:
                d = cache[key]
                rec.results.append(Result(
                    text=unit.text, index=unit.index, source=unit.source,
                    section=unit.section, kind=unit.kind,
                    is_sdg=d["is_sdg"], sdg_goals=d["sdg_goals"],
                    confidence=d["confidence"], method=d["method"],
                    reason=d["reason"]))
                cached += 1
                continue
            res = classify_llm(unit)          # ← existing pipeline logic
            rec.results.append(res)
            if res.method == "llm-failed":
                failed += 1
            else:
                llm += 1
                if cache_f:
                    cache_f.write(json.dumps({
                        "key": key, "dataset": rec.dataset, "ckey": rec.ckey,
                        "result": {"is_sdg": res.is_sdg, "sdg_goals": res.sdg_goals,
                                   "confidence": res.confidence,
                                   "method": res.method, "reason": res.reason},
                    }, ensure_ascii=False) + "\n")
                    cache_f.flush()
        if (i + 1) % 10 == 0 or i == len(records) - 1:
            log.info(f"  {i+1}/{len(records)} modules  "
                     f"(kw={kw} llm={llm} cached={cached} failed={failed}, "
                     f"{time.time()-t0:.0f}s elapsed)")

    if cache_f:
        cache_f.close()
    if failed:
        log.warning(f"{failed} LLM calls failed — check that Ollama is running "
                    f"on {OLLAMA_BASE_URL} (curl {OLLAMA_BASE_URL}/api/tags). "
                    f"Failed units are marked method=llm-failed and excluded "
                    f"from agreement metrics.")

    # aggregate unit results → module-level prediction
    for rec in records:
        ok = [r for r in rec.results if r.method not in ("llm-failed",)]
        pos = [r for r in ok if r.is_sdg and r.confidence >= CONFIDENCE_THRESHOLD]
        rec.pred_goals   = {g for r in pos for g in r.sdg_goals if 1 <= g <= 17}
        rec.pred_is_sdg  = bool(pos)
        confs = [r.confidence for r in ok if r.method != "dry-run"]
        rec.pred_conf_max  = max(confs) if confs else 0.0
        rec.pred_conf_mean = sum(confs) / len(confs) if confs else 0.0
        rec.sdg_unit_share = len(pos) / len(ok) * 100 if ok else 0.0


# ═════════════════════════════════════════════════════════════════════════════
# 4 — STATISTICS  (implemented locally: no scipy/sklearn dependency, offline)
# ═════════════════════════════════════════════════════════════════════════════

def prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f


def cohens_kappa(pairs: list[tuple[int, int]]) -> float:
    """Binary Cohen's kappa for two raters; pairs = [(ref, pred), ...] ∈ {0,1}."""
    n = len(pairs)
    if n == 0:
        return float("nan")
    po = sum(1 for a, b in pairs if a == b) / n
    pa1 = sum(a for a, _ in pairs) / n
    pb1 = sum(b for _, b in pairs) / n
    pe = pa1 * pb1 + (1 - pa1) * (1 - pb1)
    return (po - pe) / (1 - pe) if pe < 1 else float("nan")


def krippendorff_alpha_binary(pairs: list[tuple[int, int]]) -> float:
    """Nominal Krippendorff's alpha, two raters, binary values, no missing data."""
    n_units = len(pairs)
    if n_units == 0:
        return float("nan")
    # coincidence matrix
    o = {(0, 0): 0.0, (0, 1): 0.0, (1, 0): 0.0, (1, 1): 0.0}
    for a, b in pairs:
        o[(a, b)] += 1
        o[(b, a)] += 1
    n = 2 * n_units
    n0 = o[(0, 0)] + o[(0, 1)]
    n1 = o[(1, 1)] + o[(1, 0)]
    do = (o[(0, 1)] + o[(1, 0)]) / n
    de = 2 * n0 * n1 / (n * (n - 1)) if n > 1 else 0.0
    if de == 0:
        return float("nan")
    return 1 - do / de


def _rank(vals: list[float]) -> list[float]:
    """Average ranks with tie handling."""
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(x: list[float], y: list[float]) -> float:
    """Spearman rho via Pearson on average ranks (tie-safe)."""
    if len(x) < 3 or len(x) != len(y):
        return float("nan")
    rx, ry = _rank(x), _rank(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return num / (dx * dy) if dx and dy else float("nan")


def wilson_interval(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """95% Wilson score interval for a proportion k/n. Returns (lo, hi) in %."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half) * 100, min(1.0, centre + half) * 100)


def compute_validation(records: list[ModuleRecord]) -> dict:
    """All method-agreement statistics vs. the legacy reference labels."""
    scored = [r for r in records
              if r.ref_goals is not None and r.n_units > 0
              and not all(x.method == "llm-failed" for x in r.results)]
    out: dict = {"n_modules_scored": len(scored),
                 "n_modules_total": len(records)}

    # per-goal binary confusion + kappa + alpha
    per_goal = {}
    micro_tp = micro_fp = micro_fn = 0
    for g in ALL_GOALS:
        pairs = [(1 if g in r.ref_goals else 0, 1 if g in r.pred_goals else 0)
                 for r in scored]
        tp = sum(1 for a, b in pairs if a == 1 and b == 1)
        fp = sum(1 for a, b in pairs if a == 0 and b == 1)
        fn = sum(1 for a, b in pairs if a == 1 and b == 0)
        tn = len(pairs) - tp - fp - fn
        p, rcl, f1 = prf(tp, fp, fn)
        per_goal[g] = {
            "support_ref": tp + fn, "support_pred": tp + fp,
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": p, "recall": rcl, "f1": f1,
            "kappa": cohens_kappa(pairs),
            "kripp_alpha": krippendorff_alpha_binary(pairs),
        }
        micro_tp += tp; micro_fp += fp; micro_fn += fn
    out["per_goal"] = per_goal
    mp, mr, mf = prf(micro_tp, micro_fp, micro_fn)
    out["micro"] = {"precision": mp, "recall": mr, "f1": mf}
    valid_f1 = [v["f1"] for v in per_goal.values() if v["support_ref"] > 0]
    out["macro_f1_supported"] = (sum(valid_f1) / len(valid_f1)) if valid_f1 else float("nan")

    # module-level set agreement
    jac = []
    exact = 0
    for r in scored:
        u = r.ref_goals | r.pred_goals
        jac.append(len(r.ref_goals & r.pred_goals) / len(u) if u else 1.0)
        exact += (r.ref_goals == r.pred_goals)
    out["mean_jaccard"] = sum(jac) / len(jac) if jac else float("nan")
    out["exact_match_rate"] = exact / len(scored) if scored else float("nan")

    # binary "any SDG" agreement — two operationalizations of the reference:
    #  (a) ref set non-empty (liberal: legacy assigns SDGs to nearly all modules)
    #  (b) AASHE Categorisation not "No sustainability*" (conservative)
    pairs_a = [(1 if r.ref_goals else 0, 1 if r.pred_is_sdg else 0) for r in scored]
    aashe_scored = [r for r in scored if r.ref_aashe]
    pairs_b = [(0 if r.ref_aashe.lower().startswith("no sustainability") else 1,
                1 if r.pred_is_sdg else 0) for r in aashe_scored]
    out["binary_any_sdg"] = {
        "ref=label-set":  {"n": len(pairs_a), "kappa": cohens_kappa(pairs_a),
                           "agreement": sum(a == b for a, b in pairs_a) / len(pairs_a) if pairs_a else float("nan")},
        "ref=AASHE":      {"n": len(pairs_b), "kappa": cohens_kappa(pairs_b),
                           "agreement": sum(a == b for a, b in pairs_b) / len(pairs_b) if pairs_b else float("nan")},
    }

    # Spearman: legacy SI score vs. pipeline signals
    si_rec = [r for r in scored if r.ref_si is not None]
    out["spearman"] = {
        "n": len(si_rec),
        "SI_vs_conf_mean":   spearman([r.ref_si for r in si_rec],
                                      [r.pred_conf_mean for r in si_rec]),
        "SI_vs_n_pred_goals": spearman([r.ref_si for r in si_rec],
                                       [float(len(r.pred_goals)) for r in si_rec]),
        "SI_vs_sdg_unit_share": spearman([r.ref_si for r in si_rec],
                                         [r.sdg_unit_share for r in si_rec]),
        "RKcount_vs_n_pred_goals": spearman(
            [float(r.ref_rk_count) for r in si_rec if r.ref_rk_count is not None],
            [float(len(r.pred_goals)) for r in si_rec if r.ref_rk_count is not None]),
    }

    # co-occurrence matrix: ref goal (rows) × predicted goal (cols)
    co = [[0] * 17 for _ in range(17)]
    for r in scored:
        for gr in r.ref_goals:
            for gp in r.pred_goals:
                co[gr - 1][gp - 1] += 1
    out["cooccurrence"] = co
    out["scored_records"] = scored
    return out


# ═════════════════════════════════════════════════════════════════════════════
# 5 — CURRICULUM-DEVELOPMENT ANALYSIS  (programme × term aggregation)
# ═════════════════════════════════════════════════════════════════════════════

def compute_curriculum(records: list[ModuleRecord]) -> dict:
    """
    SDG-tagged share per (dataset, programme, term) with Wilson 95% CI,
    year-over-year deltas per programme where ≥2 terms exist, and per-goal
    prevalence per group. Unit of counting = module (matches reference labels);
    in --unit paragraph mode the module still counts once, via pred_is_sdg.
    """
    groups: dict[tuple[str, str, str], list[ModuleRecord]] = {}
    for r in records:
        if r.n_units == 0:
            continue
        groups.setdefault((r.dataset, r.programme, r.term), []).append(r)

    rows = []
    for (ds, prog, term), recs in sorted(groups.items()):
        n = len(recs)
        k = sum(1 for r in recs if r.pred_is_sdg)
        lo, hi = wilson_interval(k, n)
        goal_prev = {g: sum(1 for r in recs if g in r.pred_goals) for g in ALL_GOALS}
        rows.append({"dataset": ds, "programme": prog, "term": term or "(single)",
                     "modules": n, "sdg_modules": k,
                     "sdg_pct": round(k / n * 100, 2),
                     "wilson_lo": round(lo, 2), "wilson_hi": round(hi, 2),
                     "goal_prevalence": goal_prev})

    # temporal deltas per programme (formula from the project brief)
    deltas = []
    byprog: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        byprog.setdefault((row["dataset"], row["programme"]), []).append(row)
    for (ds, prog), lst in byprog.items():
        terms = sorted([r for r in lst if r["term"] != "(single)"],
                       key=lambda r: r["term"])
        for a, b in zip(terms, terms[1:]):
            dpp = round(b["sdg_pct"] - a["sdg_pct"], 2)
            drel = round((b["sdg_pct"] - a["sdg_pct"]) / a["sdg_pct"] * 100, 2) \
                if a["sdg_pct"] > 0 else float("nan")
            deltas.append({"dataset": ds, "programme": prog,
                           "from_term": a["term"], "to_term": b["term"],
                           "delta_pp": dpp, "delta_rel_pct": drel,
                           "meets_10pp": dpp >= 10.0})
    note = ""
    if not deltas:
        note = ("Temporal delta analysis not possible: every programme in the "
                "supplied data covers a single term (ATU: 2017 only; OVGU: no "
                "Term column). The pipeline computes deltas automatically as "
                "soon as ≥2 terms per programme are present.")
        log.warning(note)
    return {"groups": rows, "deltas": deltas, "note": note}


# ═════════════════════════════════════════════════════════════════════════════
# 6 — REPORTING  (CSV + Markdown + self-contained HTML/SVG charts)
# ═════════════════════════════════════════════════════════════════════════════

def write_results_csv(records: list[ModuleRecord], path: Path) -> None:
    fields = ["dataset", "programme", "term", "ckey", "ckey_raw", "title",
              "n_units", "raw_len", "clean_len", "encoding_repairs",
              "keyword_goals", "pred_is_sdg", "pred_goals", "pred_conf_max",
              "pred_conf_mean", "sdg_unit_share_pct", "methods_used",
              "ref_goals", "ref_secondary", "ref_si_score", "ref_aashe",
              "ref_rk_count", "ref_rks",
              "goals_agree_exact", "goals_intersection", "pred_only", "ref_only",
              "text_excerpt"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in records:
            kw_goals = sorted({g for res in r.results if res.method == "keyword"
                               for g in res.sdg_goals})
            inter = sorted(r.pred_goals & r.ref_goals) if r.ref_goals is not None else ""
            w.writerow({
                "dataset": r.dataset, "programme": r.programme, "term": r.term,
                "ckey": r.ckey, "ckey_raw": r.ckey_raw, "title": r.title,
                "n_units": r.n_units, "raw_len": r.raw_len,
                "clean_len": r.clean_len, "encoding_repairs": r.repairs,
                "keyword_goals": ";".join(map(str, kw_goals)),
                "pred_is_sdg": int(r.pred_is_sdg),
                "pred_goals": ";".join(map(str, sorted(r.pred_goals))),
                "pred_conf_max": round(r.pred_conf_max, 3),
                "pred_conf_mean": round(r.pred_conf_mean, 3),
                "sdg_unit_share_pct": round(r.sdg_unit_share, 2),
                "methods_used": ";".join(sorted({x.method for x in r.results})),
                "ref_goals": ";".join(map(str, sorted(r.ref_goals))) if r.ref_goals is not None else "",
                "ref_secondary": ";".join(map(str, sorted(r.ref_secondary))) if r.ref_secondary is not None else "",
                "ref_si_score": r.ref_si if r.ref_si is not None else "",
                "ref_aashe": r.ref_aashe,
                "ref_rk_count": r.ref_rk_count if r.ref_rk_count is not None else "",
                "ref_rks": r.ref_rks,
                "goals_agree_exact": (int(r.pred_goals == r.ref_goals)
                                      if r.ref_goals is not None else ""),
                "goals_intersection": ";".join(map(str, inter)) if inter != "" else "",
                "pred_only": ";".join(map(str, sorted(r.pred_goals - r.ref_goals)))
                             if r.ref_goals is not None else "",
                "ref_only": ";".join(map(str, sorted(r.ref_goals - r.pred_goals)))
                            if r.ref_goals is not None else "",
                "text_excerpt": "\n\n".join(r.fields.values())[:300].replace("\n", " "),
            })


def write_audit_jsonl(records: list[ModuleRecord], path: Path) -> None:
    """Raw per-unit classifier output — the auditability requirement."""
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            for res in r.results:
                f.write(json.dumps({
                    "dataset": r.dataset, "programme": r.programme,
                    "ckey": r.ckey, "unit_index": res.index,
                    "unit_kind": res.kind, "field": res.section,
                    "method": res.method, "is_sdg": res.is_sdg,
                    "sdg_goals": res.sdg_goals,
                    "confidence": round(res.confidence, 4),
                    "reason": res.reason, "model": MODEL_NAME,
                    "text": res.text[:1500],
                }, ensure_ascii=False) + "\n")


def write_metric_csvs(val: dict, cur: dict, outdir: Path) -> None:
    with open(outdir / "per_goal_metrics.csv", "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["sdg_goal", "support_ref", "support_pred", "tp", "fp", "fn",
                    "tn", "precision", "recall", "f1", "cohens_kappa",
                    "krippendorff_alpha"])
        for g in ALL_GOALS:
            v = val["per_goal"][g]
            w.writerow([g, v["support_ref"], v["support_pred"], v["tp"], v["fp"],
                        v["fn"], v["tn"], round(v["precision"], 3),
                        round(v["recall"], 3), round(v["f1"], 3),
                        round(v["kappa"], 3) if not math.isnan(v["kappa"]) else "",
                        round(v["kripp_alpha"], 3) if not math.isnan(v["kripp_alpha"]) else ""])
    with open(outdir / "per_programme.csv", "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["dataset", "programme", "term", "modules", "sdg_modules",
                    "sdg_pct", "wilson95_lo", "wilson95_hi"] +
                   [f"goal_{g}_modules" for g in ALL_GOALS])
        for row in cur["groups"]:
            w.writerow([row["dataset"], row["programme"], row["term"],
                        row["modules"], row["sdg_modules"], row["sdg_pct"],
                        row["wilson_lo"], row["wilson_hi"]] +
                       [row["goal_prevalence"][g] for g in ALL_GOALS])
    if cur["deltas"]:
        with open(outdir / "programme_deltas.csv", "w", newline="",
                  encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(cur["deltas"][0].keys()))
            w.writeheader()
            w.writerows(cur["deltas"])


def _fmt(x, nd=3):
    return "n/a" if (isinstance(x, float) and math.isnan(x)) else f"{x:.{nd}f}"


def write_results_md(val: dict, cur: dict, args, path: Path) -> None:
    """Auto-generated Results section (numbers only; prose lives in
    METHODS_RESULTS_LIMITATIONS.md, which references this file)."""
    L = []
    L.append("## Results (auto-generated by sdg_lab_test.py)\n")
    L.append(f"- Run configuration: unit=`{args.unit}`, dry_run={args.dry_run}, "
             f"prefilter={'on' if not args.no_prefilter else 'off'}, "
             f"model=`{MODEL_NAME}`, confidence threshold={CONFIDENCE_THRESHOLD}, "
             f"sample={args.sample or 'all'}\n")
    L.append(f"- Modules analysed: {val['n_modules_total']}; with reference "
             f"labels and non-empty text: **{val['n_modules_scored']}**\n")
    L.append("### Method agreement (pipeline vs. legacy keyword reference)\n")
    m = val["micro"]
    L.append(f"- Micro-averaged: precision {_fmt(m['precision'])}, "
             f"recall {_fmt(m['recall'])}, F1 {_fmt(m['f1'])}")
    L.append(f"- Macro-F1 over goals with reference support: "
             f"{_fmt(val['macro_f1_supported'])}")
    L.append(f"- Mean per-module Jaccard overlap of SDG sets: "
             f"{_fmt(val['mean_jaccard'])}")
    L.append(f"- Exact-set match rate: {_fmt(val['exact_match_rate'])}\n")
    if val.get("per_dataset"):
        L.append("### Per-dataset breakdown\n")
        L.append("| Dataset | n | micro P | micro R | micro F1 | mean Jaccard |")
        L.append("|---|---:|---:|---:|---:|---:|")
        for ds, v in val["per_dataset"].items():
            L.append(f"| {ds} | {v['n']} | {_fmt(v['micro']['precision'])} | "
                     f"{_fmt(v['micro']['recall'])} | {_fmt(v['micro']['f1'])} | "
                     f"{_fmt(v['mean_jaccard'])} |")
        L.append("")
    b = val["binary_any_sdg"]
    L.append("### Binary \"any SDG content\" agreement\n")
    L.append(f"- Reference = non-empty label set (liberal): agreement "
             f"{_fmt(b['ref=label-set']['agreement'])}, κ "
             f"{_fmt(b['ref=label-set']['kappa'])} (n={b['ref=label-set']['n']})")
    L.append(f"- Reference = AASHE ≠ 'No sustainability' (conservative): agreement "
             f"{_fmt(b['ref=AASHE']['agreement'])}, κ "
             f"{_fmt(b['ref=AASHE']['kappa'])} (n={b['ref=AASHE']['n']})\n")
    s = val["spearman"]
    L.append("### Rank correlation with the legacy SI score (Spearman ρ, "
             f"n={s['n']})\n")
    L.append(f"- SI vs. mean classifier confidence: {_fmt(s['SI_vs_conf_mean'])}")
    L.append(f"- SI vs. number of predicted SDGs: {_fmt(s['SI_vs_n_pred_goals'])}")
    L.append(f"- SI vs. SDG-tagged unit share: {_fmt(s['SI_vs_sdg_unit_share'])}")
    L.append(f"- Legacy RK count vs. number of predicted SDGs: "
             f"{_fmt(s['RKcount_vs_n_pred_goals'])}\n")
    L.append("### Per-goal agreement (goals with reference support > 0)\n")
    L.append("| SDG | ref n | pred n | P | R | F1 | κ | α |")
    L.append("|----:|------:|-------:|---:|---:|---:|---:|---:|")
    for g in ALL_GOALS:
        v = val["per_goal"][g]
        if v["support_ref"] == 0 and v["support_pred"] == 0:
            continue
        L.append(f"| {g} | {v['support_ref']} | {v['support_pred']} | "
                 f"{_fmt(v['precision'])} | {_fmt(v['recall'])} | {_fmt(v['f1'])} | "
                 f"{_fmt(v['kappa'])} | {_fmt(v['kripp_alpha'])} |")
    L.append("\n### Curriculum coverage per programme\n")
    L.append("| Dataset | Programme | Term | Modules | SDG modules | SDG % | 95% Wilson CI |")
    L.append("|---|---|---|---:|---:|---:|---|")
    for row in cur["groups"]:
        L.append(f"| {row['dataset']} | {row['programme']} | {row['term']} | "
                 f"{row['modules']} | {row['sdg_modules']} | {row['sdg_pct']} | "
                 f"[{row['wilson_lo']}, {row['wilson_hi']}] |")
    if cur["deltas"]:
        L.append("\n### Temporal deltas\n")
        L.append("| Dataset | Programme | From | To | Δ pp | Δ rel % | ≥10 pp |")
        L.append("|---|---|---|---|---:|---:|---|")
        for d in cur["deltas"]:
            L.append(f"| {d['dataset']} | {d['programme']} | {d['from_term']} | "
                     f"{d['to_term']} | {d['delta_pp']} | {d['delta_rel_pct']} | "
                     f"{'YES' if d['meets_10pp'] else 'no'} |")
    else:
        L.append(f"\n> **Note.** {cur['note']}\n")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


# ── Minimal inline-SVG chart helpers (zero plotting dependencies) ──────────

_SVG_CSS = ("font-family:Segoe UI,Helvetica,Arial,sans-serif;font-size:11px;")

def svg_bar_chart(labels, values, title, width=760, height=280,
                  color="#2f6f4f", fmt="{:.2f}") -> str:
    n = len(values)
    if n == 0:
        return ""
    vmax = max(max(values), 1e-9)
    pad_l, pad_b, pad_t = 40, 40, 28
    bw = (width - pad_l - 10) / n
    parts = [f'<svg viewBox="0 0 {width} {height}" style="{_SVG_CSS}" '
             f'xmlns="http://www.w3.org/2000/svg">',
             f'<text x="{width/2}" y="16" text-anchor="middle" '
             f'font-size="13" font-weight="600">{title}</text>']
    for i, (lab, v) in enumerate(zip(labels, values)):
        h = (height - pad_b - pad_t) * v / vmax
        x = pad_l + i * bw
        y = height - pad_b - h
        parts.append(f'<rect x="{x+2:.1f}" y="{y:.1f}" width="{bw-4:.1f}" '
                     f'height="{h:.1f}" fill="{color}" rx="2"/>')
        parts.append(f'<text x="{x+bw/2:.1f}" y="{y-3:.1f}" text-anchor="middle" '
                     f'font-size="9">{fmt.format(v)}</text>')
        parts.append(f'<text x="{x+bw/2:.1f}" y="{height-pad_b+14}" '
                     f'text-anchor="middle" font-size="9">{lab}</text>')
    parts.append(f'<line x1="{pad_l}" y1="{height-pad_b}" x2="{width-10}" '
                 f'y2="{height-pad_b}" stroke="#999"/>')
    parts.append("</svg>")
    return "".join(parts)


def svg_heatmap(matrix, title, width=640, height=640) -> str:
    n = 17
    vmax = max((max(row) for row in matrix), default=0) or 1
    pad = 46
    cell = (width - pad - 10) / n
    parts = [f'<svg viewBox="0 0 {width} {height}" style="{_SVG_CSS}" '
             f'xmlns="http://www.w3.org/2000/svg">',
             f'<text x="{width/2}" y="16" text-anchor="middle" font-size="13" '
             f'font-weight="600">{title}</text>',
             f'<text x="{width/2}" y="{height-4}" text-anchor="middle" '
             f'font-size="11">Predicted SDG →</text>',
             f'<text x="12" y="{height/2}" text-anchor="middle" font-size="11" '
             f'transform="rotate(-90 12 {height/2})">Reference SDG →</text>']
    for i in range(n):
        for j in range(n):
            v = matrix[i][j]
            t = v / vmax
            col = f"rgb({int(255-180*t)},{int(255-120*t)},{int(255-60*t)})" \
                  if v else "#f7f7f5"
            x = pad + j * cell
            y = 30 + i * cell
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell-1:.1f}" '
                         f'height="{cell-1:.1f}" fill="{col}"/>')
            if v:
                parts.append(f'<text x="{x+cell/2:.1f}" y="{y+cell/2+3:.1f}" '
                             f'text-anchor="middle" font-size="8">{v}</text>')
        parts.append(f'<text x="{pad-6}" y="{30+i*cell+cell/2+3:.1f}" '
                     f'text-anchor="end" font-size="9">{i+1}</text>')
        parts.append(f'<text x="{pad+i*cell+cell/2:.1f}" y="{30+n*cell+12:.1f}" '
                     f'text-anchor="middle" font-size="9">{i+1}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_scatter(xs, ys, title, xlabel, ylabel, width=560, height=420) -> str:
    if not xs:
        return ""
    pad_l, pad_b, pad_t = 50, 46, 28
    xmin, xmax = min(xs), max(xs) or 1
    ymin, ymax = min(ys), max(ys) or 1
    xr = (xmax - xmin) or 1
    yr = (ymax - ymin) or 1
    def X(v): return pad_l + (v - xmin) / xr * (width - pad_l - 16)
    def Y(v): return height - pad_b - (v - ymin) / yr * (height - pad_b - pad_t)
    parts = [f'<svg viewBox="0 0 {width} {height}" style="{_SVG_CSS}" '
             f'xmlns="http://www.w3.org/2000/svg">',
             f'<text x="{width/2}" y="16" text-anchor="middle" font-size="13" '
             f'font-weight="600">{title}</text>',
             f'<line x1="{pad_l}" y1="{height-pad_b}" x2="{width-16}" '
             f'y2="{height-pad_b}" stroke="#999"/>',
             f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" '
             f'y2="{height-pad_b}" stroke="#999"/>',
             f'<text x="{width/2}" y="{height-8}" text-anchor="middle" '
             f'font-size="11">{xlabel}</text>',
             f'<text x="14" y="{height/2}" text-anchor="middle" font-size="11" '
             f'transform="rotate(-90 14 {height/2})">{ylabel}</text>']
    for x, y in zip(xs, ys):
        parts.append(f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="4" '
                     f'fill="#2f6f4f" fill-opacity="0.55"/>')
    for v in (xmin, xmax):
        parts.append(f'<text x="{X(v):.1f}" y="{height-pad_b+14}" '
                     f'text-anchor="middle" font-size="9">{v:.1f}</text>')
    for v in (ymin, ymax):
        parts.append(f'<text x="{pad_l-6}" y="{Y(v)+3:.1f}" text-anchor="end" '
                     f'font-size="9">{v:.1f}</text>')
    parts.append("</svg>")
    return "".join(parts)


def write_html_report(val: dict, cur: dict, args, path: Path) -> None:
    scored = val["scored_records"]
    goals_lbl = [str(g) for g in ALL_GOALS]
    f1_chart = svg_bar_chart(goals_lbl,
                             [val["per_goal"][g]["f1"] for g in ALL_GOALS],
                             "Per-SDG F1 (method agreement vs. legacy reference)")
    ref_prev = svg_bar_chart(goals_lbl,
                             [val["per_goal"][g]["support_ref"] for g in ALL_GOALS],
                             "Reference label prevalence per SDG (modules)",
                             color="#8a6d3b", fmt="{:.0f}")
    pred_prev = svg_bar_chart(goals_lbl,
                              [val["per_goal"][g]["support_pred"] for g in ALL_GOALS],
                              "Pipeline prediction prevalence per SDG (modules)",
                              color="#31708f", fmt="{:.0f}")
    heat = svg_heatmap(val["cooccurrence"],
                       "Reference × Predicted SDG co-occurrence")
    si = [(r.ref_si, r.pred_conf_mean) for r in scored if r.ref_si is not None]
    scatter = svg_scatter([a for a, _ in si], [b for _, b in si],
                          "Legacy SI score vs. mean classifier confidence",
                          "SI score (legacy keyword method)",
                          "Mean confidence (pipeline)")
    prog_chart = svg_bar_chart(
        [f"{r['dataset']}·{r['programme'][:16]}" for r in cur["groups"]],
        [r["sdg_pct"] for r in cur["groups"]],
        "SDG-tagged module share per programme (%)", fmt="{:.1f}")

    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>SDG AI Lab Test — Validation Report</title>
<style>body{{max-width:900px;margin:2rem auto;padding:0 1rem;
font-family:Segoe UI,Helvetica,Arial,sans-serif;color:#222;line-height:1.5}}
h1{{font-size:1.5rem}} h2{{font-size:1.15rem;margin-top:2rem;
border-bottom:1px solid #ddd;padding-bottom:.3rem}}
.note{{background:#f6f4ec;border-left:4px solid #8a6d3b;padding:.6rem 1rem;
font-size:.92rem}} figure{{margin:1.2rem 0}}</style></head><body>
<h1>SDG Syllabus Analyzer — AI Lab Test Report</h1>
<p>EU Green Alliance · OVGU · UNESCO UNEVOC Centre Magdeburg —
model <code>{MODEL_NAME}</code>, unit <code>{args.unit}</code>,
prefilter <code>{'on' if not args.no_prefilter else 'off'}</code>,
dry-run <code>{args.dry_run}</code>,
confidence threshold <code>{CONFIDENCE_THRESHOLD}</code>.</p>
<div class="note"><b>Interpretation caveat.</b> The reference labels
(&ldquo;Most Likely SDG Associations&rdquo;) were produced by a legacy keyword
root-matching method, not by human annotators. All statistics below therefore
measure <b>agreement between two automated methods</b>, not accuracy against
ground truth. See METHODS_RESULTS_LIMITATIONS.md.</div>
<h2>Method agreement</h2>
<p>Modules scored: {val['n_modules_scored']} / {val['n_modules_total']}.
Micro P/R/F1: {_fmt(val['micro']['precision'])} /
{_fmt(val['micro']['recall'])} / {_fmt(val['micro']['f1'])} ·
macro-F1 (supported goals): {_fmt(val['macro_f1_supported'])} ·
mean Jaccard: {_fmt(val['mean_jaccard'])} ·
exact-set match: {_fmt(val['exact_match_rate'])}</p>
<figure>{f1_chart}</figure>
<figure>{ref_prev}</figure>
<figure>{pred_prev}</figure>
<h2>Confusion structure</h2>
<figure>{heat}</figure>
<h2>Continuous-score correlation</h2>
<p>Spearman ρ (n={val['spearman']['n']}): SI vs. mean confidence
{_fmt(val['spearman']['SI_vs_conf_mean'])}; SI vs. #predicted SDGs
{_fmt(val['spearman']['SI_vs_n_pred_goals'])}; SI vs. SDG-unit share
{_fmt(val['spearman']['SI_vs_sdg_unit_share'])}.</p>
<figure>{scatter}</figure>
<h2>Curriculum coverage</h2>
<figure>{prog_chart}</figure>
{'<div class="note">' + cur['note'] + '</div>' if cur['note'] else ''}
<p style="color:#777;font-size:.85rem">Generated by sdg_lab_test.py — all
charts are inline SVG, no external dependencies.</p>
</body></html>"""
    path.write_text(html, encoding="utf-8")


# ═════════════════════════════════════════════════════════════════════════════
# MAIN
# ═════════════════════════════════════════════════════════════════════════════

def main() -> None:
    ap = argparse.ArgumentParser(
        description="AI Lab Test — validate the SDG pipeline against real "
                    "spreadsheet module databases (ATU + OVGU)")
    ap.add_argument("--data-dir", type=Path, default=Path("./data_xlsx"),
                    help="Directory containing the four .xlsx files")
    ap.add_argument("--atu-raw",   default="ATU_sdg_list__3_.xlsx")
    ap.add_argument("--atu-pilot", default="ATU_Pilot.xlsx")
    ap.add_argument("--ovgu-raw",  default="OVGUmapping_BASS_and_MAPACS.xlsx")
    ap.add_argument("--ovgu-pilot", default="OVGU_Pilot.xlsx")
    ap.add_argument("--dataset", choices=["atu", "ovgu", "all"], default="all")
    ap.add_argument("--unit", choices=["module", "paragraph", "sentence", "section"],
                    default="module",
                    help="Unit of analysis. 'module' (default) matches the "
                         "granularity of the reference labels; other values "
                         f"reuse sdg_pipeline.segment() (config default: "
                         f"{MEASUREMENT_UNIT})")
    ap.add_argument("--dry-run", action="store_true",
                    help="Keyword prefilter only — no LLM calls (seconds)")
    ap.add_argument("--sample", type=int, default=0, metavar="N",
                    help="Classify only the first N modules per dataset")
    ap.add_argument("--no-prefilter", action="store_true",
                    help="Send every unit to the LLM (recommended for "
                         "validation runs: SDG-4 keywords like 'education' "
                         "match nearly every syllabus and would bypass the LLM)")
    ap.add_argument("--no-cache", action="store_true",
                    help="Ignore and do not write the resume cache")
    ap.add_argument("--ovgu-ma-offset-fix", action="store_true",
                    help="Apply the suspected +11-row SDG label realignment "
                         "in the OVGU MA pilot sheet (see DATA_QUALITY_NOTE.md "
                         "§5 — confirm with the data owner first)")
    ap.add_argument("--output", type=Path, default=Path("./lab_output"))
    args = ap.parse_args()

    if args.dry_run and args.no_prefilter:
        ap.error("--dry-run with --no-prefilter would classify nothing")

    args.output.mkdir(parents=True, exist_ok=True)
    paths = {"atu_raw": args.data_dir / args.atu_raw,
             "atu_pilot": args.data_dir / args.atu_pilot,
             "ovgu_raw": args.data_dir / args.ovgu_raw,
             "ovgu_pilot": args.data_dir / args.ovgu_pilot}
    for k, p in paths.items():
        if args.dataset != "all" and not k.startswith(args.dataset):
            continue
        if not p.exists():
            log.error(f"Missing input file: {p}")
            sys.exit(1)

    log.info("─" * 60)
    log.info(f"Model      : {MODEL_NAME} @ {OLLAMA_BASE_URL}")
    log.info(f"Unit       : {args.unit}   Prefilter: "
             f"{'OFF (forced LLM)' if args.no_prefilter else ('on' if USE_KEYWORD_PREFILTER else 'off (config)')}")
    log.info(f"Dry-run    : {args.dry_run}   Sample: {args.sample or 'all'}")
    log.info(f"Output     : {args.output}")
    log.info("─" * 60)

    # 1 — ingest & join
    records: list[ModuleRecord] = []
    diags = []
    if args.dataset in ("atu", "all"):
        r, d = load_atu(paths); records += r; diags.append(d)
    if args.dataset in ("ovgu", "all"):
        r, d = load_ovgu(paths, ma_offset_fix=args.ovgu_ma_offset_fix)
        records += r; diags.append(d)
    (args.output / "join_diagnostics.json").write_text(
        json.dumps(diags, indent=2, ensure_ascii=False), encoding="utf-8")

    n_norep = sum(1 for r in records if r.ref_goals is None)
    n_notext = sum(1 for r in records if not r.fields)
    log.info(f"Loaded {len(records)} modules "
             f"({n_norep} without reference labels, {n_notext} without text)")

    if args.sample:
        by_ds: dict[str, list[ModuleRecord]] = {}
        for r in records:
            by_ds.setdefault(r.dataset, []).append(r)
        records = [r for lst in by_ds.values() for r in lst[:args.sample]]
        log.info(f"--sample {args.sample}: {len(records)} modules retained")

    # 2 — classify (reusing pipeline logic)
    use_prefilter = (USE_KEYWORD_PREFILTER and not args.no_prefilter)
    classify_records(records, args.unit,
                     dry_run=args.dry_run, use_prefilter=use_prefilter,
                     cache_path=args.output / "llm_cache.jsonl",
                     use_cache=not args.no_cache)

    # 3 — validation vs. reference labels (overall + per dataset, because the
    #     ATU and OVGU reference labels differ sharply in breadth — ATU lists
    #     many candidate goals per module, OVGU 'Most Likely' is often a single
    #     goal — so pooled metrics can mislead)
    val = compute_validation(records)
    val["per_dataset"] = {}
    for ds in sorted({r.dataset for r in records}):
        sub = compute_validation([r for r in records if r.dataset == ds])
        val["per_dataset"][ds] = {
            "n": sub["n_modules_scored"], "micro": sub["micro"],
            "mean_jaccard": sub["mean_jaccard"],
            "binary_any_sdg": sub["binary_any_sdg"],
        }

    # 4 — curriculum analysis
    cur = compute_curriculum(records)

    # 5 — outputs
    write_results_csv(records, args.output / "results_per_module.csv")
    write_audit_jsonl(records, args.output / "llm_audit.jsonl")
    write_metric_csvs(val, cur, args.output)
    write_results_md(val, cur, args, args.output / "results_section.md")
    write_html_report(val, cur, args, args.output / "report.html")

    log.info("Outputs written:")
    for name in ["results_per_module.csv", "per_goal_metrics.csv",
                 "per_programme.csv", "llm_audit.jsonl",
                 "join_diagnostics.json", "results_section.md", "report.html"]:
        log.info(f"  {args.output / name}")
    m = val["micro"]
    log.info(f"Micro P/R/F1 = {_fmt(m['precision'])}/{_fmt(m['recall'])}/"
             f"{_fmt(m['f1'])}   mean Jaccard = {_fmt(val['mean_jaccard'])}")
    if args.dry_run:
        log.info("Dry-run complete. Re-run without --dry-run (add "
                 "--no-prefilter for the full validation) once Ollama is up.")


if __name__ == "__main__":
    main()
