"""Weekly LLM budget (hard cap) split into groups, with optional daily smoothing.

Before each call a conservative estimate is reserved; after the call the actual cost is
written to the ledger and the reservation released. When a group's share (or today's
smoothed allowance) cannot cover the estimate, BudgetExhausted is raised and the stage
pauses: unprocessed items stay in the backlog and are reported.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from painminer.config import LLMConfig
from painminer.llm.store import LLMStore

MSK = ZoneInfo("Europe/Moscow")


class BudgetExhausted(Exception):
    def __init__(self, group: str, scope: str, remaining: float, needed: float):
        super().__init__(f"budget '{group}' exhausted for the {scope}: remaining {remaining:.2f} RUB, "
                         f"needed {needed:.2f} RUB")
        self.group, self.scope, self.remaining, self.needed = group, scope, remaining, needed


def week_key(now: datetime) -> str:
    y, w, _ = now.astimezone(MSK).isocalendar()
    return f"{y}-W{w:02d}"


def day_start(now: datetime) -> datetime:
    local = now.astimezone(MSK)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def days_left_in_week(now: datetime) -> int:
    return 7 - now.astimezone(MSK).weekday()  # Monday -> 7, Sunday -> 1


def estimate_tokens(text: str) -> int:
    """Rough token count for RU/EN mix (Qwen tokenizer ~2.6 chars per token on Russian)."""
    return math.ceil(len(text) / 2.6)


class BudgetGuard:
    def __init__(self, cfg: LLMConfig, store: LLMStore, now: Callable[[], datetime] | None = None):
        self.cfg = cfg
        self.store = store
        self._now = now or (lambda: datetime.now(MSK))
        self._reserved: dict[str, float] = {}
        self._lock = threading.Lock()

    def cap(self, group: str) -> float:
        return self.cfg.weekly_budget_rub * self.cfg.budget_shares.get(group, 0.0)

    def estimate(self, prompt_chars: int, max_tokens: int) -> float:
        tin = math.ceil(prompt_chars / 2.6)
        return (tin * self.cfg.price_in_rub_per_1m + max_tokens * self.cfg.price_out_rub_per_1m) / 1e6

    def status(self, group: str) -> dict[str, float]:
        now = self._now()
        wk = week_key(now)
        spent_week = self.store.spent(wk, group)
        out = {"cap_week": self.cap(group), "spent_week": spent_week, "remaining_week": self.cap(group) - spent_week}
        if group in self.cfg.daily_smoothing:
            start = day_start(now)
            spent_today = self.store.spent(wk, group, since=start)
            allowance = (self.cap(group) - (spent_week - spent_today)) / days_left_in_week(now)
            out |= {"allowance_today": allowance, "spent_today": spent_today,
                    "remaining_today": allowance - spent_today}
        return out

    def reserve(self, group: str, amount: float) -> None:
        with self._lock:
            st = self.status(group)
            reserved = self._reserved.get(group, 0.0)
            # Every configured task group counts toward the hard weekly cap, even if a
            # group has no explicit share in budget_shares.
            groups = set(self.cfg.budget_shares) | {t.budget_group for t in self.cfg.tasks.values()}
            total_spent = sum(self.store.spent(week_key(self._now()), g) for g in groups)
            if total_spent + sum(self._reserved.values()) + amount > self.cfg.weekly_budget_rub:
                raise BudgetExhausted("total", "week", self.cfg.weekly_budget_rub - total_spent, amount)
            if st["remaining_week"] - reserved < amount:
                raise BudgetExhausted(group, "week", st["remaining_week"] - reserved, amount)
            if "remaining_today" in st and st["remaining_today"] - reserved < amount:
                raise BudgetExhausted(group, "day", st["remaining_today"] - reserved, amount)
            self._reserved[group] = reserved + amount

    def release(self, group: str, amount: float) -> None:
        with self._lock:
            self._reserved[group] = max(0.0, self._reserved.get(group, 0.0) - amount)

    def next_reset(self) -> datetime:
        now = self._now().astimezone(MSK)
        return day_start(now) + timedelta(days=days_left_in_week(now))
