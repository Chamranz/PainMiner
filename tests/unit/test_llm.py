"""LLM layer on a mocked OpenAI-compatible endpoint: no network, no spend."""

import json
from datetime import datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from painminer.config import LLMConfig, LLMTaskConfig, Settings
from painminer.llm import BudgetExhausted, BudgetGuard, LLMInvalidOutput, OpenAICompatibleClient
from painminer.llm.budget import MSK, days_left_in_week, week_key
from painminer.llm.client import parse_json_content
from painminer.llm.prompts import load_prompt, parse_prompt
from painminer.llm.store import MemoryLLMStore
from painminer.schemas import FilterBatch

OK_BATCH = {"items": [{"id": 1, "pain": True, "money": True, "confidence": 0.9}]}


def completion(content, cost_rub=0.05, prompt_tokens=500, completion_tokens=40, reasoning=0):
    return {
        "id": "x", "object": "chat.completion", "created": 0, "model": "qwen3.6-35b-a3b",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                  "total_tokens": prompt_tokens + completion_tokens,
                  "completion_tokens_details": {"reasoning_tokens": reasoning}, "cost_rub": cost_rub},
    }


def llm_cfg(**kw) -> LLMConfig:
    base = dict(weekly_budget_rub=500, budget_shares={"filter": 0.2, "extract": 0.45}, daily_smoothing=["filter"],
                backoff_base_s=0, max_retries=2,
                tasks={"filter": LLMTaskConfig(prompt="filter/v1", budget_group="filter", batch_size=25,
                                               max_tokens=1500)})
    base.update(kw)
    return LLMConfig(**base)


def make_client(handler, cfg=None, store=None, now=None):
    cfg = cfg or llm_cfg()
    store = store or MemoryLLMStore()
    budget = BudgetGuard(cfg, store, now=now)
    settings = Settings(qwen_token=SecretStr("test-key"), qwen_base_url="https://llm.test/v1/", qwen_model="m1")
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def nosleep(_):
        return None

    return OpenAICompatibleClient(cfg, settings, store, budget, http_client=http, sleep=nosleep), store


async def test_ok_call_records_provider_cost_and_disables_thinking():
    seen = []

    def handler(req: httpx.Request):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=completion(json.dumps(OK_BATCH), cost_rub=0.07))

    client, store = make_client(handler)
    res = await client.complete("filter", {"items": [{"id": 1, "text": "штраф"}]}, FilterBatch)
    assert res.value.items[0].pain and not res.cached
    body = seen[0]
    assert body["reasoning"] == {"enabled": False}  # AITunnel switch, sent via extra_body
    assert body["response_format"] == {"type": "json_object"} and body["model"] == "m1"
    assert "Authorization" not in json.dumps(store.calls, default=str)
    call = store.calls[0]
    assert call["cost_rub"] == 0.07 and call["cost_source"] == "provider" and call["status"] == "ok"


async def test_cache_hit_skips_http():
    n = {"calls": 0}

    def handler(req):
        n["calls"] += 1
        return httpx.Response(200, json=completion(json.dumps(OK_BATCH)))

    client, store = make_client(handler)
    payload = {"items": [{"id": 1, "text": "a"}]}
    await client.complete("filter", payload, FilterBatch)
    res = await client.complete("filter", payload, FilterBatch)
    assert res.cached and n["calls"] == 1 and store.calls[-1]["cost_rub"] == 0 and store.calls[-1]["cached"]


async def test_invalid_json_is_repaired_once():
    answers = iter(["вот ответ: не json", "```json\n" + json.dumps(OK_BATCH) + "\n```"])

    def handler(req):
        return httpx.Response(200, json=completion(next(answers)))

    client, store = make_client(handler)
    res = await client.complete("filter", {"items": []}, FilterBatch)
    assert res.value.items[0].id == 1
    assert [c["status"] for c in store.calls] == ["invalid", "ok"]


async def test_invalid_twice_raises_and_is_not_cached():
    client, store = make_client(lambda req: httpx.Response(200, json=completion('{"items": [{"id": "x"}]}')))
    with pytest.raises(LLMInvalidOutput):
        await client.complete("filter", {"items": []}, FilterBatch)
    assert not store.cache and len(store.calls) == 2


async def test_retries_429_and_5xx():
    responses = iter([httpx.Response(429, json={"error": "rate"}), httpx.Response(503, json={"error": "x"}),
                      httpx.Response(200, json=completion(json.dumps(OK_BATCH)))])
    client, _ = make_client(lambda req: next(responses))
    res = await client.complete("filter", {"items": []}, FilterBatch)
    assert res.value.items


async def test_budget_exhausted_before_any_request():
    hit = {"n": 0}

    def handler(req):
        hit["n"] += 1
        return httpx.Response(200, json=completion(json.dumps(OK_BATCH)))

    cfg = llm_cfg(weekly_budget_rub=0.001)
    client, _ = make_client(handler, cfg=cfg)
    with pytest.raises(BudgetExhausted):
        await client.complete("filter", {"items": [{"id": 1, "text": "x" * 3000}]}, FilterBatch)
    assert hit["n"] == 0


def test_daily_smoothing_and_week_caps():
    cfg = llm_cfg()
    store = MemoryLLMStore()
    monday = datetime(2026, 11, 16, 10, 0, tzinfo=MSK)  # Monday, 7 days left
    guard = BudgetGuard(cfg, store, now=lambda: monday)
    st = guard.status("filter")
    assert st["cap_week"] == 100 and round(st["allowance_today"], 2) == round(100 / 7, 2)
    store.record_call({"budget_week": week_key(monday), "budget_group": "filter", "cost_rub": 14.0,
                       "created_at": monday})
    with pytest.raises(BudgetExhausted) as e:
        guard.reserve("filter", 1.0)
    assert e.value.scope == "day"
    # next day the allowance is recomputed from what is left
    tuesday = monday + timedelta(days=1)
    guard2 = BudgetGuard(cfg, store, now=lambda: tuesday)
    assert round(guard2.status("filter")["allowance_today"], 2) == round((100 - 14) / 6, 2)
    guard2.reserve("filter", 1.0)
    # extract has no smoothing: only the weekly cap applies
    guard2.reserve("extract", 200.0)
    with pytest.raises(BudgetExhausted):
        guard2.reserve("extract", 30.0)


def test_week_key_and_days_left():
    sunday = datetime(2026, 11, 22, 23, 30, tzinfo=MSK)
    assert days_left_in_week(sunday) == 1 and week_key(sunday) == "2026-W47"
    assert week_key(sunday + timedelta(hours=1)) == "2026-W48"


def test_parse_json_content_variants():
    assert parse_json_content('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_content('Ответ: {"a": [1, 2]} конец') == {"a": [1, 2]}
    with pytest.raises(ValueError):
        parse_json_content("")


def test_prompts_are_valid_files():
    for ref in ("filter/v1", "extract/v1"):
        p = load_prompt(ref)
        assert p.ref == ref and "JSON" in p.system and "{{input}}" in p.user_template
    with pytest.raises(ValueError):
        parse_prompt("---\ntask: x\nversion: v1\n---\n## system\nhi\n")
