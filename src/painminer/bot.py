"""Telegram long-polling bot: decision buttons, /report, /journal, /brief, /reason."""

from __future__ import annotations

import time
from typing import Any

import structlog

from painminer.config import AppConfig, get_settings
from painminer.db.session import get_engine
from painminer.report.decisions import add_reason, record_decision, record_experiment_decision
from painminer.report.telegram import REASON_LABELS, TelegramClient, build_reason_keyboard, parse_callback_data

log = structlog.get_logger(__name__)

HELP = (
    "PainMiner\n"
    "/ping — проверить связь с ботом\n"
    "/report — собрать и отправить отчёт\n"
    "/journal — проверить метрики идущих тестов\n"
    "/brief <pain_id> — сгенерировать BRIEF для Claude Code\n"
    "/reason <pain_id> <текст> — добавить причину решения\n"
    "/experiments — список тестов\n"
)


def _allowed(user_id: int | None, chat_id: int | None) -> bool:
    settings = get_settings()
    admins = {x.strip() for x in settings.telegram_admin_ids.split(",") if x.strip()}
    if not admins:
        return True
    return str(user_id) in admins or str(chat_id) in admins


def _handle_callback(client: TelegramClient, cfg: AppConfig, engine, cq: dict[str, Any]) -> None:
    parsed = parse_callback_data(cq.get("data", ""))
    if parsed is None:
        client.answer_callback_query(cq["id"], "Неизвестная команда")
        return
    kind, target, action = parsed
    if kind == "reason":
        ok = add_reason(engine, target, REASON_LABELS.get(action, action))
        client.answer_callback_query(cq["id"], "Причина сохранена" if ok else "Решение не найдено")
        client.edit_message_reply_markup(cq["message"]["message_id"])
        return
    if kind == "decision":
        res = record_decision(engine, target, action)
        if not res.get("ok"):
            client.answer_callback_query(cq["id"], res.get("error", "Ошибка"))
            return
        if action == "do":
            from painminer.spec.brief import generate_brief

            brief = generate_brief(cfg, engine, target)
            text = (f"Принято: делаем «{res['title']}».\nBRIEF: {brief['path']}" if brief.get("ok")
                    else f"Принято, но BRIEF не создан: {brief.get('error')}")
        elif action == "no":
            # Ask for a reason right away: it is the only training signal for weights.
            client.answer_callback_query(cq["id"], "Почему нет?")
            client.edit_message_reply_markup(cq["message"]["message_id"])
            client.send_message(f"«{res['title']}» отклонено. Почему?",
                                reply_markup=build_reason_keyboard(target))
            return
        else:
            text = f"Отложено: «{res['title']}»."
        client.answer_callback_query(cq["id"], text)
        client.edit_message_reply_markup(cq["message"]["message_id"])
        client.send_message(text)
        return
    exp_id = int(target) if target.isdigit() else 0
    res = record_experiment_decision(engine, exp_id, action)
    text = (f"Тест {res['slug']}: {action}" if res.get("ok") else res.get("error", "Ошибка"))
    client.answer_callback_query(cq["id"], text)
    client.edit_message_reply_markup(cq["message"]["message_id"])
    client.send_message(text)


def _handle_message(client: TelegramClient, cfg: AppConfig, engine, msg: dict[str, Any]) -> None:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return
    parts = text.split(maxsplit=2)
    command = parts[0].split("@")[0]
    if command in {"/start", "/help"}:
        client.send_message(HELP)
    elif command == "/ping":
        client.send_message("pong")
    elif command == "/report":
        from painminer.report.run import run_weekly_report

        try:
            res = run_weekly_report(cfg, engine=engine, dry_run=False)
        except Exception as e:  # noqa: BLE001 - tell the owner instead of failing silently
            log.exception("bot.report_failed")
            client.send_message(f"Отчёт не собран: {type(e).__name__}: {str(e)[:300]}")
            return
        client.send_message(f"Отчёт за {res['week']} отправлен, сообщений: {res['messages']}.")
    elif command == "/journal":
        from painminer.farm.journal import journal_summary, run_journal

        res = run_journal(cfg, engine=engine)
        client.send_message(journal_summary(res))
    elif command == "/brief" and len(parts) >= 2:
        from painminer.spec.brief import generate_brief

        res = generate_brief(cfg, engine, parts[1])
        client.send_message(f"BRIEF: {res['path']}" if res.get("ok") else f"Ошибка: {res.get('error')}")
    elif command == "/reason" and len(parts) >= 3:
        ok = add_reason(engine, parts[1], parts[2])
        client.send_message("Причина сохранена." if ok else "Решение не найдено.")
    elif command == "/experiments":
        from sqlalchemy import select

        from painminer.db.models import Experiment
        from painminer.db.session import session_scope

        with session_scope(engine) as s:
            rows = s.scalars(select(Experiment).order_by(Experiment.created_at.desc()).limit(20)).all()
        lines = [f"{e.id}. {e.slug} — {e.status} — {e.recommendation or 'нет рекомендации'}" for e in rows]
        client.send_message("\n".join(lines) or "Тестов нет.")
    else:
        client.send_message(HELP)


def run_bot(cfg: AppConfig, *, engine=None) -> None:
    settings = get_settings()
    token = settings.telegram_bot_token.get_secret_value()
    chat_id = settings.telegram_chat_id
    if not token or not chat_id:
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID не заданы; бот не запущен.")
        return
    engine = engine or get_engine()
    client = TelegramClient(token, chat_id,
                            proxy=settings.telegram_proxy.get_secret_value() or None)
    offset: int | None = None
    log.info("bot.started")
    try:
        while True:
            updates = client.get_updates(offset, timeout=30)
            if not updates:
                # A failed poll (bad proxy, 409 conflict) returns instantly; without a
                # pause this becomes a hot loop that hammers the Bot API.
                time.sleep(1.0)
            for update in updates:
                offset = int(update["update_id"]) + 1
                try:
                    if "callback_query" in update:
                        cq = update["callback_query"]
                        if _allowed((cq.get("from") or {}).get("id"),
                                    (cq.get("message") or {}).get("chat", {}).get("id")):
                            _handle_callback(client, cfg, engine, cq)
                    elif "message" in update:
                        msg = update["message"]
                        if _allowed((msg.get("from") or {}).get("id"), (msg.get("chat") or {}).get("id")):
                            _handle_message(client, cfg, engine, msg)
                except Exception as e:  # noqa: BLE001 - one bad update must not stop the bot
                    log.exception("bot.update_failed", update_id=update.get("update_id"),
                                  error=f"{type(e).__name__}: {str(e)[:300]}")
    except KeyboardInterrupt:
        log.info("bot.stopped")
    finally:
        client.close()
