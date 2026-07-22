# Data-Quality Note — AI Lab Test input files
EU Green Alliance · OVGU · UNESCO UNEVOC Centre Magdeburg
Files inspected: `ATU_sdg_list__3_.xlsx`, `ATU_Pilot.xlsx`, `OVGU_Pilot.xlsx`, `OVGUmapping_BASS_and_MAPACS.xlsx`
All findings below were verified programmatically against the actual files; row/column references are exact.

## 1. Corpus size and join structure (differs from the project brief)

The brief described "~1000 rows" (raw) and "804 rows" (pilot). The actual files contain:

| Pair | Raw rows | Pilot rows | CKEY overlap | Duplicates |
|---|---:|---:|---|---|
| ATU (`sdg_list (3)` ↔ `Sheet1`) | 78 | 78 | 78/78 = 100% | none |
| OVGU BA (`B.A. Social Sciences` ↔ `BA in Social Sciences`) | 17 | 17 | 17/17 | none |
| OVGU MA (`M.A. Peace and Conflict Studies` ↔ `MA in Peace & Conflict Studies`) | 11 | 11 (+5 fully empty rows) | 11/11 | none |

**Handling:** the harness computes and logs join diagnostics on every run (`join_diagnostics.json`) instead of assuming these numbers, so it remains correct if larger files arrive later.

**Consequence for statistics:** n = 95 modules with both text and reference labels. Per-goal agreement statistics on this sample have wide uncertainty; Wilson 95% CIs are reported on all proportions.

## 2. Temporal structure is degenerate in the supplied data

- ATU: exactly **one Programme** (`GA_OIHMG_H08`) and **one Term** (2017).
- OVGU: **no Term column at all** (two programmes: BA, MA — a cross-sectional contrast only).

**Handling:** the programme×term aggregation and the `Δpp / Δrel%` formulas from the project brief are fully implemented and activate automatically when ≥2 terms per programme exist; with the current data the harness prints an explicit "temporal delta analysis not possible" note rather than fabricating a pre/post result.

## 3. OVGU text and labels live in different workbooks

- `OVGU_Pilot.xlsx`, MA sheet: the text columns (`DESCRIPTION.Overview`, `SYLLABUS`, `Aims`, `TOTALOUTCOME`) are **empty for all rows**. The BA sheet has text, but with pilot-style re-encoding damage.
- `OVGUmapping_BASS_and_MAPACS.xlsx` holds the authoritative raw text for both programmes, including a `MODULEAIMS` column absent from the pilot, but its header row is **row 2** (row 1 is a title banner such as `Bachelor of Arts "Social Sciences" at OVGU`).

**Handling:** OVGU text is always taken from the mapping workbook (`header=1`), labels from the pilot workbook, joined on normalized CKEY.

## 4. CKEY hygiene

- Trailing whitespace in real keys: `'WPM12 '` (BA, both workbooks), `'PM5 '` (MA).
- Non-code keys used as CKEYs: `Optional Area`, `Internship`, `Colloquium and Bachelor Thesis`, `Module 10`, `Module 11`.
- ATU `SUBJ`/`CRSE` are empty; OVGU `SUBJ` repeats the title.

**Handling:** `normalize_ckey()` = to-string → collapse whitespace runs → strip → uppercase, applied to every source before joining. The raw key is preserved in `ckey_raw` for the audit trail.

## 5. ⚠ Suspected row misalignment in the OVGU MA pilot sheet (open question)

In `OVGU_Pilot.xlsx` / `MA in Peace & Conflict Studies`:

- Modules **PM1–PM5** have `Unique RKs Found`, SI scores, and AASHE categories, but **empty** `Most Likely SDG Associations` / `possible SDGs to consider`.
- Rows 12–16 of the sheet have **no CKEY** but **do** contain SDG associations (e.g. `17 | 12,14,15,17,6,8,9`).
- The pattern is consistent with an exact **+11-row vertical paste offset**: PM4 ("No sustainability Element") maps onto the one orphan row that is empty, as expected.

**Handling:** by default the harness treats PM1–PM5 as **unlabeled** (conservative — they are excluded from agreement metrics). The realignment can be applied explicitly with `--ovgu-ma-offset-fix`, which logs a warning. **Please confirm against the original scoring records before enabling the fix in any reported result.**

## 6. Character-encoding corruption (three distinct classes)

| Class | Example in file | Source file(s) | Root cause |
|---|---|---|---|
| C1 HTML entities | `L&oacute;n` → `Lón` | all | HTML export upstream |
| C2 openpyxl control escapes | `â_x0080__x0099_` → `’` (578 occurrences sampled) | `ATU_sdg_list` | UTF-8 bytes stored as characters; Excel/openpyxl escapes the C1 control range as `_xNNNN_` |
| C3 double-encoded UTF-8 | `Ã¢Â\x80Â\x99` → `’`, `Ã©` → `é`, `Â\xa0` → NBSP (2500+ occurrences) | both pilot files, mapping file | Oracle `CONVERT(...,'AL32UTF8','WE8ISO8859P1')` output read back as cp1252/latin-1 |

**Handling** (`clean_text()` in `sdg_lab_test.py`, applied identically to every text field of every source so that comparisons are not confounded):
1. `html.unescape` (C1);
2. `_xNNNN_` → `chr(0xNNNN)` (C2, which turns the ATU case into a C3 case);
3. iterative strict `cp1252`→`utf-8` round-trip with `latin-1` fallback, ≤3 passes (C3, including double/triple encoding); strings that are already clean fail the strict encode and are left untouched — verified on real samples;
4. control characters and NBSP → space, whitespace-run collapse.

Verification: after cleaning, **zero** residual `_xNNNN_`, `Ã.`, `Â.` or `&…;` patterns remain in any exported excerpt (checked over all 106 modules; 266 repair operations logged). The per-module repair count is exported in `results_per_module.csv` (`encoding_repairs`).

## 7. Reference-label semantics differ between ATU and OVGU

- **ATU:** `Most Likely SDG Associations` is a **broad** list (median ~5 goals/module; e.g. `14,15,17,2,3,4,5,6,9`), `Other possible SDGs to consider?` a subset of it.
- **OVGU:** `Most Likely SDG Associations` is **narrow** (often a single goal), and `possible SDGs to consider` is the broad candidate list — the column roles are effectively swapped relative to ATU.
- ATU has 4 modules without any reference labels (`HOSP06089`, `INFO06044`, `FREN07002`, `SPAN07002`); OVGU BA has 2 (`Internship`, `Colloquium and Bachelor Thesis`).
- Modules categorized by AASHE as "No sustainability" **still** carry SDG associations in ATU (e.g. `INFO06056`: SI = 2.09, AASHE "No sustainability", labels `11,12,17`) — the legacy labels are candidate associations, not confirmed content.

**Handling:** metrics are reported pooled **and per dataset**; the binary "any SDG" agreement is computed under two operationalizations (label-set non-empty vs. AASHE-based). Both `Most Likely` and the secondary column are exported per module.

## 8. Keyword-prefilter degeneracy on syllabus corpora

`SDG_KEYWORDS[4]` (Quality Education) includes "education", "learning", "teaching", "curriculum", "competency". On a corpus of course syllabi these match almost universally: at module granularity, **72 of 106 modules (68%)** are resolved by the prefilter alone (nearly all via SDG 4) and would never reach the LLM, with the fixed prefilter confidence 0.85.

**Handling:** the harness records keyword-matched goals separately (`keyword_goals` column) and offers `--no-prefilter` to force full LLM classification. **For validation runs, `--no-prefilter` is recommended**; for production speed, the prefilter remains available unchanged. Longer-term, consider removing generic pedagogy terms from goal 4 or requiring them to co-occur with a sustainability term.

## 9. Miscellaneous

- ATU `Teaching Method` is empty throughout; the pilot's `TEACHINGMETHOD` duplicates the Title in several rows — excluded from the classified text.
- Pilot column headers embed Oracle `CONVERT(...)` expressions and, in one case, an embedded newline; columns are therefore located by substring match, not exact name.
- The blank spacer column (index 8) in both pilot files is ignored.
- All SDG label values parse cleanly to integers 1–17 (no out-of-range or non-numeric values found).
