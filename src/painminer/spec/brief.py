"""Turn an approved pain card into `~/Business/<slug>/BRIEF.md` for Claude Code."""

from __future__ import annotations

import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.config import ROOT, AppConfig
from painminer.db.models import Experiment, PainCard, PainCluster
from painminer.db.session import get_engine, session_scope
from painminer.farm.config import FarmConfig, ServiceConfig, load_farm_config
from painminer.farm.contract import CONTRACT_MD

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
SEGMENT_LABELS = {
    "seller_active": "действующие селлеры маркетплейсов",
    "seller_beginner": "начинающие селлеры",
    "mp_manager": "менеджеры маркетплейсов и фрилансеры",
    "small_online_biz": "ИП и самозанятые с онлайн-продажами",
    "other_b2b": "другой малый бизнес",
    "consumer": "частные лица",
    "unknown": "сегмент не определён",
}


def slugify(text: str, fallback: str = "service") -> str:
    out = []
    for ch in (text or "").lower():
        if ch in TRANSLIT:
            out.append(TRANSLIT[ch])
        elif ch.isalnum():
            out.append(ch)
        elif ch in " -_/":
            out.append("-")
    slug = re.sub(r"-+", "-", "".join(out)).strip("-")
    return slug[:50].strip("-") or fallback


def _direct_keys(payload: dict[str, Any], title: str) -> list[str]:
    base = [str(x) for x in (payload.get("search_queries") or [])]
    # Long sentences are not ad keys: keep only short, search-like phrases.
    for candidate in (title, str(payload.get("job") or ""), SEGMENT_LABELS.get(str(payload.get("segment")), "")):
        if candidate and len(candidate) <= 70:
            base.append(candidate)
    keys: list[str] = []
    for item in base:
        item = re.sub(r"\s+", " ", item).strip()
        if item and item not in keys:
            keys.append(item)
    variants: list[str] = []
    for item in keys:
        if len(item) > 45:
            continue
        for suffix in ("сервис", "автоматизация", "калькулятор", "для селлеров"):
            variant = f"{item} {suffix}".strip()
            if variant not in keys and variant not in variants:
                variants.append(variant)
    return (keys + variants)[:20]


def _acceptance_tests(service: str, price: int) -> list[str]:
    return [
        f"Дано сервис запущен, когда GET /health, тогда 200 и JSON с service={service}.",
        "Дано сервис запущен, когда GET /metrics, тогда есть farm_funnel_events_total и farm_revenue_rub_total.",
        "Дано пользователь открыл лендинг, когда страница загрузилась, тогда отправлено событие visit.",
        "Дано пользователь начал ввод, когда нажал «Старт», тогда отправлено событие start.",
        "Дано ввод корректен, когда расчёт завершён, тогда показан результат и отправлено result_shown.",
        "Дано результат показан, когда пользователь нажал «Купить», тогда отправлено paywall_view.",
        f"Дано оплата {price} ₽ прошла, когда платёж подтверждён, тогда отправлены pay_click и paid, "
        f"а farm_revenue_rub_total вырос на {price}.",
        "Дано ввод некорректен, когда пользователь отправил форму, тогда показана понятная ошибка без результата.",
        "Дано мобильный экран 375px, когда открыт лендинг, тогда основной CTA виден без горизонтальной прокрутки.",
    ]


def _premortem(payload: dict[str, Any]) -> list[str]:
    """Five ways the idea dies, so the builder checks them before writing code."""
    reasons: list[str] = []
    kill = str(payload.get("kill_signal") or "").strip()
    if kill:
        reasons.append(f"Проверяемый провал: {kill}")
    for stopper in payload.get("stoppers") or []:
        if isinstance(stopper, dict) and (stopper.get("reason") or stopper.get("code")):
            reasons.append(f"Стоппер: {stopper.get('reason') or stopper.get('code')}")
    reasons.append("Если 5 разговоров с селлерами не дают ни одной оплаты — MVP не строить.")
    return reasons[:5]


def _legal_flags(payload: dict[str, Any]) -> list[str]:
    flags = [
        "Персональные данные: собирать минимум (email только для чека), не хранить лишнее.",
        "Оферта и политика обработки ПДн обязательны до приёма оплат.",
        "Реклама: без обещаний гарантированного дохода и без запрещённых тематик.",
    ]
    for stopper in payload.get("stoppers") or []:
        flags.append(f"Стоппер: {stopper.get('reason') or stopper.get('code')}")
    return flags


def render_brief(card: PainCard, cluster: PainCluster, payload: dict[str, Any], *,
                 farm: FarmConfig, svc: ServiceConfig, slug: str) -> str:
    price = card.price_hypothesis_rub or payload.get("price_hypothesis_rub") or 490
    thresholds = svc.thresholds
    evidence = payload.get("evidence") or []
    quotes = []
    for e in evidence[:5]:
        quote = str(e.get("quote") or "").strip().replace("\n", " ")
        if quote:
            quotes.append(f"> «{quote[:300]}» — {e.get('source', 'source')}, {e.get('url', '')}")
    first_quote = ""
    if evidence:
        first_quote = str(evidence[0].get("quote") or "").strip().replace("\n", " ")[:160]
    eco = payload.get("economics") or {}
    revenue = eco.get("expected_monthly_revenue_rub")
    if revenue is not None:
        economics = (
            f"Оценка: ~{revenue:,.0f} ₽/мес при допущениях CTR {eco['assumptions']['ctr']:.0%}, "
            f"конверсия в оплату {eco['assumptions']['paid_conversion']:.0%}, "
            f"CAC-потолок {eco.get('cac_ceiling_rub', 0):,.0f} ₽. Это гипотеза, которую проверяет тест."
        ).replace(",", " ")
    else:
        economics = "Нет данных о спросе. До запуска рекламы нужен Wordstat или ручной ввод частот."
    keys = _direct_keys(payload, card.title)
    tests = _acceptance_tests(slug, int(price))
    stoppers = payload.get("stoppers") or []
    if any(s.get("code") != "llm" for s in stoppers):
        raise ValueError("card has blocking stoppers and must not become a service")
    lines = [
        f"# Промпт для Claude Code: сервис «{card.title}»",
        "",
        "> Как использовать: открой эту папку в Claude Code и напиши «Прочитай BRIEF.md и начни с шага 0».",
        f"> Идея: `{card.id}`. Slug: `{slug}`. Кольцо ниши: {farm.ring}. Создан: {datetime.now(UTC):%Y-%m-%d}.",
        "",
        "## Роль",
        "",
        "Ты senior-инженер. Собери MVP маленького веб-сервиса с одним ключевым действием. "
        "MVP должен быть готов за ≤ 2 дня, без лицензий, без закрытых данных и без тяжёлых интеграций.",
        "",
        "## Проблема и сегмент",
        "",
        f"- **Сегмент:** {SEGMENT_LABELS.get(str(payload.get('segment')), 'не определён')}.",
        f"- **Боль:** {payload.get('summary') or card.title}",
        f"- **Job-to-be-done:** {payload.get('job') or 'не указан'}",
        f"- **Препятствия:** {'; '.join(payload.get('obstacles') or []) or 'нет данных'}",
        f"- **Как решают сейчас:** {'; '.join(payload.get('workarounds') or []) or 'нет данных'}",
        "",
        "## Бизнес-логика",
        "",
        f"- **Когда болит:** {payload.get('trigger') or 'не определено'}",
        f"- **Кто платит:** {payload.get('who_pays') or 'не определено'}",
        f"- **Вход → выход:** {payload.get('input') or '—'} → {payload.get('output') or '—'}",
        f"- **Почему не бесплатно:** {payload.get('why_not_free') or 'не указано'}",
        f"- **Чем лучше текущего:** {payload.get('wedge') or 'не указано'}",
        f"- **Первые 10 клиентов:** {payload.get('first_channel') or 'не указано'}",
        f"- **Что убьёт идею:** {payload.get('kill_signal') or 'не указано'}",
        "",
        "## Доказательства из данных",
        "",
        "\n".join(quotes) if quotes else "_Цитаты не сохранены; проверьте evidence в PainMiner._",
        "",
        "## MVP: одно ключевое действие",
        "",
        f"{payload.get('mvp_hypothesis') or 'Пользователь загружает данные и получает результат по одному действию.'}",
        "",
        "Сценарий: **лендинг → ввод → результат → paywall → оплата**.",
        f"Разовая цена на старте: **{price} ₽**, без регистрации. Если оплата недоступна — fake door.",
        "",
        "## Вне скоупа",
        "",
        "- Регистрация, личный кабинет, подписки.",
        "- Интеграции с закрытыми API и личными кабинетами.",
        "- Юридические, налоговые и финансовые консультации.",
        "- Мобильные приложения.",
        "",
        "## Экономика",
        "",
        f"- {economics}",
        f"- Цена: {price} ₽. Ориентир по рынку: {payload.get('price_hypothesis_rub') or 'нет данных'}.",
        f"- Лестница цен: {max(100, int(price * 0.6))} ₽ / {price} ₽ / {int(price * 1.8)} ₽ "
        "(низкая / старт / высокая) — проверить в тесте, не занижать старт.",
        "- Выручка считается только по фактическим оплатам.",
        "",
        "## Контракт фермы",
        "",
        CONTRACT_MD,
        "",
        "## События аналитики",
        "",
        "Обязательные этапы: `visit → start → result_shown → paywall_view → pay_click → paid`.",
        "Метрики: `farm_funnel_events_total{service,stage}`, `farm_revenue_rub_total{service}`, "
        "`farm_errors_total{service,kind}`, `farm_health{service}`.",
        "",
        "## Тексты лендинга",
        "",
        f"- **Заголовок:** {card.title}",
        f"- **Буллет 1:** {payload.get('summary') or 'Решает одну конкретную задачу.'}",
        f"- **Буллет 2:** {payload.get('workarounds')[0] if payload.get('workarounds') else 'Без ручных таблиц.'}",
        f"- **Буллет 3 (из цитаты):** {first_quote or payload.get('mvp_hypothesis') or 'Результат за один шаг.'}",
        f"- **CTA:** Проверить за {price} ₽",
        "",
        "## Ключи для Яндекс Директа",
        "",
        "\n".join(f"- {k}" for k in keys) if keys else "- нет данных",
        "",
        "## Критерии keep/kill",
        "",
        f"- Окно теста: {svc.window_days} дней.",
        f"- Keep: paid ≥ {thresholds.min_paid} и выручка ≥ {thresholds.min_revenue_rub:.0f} ₽.",
        f"- Kill: paid = 0 и pay_click = 0 при ≥ {thresholds.min_visits} визитах, "
        f"или конверсия ниже {thresholds.min_conversion_visit_to_paid:.2%}, "
        f"или CAC выше {thresholds.max_cac_rub:.0f} ₽.",
        "- Решение принимает владелец по кнопкам в Telegram.",
        "",
        "## Пре-мортем",
        "",
        "\n".join(f"- {reason}" for reason in _premortem(payload)),
        "",
        "## Юридические флаги",
        "",
        "\n".join(f"- {f}" for f in _legal_flags(payload)),
        "",
        "## Приёмочные тесты",
        "",
        "\n".join(f"{i}. {t}" for i, t in enumerate(tests, 1)),
        "",
        "## Технические требования",
        "",
        "- Python 3.12, FastAPI, Prometheus-клиент, Docker.",
        "- `GET /health` и `GET /metrics` обязательны.",
        "- Все LLM-вызовы (если есть) возвращают JSON по Pydantic-схеме.",
        "- Секреты только в `.env`; `.env` в `.gitignore`.",
        "- Никаких персональных данных сверх необходимого.",
        "",
        "## Как работать",
        "",
        "1. Прочитай BRIEF и `CONTRACT.md`.",
        "2. Задай до 5 вопросов, которые меняют архитектуру.",
        "3. Предложи план и схему данных. Код пиши после подтверждения.",
        "4. Собери MVP, прогони приёмочные тесты, проверь `/health` и `/metrics`.",
        "5. Обнови README и задеплой через `docker compose up -d`.",
        "",
        "## Ограничения",
        "",
        "- Не выдумывать цифры и конкурентов.",
        "- Не обходить защиты и не нарушать правила платформ.",
        "- Не принимать решение о запуске: его принимает владелец.",
        "",
        "## Параметры",
        "",
        f"- Slug: `{slug}`.",
        f"- Idea id: `{card.id}`.",
        f"- Цена: {price} ₽.",
        f"- Окно теста: {svc.window_days} дней.",
        "- Сервер: VPS в российском облаке, Docker.",
        "",
    ]
    return "\n".join(lines)


def _copy_template(target: Path) -> None:
    src = ROOT / "templates" / "farm_service"
    for name in ("contract.py", "main.py", "requirements.txt", "Dockerfile", "docker-compose.yml", "README.md"):
        if (src / name).exists():
            shutil.copyfile(src / name, target / name)
    (target / "CONTRACT.md").write_text(CONTRACT_MD, encoding="utf-8")
    (target / ".env.example").write_text("SERVICE_SLUG=\nPAYMENT_PROVIDER=\nQWEN_TOKEN=\n", encoding="utf-8")


def generate_brief(cfg: AppConfig, engine: Engine | None, pain_id: str, *, force: bool = False) -> dict[str, Any]:
    engine = engine or get_engine()
    farm = load_farm_config()
    with session_scope(engine) as s:
        card = s.get(PainCard, pain_id)
        if card is None:
            return {"ok": False, "error": "card not found"}
        if card.status in {"stopped", "rejected"} and not force:
            return {"ok": False, "error": f"card status is {card.status}; use --force to override"}
        cluster = s.get(PainCluster, card.cluster_id)
        if cluster is None:
            return {"ok": False, "error": "cluster not found"}
        payload = dict(card.payload or {})
        title = card.title
        existing = s.execute(select(Experiment).where(Experiment.pain_card_id == pain_id)).scalar_one_or_none()
        if existing is not None and not force:
            return {"ok": True, "path": str(farm.business_path / existing.slug), "slug": existing.slug,
                    "experiment_id": existing.id, "already": True}

    base = slugify(title, fallback=f"pain-{pain_id}")
    business_dir = farm.business_path
    business_dir.mkdir(parents=True, exist_ok=True)
    slug = base
    n = 2
    while (business_dir / slug).exists() and not force:
        slug = f"{base}-{n}"
        n += 1
    target = business_dir / slug
    target.mkdir(parents=True, exist_ok=True)
    svc = farm.service(slug)
    try:
        brief = render_brief(card, cluster, payload, farm=farm, svc=svc, slug=slug)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    (target / "BRIEF.md").write_text(brief, encoding="utf-8")
    _copy_template(target)
    with session_scope(engine) as s:
        exp = s.execute(select(Experiment).where(Experiment.pain_card_id == pain_id)).scalar_one_or_none()
        if exp is None:
            exp = Experiment(pain_card_id=pain_id, slug=slug, status="planned", window_days=svc.window_days)
            s.add(exp)
            s.flush()
            exp_id = exp.id
        else:
            exp_id = exp.id
            slug = exp.slug
        c = s.get(PainCard, pain_id)
        if c is not None:
            c.status = "approved"
    return {"ok": True, "path": str(target), "slug": slug, "experiment_id": exp_id}
