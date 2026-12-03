"""Compare s4pipe outputs across machines / models.  Codes and numbers only: the `evidence`
column (model quotes) and audit/cache files are never read into the report.

Run from the project root:
  PYTHONPATH=. python compare_runs.py --det mac=output/mac dgx=output/dgx_qwen \
      --llm "Mac gemma3:12b=output/mac" "DGX gemma3:12b=output/dgx_gemma" "DGX qwen3.8:27b=output/dgx_qwen" \
      --report output/comparison
"""
import argparse
import hashlib
import itertools
import json
from collections import Counter
from pathlib import Path

import pandas as pd

from s4pipe.metrics import cohens_kappa
from s4pipe.scoring import spearman

THEMES = ["ENV_SUS", "CLIMATE", "BIODIV"]
DET_FILES = ["baseline/GCI-HE_2023_reproduced.csv", "baseline/reproduction_check.csv",
             "baseline/GCI-HE_2023_M2_fixed.csv", "baseline/modules_M2_fixed.csv",
             "baseline/delta_2023rule_vs_M2fixed.csv",
             "gold/predictions_M2_strict.csv", "gold/predictions_M2_strict.json",
             "gold/predictions_M2_compound.csv", "gold/predictions_M2_compound.json"]


def sha(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def jload(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def strip(preds: dict) -> dict:
    """Keep only codes; drop evidence and anything textual."""
    keep = ("scope", "themes", "mode", "sdgs", "confidence", "status", "attempts", "nachhaltig_lasting")
    return {u: {k: v.get(k) for k in keep} for u, v in preds.items()}


def nkey(v):
    return v if v is not None else "∅"


# ── 1. deterministic layer ────────────────────────────────────────────────
def det_compare(runs: dict[str, Path]) -> dict:
    names = list(runs)
    rows = []
    for f in DET_FILES:
        hs = {n: sha(runs[n] / f) for n in names}
        row = {"file": f, **{f"sha_{n}": (h or "MISSING")[:12] for n, h in hs.items()},
               "identical": len(set(hs.values())) == 1 and None not in hs.values()}
        if not row["identical"] and f.endswith(".csv") and None not in hs.values():
            a, b = (pd.read_csv(runs[n] / f, encoding="utf-8-sig", dtype=str) for n in names[:2])
            a, b = a.drop(columns=["evidence"], errors="ignore"), b.drop(columns=["evidence"], errors="ignore")
            if a.shape == b.shape and list(a.columns) == list(b.columns):
                row["differing_cells"] = int((a.fillna("∅") != b.fillna("∅")).to_numpy().sum())
            else:
                row["differing_cells"] = f"shape {a.shape} vs {b.shape}"
        rows.append(row)
    env = {}
    for n in names:
        m = jload(runs[n] / "baseline" / "run_manifest_baseline.json") or {}
        env[n] = {"environment": m.get("environment"), "packages": m.get("packages"),
                  "git_commit": m.get("git_commit"),
                  "input_hashes_equal_to_first": None}
        env[n]["_inputs"] = {Path(k).name: v for k, v in (m.get("inputs") or {}).items()}
    first = env[names[0]]["_inputs"]
    for n in names:
        env[n]["input_hashes_equal_to_first"] = env[n].pop("_inputs") == first
    return {"files": rows, "env": env, "all_identical": all(r["identical"] for r in rows)}


# ── 2. gold-run LLM layer ─────────────────────────────────────────────────
def load_gold(run_dir: Path, tag="M3_ollama"):
    j = jload(run_dir / "gold" / f"predictions_{tag}.json")
    if j is None:
        return None, None, None
    meta = pd.read_csv(run_dir / "gold" / f"predictions_{tag}.csv", encoding="utf-8-sig",
                       usecols=["unit_id", "lang", "stratum"]).set_index("unit_id")
    man = jload(run_dir / "gold" / f"run_manifest_gold_{tag}.json") or {}
    return strip(j), meta, man


def run_summary(name, preds, meta, man, timing) -> dict:
    ok = {u: p for u, p in preds.items() if p["status"] == "ok"}
    llm = man.get("llm", {})
    s = {"run": name, "model": llm.get("model"), "digest": (llm.get("model_digest") or "")[:12],
         "ollama": llm.get("ollama_version"), "think_sent": llm.get("think_sent"),
         "platform": (man.get("environment") or {}).get("platform"),
         "python": (man.get("environment") or {}).get("python"),
         "git_commit": (man.get("git_commit") or "")[:7], "prompt_sha": (man.get("prompt_sha256") or "")[:12],
         "n_units": len(preds), "n_ok": len(ok), "llm_stats": man.get("llm_stats"),
         "scope": dict(Counter(nkey(p["scope"]) for p in preds.values())),
         "themes": {t: sum(t in (p["themes"] or []) for p in ok.values()) for t in THEMES},
         "mode": dict(Counter(nkey(p["mode"]) for p in ok.values() if p["scope"] != "out")),
         "mean_confidence": (round(sum(c) / len(c), 3) if (c := [p["confidence"] for p in ok.values()
                                                                   if p["confidence"] is not None]) else None),
         "sdg_counts": dict(Counter(s for p in ok.values() for s in (p["sdgs"] or [])).most_common(6))}
    by = {}
    for lg, grp in meta.groupby("lang"):
        ids = [u for u in grp.index if u in ok]
        by[lg] = {"n": len(ids), "in_or_partial": sum(ok[u]["scope"] != "out" for u in ids)}
    s["by_lang"] = by
    t = None
    for k, v in (timing or {}).items():
        if k.startswith("gold/"):
            t = v
    s["timing"] = t
    return s


def pair_agreement(a: dict, b: dict) -> dict:
    ids = sorted(i for i in set(a) & set(b) if a[i].get("scope") and b[i].get("scope"))
    ba = [a[i]["scope"] != "out" for i in ids]
    bb = [b[i]["scope"] != "out" for i in ids]
    r = {"n": len(ids),
         "bin_agree": round(sum(x == y for x, y in zip(ba, bb)) / len(ids), 4) if ids else None,
         "bin_kappa": cohens_kappa(ba, bb),
         "scope3_agree": round(sum(a[i]["scope"] == b[i]["scope"] for i in ids) / len(ids), 4) if ids else None,
         "scope3_kappa": cohens_kappa([a[i]["scope"] for i in ids], [b[i]["scope"] for i in ids]),
         "identical_theme_sets": sum(sorted(a[i]["themes"] or []) == sorted(b[i]["themes"] or []) for i in ids),
         "identical_full_code": sum(a[i]["scope"] == b[i]["scope"]
                                    and sorted(a[i]["themes"] or []) == sorted(b[i]["themes"] or [])
                                    and a[i].get("mode") == b[i].get("mode")
                                    and sorted(a[i].get("sdgs") or []) == sorted(b[i].get("sdgs") or [])
                                    for i in ids)}
    for t in THEMES:
        r[f"kappa_{t}"] = cohens_kappa([t in (a[i]["themes"] or []) for i in ids],
                                       [t in (b[i]["themes"] or []) for i in ids])
    r["confusion_scope"] = {f"{x}→{y}": n for (x, y), n in
                            sorted(Counter((a[i]["scope"], b[i]["scope"]) for i in ids).items())}
    r["differing_units"] = [{"unit_id": i, "scope_a": a[i]["scope"], "scope_b": b[i]["scope"],
                             "themes_a": a[i]["themes"], "themes_b": b[i]["themes"],
                             "mode_a": a[i].get("mode"), "mode_b": b[i].get("mode"),
                             "conf_a": a[i].get("confidence"), "conf_b": b[i].get("confidence")}
                            for i in ids if a[i]["scope"] != b[i]["scope"]
                            or sorted(a[i]["themes"] or []) != sorted(b[i]["themes"] or [])]
    return r


# ── 3. HE probe ───────────────────────────────────────────────────────────
def he_tables(runs: dict[str, Path]) -> dict:
    out = {"gci": [], "agreement": {}, "units": {}}
    preds = {}
    for n, d in runs.items():
        he = d / "he"
        p = jload(he / "predictions_M3_ollama.json")
        if p is None:
            continue
        preds[n] = strip(p)
        man = jload(he / "run_manifest_he_M3_ollama.json") or {}
        out["units"][n] = {"n_modules": man.get("n_modules"), "n_units": man.get("n_units"),
                           "llm_stats": man.get("llm_stats"),
                           "scope": dict(Counter(nkey(v["scope"]) for v in preds[n].values()))}
        for variant, f in [("M2_fixed", "GCI-HE_M2_fixed.csv"), ("filtered", "GCI-HE_M3_ollama_filtered.csv"),
                           ("semantic", "GCI-HE_M3_ollama_semantic.csv")]:
            if (he / f).exists():
                df = pd.read_csv(he / f, encoding="utf-8-sig")
                for _, r in df.iterrows():
                    out["gci"].append({"run": n, "variant": variant, "programme": r["programme"],
                                       "n_modules": int(r["n_modules"]),
                                       "GCI": None if pd.isna(r["GCI_0_100"]) else float(r["GCI_0_100"]),
                                       "validity": r["validity"]})
    for a, b in itertools.combinations(preds, 2):
        ag = pair_agreement(preds[a], preds[b])
        ag.pop("differing_units")
        out["agreement"][f"{a} | {b}"] = ag
    return out


def gci_rank_rho(gci_rows, run_a, run_b, variant):
    ia = {r["programme"]: r["GCI"] for r in gci_rows if r["run"] == run_a and r["variant"] == variant}
    ib = {r["programme"]: r["GCI"] for r in gci_rows if r["run"] == run_b and r["variant"] == variant}
    ps = [p for p in sorted(set(ia) & set(ib)) if ia[p] is not None and ib[p] is not None]
    if len(ps) < 3:
        return None
    return {"rho": spearman([ia[p] for p in ps], [ib[p] for p in ps]), "n": len(ps),
            "mean_abs_delta": round(sum(abs(ia[p] - ib[p]) for p in ps) / len(ps), 2)}


def _split(name: str) -> tuple[str, str]:
    """'Mac gemma3:12b' → ('Mac', 'gemma3:12b'); 'M2 keywords (strict)' → ('–', 'keyword rule (strict)')."""
    if name.startswith("M2"):
        return "both (identical)", "keyword rule M2 " + name.split("(")[-1].rstrip(")")
    m, mod = name.split(" ", 1)
    return m, mod


def _pair_kind(a: str, b: str) -> str:
    if a.startswith("M2") or b.startswith("M2"):
        return "LLM vs keyword rule"
    (ma, xa), (mb, xb) = _split(a), _split(b)
    if xa == xb:
        return "same model, other machine"
    if ma == mb:
        return "same machine, other model"
    return "other machine and model"


STEP_LOGS = [  # (step label, log file, line selector)
    ("tests (pytest)", "pytest.log", lambda ls: [l for l in ls if "passed" in l][-1:]),
    ("baseline: 2023 reproduction", "baseline.log", lambda ls: [l for l in ls if l.startswith("Max abs.")]),
    ("baseline: fixed M2 vs 2023 rule", "baseline.log", lambda ls: [l for l in ls if l.startswith("Fixed M2")]),
    ("gold-run M2 strict", "gold_m2_strict.log", lambda ls: [l for l in ls if "units coded" in l]),
    ("gold-run M2 compound", "gold_m2_compound.log", lambda ls: [l for l in ls if "units coded" in l]),
    ("check gemma3:12b", "check_gemma.log", lambda ls: [l for l in ls if "checks" in l][-1:]),
    ("gold-run M3 gemma3:12b", "gold_m3_gemma.log", lambda ls: [l for l in ls if "units coded" in l]),
    ("he-run M3 probe gemma3:12b", "he_m3_gemma_s10.log", lambda ls: [l.strip() for l in ls if l.startswith("M3_ollama:") or "M2 vs M3" in l]),
    ("check qwen3.8:27b", "check_qwen.log", lambda ls: [l for l in ls if "checks" in l][-1:]),
    ("gold-run M3 qwen3.8:27b", "gold_m3_qwen.log", lambda ls: [l for l in ls if "units coded" in l]),
    ("he-run M3 probe qwen3.8:27b", "he_m3_qwen_s10.log", lambda ls: [l.strip() for l in ls if l.startswith("M3_ollama:") or "M2 vs M3" in l]),
]


def step_rows(log_dirs: dict[str, Path]) -> list[dict]:
    import re
    rows = []
    for label, fn, sel in STEP_LOGS:
        for machine, d in log_dirs.items():
            p = d / fn
            if not p.exists():
                continue
            lines = [l.rstrip() for l in p.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
            got = sel(lines)
            # drop absolute paths from "→ output/..." and keep it short
            txt = " | ".join(re.sub(r"\s*→\s*\S+$", "", g) for g in got) or "(no summary line; see log)"
            rows.append({"step": label, "machine": machine, "result": txt})
    return rows


def write_datasets(res: dict, out: Path, det_runs: dict, llm_runs: dict, log_dirs: dict | None = None) -> None:
    """Numbers-only JSON datasets {rows, meta} for the report page; meta carries this script."""
    out.mkdir(parents=True, exist_ok=True)
    code = Path(__file__).read_text(encoding="utf-8")
    inputs = "; ".join(f"{k} = {v}" for k, v in {**det_runs, **llm_runs}.items())
    meta = [{"label": "compare_runs.py", "value": code, "type": "code", "lang": "python"},
            {"label": "Inputs", "value": inputs},
            {"label": "Pipeline", "value": "s4pipe 0.3.0, commit a778c6a; run 2026-12-02"}]

    def w(name, rows):
        (out / f"{name}.json").write_text(json.dumps({"rows": rows, "meta": meta}, ensure_ascii=False,
                                                     indent=1, default=str), encoding="utf-8")

    # 1 deterministic files
    det = res["deterministic"]
    names = list(det_runs)
    w("det_files", [{"file": r["file"], "sha_" + names[0]: r[f"sha_{names[0]}"],
                     "sha_" + names[1]: r[f"sha_{names[1]}"], "identical": "yes" if r["identical"] else "no",
                     "differing_cells": r.get("differing_cells", 0)} for r in det["files"]])
    # 2 environment + gold run summaries (one row per run)
    rows = []
    for s in res["gold_summary"]:
        machine, model = _split(s["run"])
        t = s.get("timing") or {}
        lat = t.get("latency_s") or {}
        ls_ = s.get("llm_stats") or {}
        sc = s["scope"]
        bl = s["by_lang"]
        rows.append({"run": s["run"], "machine": machine, "model": model, "digest": s["digest"],
                     "ollama": s["ollama"], "think": s["think_sent"].split(" (")[0] if s["think_sent"] else None,
                     "python": s["python"], "platform": s["platform"], "commit": s["git_commit"],
                     "prompt_sha": s["prompt_sha"], "units": s["n_units"], "coded": s["n_ok"],
                     "failed": s["n_units"] - s["n_ok"], "retries": ls_.get("retries"),
                     "in": sc.get("in", 0), "partial": sc.get("partial", 0), "out": sc.get("out", 0),
                     "ENV_SUS": s["themes"]["ENV_SUS"], "CLIMATE": s["themes"]["CLIMATE"],
                     "BIODIV": s["themes"]["BIODIV"], "mean_confidence": s["mean_confidence"],
                     "en_in_or_partial": bl.get("en", {}).get("in_or_partial"), "en_coded": bl.get("en", {}).get("n"),
                     "de_in_or_partial": bl.get("de", {}).get("in_or_partial"), "de_coded": bl.get("de", {}).get("n"),
                     "median_s_per_call": lat.get("median"), "p90_s_per_call": lat.get("p90"),
                     "wall_clock_min": t.get("wall_clock_min"),
                     "output_tokens_mean": (t.get("output_tokens") or {}).get("mean")})
    w("gold_runs", rows)
    # 3 pairwise agreement
    prow = []
    for pair, ag in res["gold_pairs"].items():
        a, b = pair.split(" | ")
        prow.append({"pair": pair, "run_a": a, "run_b": b, "comparison": _pair_kind(a, b), "n": ag["n"],
                     "binary_agreement": ag["bin_agree"], "binary_kappa": ag["bin_kappa"],
                     "scope3_agreement": ag["scope3_agree"], "scope3_kappa": ag["scope3_kappa"],
                     "kappa_ENV_SUS": ag["kappa_ENV_SUS"], "kappa_CLIMATE": ag["kappa_CLIMATE"],
                     "kappa_BIODIV": ag["kappa_BIODIV"], "identical_full_code": ag["identical_full_code"],
                     "units_differing": len(ag["differing_units"])})
    w("gold_pairs", prow)
    # 4 scope confusion per LLM pair
    crow = []
    for pair, ag in res["gold_pairs"].items():
        if "M2" in pair:
            continue
        for k, n in ag["confusion_scope"].items():
            x, y = k.split("→")
            crow.append({"pair": pair, "scope_a": x, "scope_b": y, "units": n})
    w("gold_confusion", crow)
    # 5 strata
    srow = []
    for st, d in (res.get("gold_by_stratum") or {}).items():
        for run, v in d.items():
            if run == "n":
                continue
            srow.append({"stratum": st, "run": run, "units_in_stratum": d["n"], "in_or_partial": v})
    w("gold_strata", srow)
    # 6 HE probe
    w("he_gci", res["he_probe"]["gci"])
    hrow = []
    for pair, ag in res["he_probe"]["agreement"].items():
        a, b = pair.split(" | ")
        hrow.append({"pair": pair, "comparison": _pair_kind(a, b), "n_units": ag["n"],
                     "binary_agreement": ag["bin_agree"], "binary_kappa": ag["bin_kappa"],
                     "scope3_kappa": ag["scope3_kappa"], "identical_full_code": ag["identical_full_code"]})
    w("he_pairs", hrow)
    if log_dirs:
        w("steps", step_rows(log_dirs))
    w("he_runs", [{"run": run, "modules": u["n_modules"], "units": u["n_units"],
                   "failed": (u.get("llm_stats") or {}).get("failed"),
                   "in": u["scope"].get("in", 0), "partial": u["scope"].get("partial", 0),
                   "out": u["scope"].get("out", 0)} for run, u in res["he_probe"]["units"].items()])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--det", nargs="+", required=True, help="name=dir for the deterministic layer")
    ap.add_argument("--llm", nargs="+", required=True, help="name=dir with gold/predictions_M3_ollama.json")
    ap.add_argument("--m2", required=True, help="dir with gold/predictions_M2_*.json (reference)")
    ap.add_argument("--report", required=True)
    ap.add_argument("--logs", nargs="*", default=[], help="machine=log dir")
    a = ap.parse_args()
    det_runs = {k: Path(v) for k, v in (x.split("=", 1) for x in a.det)}
    llm_runs = {k: Path(v) for k, v in (x.split("=", 1) for x in a.llm)}
    rep = Path(a.report)
    rep.mkdir(parents=True, exist_ok=True)

    res = {"deterministic": det_compare(det_runs)}

    gold, summ = {}, []
    meta_any = None
    for n, d in llm_runs.items():
        p, meta, man = load_gold(d)
        if p is None:
            print(f"!! no gold M3 predictions in {d}")
            continue
        gold[n], meta_any = p, meta
        summ.append(run_summary(n, p, meta, man, jload(d / "timing_summary.json")))
    m2dir = Path(a.m2)
    for v in ("strict", "compound"):
        j = jload(m2dir / "gold" / f"predictions_M2_{v}.json")
        if j:
            gold[f"M2 keywords ({v})"] = strip(j)
            p2, meta2, man2 = load_gold(m2dir, f"M2_{v}")
            summ.append(run_summary(f"M2 keywords ({v})", p2, meta2, man2, None))
    res["gold_summary"] = summ
    res["gold_pairs"] = {}
    for x, y in itertools.combinations(gold, 2):
        if x.startswith("M2") and y.startswith("M2"):
            continue
        res["gold_pairs"][f"{x} | {y}"] = pair_agreement(gold[x], gold[y])

    # per-stratum in-scope rates (stratum = how the gold sample was drawn)
    if meta_any is not None:
        strat = {}
        for n, p in gold.items():
            for st, grp in meta_any.groupby("stratum"):
                ids = [u for u in grp.index if u in p and p[u]["scope"]]
                strat.setdefault(st, {"n": len(grp)})[n] = sum(p[u]["scope"] != "out" for u in ids)
        res["gold_by_stratum"] = strat

    res["he_probe"] = he_tables(llm_runs)
    names = list(llm_runs)
    res["he_probe"]["gci_rho"] = {f"{x} | {y} [{v}]": gci_rank_rho(res["he_probe"]["gci"], x, y, v)
                                  for x, y in itertools.combinations(names, 2)
                                  for v in ("M2_fixed", "filtered", "semantic")}

    (rep / "comparison.json").write_text(json.dumps(res, indent=2, ensure_ascii=False, default=str),
                                         encoding="utf-8")
    diff_rows = []
    for pair, ag in res["gold_pairs"].items():
        for d in ag["differing_units"]:
            diff_rows.append({"pair": pair, **{k: (";".join(v) if isinstance(v, list) else v)
                                               for k, v in d.items()}})
    pd.DataFrame(diff_rows).to_csv(rep / "gold_unit_differences.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(res["he_probe"]["gci"]).to_csv(rep / "he_probe_gci.csv", index=False, encoding="utf-8-sig")
    log_dirs = {k: Path(v) for k, v in (x.split("=", 1) for x in a.logs)}
    write_datasets(res, rep / "datasets", det_runs, llm_runs, log_dirs)
    print(json.dumps({k: v for k, v in res.items() if k != "gold_pairs"}, indent=1, ensure_ascii=False,
                     default=str)[:6000])
    for pair, ag in res["gold_pairs"].items():
        print(f"{pair:<60} n={ag['n']} bin={ag['bin_agree']} κ={ag['bin_kappa']} 3cls κ={ag['scope3_kappa']} "
              f"themes={ag['identical_theme_sets']} full={ag['identical_full_code']} diff={len(ag['differing_units'])}")


if __name__ == "__main__":
    main()
