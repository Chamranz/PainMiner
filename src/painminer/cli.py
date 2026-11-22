"""Command line entry point: `painminer --help`."""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer

from painminer.config import ROOT, get_settings, load_config
from painminer.logging import setup_logging

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _http(cfg):
    from painminer.collectors.http import PoliteClient

    settings = get_settings()
    ua = cfg.http.user_agent + (f"; {settings.http_contact}" if settings.http_contact else "")
    return PoliteClient(cfg.http, user_agent=ua)


@app.callback()
def main(log_level: str = "INFO", pretty: bool = typer.Option(False, help="human-readable logs")) -> None:
    setup_logging(log_level, json=not pretty)


@app.command("tg-discover")
def tg_discover(
    seeds: list[str] = typer.Argument(..., help="seed channel handles"),
    out: Path = typer.Option(ROOT / "sources" / "telegram_candidates.csv"),
    max_depth: int = 2,
    max_probes: int = 150,
) -> None:
    """Snowball Telegram channel candidates into a CSV for manual approval."""
    from painminer.tg_discovery import discover, write_csv

    cfg = load_config()

    async def run():
        async with _http(cfg) as http:
            return await discover(http, seeds, max_depth=max_depth, max_probes=max_probes)

    cands = asyncio.run(run())
    write_csv(cands, out)
    typer.echo(f"{len(cands)} candidates -> {out}; recommend={sum(c.verdict == 'recommend' for c in cands)}")


@app.command()
def collect(source: list[str] = typer.Option(None, "--source", "-s", help="only these sources")) -> None:
    """Run collectors once (incremental, idempotent) and store anonymized items."""
    from painminer.pipeline.collect import run_collect

    cfg = load_config()
    summary = asyncio.run(run_collect(cfg, only=source or None))
    for slug, s in summary.items():
        typer.echo(f"{slug}: {s}")


@app.command("db-upgrade")
def db_upgrade(revision: str = "head") -> None:
    """Apply Alembic migrations."""
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(ROOT / "alembic.ini")), revision)


@app.command()
def purge() -> None:
    """Drop full texts past their TTL (quotes/evidence are kept)."""
    from painminer.pipeline.retention import purge_expired

    typer.echo(f"purged texts: {purge_expired()}")


@app.command()
def worker() -> None:
    """Long-running scheduler: daily collection + processing (MSK) + /metrics."""
    from painminer.scheduler import run_worker

    run_worker(load_config())


@app.command()
def process(
    stage: list[str] = typer.Option(None, "--stage", help="prefilter | filter | extract (default: all)"),
    limit: int = typer.Option(None, help="max documents per LLM stage in this run"),
) -> None:
    """Prefilter -> LLM filter -> extract, within the weekly LLM budget."""
    import json

    from painminer.pipeline.process import run_process

    stats = asyncio.run(run_process(load_config(), stages=stage or ("prefilter", "filter", "extract"), limit=limit))
    typer.echo(json.dumps(stats, ensure_ascii=False, indent=2, default=str))


@app.command()
def cluster(
    limit: int = typer.Option(5000, help="max new pain documents to cluster"),
    no_llm: bool = typer.Option(False, "--no-llm", help="skip LLM naming (fallback titles)"),
) -> None:
    """Embed new pain signals, cluster them, dedupe and create pain cards (M3)."""
    import json

    from painminer.cluster.run import run_clustering
    from painminer.db.session import get_engine
    from painminer.pipeline.process import build_client

    cfg = load_config()
    engine = get_engine()

    async def go():
        client = None
        if not no_llm:
            client, _ = build_client(cfg, engine)
        try:
            return await run_clustering(cfg, engine=engine, client=client, limit=limit)
        finally:
            if client is not None:
                await client.aclose()

    typer.echo(json.dumps(asyncio.run(go()), ensure_ascii=False, indent=2, default=str))


@app.command()
def score(limit: int = typer.Option(200, help="max pain cards to score")) -> None:
    """Enrich and score pain cards with evidence checks and stoppers (M4)."""
    import json

    from painminer.db.session import get_engine
    from painminer.score.run import run_scoring

    stats = run_scoring(load_config(), engine=get_engine(), limit=limit)
    typer.echo(json.dumps(stats, ensure_ascii=False, indent=2, default=str))


@app.command()
def calibrate(
    min_tests: int = typer.Option(10, help="completed tests needed before recalibration"),
    apply: bool = typer.Option(True, help="store the new weights in calibration_runs"),
) -> None:
    """Recalibrate scoring weights from keep/kill outcomes (M6)."""
    import json

    from painminer.db.session import get_engine
    from painminer.score.calibrate import recalibrate

    res = recalibrate(get_engine(), load_config(), min_tests=min_tests, apply=apply)
    typer.echo(json.dumps(res.__dict__, ensure_ascii=False, indent=2, default=str))


@app.command()
def report(
    week: str = typer.Option(None, help="ISO week, e.g. 2026-W47"),
    send: bool = typer.Option(False, "--send", help="send to Telegram (otherwise print only)"),
) -> None:
    """Build the weekly Markdown report and optionally send it to Telegram (M5)."""
    import json

    from painminer.report.run import run_weekly_report

    res = run_weekly_report(load_config(), dry_run=not send, week=week)
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2, default=str))


@app.command()
def bot() -> None:
    """Run the Telegram long-polling bot with decision buttons (M5)."""
    from painminer.bot import run_bot

    run_bot(load_config())


@app.command()
def journal() -> None:
    """Pull farm metrics from Prometheus and recommend keep/kill (M6)."""
    import json

    from painminer.farm.journal import journal_summary, run_journal

    res = run_journal(load_config())
    typer.echo(journal_summary(res))
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2, default=str))


@app.command()
def retro() -> None:
    """Monthly niche-ring retro: stay or move to the next ring (M6)."""
    import json

    from painminer.farm.rings import retro as run_retro

    typer.echo(json.dumps(run_retro(), ensure_ascii=False, indent=2, default=str))


@app.command()
def brief(
    pain_id: str = typer.Argument(..., help="pain card id, e.g. pain_2026_11_0042"),
    force: bool = typer.Option(False, help="regenerate even if the folder or decision exists"),
) -> None:
    """Generate ~/Business/<slug>/BRIEF.md for Claude Code (M6)."""
    import json

    from painminer.spec.brief import generate_brief

    res = generate_brief(load_config(), None, pain_id, force=force)
    typer.echo(json.dumps(res, ensure_ascii=False, indent=2, default=str))


@app.command()
def budget() -> None:
    """Show this week's LLM spend per budget group."""
    from painminer.db.session import get_engine
    from painminer.llm.budget import BudgetGuard, week_key
    from painminer.llm.store import SqlLLMStore

    cfg = load_config()
    guard = BudgetGuard(cfg.llm, SqlLLMStore(get_engine()))
    from datetime import datetime

    typer.echo(f"неделя {week_key(datetime.now())}, лимит {cfg.llm.weekly_budget_rub:.0f} ₽, "
               f"сброс {guard.next_reset():%Y-%m-%d %H:%M} МСК")
    for g in cfg.llm.budget_shares:
        st = guard.status(g)
        line = f"  {g:<12} потрачено {st['spent_week']:7.2f} из {st['cap_week']:6.2f} ₽"
        if "allowance_today" in st:
            line += f" | сегодня {st['spent_today']:.2f} из {st['allowance_today']:.2f} ₽"
        typer.echo(line)


@app.command("dry-run")
def dry_run_cmd(
    days: int = 7,
    fixtures: bool = typer.Option(False, help="estimate on test fixtures instead of collected data"),
    add: list[str] = typer.Option(None, help="extra volume, e.g. --add telegram_web=800 (texts/day)"),
) -> None:
    """Estimate the weekly LLM cost at the current collection volume (no LLM calls)."""
    from painminer.db.session import get_engine
    from painminer.quality.dry_run import dry_run

    extra = {k: float(v) for k, v in (a.split("=", 1) for a in (add or []))}
    texts = _fixture_texts() if fixtures else None
    rep = dry_run(get_engine(), load_config(), days=days, extra_docs_per_day=extra, texts_override=texts)
    typer.echo(f"Наблюдаемый период: {rep.days_observed} дн. Текстов в день: {rep.docs_per_day}")
    typer.echo(f"Проходит префильтр: {rep.prefilter_pass_rate:.0%}; доля болей: {rep.pain_rate:.0%}")
    for task, v in rep.weekly.items():
        typer.echo(f"  {task:<8} {v['texts']:>6} текстов/нед, {v['calls']:>5} вызовов, ~{v['rub']:7.2f} ₽ "
                   f"(доля {v['cap']:.0f} ₽)")
    typer.echo(f"Итого ~{rep.total_week_rub:.2f} ₽ из {rep.budget_rub:.0f} ₽ в неделю")
    for a in rep.assumptions:
        typer.echo(f"  допущение: {a}")
    for s in rep.suggestions:
        typer.echo(f"  ! {s}")


def _fixture_texts() -> list[tuple[str, str, str]]:
    from painminer.collectors.fl_ru import parse_fl_project
    from painminer.collectors.habr_qna import parse_qna_question
    from painminer.collectors.kwork import parse_kwork_view
    from painminer.collectors.telegram_web import parse_channel_page, parse_discussion

    f = ROOT / "tests" / "fixtures"
    out = []
    it = parse_fl_project((f / "fl_ru/project.html").read_text(), "https://www.fl.ru/projects/1/x.html")
    if it:
        out.append(("fl_ru", it.kind, f"{it.title}\n{it.text}"))
    it = parse_kwork_view((f / "kwork/view.html").read_text(), "https://kwork.ru/projects/1/view")
    out.append(("kwork", it.kind, f"{it.title}\n{it.text}"))
    it = parse_qna_question((f / "habr_qna/question.html").read_text(), "https://qna.habr.com/q/1")
    out.append(("habr_qna", it.kind, f"{it.title}\n{it.text}"))
    out += [("telegram_web", "post", p.text) for p in
            parse_channel_page((f / "telegram/channel.html").read_text(), "wbsellerofficial").posts if p.text]
    out += [("telegram_web", "comment", c.text) for c in
            parse_discussion((f / "telegram/discussion.html").read_text()).comments if not c.verified]
    return out


golden_app = typer.Typer(no_args_is_help=True, help="Golden set: sample, label, evaluate")
app.add_typer(golden_app, name="golden")


@golden_app.command("sample")
def golden_sample(n: int = 200, seed: int = 42) -> None:
    """Add a stratified sample of documents to the labelling queue (run `painminer process --stage prefilter` first)."""
    from painminer.db.session import get_engine
    from painminer.quality.golden import sample_golden

    typer.echo(f"добавлено в очередь: {sample_golden(get_engine(), n=n, seed=seed)}")


@golden_app.command("label")
def golden_label() -> None:
    """Interactive labelling in the terminal. Keys: y = боль, n = не боль, s = пропустить, q = выход."""
    from painminer.db.session import get_engine
    from painminer.quality.golden import SEGMENT_NAMES, SEGMENTS, next_unlabeled, save_label, skip

    engine = get_engine()
    done = 0
    while (item := next_unlabeled(engine)) is not None:
        g, d = item
        typer.clear()
        typer.secho(f"[{d.source} · {d.kind} · {d.quota} · {g.stratum}]  {d.url}", fg="cyan")
        if d.title_anon:
            typer.secho(d.title_anon, bold=True)
        typer.echo((d.text_anon or "")[:2000])
        typer.echo("")
        ans = typer.prompt("Боль, за решение которой могут платить? [y/n/s/q]", default="s").strip().lower()
        if ans == "q":
            break
        if ans == "s":
            skip(engine, d.id)
            continue
        if ans not in ("y", "n"):
            continue
        segment, money = None, None
        if ans == "y":
            for i, seg in enumerate(SEGMENTS, 1):
                typer.echo(f"  {i}. {SEGMENT_NAMES[seg]}")
            k = typer.prompt("Сегмент [1-7]", default="7")
            segment = SEGMENTS[int(k) - 1] if k.isdigit() and 1 <= int(k) <= 7 else "unknown"
        money = typer.prompt("Есть денежный сигнал (цена, бюджет, потери)? [y/n]", default="n").lower() == "y"
        notes = typer.prompt("Заметка (Enter — пропустить)", default="", show_default=False)
        save_label(engine, d.id, is_pain=ans == "y", segment=segment, money=money, notes=notes)
        done += 1
    typer.echo(f"размечено за сессию: {done}")


@golden_app.command("eval")
def golden_eval(
    run_llm: bool = typer.Option(False, "--run-llm",
                                 help="label golden docs with the LLM filter first (spends budget)"),
) -> None:
    """Quality metrics on the labelled golden set."""
    import json

    from painminer.db.session import get_engine
    from painminer.quality.golden import evaluate, golden_without_llm_label

    engine = get_engine()
    if run_llm:
        from painminer.pipeline.process import build_client, filter_documents

        async def go():
            client, _ = build_client(load_config(), engine)
            try:
                return await filter_documents(engine, load_config(), client, golden_without_llm_label(engine), None)
            finally:
                await client.aclose()

        typer.echo(f"LLM-фильтр по golden: {asyncio.run(go())}")
    typer.echo(json.dumps(evaluate(engine), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    app()
