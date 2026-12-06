"""Anthropic SDK wrapper: forced tool_use for structured JSON, prompt caching, cost tracking + budget abort."""
import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)
PROMPTS_DIR = Path(__file__).parent / "prompts"


class BudgetExceeded(RuntimeError):
    pass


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
                  schema: Dict[str, Any], max_tokens: int = 4096, label: str = "") -> Dict[str, Any]:
        if self.spent >= self.budget:
            raise BudgetExceeded(f"Budget ${self.budget:.2f} already reached (${self.spent:.4f})")
        if not self.prices.get(model):  # fail fast: never make a call we cannot meter
            raise BudgetExceeded(f"No price entry for model {model!r} in config 'prices'; refusing to run unmetered")
        resp = self.client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": static_system, "cache_control": {"type": "ephemeral"}}],
            tools=[{"name": tool_name, "description": tool_description, "input_schema": schema}],
            tool_choice={"type": "tool", "name": tool_name},
            messages=[{"role": "user", "content": user}],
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
        if getattr(resp, "stop_reason", None) == "max_tokens":
            raise RuntimeError(f"{tool_name}: output truncated at max_tokens={max_tokens}")
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use" and block.name == tool_name:
                return dict(block.input)
        raise RuntimeError(f"{tool_name}: no tool_use block in response")
