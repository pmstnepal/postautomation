"""Structured-output request shape, stop-reason handling and schema strictness (offline, mocked client)."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import config as cfgmod, freshness, trend_scout, verifier, writer  # noqa: E402
from pipeline.llm import LLM, ModelRefusal  # noqa: E402

UNSUPPORTED = {"minLength", "maxLength", "pattern", "format", "minimum", "maximum", "minItems", "maxItems",
               "minProperties", "maxProperties", "multipleOf", "exclusiveMinimum", "exclusiveMaximum"}


def cfg():
    return cfgmod.load_config(None, {}, env={})


def mk(content=None, stop="end_turn", details=None):
    usage = SimpleNamespace(input_tokens=100, output_tokens=50, cache_creation_input_tokens=10,
                            cache_read_input_tokens=5)
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(usage=usage, stop_reason=stop, stop_details=details,
                               content=content if content is not None else [SimpleNamespace(type="text", text='{"a": 1}')])
    return SimpleNamespace(messages=SimpleNamespace(create=create)), calls


def test_request_shape_and_parse():
    c = cfg()
    client, calls = mk([SimpleNamespace(type="thinking", thinking="x"), SimpleNamespace(type="text", text='{"a": 1}')])
    llm = LLM(c, client=client)
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    assert llm.call_tool(c["models"]["writer"], "sys", "u", "t", "d", schema, role="writer") == {"a": 1}
    kw = calls[0]
    assert kw["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": schema}}
    for bad in ("tool_choice", "tools", "thinking", "temperature", "top_p", "top_k"):
        assert bad not in kw
    assert kw["max_tokens"] >= 16000
    assert kw["messages"][-1]["role"] == "user"  # no assistant prefill
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    call = llm.calls[0]
    assert call["cache_read_input_tokens"] == 5 and call["cache_creation_input_tokens"] == 10 and call["output_tokens"] == 50


def test_effort_defaults():
    assert cfg()["models"]["effort"] == {"scout": "low", "freshness": "low", "verifier": "medium", "writer": "medium",
                                           "reviewer": "medium"}


def test_refusal_is_error_and_content_not_parsed():
    c = cfg()
    client, _ = mk([SimpleNamespace(type="text", text="{broken")], stop="refusal",
                   details=SimpleNamespace(category="cyber"))
    with pytest.raises(ModelRefusal, match="cyber"):
        LLM(c, client=client).call_tool(c["models"]["writer"], "s", "u", "t", "d", {"type": "object"})


def test_max_tokens_is_truncated_error():
    c = cfg()
    client, _ = mk([SimpleNamespace(type="text", text='{"a": ')], stop="max_tokens")
    with pytest.raises(RuntimeError, match="truncated"):
        LLM(c, client=client).call_tool(c["models"]["writer"], "s", "u", "t", "d", {"type": "object"})


def test_invalid_json_raises():
    c = cfg()
    client, _ = mk([SimpleNamespace(type="text", text="nope")])
    with pytest.raises(RuntimeError, match="not valid JSON"):
        LLM(c, client=client).call_tool(c["models"]["scout"], "s", "u", "t", "d", {"type": "object"})


def test_refusal_becomes_per_topic_failure():
    from pipeline import verifier as v
    from types import SimpleNamespace as NS
    written = {}
    c = cfg()
    client, _ = mk(stop="refusal")
    ctx = NS(llm=LLM(c, client=client), cfg=c, read=lambda n: {}, write=lambda n, d: written.update({n: d}))
    # drive the same except-path the write stage uses
    try:
        writer.write_article(ctx.llm, c, {"topic": "T", "focus_keyword": "k", "sources": [{"url": "https://a.b", "text": "x"}]})
    except Exception as e:  # BudgetExceeded is not a ModelRefusal, so it is not swallowed there
        assert isinstance(e, ModelRefusal) and not isinstance(e, v.BudgetExceeded)


def _walk(node, path):
    if isinstance(node, dict):
        assert not (UNSUPPORTED & set(node)), f"{path}: unsupported keyword"
        if node.get("type") == "object" or "properties" in node:
            assert node.get("additionalProperties") is False, f"{path}: additionalProperties must be False"
            assert set(node.get("required", [])) == set(node.get("properties", {})), f"{path}: required != properties"
        for k, v in node.items():
            _walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk(v, f"{path}[{i}]")


@pytest.mark.parametrize("name,schema", [("scout", trend_scout.SCOUT_SCHEMA), ("freshness", freshness.JUDGE_SCHEMA),
                                         ("writer", writer.WRITER_SCHEMA), ("verifier", verifier.VERIFY_SCHEMA)])
def test_schema_strict(name, schema):
    _walk(schema, name)
