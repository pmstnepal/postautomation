"""Anthropic SDK wrapper: structured outputs (json_schema) for JSON, prompt caching, cost tracking + budget abort."""
import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)
PROMPTS_DIR = Path(__file__).parent / "prompts"


MAX_TOKENS = 16000
DEFAULT_EFFORT = "low"


class BudgetExceeded(RuntimeError):
    pass


class ModelRefusal(RuntimeError):
    """stop_reason == 'refusal': recorded by the stage as a per-topic failure."""


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def estimate_cost(prices: Dict[str, Dict[str, float]], model: str, usage: Dict[str, int]) -> float:
    p = prices.get(model)
    if not p:
        raise BudgetExceeded(f"No price entry for model {model!r} in config 'prices'; refusing to run unmetered")
    return (
        usage.get("input_tokens", 0) * p["input"]
        + usage.get("output_tokens", 0) * p["output"]
        + usage.get("cache_creation_input_tokens", 0) * p["cache_write"]
        + usage.get("cache_read_input_tokens", 0) * p["cache_read"]
    ) / 1_000_000


class LLM:
    def __init__(self, cfg: Dict[str, Any], usage_path: Optional[Path] = None, client: Any = None):
        self.cfg = cfg
        self.budget = float(cfg["token_budget_usd_per_run"])
        self.prices = cfg["prices"]
        self.usage_path = Path(usage_path) if usage_path else None
        self._client = client
        self.calls = []
        self.spent = 0.0
        if self.usage_path and self.usage_path.exists():  # resumed run keeps cumulative spend
            prev = json.loads(self.usage_path.read_text(encoding="utf-8"))
            self.calls = prev.get("calls", [])
            self.spent = float(prev.get("total_usd", 0.0))

    @property
    def client(self):
        if self._client is None:
            import anthropic
            from .common import anthropic_key
            self._client = anthropic.Anthropic(api_key=anthropic_key())  # env override, else PMST_ANTHROPIC_KEY_FILE
        return self._client

    def _save(self):
        if self.usage_path:
            self.usage_path.write_text(
                json.dumps({"total_usd": round(self.spent, 6), "budget_usd": self.budget, "calls": self.calls}, indent=2),
                encoding="utf-8")

    def call_tool(self, model: str, static_system: str, user: str, tool_name: str, tool_description: str,
                  schema: Dict[str, Any], max_tokens: int = 4096, label: str = "",
                  role: str = "scout") -> Dict[str, Any]:
        if self.spent >= self.budget:
            raise BudgetExceeded(f"Budget ${self.budget:.2f} already reached (${self.spent:.4f})")
        if not self.prices.get(model):  # fail fast: never make a call we cannot meter
            raise BudgetExceeded(f"No price entry for model {model!r} in config 'prices'; refusing to run unmetered")
        effort = (self.cfg.get("models", {}).get("effort") or {}).get(role, DEFAULT_EFFORT)
        # Structured outputs (output_config.format), not forced tool_choice: Sonnet/Opus 5.x reject forced tools.
        # No thinking param (adaptive by default), no temperature/top_p/top_k, no assistant prefill.
        # Thinking tokens are billed as output, so keep generous room: floor max_tokens at MAX_TOKENS.
        max_tokens = max(int(max_tokens), MAX_TOKENS)
        resp = self.client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": static_system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        u = resp.usage
        usage = {k: int(getattr(u, k, 0) or 0) for k in
                 ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
        cost = estimate_cost(self.prices, model, usage)
        self.spent += cost
        self.calls.append({"label": label or tool_name, "model": model, **usage, "usd": round(cost, 6)})
        self._save()
        if self.spent > self.budget:
            # The call already happened and was paid for: keep its result, stop before the NEXT call.
            log.warning("Budget exceeded after this call ($%.4f > $%.2f); next call will abort", self.spent, self.budget)
        stop = getattr(resp, "stop_reason", None)
        if stop == "refusal":  # check before touching content; never parse partial output
            sd = getattr(resp, "stop_details", None)
            cat = getattr(sd, "category", None) if sd is not None else None
            raise ModelRefusal(f"{tool_name}: model refused (category={cat or 'unknown'})")
        if stop == "max_tokens":
            raise RuntimeError(f"{tool_name}: truncated at max_tokens={max_tokens}")
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise RuntimeError(f"{tool_name}: no text block in response")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"{tool_name}: response is not valid JSON ({e.msg})") from None
        if not isinstance(data, dict):
            raise RuntimeError(f"{tool_name}: response JSON is not an object")
        return data
