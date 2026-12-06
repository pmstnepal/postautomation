"""Offline: re-run ONLY the new verdict aggregation + unclaimed heuristic on a saved run (no API calls).
Usage: python scripts/reeval_verify.py runs/<run_id>
Old verify.json has boolean `supported`; a False whose note says 'supported' is mapped to supported_other_source
(the model cannot be re-asked offline), a bare False to unsupported."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import verifier

wr = json.loads((Path(sys.argv[1]) / "write.json").read_text(encoding="utf-8"))
for a in wr["articles"]:
    d, t, v = a["draft"], a["topic"], a["verification"]
    mapped = []
    for c in v["claims"]:
        if "verdict" in c:
            mapped.append(c); continue
        note = str(c.get("note") or "").lower()
        verdict = "supported" if c.get("supported") else ("supported_other_source" if "supported" in note and "unsupported" not in note and "not supported" not in note else "unsupported")
        mapped.append({**c, "verdict": verdict, "supporting_source_idx": []})
    ok, minor, failing = verifier.aggregate_claims(mapped, len(d["claims"]))
    exempt = " ".join([str(t.get("topic", "")), str(t.get("focus_keyword", ""))] + [str(s.get("publisher") or "") + " " + str(s.get("domain") or "") for s in t["sources"]])
    un = verifier.find_unclaimed(d, exempt, verifier.outlet_keys(t["sources"]))
    n = sum(u.startswith("number ") for u in un)
    print(t["topic"][:60], "| claims ok:", ok, "| mismatches:", len(minor), "| failing:", failing)
    print("  unclaimed:", un, "| numeric", n, "-> block" if n > 2 else "-> no block")
    print("  would pass aggregation:", ok and n <= 2 and not d.get("problems"))
