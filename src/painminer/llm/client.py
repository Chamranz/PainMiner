"""LLMClient interface and the OpenAI-compatible implementation (AITunnel).

Every call: cache lookup -> budget reservation -> request (retries on 429/5xx/timeouts,
bounded concurrency) -> JSON parse + Pydantic validation (repair retry) -> ledger + metrics.
Free-text answers are never parsed: output must validate against the task schema.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Generic, Protocol, TypeVar

import httpx
import openai
import structlog
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from painminer.config import LLMConfig, LLMTaskConfig, Settings
from painminer.llm.budget import BudgetGuard, week_key
from painminer.llm.prompts import Prompt, load_prompt
from painminer.llm.store import LLMStore
from painminer.metrics import LLM_COST, LLM_LATENCY, LLM_REQUESTS, LLM_TOKENS

log = structlog.get_logger(__name__)
T = TypeVar("T", bound=BaseModel)
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.S)


class LLMInvalidOutput(Exception):
    """The model did not return JSON matching the schema after repair retries."""


class LLMUnavailable(Exception):
    """Transport/provider failure after all retries."""


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cost_rub: float = 0.0
    cost_source: str = "estimate"


@dataclass
class LLMResult(Generic[T]):
    value: T
    usage: LLMUsage
    cached: bool
    model: str
    prompt_version: str
    latency_ms: int = 0


class LLMClient(Protocol):
    async def complete(self, task: str, payload: Any, schema: type[T], *, run_id: int | None = None) \
            -> LLMResult[T]: ...


def parse_json_content(content: str | None) -> Any:
    if not content:
        raise ValueError("empty content")
    text = FENCE_RE.sub("", content.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
        if start < 0:
            raise
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
        return obj


def cache_key(task: str, prompt: Prompt, model: str, payload_text: str) -> str:
    raw = json.dumps({"t": task, "p": prompt.ref, "s": prompt.sha, "m": model, "i": payload_text},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


class OpenAICompatibleClient:
    def __init__(self, cfg: LLMConfig, settings: Settings, store: LLMStore, budget: BudgetGuard, *,
                 http_client: httpx.AsyncClient | None = None, sleep=asyncio.sleep):
        self.cfg = cfg
        self.settings = settings
        self.store = store
        self.budget = budget
        self._sem = asyncio.Semaphore(cfg.concurrency)
        self._sleep = sleep
        self._api = AsyncOpenAI(
            base_url=settings.qwen_base_url,
            api_key=settings.qwen_token.get_secret_value() or "missing",
            timeout=cfg.timeout_s,
            max_retries=0,  # retries are ours, so they are logged and counted
            http_client=http_client,
        )

    async def aclose(self) -> None:
        await self._api.close()

    def task_cfg(self, task: str) -> LLMTaskConfig:
        if task not in self.cfg.tasks:
            raise KeyError(f"LLM task '{task}' is not configured")
        return self.cfg.tasks[task]

    def model_for(self, task: str) -> str:
        return self.task_cfg(task).model or self.settings.qwen_model

    async def complete(self, task: str, payload: Any, schema: type[T], *, run_id: int | None = None) \
            -> LLMResult[T]:
        tcfg = self.task_cfg(task)
        prompt = load_prompt(tcfg.prompt)
        model = self.model_for(task)
        payload_text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        key = cache_key(task, prompt, model, payload_text)
        base_row = {"run_id": run_id, "task": task, "budget_group": tcfg.budget_group, "model": model,
                    "prompt_version": prompt.ref, "input_hash": key}

        if (hit := self.store.get_cache(key)) is not None:
            value = schema.model_validate(hit)
            self._ledger(base_row, LLMUsage(cost_source="cache"), 0, cached=True, status="ok")
            LLM_REQUESTS.labels(task, "cache").inc()
            return LLMResult(value, LLMUsage(cost_source="cache"), True, model, prompt.ref)

        messages = prompt.render(payload_text)
        estimate = self.budget.estimate(sum(len(m["content"]) for m in messages), tcfg.max_tokens)
        attempts = 1 + self.cfg.validation_retries
        last_err = ""
        for _ in range(attempts):
            self.budget.reserve(tcfg.budget_group, estimate)
            try:
                content, usage, latency = await self._request(model, messages, tcfg)
            except Exception:
                self.budget.release(tcfg.budget_group, estimate)
                raise
            try:
                parsed = parse_json_content(content)
                value = schema.model_validate(parsed)
            except (ValueError, ValidationError) as e:
                last_err = f"{type(e).__name__}: {str(e)[:500]}"
                self._ledger(base_row, usage, latency, status="invalid", error=last_err)
                self.budget.release(tcfg.budget_group, estimate)
                LLM_REQUESTS.labels(task, "invalid").inc()
                messages = messages + [
                    {"role": "assistant", "content": (content or "")[:4000]},
                    {"role": "user", "content": "Ответ не прошёл проверку схемы: " + last_err[:300]
                     + "\nВерни только корректный JSON по схеме из инструкции, без пояснений."},
                ]
                continue
            self._ledger(base_row, usage, latency, status="ok")
            self.budget.release(tcfg.budget_group, estimate)
            self.store.put_cache(key, task, value.model_dump(mode="json"))
            LLM_REQUESTS.labels(task, "ok").inc()
            return LLMResult(value, usage, False, model, prompt.ref, latency)
        raise LLMInvalidOutput(f"{task}: invalid output after {attempts} attempts: {last_err}")

    async def _request(self, model: str, messages: list[dict[str, str]], tcfg: LLMTaskConfig) \
            -> tuple[str | None, LLMUsage, int]:
        extra_body = self.cfg.thinking_on_extra_body if tcfg.thinking else self.cfg.thinking_off_extra_body
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": tcfg.max_tokens,
                                  "temperature": tcfg.temperature, "extra_body": extra_body or None}
        if self.cfg.json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        last: Exception | None = None
        for attempt in range(self.cfg.max_retries + 1):
            async with self._sem:
                t0 = time.monotonic()
                try:
                    resp = await self._api.chat.completions.create(**kwargs)
                except (openai.RateLimitError, openai.APITimeoutError, openai.APIConnectionError,
                        openai.InternalServerError) as e:
                    last = e
                    LLM_REQUESTS.labels(tcfg.prompt.split("/")[0], "retry").inc()
                    log.warning("llm.retry", attempt=attempt, error=type(e).__name__)
                    retry_after = None
                    if isinstance(e, openai.APIStatusError):
                        retry_after = e.response.headers.get("retry-after")
                    delay = self.cfg.backoff_base_s * 2**attempt + random.uniform(0, 0.5)
                    if retry_after and retry_after.isdigit():
                        delay = max(delay, float(retry_after))
                    if attempt < self.cfg.max_retries:
                        await self._sleep(min(delay, 120))
                    continue
                latency = int((time.monotonic() - t0) * 1000)
            return resp.choices[0].message.content, self._usage(resp), latency
        raise LLMUnavailable(f"LLM request failed after retries: {type(last).__name__}")

    def _usage(self, resp) -> LLMUsage:
        u = resp.usage
        if u is None:
            return LLMUsage()
        details = getattr(u, "completion_tokens_details", None)
        reasoning = int(getattr(details, "reasoning_tokens", 0) or 0) if details else 0
        extra = u.model_extra or {}
        estimate = (u.prompt_tokens * self.cfg.price_in_rub_per_1m
                    + u.completion_tokens * self.cfg.price_out_rub_per_1m) / 1e6
        if self.cfg.prefer_provider_cost and extra.get("cost_rub") is not None:
            return LLMUsage(u.prompt_tokens, u.completion_tokens, reasoning, float(extra["cost_rub"]), "provider")
        return LLMUsage(u.prompt_tokens, u.completion_tokens, reasoning, estimate, "estimate")

    def _ledger(self, base: dict[str, Any], usage: LLMUsage, latency_ms: int, *, cached: bool = False,
                status: str, error: str | None = None) -> None:
        now = datetime.now(UTC)
        self.store.record_call(base | {
            "budget_week": week_key(now), "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens, "reasoning_tokens": usage.reasoning_tokens,
            "cost_rub": usage.cost_rub, "cost_source": usage.cost_source, "latency_ms": latency_ms,
            "cached": cached, "status": status, "error": error, "created_at": now,
        })
        task = base["task"]
        LLM_COST.labels(task).inc(usage.cost_rub)
        LLM_TOKENS.labels(task, "prompt").inc(usage.prompt_tokens)
        LLM_TOKENS.labels(task, "completion").inc(usage.completion_tokens)
        LLM_TOKENS.labels(task, "reasoning").inc(usage.reasoning_tokens)
        if latency_ms:
            LLM_LATENCY.labels(task).observe(latency_ms / 1000)
