"""Numbers-only summary of every llm_audit.jsonl under an output folder.

Reads latency, token counts and event types; never copies raw replies, reasoning or text.
Usage: python timing_summary.py <out_dir>   → writes <out_dir>/timing_summary.json
"""
import json
import statistics as st
import sys
from pathlib import Path


def q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))] if xs else None


def main(out_dir: str) -> None:
    root = Path(out_dir)
    res = {}
    for audit in sorted(root.rglob("llm_audit.jsonl")):
        if "check" in audit.parts:
            continue
        lat, ev, ec, pec, model, digest, opts, ts = [], {}, [], [], None, None, None, []
        done = {}
        for line in audit.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            ev[r.get("event")] = ev.get(r.get("event"), 0) + 1
            model, digest, opts = r.get("model"), r.get("model_digest"), r.get("request_options")
            if r.get("ts"):
                ts.append(r["ts"])
            m = r.get("meta") or {}
            if m.get("done_reason"):
                done[m["done_reason"]] = done.get(m["done_reason"], 0) + 1
            if r.get("event") == "ok":
                lat.append(r.get("latency_s") or 0)
                if m.get("eval_count") is not None:
                    ec.append(m["eval_count"])
                if m.get("prompt_eval_count") is not None:
                    pec.append(m["prompt_eval_count"])
        key = str(audit.parent.relative_to(root))
        res[key] = {
            "model": model, "model_digest": digest, "request_options": opts, "events": ev,
            "done_reasons": done, "n_ok_calls": len(lat),
            "latency_s": {"mean": round(st.mean(lat), 2) if lat else None,
                          "median": round(st.median(lat), 2) if lat else None,
                          "p90": q(lat, .9), "max": max(lat) if lat else None,
                          "sum_min": round(sum(lat) / 60, 1)},
            "wall_clock_min": round((max(ts) - min(ts)) / 60, 1) if len(ts) > 1 else None,
            "output_tokens": {"mean": round(st.mean(ec), 1) if ec else None, "max": max(ec) if ec else None},
            "prompt_tokens_mean": round(st.mean(pec), 1) if pec else None,
        }
    (root / "timing_summary.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main(sys.argv[1])
