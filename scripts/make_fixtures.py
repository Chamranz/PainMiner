"""Build minimal, PII-free test fixtures from real pages saved during research.

Real pages are reduced to the fragments the parsers need, and every identity field
(nicknames, user ids, display names, profile links, avatars) is replaced with fakes.
Usage: python scripts/make_fixtures.py <probe_dir>
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from selectolax.lexbor import LexborHTMLParser

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def fl_project(src: Path) -> str:
    page = src.read_text(encoding="utf-8")
    tree = LexborHTMLParser(page)
    ld = next(n.html for n in tree.css('script[type="application/ld+json"]') if '"Product"' in n.text())
    crumbs = tree.css_first('[itemtype="https://schema.org/BreadcrumbList"]').html
    pid = re.search(r'id="projectp(\d+)"', page).group(1)
    desc = tree.css_first(f"#projectp{pid}").html
    published = re.search(r"Опубликован\s+\d{2}\.\d{2}\.\d{4}\s+в\s+\d{2}:\d{2}", page).group(0)
    return (f"<!DOCTYPE html><html><head><title>fixture</title>{ld}</head><body>{crumbs}"
            f"<div class=\"fl-project-content\">{desc}</div><div class=\"text-gray\">{published}</div></body></html>")


def kwork_view(src: Path) -> str:
    page = src.read_text(encoding="utf-8")
    i = page.find("window.stateData=")
    state, _ = json.JSONDecoder().raw_decode(page[i + len("window.stateData="):])
    want = state["wantData"]
    want["user"] = {"USERID": 1000001, "username": "test_customer", "profilepicture": "noprofilepicture.gif",
                    "badges": [], "data": {"wants_count": "1", "wants_hired_percent": "0"}}
    want["wantUserGetProfileUrl"] = "https://kwork.ru/user/test_customer"
    keep = {k: want[k] for k in ("id", "status", "name", "description", "priceLimit", "possiblePriceLimit",
                                 "category_id", "date_create", "date_active", "kwork_count", "user",
                                 "wantUserGetProfileUrl", "lang")}
    return (f"<!DOCTYPE html><html><head><title>fixture</title></head><body><script>window.stateData="
            f"{json.dumps({'pageName': 'view_project', 'wantData': keep}, ensure_ascii=False)};</script></body></html>")


def habr_question(src: Path) -> str:
    tree = LexborHTMLParser(src.read_text(encoding="utf-8"))
    q = tree.css_first(".question_full")
    html = q.html
    # keep only the question head (title, text, tags, date), drop answers/comments
    body_end = html.find('class="question__text')
    cut = html.find("</div>", html.find("</ul>", body_end)) if body_end > 0 else len(html)
    head = html[: cut + 6] if cut > 0 else html
    head = re.sub(r'(itemprop="alternateName" content=")[^"]*', r"\1test_author", head)
    head = re.sub(r"@[A-Za-z0-9_]+", "@test_author", head)
    head = re.sub(r'href="https://qna\.habr\.com/user/[^"]*"', 'href="https://qna.habr.com/user/test_author"', head)
    head = re.sub(r'src="https://habrastorage[^"]*"', 'src=""', head)
    meta = ('<div class="user-summary__nickname"><meta itemprop="alternateName" content="test_author">'
            "@test_author</div>")
    if "user-summary__nickname" not in head:
        head = head.replace('<h1 class="question__title"', meta + '<h1 class="question__title"', 1)
    return f"<!DOCTYPE html><html><body>{head}</div></div></body></html>"


def habr_list(src: Path, n: int = 5) -> str:
    tree = LexborHTMLParser(src.read_text(encoding="utf-8"))
    items = [li.html for li in tree.css("li.content-list__item")[:n]]
    joined = re.sub(r'src="https://habrastorage[^"]*"', 'src=""', "".join(items))
    return f"<!DOCTYPE html><html><body><ul class=\"content-list\">{joined}</ul></body></html>"


def tg_channel(src: Path, n: int = 4) -> str:
    tree = LexborHTMLParser(src.read_text(encoding="utf-8"))
    header = tree.css_first(".tgme_channel_info").html
    msgs = [m.html for m in tree.css(".tgme_widget_message_wrap")[-n:]]
    more = '<a class="tme_messages_more" data-before="6900" href="/s/wbsellerofficial?before=6900"></a>'
    html = header + more + "".join(msgs)
    html = re.sub(r"https://cdn\d\.telesco\.pe/[^'\")]*", "", html)
    return f"<!DOCTYPE html><html><body>{html}</body></html>"


def tg_discussion(src: Path, n: int = 8) -> str:
    page = src.read_text(encoding="utf-8")
    tree = LexborHTMLParser(page)
    out = []
    for k, m in enumerate(tree.css(".tgme_widget_message[data-post-id]")[:n]):
        html = m.html
        html = re.sub(r'href="https://t\.me/(?!partners_WBot)[^"]*"', f'href="https://t.me/test_user{k}"', html)
        html = re.sub(r'(<span dir="auto" class="name[^"]*">)[^<]*(</span>)', rf"\1Тест Пользователь{k}\2", html)
        html = re.sub(r'(class="tgme_widget_message_author_name" dir="auto">)[^<]*', r"\1Автор", html)
        html = re.sub(r'data-content="[^"]*"', 'data-content="T"', html)
        html = re.sub(r'src="data:image[^"]*"', 'src=""', html)
        html = re.sub(r'data-peer(-hash)?="[^"]*"', "", html)
        out.append(f'<div class="tgme_widget_message_wrap js-widget_message_wrap">{html}</div>')
    init = re.search(r"TWidgetDiscussion\.init\([^)]*\)", page).group(0)
    return ("<!DOCTYPE html><html><body class=\"body_widget_discussion\"><div class=\"tgme_post_discussion "
            f"js-message_history\">{''.join(out)}</div><script>{init};</script></body></html>")


def trim_sitemap(src: Path, keep: int) -> str:
    xml = src.read_text(encoding="utf-8")
    urls = re.findall(r"<url>.*?</url>", xml, re.S)
    head = xml[: xml.find("<url>")]
    return head + "".join(urls[-keep:]) + "</urlset>\n"


def main(probe: Path) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    files = {
        "fl_ru/project.html": fl_project(probe / "fl_proj.html"),
        "fl_ru/sitemap.xml": trim_sitemap(probe / "fl_sitemap.xml", 25),
        "kwork/view.html": kwork_view(probe / "kwork_view.html"),
        "kwork/sitemap_wants.xml": trim_sitemap(probe / "kwork_wants.xml", 12),
        "habr_qna/question.html": habr_question(probe / "qna" / "q1409398.html"),
        "habr_qna/tag_questions.html": habr_list(probe / "qna" / "im_questions.html"),
        "telegram/channel.html": tg_channel(probe / "tg_wbseller.html"),
        "telegram/discussion.html": tg_discussion(probe / "tg_wbdisc.html"),
    }
    for rel, content in files.items():
        p = OUT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        print(f"{rel}: {len(content)} bytes")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
