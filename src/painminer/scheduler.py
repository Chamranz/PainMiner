"""Worker process: APScheduler cron jobs + Prometheus /metrics."""

from __future__ import annotations

import asyncio
from zoneinfo import ZoneInfo

import structlog
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from prometheus_client import start_http_server

from painminer.config import AppConfig

log = structlog.get_logger(__name__)


def run_worker(cfg: AppConfig) -> None:
    from painminer.pipeline.collect import run_collect
    from painminer.pipeline.process import run_process
    from painminer.pipeline.retention import purge_expired

    tz = ZoneInfo(cfg.timezone)
    start_http_server(cfg.metrics_port)
    sched = BlockingScheduler(timezone=tz)

    def collect_job() -> None:
        log.info("job.collect.start")
        summary = asyncio.run(run_collect(cfg))
        log.info("job.collect.done", summary=summary)

    sched.add_job(collect_job, CronTrigger.from_crontab(cfg.collect_cron, timezone=tz), id="collect",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)

    def process_job() -> None:
        log.info("job.process.start")
        asyncio.run(run_process(cfg))

    sched.add_job(process_job, CronTrigger.from_crontab(cfg.process_cron, timezone=tz), id="process",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(purge_expired, CronTrigger(hour=3, minute=30, timezone=tz), id="purge", max_instances=1)
    log.info("worker.started", metrics_port=cfg.metrics_port, collect_cron=cfg.collect_cron,
             process_cron=cfg.process_cron)
    sched.start()
