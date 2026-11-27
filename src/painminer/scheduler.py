"""Worker process: APScheduler cron jobs + Prometheus /metrics and /health."""

from __future__ import annotations

import asyncio
from zoneinfo import ZoneInfo

import structlog
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from painminer.config import AppConfig
from painminer.health import serve

log = structlog.get_logger(__name__)


def run_worker(cfg: AppConfig) -> None:
    from painminer.cluster.run import run_clustering
    from painminer.db.session import get_engine
    from painminer.enrich.auto import run_auto_enrich
    from painminer.farm.journal import run_journal
    from painminer.farm.rings import retro
    from painminer.pipeline.collect import run_collect
    from painminer.pipeline.process import build_client, run_process
    from painminer.pipeline.retention import purge_expired
    from painminer.report.run import run_weekly_report
    from painminer.score.run import run_scoring

    tz = ZoneInfo(cfg.timezone)
    serve(cfg.metrics_port)
    sched = BlockingScheduler(timezone=tz)

    def collect_job() -> None:
        log.info("job.collect.start")
        summary = asyncio.run(run_collect(cfg))
        log.info("job.collect.done", summary=summary)

    def process_job() -> None:
        log.info("job.process.start")
        log.info("job.process.done", stats=asyncio.run(run_process(cfg)))

    def cluster_job() -> None:
        log.info("job.cluster.start")
        engine = get_engine()

        async def go():
            client, _ = build_client(cfg, engine)
            try:
                return await run_clustering(cfg, engine=engine, client=client)
            finally:
                await client.aclose()

        log.info("job.cluster.done", stats=asyncio.run(go()))

    def enrich_job() -> None:
        log.info("job.enrich.start")
        try:
            stats = run_auto_enrich(cfg, get_engine(), limit=40)
            log.info("job.enrich.done", stats=stats.as_dict())
        except Exception as e:  # noqa: BLE001 - enrichment must not stop the scheduler
            log.warning("job.enrich.failed", error=type(e).__name__)

    def score_job() -> None:
        log.info("job.score.start")
        log.info("job.score.done", stats=run_scoring(cfg))

    def journal_job() -> None:
        log.info("job.journal.start")
        log.info("job.journal.done", stats=run_journal(cfg))

    def report_job() -> None:
        log.info("job.report.start")
        log.info("job.report.done", stats=run_weekly_report(cfg, dry_run=False))

    def retro_job() -> None:
        log.info("job.retro.done", result=retro())

    sched.add_job(collect_job, CronTrigger.from_crontab(cfg.collect_cron, timezone=tz), id="collect",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(process_job, CronTrigger.from_crontab(cfg.process_cron, timezone=tz), id="process",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(cluster_job, CronTrigger.from_crontab(cfg.cluster_cron, timezone=tz), id="cluster",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(enrich_job, CronTrigger.from_crontab(cfg.enrich_cron, timezone=tz), id="enrich",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(score_job, CronTrigger.from_crontab(cfg.score_cron, timezone=tz), id="score",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(journal_job, CronTrigger.from_crontab(cfg.journal_cron, timezone=tz), id="journal",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(report_job, CronTrigger.from_crontab(cfg.report_cron, timezone=tz), id="report",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(retro_job, CronTrigger(day=1, hour=10, minute=0, timezone=tz), id="retro",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    sched.add_job(purge_expired, CronTrigger(hour=3, minute=30, timezone=tz), id="purge", max_instances=1)
    log.info("worker.started", metrics_port=cfg.metrics_port, collect_cron=cfg.collect_cron,
             process_cron=cfg.process_cron, cluster_cron=cfg.cluster_cron, enrich_cron=cfg.enrich_cron,
             score_cron=cfg.score_cron, journal_cron=cfg.journal_cron, report_cron=cfg.report_cron)
    sched.start()
