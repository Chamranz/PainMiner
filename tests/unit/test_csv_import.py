from painminer.collectors.csv_import import CsvImportCollector, CsvImportConfig

HEADER = "external_id,url,published_at,kind,title,text,author_ref,quota\n"


async def test_csv_import_once_per_file(tmp_path):
    d = tmp_path / "telegram_manual"
    d.mkdir()
    f = d / "batch1.csv"
    f.write_text(HEADER + '1,https://t.me/x/1,2026-11-01T10:00:00+03:00,comment,,"WB снова штраф, как быть?",u1,core\n'
                 '2,https://t.me/x/2,not-a-date,comment,,текст,,\n', encoding="utf-8")
    col = CsvImportCollector(CsvImportConfig(directory=str(tmp_path)), http=None)
    r1 = await col.collect(None)
    assert [i.external_id for i in r1.items] == ["telegram_manual:1"]
    assert r1.items[0].quota_hint == "core" and r1.items[0].meta["origin"] == "telegram_manual"
    assert any("batch1.csv:3" in w for w in r1.warnings)
    r2 = await col.collect(r1.cursor)
    assert r2.items == []


async def test_csv_missing_columns_reported(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    (d / "bad.csv").write_text("id,text\n1,abc\n", encoding="utf-8")
    r = await CsvImportCollector(CsvImportConfig(directory=str(tmp_path)), http=None).collect(None)
    assert r.items == [] and "missing columns" in r.warnings[0]
