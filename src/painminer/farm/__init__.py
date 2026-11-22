"""Farm integration: service contract, Prometheus journal, portfolio rings (M6)."""

from painminer.farm.config import FarmConfig, ServiceConfig, Thresholds, load_farm_config
from painminer.farm.contract import FUNNEL_STAGES, health_payload

__all__ = ["FUNNEL_STAGES", "FarmConfig", "ServiceConfig", "Thresholds", "health_payload", "load_farm_config"]
