"""Local-language support: native-script matching, translation flow, DB upgrade."""
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from osint.analyzer import Taxonomy, analyze
from osint.collectors import Collector
from osint.db import Database, title_fingerprint, utcnow
from osint.translate import ArgosTranslator, Translator, make_translator


class FakeTranslator(Translator):
    """Dictionary 'translator' so tests run offline. Pashto unsupported, like Argos."""
    name = "fake"
    table = {
        "بھارت نے میزائل کا تجربہ کیا، پاکستان کی مذمت": "India tested a missile, Pakistan condemns",
        "بھارتی فوج کی لائن آف کنٹرول پر نقل و حرکت": "Indian army movement on the Line of Control",
    }

    def __init__(self):
        self.calls = 0

    def supports(self, lang):
        return lang in ("ur", "hi", "fa", "prs", "zh")

    def translate(self, text, lang):
        self.calls += 1
        return self.table.get(text)


@pytest.fixture(scope="module")
def tx():
    return Taxonomy.load()


def entry(title, summary="", url=None, hours_ago=1):
    return {"title": title, "summary": summary, "url": url or f"https://example.org/{abs(hash(title))}",
            "published": utcnow() - timedelta(hours=hours_ago), "publisher": "Fixture"}


@pytest.mark.parametrize("title,country,topic,place", [
    ("بھارت نے لائن آف کنٹرول پر میزائل تجربہ کیا، پاکستان کا ردعمل", "IN", "strategic_weapons", None),   # Urdu
    ("भारत ने अग्नि मिसाइल का परीक्षण किया, पाकिस्तान सीमा पर सेना तैनात", "IN", "strategic_weapons", None),  # Hindi
    ("حمله تروریستی در زاهدان؛ ایران به پاکستان هشدار داد", "IR", "terrorism", "Zahedan"),               # Persian
    ("په تورخم کې د پاکستان او افغانستان پوځونو ترمنځ نښته", "AF", "military", "Torkham"),               # Pashto
    ("巴基斯坦与中国签署中巴经济走廊瓜达尔港协议", "CN", "economy", "Gwadar"),                                # Chinese
])
def test_native_script_classification(tx, title, country, topic, place):
    a = analyze(tx, title, "", english=False)
    assert a["primary_country"] == country
    assert a["pak_related"] == 1
    assert topic in a["topics"]
    assert a["place"] == place
    assert a["tone"] is None  # no tone for untranslated text


def test_devanagari_word_boundary(tx):
    # "भारती" (Bharti, a company) must not match "भारत" (India)
    assert analyze(tx, "भारती एयरटेल के शेयर बढ़े", "", english=False) is None


def test_arabic_letter_variants_normalised(tx):
    # Pakistan typed with Arabic kaf (ك) and yeh (ي) instead of Persian/Urdu forms
    a = analyze(tx, "ايران و پاكستان مذاكرات", "", english=False)
    assert a["primary_country"] == "IR" and a["pak_related"] == 1


def test_unicode_titles_get_distinct_fingerprints():
    assert title_fingerprint("بھارت نے میزائل تجربہ کیا") != title_fingerprint("ایران نے میزائل تجربہ کیا")
    assert title_fingerprint("印度试射导弹") != title_fingerprint("伊朗试射导弹")


def test_translated_ingest_keeps_original(tx, tmp_path):
    db = Database(tmp_path / "t.db")
    fake = FakeTranslator()
    c = Collector(db, tx, {"settings": {}}, translator=fake)
    n = c.ingest([entry("بھارت نے میزائل کا تجربہ کیا، پاکستان کی مذمت")], source="BBC Urdu",
                 source_type="rss", lang="ur")
    assert n == 1
    item = db.query_items(lang="ur")[0]
    assert item["title"] == "India tested a missile, Pakistan condemns"
    assert item["title_orig"].startswith("بھارت")
    assert item["translated_by"] == "fake"
    assert item["tone"] is not None and item["tone"] < 0     # English lexicon applies after translation
    assert "weapons_tests" in item["trackers"]                # English tracker rules apply too
    # same feed again: stored URL is skipped before translation
    calls = fake.calls
    c.ingest([entry("بھارت نے میزائل کا تجربہ کیا، پاکستان کی مذمت")], source="BBC Urdu", source_type="rss", lang="ur")
    assert fake.calls == calls


def test_translation_cache(tx, tmp_path):
    db = Database(tmp_path / "t.db")
    fake = FakeTranslator()
    c = Collector(db, tx, {"settings": {}}, translator=fake)
    t = "بھارتی فوج کی لائن آف کنٹرول پر نقل و حرکت"
    assert c._translate(t, "ur") == "Indian army movement on the Line of Control"
    assert c._translate(t, "ur") == "Indian army movement on the Line of Control"
    assert fake.calls == 1


def test_pashto_stays_original(tx, tmp_path):
    db = Database(tmp_path / "t.db")
    c = Collector(db, tx, {"settings": {}}, translator=FakeTranslator())
    c.ingest([entry("په تورخم کې د پاکستان او افغانستان پوځونو ترمنځ نښته")], source="BBC Pashto",
             source_type="rss", country="AF", lang="ps")
    item = db.query_items(lang="ps")[0]
    assert item["translated_by"] is None and item["tone"] is None
    assert item["title"] == item["title_orig"] and item["place"] == "Torkham"


def test_reanalyse_translates_once_engine_available(tx, tmp_path):
    db = Database(tmp_path / "t.db")
    Collector(db, tx, {"settings": {}}, translator=Translator()).ingest(
        [entry("بھارت نے میزائل کا تجربہ کیا، پاکستان کی مذمت")], source="BBC Urdu", source_type="rss", lang="ur")
    assert db.query_items()[0]["translated_by"] is None
    Collector(db, tx, {"settings": {}}, translator=FakeTranslator()).reanalyse_all()
    item = db.query_items()[0]
    assert item["title"] == "India tested a missile, Pakistan condemns" and item["translated_by"] == "fake"
    assert item["tone"] is not None


def test_v1_database_is_upgraded(tmp_path):
    path = tmp_path / "v1.db"
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE NOT NULL,
        title_fp TEXT NOT NULL, title TEXT NOT NULL, summary TEXT, url TEXT, source TEXT, source_type TEXT,
        publisher TEXT, published TEXT NOT NULL, fetched TEXT NOT NULL, countries TEXT, primary_country TEXT,
        pak_related INTEGER DEFAULT 0, topics TEXT, trackers TEXT, alerts TEXT, score INTEGER, severity TEXT,
        tone REAL, place TEXT, lat REAL, lon REAL, source_country TEXT, source_weight INTEGER DEFAULT 0,
        starred INTEGER DEFAULT 0)""")
    con.execute("""INSERT INTO items (uid, title_fp, title, published, fetched, countries, topics, trackers, alerts,
        primary_country, score, severity) VALUES ('u','f','Old item','2026-12-18T00:00:00Z','2026-12-18T00:00:00Z',
        '["IN"]','[]','[]','[]','IN',10,'low')""")
    con.commit()
    con.close()
    db = Database(path)
    items = db.query_items(lang="en")
    assert len(items) == 1 and items[0]["title"] == "Old item" and items[0]["title_orig"] is None


def test_argos_missing_is_reported_not_fatal():
    t = make_translator({"engine": "argos"})
    if isinstance(t, ArgosTranslator) and not t.available:
        assert not t.supports("ur") and t.translate("x", "ur") is None
        assert "pip install" in t.status()["message"]


def test_api_language_filter_and_status(tx, tmp_path):
    from osint.app import create_app
    db = Database(tmp_path / "t.db")
    app = create_app(db, start_scheduler=False)
    c = app.state.collector
    c.translator = FakeTranslator()
    c.ingest([entry("بھارت نے میزائل کا تجربہ کیا، پاکستان کی مذمت")], source="BBC Urdu", source_type="rss", lang="ur")
    c.ingest([entry("India and Pakistan hold talks", url="https://example.org/en")], source="X", source_type="rss")
    client = TestClient(app)
    assert len(client.get("/api/items?lang=ur").json()) == 1
    assert len(client.get("/api/items?q=میزائل").json()) == 1   # search the original script
    st = client.get("/api/translation").json()
    assert st["engine"] == "fake"
    assert {r["lang"]: r["translated"] for r in st["items_by_language"]}["ur"] == 1
    assert "Urdu" in client.get("/api/meta").json()["languages"].values()
    assert "[UR\u2192EN, machine]" in client.get("/api/brief.md").text
