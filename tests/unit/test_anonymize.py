import pytest

from painminer.anonymize import author_hash


@pytest.mark.parametrize(
    "raw, must_not_contain, placeholder",
    [
        ("звоните +7 916 123-45-67 или 8(495)1234567", ["916", "1234567"], "[ТЕЛЕФОН]"),
        ("пишите на ivan.petrov@mail.ru", ["ivan.petrov", "mail.ru"], "[EMAIL]"),
        ("в личку @seller_ivan_88", ["seller_ivan_88"], "[НИК]"),
        ("мой канал t.me/my_secret_channel и vk.com/id12345", ["my_secret_channel", "id12345"], "[ССЫЛКА]"),
        ("ИНН 771234567890 ИП", ["771234567890"], "[НОМЕР]"),
        ("карта 2200 1234 5678 9012", ["5678"], "[НОМЕР]"),
        ("Меня зовут Анна Петрова, продаю одежду", ["Анна", "Петрова"], "[ИМЯ]"),
    ],
)
def test_pii_removed(anonymizer, raw, must_not_contain, placeholder):
    out = anonymizer(raw)
    for s in must_not_contain:
        assert s not in out
    assert placeholder in out


def test_brands_and_numbers_kept(anonymizer):
    text = "Озон заблокировал карточку, штраф 30 000 ₽, артикул 123456789, Wildberries молчит"
    out = anonymizer(text)
    for kept in ("Озон", "Wildberries", "30 000", "123456789", "штраф"):
        assert kept in out


def test_non_profile_url_keeps_only_domain(anonymizer):
    out = anonymizer("считаю в https://mpstats.io/wb/item/123?utm=me, а таблица тут https://docs.google.com/d/abc")
    assert "[ссылка: mpstats.io]" in out
    assert "/wb/item" not in out and "abc" not in out


def test_author_hash_is_keyed_and_stable():
    a = author_hash("kwork", "User42", "salt-1")
    assert a == author_hash("kwork", "user42 ", "salt-1")  # normalized
    assert a != author_hash("kwork", "User42", "salt-2")
    assert a != author_hash("fl_ru", "User42", "salt-1")
    assert author_hash("kwork", None, "salt-1") is None
    assert "User42" not in a and len(a) == 32


def test_author_hash_refuses_empty_salt():
    with pytest.raises(RuntimeError):
        author_hash("kwork", "x", "")
