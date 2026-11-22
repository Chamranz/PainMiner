"""`config/farm.yaml` models. Business directory can be overridden for Docker."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from painminer.config import ROOT


class Thresholds(BaseModel):
    min_visits: int = 100
    min_starts: int = 30
    min_results_shown: int = 20
    min_paywall_views: int = 10
    min_pay_clicks: int = 3
    min_paid: int = 1
    min_revenue_rub: float = 490
    max_cac_rub: float = 300
    min_conversion_visit_to_paid: float = 0.01


class ServiceConfig(BaseModel):
    slug: str
    name: str = ""
    url: str = ""
    prometheus_job: str = ""
    window_days: int = 14
    thresholds: Thresholds = Field(default_factory=Thresholds)


class FarmConfig(BaseModel):
    business_dir: str = "~/Business"
    prometheus_url: str = ""
    prometheus_timeout_s: float = 15
    max_active_experiments: int = 2
    weekly_launch_capacity: int = 1
    default_window_days: int = 14
    ring: int = 0
    defaults: Thresholds = Field(default_factory=Thresholds)
    services: list[ServiceConfig] = Field(default_factory=list)

    def service(self, slug: str) -> ServiceConfig:
        for svc in self.services:
            if svc.slug == slug:
                return svc
        return ServiceConfig(slug=slug, name=slug, window_days=self.default_window_days,
                             thresholds=self.defaults)

    @property
    def business_path(self) -> Path:
        override = os.environ.get("PAINMINER_BUSINESS_DIR")
        return Path(override or self.business_dir).expanduser()


def load_farm_config(path: Path | None = None) -> FarmConfig:
    path = path or ROOT / "config" / "farm.yaml"
    if not path.exists():
        return FarmConfig()
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return FarmConfig.model_validate(data)
