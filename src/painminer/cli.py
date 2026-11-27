"""Command line entry point: `painminer --help`."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click
import typer

from painminer.config import ROOT, get_settings, load_config
from painminer.logging import setup_logging

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _http(cfg):
    from painminer.collectors.http import PoliteClient

    settings = get_settings()
    ua = cfg.http.user_agent + (f"; {settings.http_contact}" if settings.http_contact else "")
    return PoliteClient(cfg.http, user_agent=ua,
                        telegram_proxy=settings.telegram_proxy.get_secret_value() or None)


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
def score(
    limit: int = typer.Option(200, help="max pain cards to score"),
    rescore_stopped: bool = typer.Option(
        False, "--rescore-stopped",
        help="re-check cards stopped by an earlier (possibly buggy) rule",
    ),
) -> None:
    """Enrich and score pain cards with evidence checks and stoppers (M4)."""
    import json

    from painminer.db.session import get_engine
    from painminer.score.run import run_scoring

    stats = run_scoring(load_config(), engine=get_engine(), limit=limit,
                        rescore_stopped=rescore_stopped)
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


@app.command("enrich-template")
def enrich_template(
    wordstat_out: Path = typer.Option(Path("imports/wordstat/queries.csv"), "--wordstat-out",
                                      help="CSV с колонками query,monthly_volume"),
    competitors_out: Path = typer.Option(Path("imports/competitors/queries.csv"), "--competitors-out",
                                         help="CSV с колонками query,name,url,price_rub,weakness"),
) -> None:
    """Create or merge CSV templates with every search query from pain cards."""
    from painminer.db.session import get_engine
    from painminer.enrich.template import (
        collect_queries,
        merge_competitors_template,
        merge_wordstat_template,
    )

    queries = collect_queries(get_engine())
    added_ws, total_ws = merge_wordstat_template(wordstat_out, queries)
    added_cmp, total_cmp = merge_competitors_template(competitors_out, queries)
    typer.echo(f"запросов в карточках: {len(queries)}")
    typer.echo(f"wordstat: +{added_ws} строк -> {wordstat_out} (всего {total_ws})")
    typer.echo(f"конкуренты: +{added_cmp} строк -> {competitors_out} (всего {total_cmp})")
    typer.echo("заполните monthly_volume / name, затем `painminer enrich-clear && painminer score`")
    typer.echo("или не заполняйте вручную: `painminer enrich-auto` (оценки LLM в imports/*/auto.csv)")


@app.command("enrich-auto")
def enrich_auto(
    limit: int = typer.Option(20, help="max unique queries per run"),
    refresh: bool = typer.Option(False, help="re-estimate queries that already have data"),
    dry_run: bool = typer.Option(False, "--dry-run", help="only list pending queries, no LLM calls"),
) -> None:
    """Estimate demand and competitors automatically (LLM) into `imports/*/auto.csv`."""
    import json

    from painminer.db.session import get_engine
    from painminer.enrich.auto import pending_queries, run_auto_enrich

    cfg = load_config()
    engine = get_engine()
    if dry_run:
        pending = pending_queries(cfg, engine, refresh=refresh)
        typer.echo(json.dumps({"pending": len(pending), "sample": pending[:10]},
                              ensure_ascii=False, indent=2))
        return
    stats = run_auto_enrich(cfg, engine, limit=limit, refresh=refresh)
    typer.echo(json.dumps(stats.as_dict(), ensure_ascii=False, indent=2))
    if stats.errors:
        typer.secho("оценки записаны частично; повторите позже", fg="yellow")
    typer.echo("далее: `uv run painminer score` (кэш enrichment уже сброшен)")


@app.command("enrich-calibrate")
def enrich_calibrate(
    truth: Path = typer.Option(Path("imports/wordstat/ground_truth.csv"), "--truth",
                               help="CSV с реальными объёмами Wordstat"),
    init: bool = typer.Option(False, "--init", help="создать/дополнить шаблон head-запросами из auto.csv"),
    out: Path = typer.Option(Path("plans/enrich_calibration.md"), "--out"),
    min_samples: int = typer.Option(5, "--min-samples", help="минимум сопоставленных строк для рекомендации"),
) -> None:
    """Compare LLM demand estimates with real Wordstat and recommend `estimate_discount`."""
    import json

    from painminer.enrich.auto import auto_path
    from painminer.enrich.calibrate import (
        calibrate,
        init_ground_truth,
        load_estimate_heads,
        load_estimates,
        render_report,
    )

    cfg = load_config()
    auto_file = auto_path(cfg.enrich.wordstat.csv_dir)
    estimates = load_estimates(auto_file)
    if init:
        added, total = init_ground_truth(truth, load_estimate_heads(auto_file), limit=10)
        typer.echo(f"шаблон: +{added} строк -> {truth} (всего {total})")
        typer.echo("заполните monthly_volume в Wordstat, затем `uv run painminer enrich-calibrate`")
        return
    calibration = calibrate(truth, estimates, min_samples=min_samples)
    report = render_report(calibration, truth_path=truth, current_discount=cfg.scoring.estimate_discount)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")
        typer.echo(f"отчёт: {out}")
    except OSError as e:
        typer.secho(f"не удалось записать {out}: {e}", fg="yellow")
        typer.echo(report)
    typer.echo(json.dumps(calibration.as_dict(), ensure_ascii=False, indent=2))
    recommended = calibration.recommendation.get("recommended")
    if recommended is not None:
        typer.echo(f"впишите в config/painminer.yaml: scoring.estimate_discount: {recommended}")


@app.command("enrich-status")
def enrich_status() -> None:
    """Show how many card queries are covered by the CSV enrichment files."""
    import json

    from painminer.db.session import get_engine
    from painminer.enrich.template import enrichment_coverage

    typer.echo(json.dumps(enrichment_coverage(load_config(), get_engine()), ensure_ascii=False, indent=2))


@app.command("enrich-clear")
def enrich_clear() -> None:
    """Drop cached enrichment answers after editing the CSV files."""
    from painminer.db.session import get_engine
    from painminer.enrich.template import clear_enrichment_cache

    typer.echo(f"удалено записей кэша enrichment: {clear_enrichment_cache(get_engine())}")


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


@golden_app.command("export")
def golden_export(
    out: Path = typer.Option(Path("plans/prelabel/pending.json"), "--out", "-o"),
    limit: int | None = typer.Option(None, help="сколько документов выгрузить"),
    offset: int = typer.Option(0, help="пропустить первые N"),
) -> None:
    """Dump unlabelled golden documents to JSON for pre-labelling."""
    import json

    from painminer.db.session import get_engine
    from painminer.quality.golden import pending_items

    items = pending_items(get_engine(), limit=limit, offset=offset)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    typer.echo(f"выгружено {len(items)} документов -> {out}")


@golden_app.command("import")
def golden_import(
    src: Path = typer.Option(Path("plans/prelabel/labels.json"), "--in", "-i"),
) -> None:
    """Apply pre-labels from JSON: [{document_id, is_pain, segment, money, reason}]."""
    import json

    from painminer.db.session import get_engine
    from painminer.quality.golden import apply_prelabels

    items = json.loads(src.read_text(encoding="utf-8"))
    stats = apply_prelabels(get_engine(), items)
    typer.echo(json.dumps(stats, ensure_ascii=False))


@golden_app.command("label")
def golden_label() -> None:
    """Interactive labelling in the terminal. Keys: y = боль, n = не боль, s = пропустить, q = выход."""
    from painminer.db.session import get_engine
    from painminer.quality.golden import (
        SEGMENT_HINTS,
        SEGMENT_NAMES,
        SEGMENTS,
        next_unlabeled,
        progress,
        save_label,
        skip,
    )

    engine = get_engine()
    stats = progress(engine)
    labeled, total = stats["labeled"], stats["total"]
    done = 0
    while (item := next_unlabeled(engine)) is not None:
        g, d = item
        click.clear()
        typer.secho(f"Размечено: {labeled}/{total} (осталось {total - labeled})", fg="green")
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
                typer.echo(f"  {i}. {SEGMENT_NAMES[seg]} — {SEGMENT_HINTS[seg]}")
            while True:
                k = typer.prompt(f"Сегмент [1-{len(SEGMENTS)}]", default=str(len(SEGMENTS))).strip()
                if k.isdigit() and 1 <= int(k) <= len(SEGMENTS):
                    segment = SEGMENTS[int(k) - 1]
                    break
                typer.secho(f"  нужно число 1-{len(SEGMENTS)}, получено {k!r} — повторите", fg="yellow")
        while True:
            m = typer.prompt("Есть денежный сигнал (цена, бюджет, потери)? [y/n]", default="n").strip().lower()
            if m in ("y", "n"):
                money = m == "y"
                break
            typer.secho(f"  нужно y или n, получено {m!r} — повторите", fg="yellow")
        notes = typer.prompt("Заметка (Enter — пропустить)", default="", show_default=False)
        save_label(engine, d.id, is_pain=ans == "y", segment=segment, money=money, notes=notes)
        done += 1
        labeled += 1
    typer.echo(f"размечено за сессию: {done}; всего: {labeled}/{total}")


@golden_app.command("relabel")
def golden_relabel(
    doc_id: int | None = typer.Option(None, "--doc-id", help="id документа в golden-выборке"),
    url: str | None = typer.Option(None, "--url", help="подстрока url документа"),
) -> None:
    """Reset a saved golden label so it is asked again (fix a mis-typed answer)."""
    from painminer.db.session import get_engine
    from painminer.quality.golden import reset_label

    if doc_id is None and not url:
        raise typer.BadParameter("нужен --doc-id или --url")
    reset = reset_label(get_engine(), doc_id=doc_id, url=url)
    if not reset:
        typer.secho("не найдено в golden-выборке", fg="red")
        raise typer.Exit(code=1)
    for d in reset:
        typer.echo(f"сброшено: документ {d} — вернётся первым в очереди `golden label`")


@golden_app.command("fix")
def golden_fix(
    src: Path = typer.Option(Path("plans/prelabel/labels_fix.json"), "--in", "-i"),
) -> None:
    """Apply owner-approved corrections: [{document_id, is_pain, segment?, money?, reason?}]."""
    import json

    from painminer.db.session import get_engine
    from painminer.quality.golden import apply_corrections

    items = json.loads(src.read_text(encoding="utf-8"))
    stats = apply_corrections(get_engine(), items)
    typer.echo(json.dumps(stats, ensure_ascii=False))


@golden_app.command("review")
def golden_review() -> None:
    """Review pre-labels: Enter accepts the suggestion, y/n/s/q work as in `golden label`."""
    from painminer.db.session import get_engine
    from painminer.quality.golden import (
        SEGMENT_HINTS,
        SEGMENT_NAMES,
        SEGMENTS,
        defer_prelabel,
        next_prelabeled,
        prelabel_reason,
        progress,
        save_label,
    )

    engine = get_engine()
    done = 0
    while (item := next_prelabeled(engine)) is not None:
        g, d = item
        stats = progress(engine)
        click.clear()
        typer.secho(f"Ревью: предразмечено {stats['prelabeled']}; размечено {stats['labeled']}/{stats['total']}",
                    fg="green")
        typer.secho(f"[{d.source} · {d.kind} · {d.quota} · {g.stratum}]  {d.url}", fg="cyan")
        if d.title_anon:
            typer.secho(d.title_anon, bold=True)
        typer.echo((d.text_anon or "")[:2000])
        reason = prelabel_reason(g.notes)
        if reason:
            typer.secho(f"\nпредразметка: {reason}", fg="yellow")
        typer.echo("")
        suggested = "y" if g.is_pain else "n"
        ans = typer.prompt(f"Боль? [y/n/s/q] (предложено: {suggested})", default=suggested).strip().lower()
        if ans == "q":
            break
        if ans == "s":
            defer_prelabel(engine, d.id)
            continue
        if ans not in ("y", "n"):
            continue
        segment, money = None, None
        if ans == "y":
            suggested_seg = (SEGMENTS.index(g.segment) + 1
                             if g.is_pain and g.segment in SEGMENTS else len(SEGMENTS))
            for i, seg in enumerate(SEGMENTS, 1):
                mark = "  <-- предложено" if i == suggested_seg else ""
                typer.echo(f"  {i}. {SEGMENT_NAMES[seg]} — {SEGMENT_HINTS[seg]}{mark}")
            while True:
                k = typer.prompt(f"Сегмент [1-{len(SEGMENTS)}]", default=str(suggested_seg)).strip()
                if k.isdigit() and 1 <= int(k) <= len(SEGMENTS):
                    segment = SEGMENTS[int(k) - 1]
                    break
                typer.secho(f"  нужно число 1-{len(SEGMENTS)}, получено {k!r} — повторите", fg="yellow")
        while True:
            default_money = "y" if g.money_signal else "n"
            m = typer.prompt("Есть денежный сигнал (цена, бюджет, потери)? [y/n]",
                             default=default_money).strip().lower()
            if m in ("y", "n"):
                money = m == "y"
                break
            typer.secho(f"  нужно y или n, получено {m!r} — повторите", fg="yellow")
        notes = typer.prompt("Заметка (Enter — оставить, '-' — очистить)", default=reason, show_default=True)
        save_label(engine, d.id, is_pain=ans == "y", segment=segment, money=money,
                   notes="" if notes.strip() == "-" else notes)
        done += 1
    typer.echo(f"проверено за сессию: {done}")


@golden_app.command("errors")
def golden_errors(
    out: Path = typer.Option(Path("plans/prelabel/errors.md"), "--out", "-o"),
    text_chars: int = typer.Option(300, help="сколько символов текста в отчёте"),
) -> None:
    """Dump LLM filter mistakes on the golden set to Markdown for prompt debugging."""
    import json

    from painminer.db.session import get_engine
    from painminer.quality.golden import error_items

    data = error_items(get_engine(), text_chars=text_chars)
    titles = {
        "llm_false_positive": "Ложные боли (модель: pain, эталон: not pain)",
        "llm_false_negative": "Пропущенные боли (модель: not_pain, эталон: pain)",
        "prefilter_false_negative": "Префильтр выбросил реальную боль",
        "money_false_positive": "Ложный money-сигнал (модель: money, эталон: нет)",
        "money_false_negative": "Пропущенный money-сигнал (модель: нет, эталон: money)",
    }
    lines = ["# Ошибки фильтра на golden-наборе", ""]
    for key, title in titles.items():
        rows = data[key]
        lines += [f"## {title} — {len(rows)}", ""]
        for r in rows:
            meta = f"{r['document_id']} · {r['source']}/{r['kind']} · {r['stratum']}"
            lines.append(f"- **{meta}** — {r['url']}")
            lines.append(f"  > {str(r['text']).replace(chr(10), ' ')}")
        lines.append("")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    typer.echo(json.dumps({k: len(v) for k, v in data.items()}, ensure_ascii=False))
    typer.echo(f"отчёт: {out}")


@golden_app.command("stats")
def golden_stats() -> None:
    """Show how many golden documents are sampled and labelled."""
    from painminer.db.session import get_engine
    from painminer.quality.golden import progress

    stats = progress(get_engine())
    typer.echo(f"Размечено: {stats['labeled']} из {stats['total']} (осталось {stats['remaining']})")
    typer.echo(f"Боль: {stats['pain']}; не боль: {stats['not_pain']}")
    if stats["prelabeled"]:
        typer.secho(f"Предразмечено и ждёт ревью: {stats['prelabeled']} — `painminer golden review`", fg="yellow")


@golden_app.command("eval")
def golden_eval(
    run_llm: bool = typer.Option(False, "--run-llm",
                                 help="label golden docs with the LLM filter first (spends budget)"),
    relabel: bool = typer.Option(False, "--relabel",
                                 help="drop existing llm_filter labels and re-label with the current prompt"),
    reprefilter: bool = typer.Option(False, "--reprefilter",
                                     help="recompute prefilter verdicts for golden docs with current thresholds"),
    reextract: bool = typer.Option(False, "--reextract",
                                   help="re-extract signals for golden docs with the current prompt"),
) -> None:
    """Quality metrics on the labelled golden set."""
    import json

    from painminer.db.session import get_engine
    from painminer.quality.golden import (
        clear_extract_labels,
        clear_llm_filter_labels,
        clear_prefilter_labels,
        evaluate,
        golden_without_llm_label,
        labelled_ids,
    )

    engine = get_engine()
    if reprefilter:
        from painminer.pipeline.process import prefilter_stage

        ids = labelled_ids(engine)
        typer.echo(f"сброшено prefilter-меток: {clear_prefilter_labels(engine, ids)}")
        typer.echo(f"префильтр: {prefilter_stage(engine, load_config(), None)}")
    if reextract:
        from painminer.pipeline.process import build_client, extract_stage

        ids = labelled_ids(engine)
        typer.echo(f"сброшено extract-меток: {clear_extract_labels(engine, ids)}")

        async def extract_go():
            client, _ = build_client(load_config(), engine)
            try:
                return await extract_stage(engine, load_config(), client, None)
            finally:
                await client.aclose()

        typer.echo(f"extract по golden: {asyncio.run(extract_go())}")
    if run_llm:
        from painminer.pipeline.process import build_client, filter_documents

        ids = labelled_ids(engine) if relabel else golden_without_llm_label(engine)
        if relabel:
            typer.echo(f"сброшено llm_filter-меток: {clear_llm_filter_labels(engine, ids)}")

        async def go():
            client, _ = build_client(load_config(), engine)
            try:
                return await filter_documents(engine, load_config(), client, ids, None)
            finally:
                await client.aclose()

        typer.echo(f"LLM-фильтр по golden: {asyncio.run(go())}")
    metrics = evaluate(engine)
    if metrics.get("prelabeled_unreviewed"):
        typer.secho(
            f"ВНИМАНИЕ: в метрики входит {metrics['prelabeled_unreviewed']} непроверенных предразметок — "
            "это согласие с моделью, а не качество. Сначала пройдите `painminer golden review`.",
            fg="yellow")
    typer.echo(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    app()
