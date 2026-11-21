from datetime import datetime

from painminer.collectors.fl_ru import parse_fl_project, parse_fl_sitemap
from painminer.collectors.habr_qna import parse_qna_list, parse_qna_question
from painminer.collectors.kwork import parse_kwork_sitemap_ids, parse_kwork_view
from painminer.collectors.telegram_web import extract_handles, parse_channel_page, parse_count, parse_discussion

FL_URL = "https://www.fl.ru/projects/5527778/rascht-logistiki-i-utrachennogo-tovara-wb-dlya-pretenzii-i-suda.html"


def test_fl_project(fixture_text):
    item = parse_fl_project(fixture_text("fl_ru/project.html"), FL_URL, ["marketplace-management"])
    assert item.external_id == "5527778"
    assert item.title.startswith("Расчёт логистики")
    assert "Wildberries" in item.text and len(item.text) > 500
    assert item.meta["price_rub"] == 30000
    assert "buhgalter-dlya-sellerov" in item.meta["category_path"]
    assert item.quota_hint == "core"
    assert item.published_at.isoformat() == "2026-11-02T20:11:00+03:00"
    assert item.author_ref is None


def test_fl_sitemap(fixture_text):
    entries = parse_fl_sitemap(fixture_text("fl_ru/sitemap.xml"))
    assert len(entries) == 25
    url, pid, lastmod = entries[0]
    assert url.startswith("https://www.fl.ru/projects/") and pid.isdigit() and isinstance(lastmod, datetime)


def test_kwork_view(fixture_text):
    item = parse_kwork_view(fixture_text("kwork/view.html"), "https://kwork.ru/projects/3271352/view")
    assert item.external_id == "3271352"
    assert item.title.startswith("Обучение созданию доменов")
    assert "«от А до Я»" in item.text  # html entities decoded
    assert item.meta["price_rub"] == 5000 and item.meta["price_max_rub"] == 15000
    assert item.author_ref == "1000001"
    assert item.published_at.isoformat() == "2026-11-04T09:00:01+03:00"


def test_kwork_view_without_data_returns_none():
    assert parse_kwork_view("<html>removed</html>", "https://kwork.ru/projects/1/view") is None


def test_kwork_sitemap(fixture_text):
    ids = parse_kwork_sitemap_ids(fixture_text("kwork/sitemap_wants.xml"))
    assert len(ids) == 12 and ids == sorted(ids) and ids[-1] == 3271352


def test_habr_question(fixture_text):
    item = parse_qna_question(fixture_text("habr_qna/question.html"), "https://qna.habr.com/q/1409398")
    assert item.title == "Проверка контрагентов на маркетплейсе?"
    assert "проверка контрагентов" in item.text
    assert item.meta["tags"] == ["интернет-магазины"]
    assert item.author_ref == "test_author"
    assert item.published_at.year == 2026


def test_habr_list(fixture_text):
    entries = parse_qna_list(fixture_text("habr_qna/tag_questions.html"))
    assert [e.question_id for e in entries][:2] == [1409398, 1403528]
    assert entries[0].published_at > entries[1].published_at


def test_tg_channel_page(fixture_text):
    page = parse_channel_page(fixture_text("telegram/channel.html"), "wbsellerofficial")
    assert page.title == "WB Партнёры"
    assert page.subscribers == 179_000
    assert [p.post_id for p in page.posts] == [6921, 6922, 6923, 6924]
    assert page.before == 6900
    assert all(p.published_at.tzinfo for p in page.posts)


def test_tg_discussion(fixture_text):
    disc = parse_discussion(fixture_text("telegram/discussion.html"))
    assert disc.available and disc.comments_count == 64
    official = [c for c in disc.comments if c.verified]
    users = [c for c in disc.comments if not c.verified]
    assert official and users
    assert users[0].text.startswith("Почему технические перебои")  # not the quoted reply
    assert all(c.author_ref and "test_user" in c.author_ref for c in users)


def test_tg_discussion_unavailable():
    html = '<div class="tme_no_messages_found">Discussion is not available at the moment.</div>'
    assert parse_discussion(html).available is False


def test_parse_count_and_handles():
    assert parse_count("179K") == 179_000 and parse_count("1.2M") == 1_200_000 and parse_count("950") == 950
    assert extract_handles('<a href="https://t.me/seller_den">x</a> t.me/s/ozon_pro t.me/joinchat/abc') == [
        "seller_den", "ozon_pro"]
