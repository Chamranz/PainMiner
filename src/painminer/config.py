"""Configuration: secrets from env (.env), everything else from config/painminer.yaml."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote_plus

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _detect_root() -> Path:
    if env := os.environ.get("PAINMINER_ROOT"):
        return Path(env)
    src_root = Path(__file__).resolve().parents[2]  # editable/dev checkout
    return src_root if (src_root / "config").is_dir() else Path.cwd()


ROOT = _detect_root()
DEFAULT_CONFIG_PATH = ROOT / "config" / "painminer.yaml"


class Settings(BaseSettings):
    """Secrets and deployment-specific values. Never logged."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", populate_by_name=True)

    database_url_override: str = Field("", alias="DATABASE_URL")
    postgres_host: str = "localhost"
    postgres_port: int = 55433
    postgres_db: str = "painminer"
    postgres_user: str = "painminer"
    postgres_password: SecretStr = SecretStr("")
    author_hash_salt: SecretStr = SecretStr("")
    config_path: Path = DEFAULT_CONFIG_PATH
    http_contact: str = ""  # optional contact appended to User-Agent

    qwen_token: SecretStr = SecretStr("")
    qwen_base_url: str = ""
    qwen_model: str = ""

    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""
    telegram_admin_ids: str = ""
    # Route only Telegram traffic (Bot API and t.me) through this proxy; everything
    # else (Kwork, FL.ru, Habr, the LLM provider) stays direct. Empty = no proxy.
    # Keep the value in .env: it may contain credentials.
    telegram_proxy: SecretStr = SecretStr("")

    @property
    def database_url(self) -> str:
        if self.database_url_override:
            return self.database_url_override
        pw = quote_plus(self.postgres_password.get_secret_value())
        return (f"postgresql+psycopg://{self.postgres_user}:{pw}@{self.postgres_host}:{self.postgres_port}/"
                f"{self.postgres_db}")


class HttpConfig(BaseModel):
    user_agent: str = "PainMinerBot/0.1"
    timeout_s: float = 30.0
    max_retries: int = 3
    backoff_base_s: float = 2.0
    default_min_interval_s: float = 3.0
    per_host_min_interval_s: dict[str, float] = Field(default_factory=dict)
    max_body_bytes: int = 5_000_000


class AnonymizeConfig(BaseModel):
    ner: bool = True
    # Words NER must never mask (brands, marketplaces): matched case-insensitively.
    keep_terms: list[str] = Field(default_factory=list)
    # URLs on these domains are treated as personal profile links and removed entirely.
    profile_domains: list[str] = Field(default_factory=list)


class StorageConfig(BaseModel):
    text_ttl_days: int = 180
    max_text_chars: int = 4000


class QuotaConfig(BaseModel):
    """Keyword rules deciding whether an item belongs to the core niche or the explore quota."""

    explore_share: float = 0.3
    core_keywords: list[str] = Field(default_factory=list)


class LLMTaskConfig(BaseModel):
    """Per-task LLM settings. Changing model/provider is a config edit, not a code change."""

    model: str | None = None  # None -> QWEN_MODEL from env
    prompt: str  # "<task>/<version>", file prompts/<task>/<version>.md
    budget_group: str
    thinking: bool = False
    max_tokens: int = 1000
    temperature: float = 0.0
    batch_size: int = 1
    max_input_chars: int = 1500


class LLMConfig(BaseModel):
    weekly_budget_rub: float = 500.0
    # Shares of the weekly budget per group; what is left unallocated is the reserve.
    budget_shares: dict[str, float] = Field(default_factory=dict)
    # Groups whose spend is smoothed across the week: today's cap = remaining / days left.
    daily_smoothing: list[str] = Field(default_factory=list)
    # Placeholder prices (RUB per 1M tokens) used for estimates and when the provider
    # does not report cost. AITunnel returns usage.cost_rub, which is preferred.
    price_in_rub_per_1m: float = 40.0
    price_out_rub_per_1m: float = 200.0
    prefer_provider_cost: bool = True
    concurrency: int = 4
    timeout_s: float = 120.0
    max_retries: int = 4
    backoff_base_s: float = 2.0
    validation_retries: int = 1
    # Provider-specific switch for reasoning ("thinking"). AITunnel honours the OpenRouter form.
    thinking_off_extra_body: dict[str, Any] = Field(default_factory=lambda: {"reasoning": {"enabled": False}})
    thinking_on_extra_body: dict[str, Any] = Field(default_factory=dict)
    json_mode: bool = True
    tasks: dict[str, LLMTaskConfig] = Field(default_factory=dict)


class PrefilterConfig(BaseModel):
    min_chars: int = 40
    pass_score: float = 2.0
    simhash_max_distance: int = 3
    dedupe_window_days: int = 30
    # regex -> weight; positive = pain/need markers, negative = generic noise
    markers: dict[str, float] = Field(default_factory=dict)
    # kind-specific extra markers (e.g. freelance orders): kind -> {regex: weight}
    kind_markers: dict[str, dict[str, float]] = Field(default_factory=dict)


class ClusterConfig(BaseModel):
    """Local embeddings and clustering. Embeddings never spend the LLM budget."""

    embedding_model: str = "intfloat/multilingual-e5-large"
    embedding_dim: int = 1024
    batch_size: int = 32
    max_text_chars: int = 1500
    min_cluster_size: int = 5
    min_samples: int = 2
    cosine_threshold: float = 0.82  # greedy fallback when HDBSCAN is unavailable/too small
    representative_docs: int = 12
    # e5 embeddings are compressed: at 0.90 distinct marketplace pains were merged
    # into one card. 0.94 keeps true duplicates while letting new themes through.
    dedupe_similarity: float = 0.94
    new_signal_min_size: int = 10
    cache_dir: str = "models_cache"


class WordstatConfig(BaseModel):
    provider: Literal["none", "csv", "yandex_cloud"] = "none"
    csv_dir: str = "imports/wordstat"
    cache_ttl_days: int = 30
    endpoint: str = ""
    api_key_env: str = "YANDEX_CLOUD_API_KEY"
    folder_id_env: str = "YANDEX_CLOUD_FOLDER_ID"


class CompetitorsConfig(BaseModel):
    provider: Literal["none", "csv", "yandex_cloud"] = "none"
    csv_dir: str = "imports/competitors"
    cache_ttl_days: int = 30
    endpoint: str = ""
    api_key_env: str = "YANDEX_CLOUD_API_KEY"
    folder_id_env: str = "YANDEX_CLOUD_FOLDER_ID"


class EnrichConfig(BaseModel):
    wordstat: WordstatConfig = Field(default_factory=WordstatConfig)
    competitors: CompetitorsConfig = Field(default_factory=CompetitorsConfig)


class ScoringWeights(BaseModel):
    recurrence: float = 0.13
    money: float = 0.22
    demand: float = 0.14
    competition_inv: float = 0.09
    buildability: float = 0.14
    niche_fit: float = 0.04
    economics: float = 0.14
    # "Клин": why this idea wins against the current workaround. Default 0.0 keeps
    # older configs working; the shipped config sets it to 0.10.
    wedge: float = 0.0

    def normalized(self) -> dict[str, float]:
        raw = self.model_dump()
        total = sum(raw.values())
        return {k: v / total for k, v in raw.items()} if total else raw


class ScoringAssumptions(BaseModel):
    # Conservative, but not so pessimistic that the economics factor is always 0:
    # 5% CTR and 3% paid conversion on a 990 ₽ B2B tool gives a usable signal.
    ctr: float = 0.05
    paid_conversion: float = 0.03
    payback_days: int = 30
    infra_cost_rub_month: float = 300.0
    acquiring_fee: float = 0.03


class ScoringConfig(BaseModel):
    weights: ScoringWeights = Field(default_factory=ScoringWeights)
    default_price_rub: int = 990
    assumptions: ScoringAssumptions = Field(default_factory=ScoringAssumptions)
    min_evidence: int = 1
    min_total_for_top: float = 3.0
    min_demand_monthly: int = 100
    # LLM estimates (source=llm_estimate) are not measurements: their factors are
    # multiplied by this value so the score stays conservative until real data arrives.
    estimate_discount: float = 0.6
    # A one-time MVP price outside this range is treated as an LLM mistake (e.g. a loss).
    min_price_hypothesis_rub: int = 100
    max_price_hypothesis_rub: int = 50_000


class AppConfig(BaseModel):
    timezone: str = "Europe/Moscow"
    collect_cron: str = "0 4 * * *"
    process_cron: str = "0 6 * * *"
    cluster_cron: str = "30 6 * * *"
    enrich_cron: str = "50 6 * * *"
    score_cron: str = "0 7 * * *"
    journal_cron: str = "30 7 * * *"
    report_cron: str = "0 9 * * 1"
    metrics_port: int = 9108
    http: HttpConfig = Field(default_factory=HttpConfig)
    anonymize: AnonymizeConfig = Field(default_factory=AnonymizeConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    quota: QuotaConfig = Field(default_factory=QuotaConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    prefilter: PrefilterConfig = Field(default_factory=PrefilterConfig)
    cluster: ClusterConfig = Field(default_factory=ClusterConfig)
    enrich: EnrichConfig = Field(default_factory=EnrichConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    # Raw per-source sections; each collector validates its own section.
    sources: dict[str, dict[str, Any]] = Field(default_factory=dict)


def load_config(path: Path | None = None) -> AppConfig:
    path = path or get_settings().config_path
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return AppConfig.model_validate(data)


@lru_cache
def get_settings() -> Settings:
    return Settings()
