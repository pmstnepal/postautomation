"""The ONE canonical, ordered, mandatory step flow of the news pipeline (owner decision 2026-12-06).

Every run executes these stages in this order; none can be skipped by config, env or CLI flag:

  1. scout      find candidate topics                       -> scout.json
  2. gather     resolve + fetch allowlisted sources         -> gather.json   (>= min_sources syndication groups)
  3. freshness  NEW / DUPLICATE / FOLLOW_UP per topic       -> freshness.json
  4. write      draft articles (needs a NEW/FOLLOW_UP verdict) -> write.json
  5. verify     fact-check claims, score quality            -> verify.json (+ verification in write.json)
  6. media      licensed image or title card                -> media.json
  7. publish    gated POST as status "pending"              -> publish.json

`--stage N` resumes at stage N only if the stage files of stages 1..N-1 exist and are valid (see SCHEMA);
otherwise the run exits 1 with a clear message. Publish refuses (gate_refusals in summary.json) any draft lacking a
freshness verdict, >= min_sources allowlisted syndication groups, a passed verifier result, the pmst-sources line (>= min_sources allowlisted links; no AI line), or status "pending". summary.json `flow` lists every stage with status/started/ended.
"""
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

STAGES = ["scout", "gather", "freshness", "write", "verify", "media", "publish"]

# stage -> (top-level key that must exist, expected type)
SCHEMA = {"scout": ("topics", list), "gather": ("topics", list), "freshness": ("decisions", dict),
          "write": ("articles", list), "verify": ("results", list), "media": ("items", list),
          "publish": ("results", list)}


class FlowError(RuntimeError):
    """A stage's prerequisites are missing/invalid or a mandatory step was bypassed."""


def stage_number(name: str) -> int:
    return STAGES.index(name) + 1


def stage_problem(ctx, name: str) -> Optional[str]:
    """None if runs/<id>/<name>.json exists and has the required key; else a human-readable reason."""
    n = stage_number(name)
    try:
        data = ctx.read(name)
    except FileNotFoundError:
        return (f"needs {name}.json, which is missing in {ctx.run_dir}; run stage {n} ({name}) first "
                f"(or omit --stage)")
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return f"{name}.json in {ctx.run_dir} is corrupt ({e}); re-run it with --stage {n} --force"
    key, typ = SCHEMA[name]
    if not isinstance(data, dict) or not isinstance(data.get(key), typ):
        return (f"{name}.json in {ctx.run_dir} is invalid (missing {key!r} {typ.__name__}); "
                f"re-run it with --stage {n} --force")
    return None


def check_inputs(ctx, n: int) -> None:
    """Stage n may start only when stages 1..n-1 left valid files."""
    for prev in STAGES[: n - 1]:
        why = stage_problem(ctx, prev)
        if why:
            raise FlowError(f"stage {n} ({STAGES[n - 1]}) {why}" if "needs" in why else
                            f"stage {n} ({STAGES[n - 1]}): {why}")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class FlowLog:
    """Collects [{stage, status, started, ended}] for summary.json. status: ran | reused | failed | not_run."""

    def __init__(self):
        self.rows: List[Dict[str, Any]] = [{"stage": s, "status": "not_run", "started": None, "ended": None}
                                            for s in STAGES]

    def begin(self, name: str) -> None:
        self.row(name).update(status="failed", started=now_iso(), ended=None)  # failed until end() says otherwise

    def end(self, name: str, status: str = "ran") -> None:
        self.row(name).update(status=status, ended=now_iso())

    def mark(self, name: str, status: str) -> None:
        r = self.row(name)
        r.update(status=status, started=r["started"] or now_iso(), ended=now_iso())

    def row(self, name: str) -> Dict[str, Any]:
        return self.rows[stage_number(name) - 1]
