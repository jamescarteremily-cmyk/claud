"""Offline tests: analyzer rules, feed parsing, storage and the API."""
from email.utils import format_datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from osint.analytics import brief, brief_markdown
from osint.analyzer import Taxonomy, analyze
from osint.collectors import Collector, parse_feed, parse_gdelt, parse_usgs
from osint.db import Database, title_fingerprint, utcnow

FIXTURE = Path(__file__).parent / "fixtures" / "sample_rss.xml"


@pytest.fixture(scope="module")
def tx():
    return Taxonomy.load()


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "t.db")


def fixture_feed() -> str:
    return FIXTURE.read_text().replace("PUBDATE", format_datetime(utcnow()))


def test_missile_test_is_india_strategic_and_tracked(tx):
    a = analyze(tx, "India successfully test-fires Agni-5 missile", "DRDO ballistic missile flight test.", "IN", 5)
    assert a["primary_country"] == "IN"
    assert "strategic_weapons" in a["topics"]
    assert "weapons_tests" in a["trackers"]
    assert a["severity"] in ("high", "critical")


def test_irrelevant_item_is_dropped(tx):
    assert analyze(tx, "Recipe of the week: mango lassi", "A cooling summer drink.") is None


def test_indian_ocean_alone_is_not_india(tx):
    assert analyze(tx, "Storm forms over the Indian Ocean", "") is None


def test_pakistan_relevance_and_geotag(tx):
    a = analyze(tx, "Taliban and Pakistan forces clash at Torkham border crossing", "Afghan officials said.")
    assert a["primary_country"] == "AF"
    assert a["pak_related"] == 1
    assert a["place"] == "Torkham"
    assert "border" in a["topics"]
    assert a["tone"] < 0


def test_cooperative_tone(tx):
    a = analyze(tx, "Iran and Pakistan hold talks on trade", "Ministers agreed to boost cooperation and dialogue.")
    assert a["primary_country"] == "IR" and a["tone"] > 0


def test_watchlist_alert_boosts_score(tx):
    base = analyze(tx, "India orders more BrahMos missiles", "")
    hit = analyze(tx, "India orders more BrahMos missiles", "", watch_terms=["BrahMos"])
    assert hit["alerts"] == ["BrahMos"] and hit["score"] == min(100, base["score"] + 10)
    assert "defence_deals" in hit["trackers"]


def test_google_news_title_split():
    xml = """<rss><channel><item><title>China pledges CPEC funds - Dawn</title><link>https://n/1</link>
    <description>&lt;a href="x"&gt;China pledges CPEC funds&lt;/a&gt; Dawn</description></item></channel></rss>"""
    e = parse_feed(xml, google_news=True)[0]
    assert e["title"] == "China pledges CPEC funds" and e["publisher"] == "Dawn" and e["summary"] == ""


def test_parse_gdelt_and_usgs():
    g = parse_gdelt({"articles": [{"title": "X", "url": "u", "seendate": "20261219T101500Z", "domain": "d.com"}]})
    assert g[0]["published"].hour == 10 and g[0]["publisher"] == "d.com"
    u = parse_usgs({"features": [{"id": "q1", "properties": {"mag": 5.1, "place": "Hindu Kush", "time": 1766140000000,
                                                            "url": "https://usgs"}, "geometry": {"coordinates": [70.5, 36.5, 200]}}]})
    assert u[0]["lat"] == 36.5 and u[0]["lon"] == 70.5


def test_title_fingerprint_ignores_publisher_suffix():
    assert title_fingerprint("India tests missile - The Hindu") == title_fingerprint("India tests missile")


def test_ingest_dedup_and_brief(tx, db):
    c = Collector(db, tx, {"settings": {}})
    entries = parse_feed(fixture_feed())
    assert c.ingest(entries, source="fixture", source_type="rss") == 3   # recipe dropped
    assert c.ingest(entries, source="fixture2", source_type="rss") == 0  # duplicates
    b = brief(db, tx, "", "daily")
    assert b["total"] == 3 and b["pak_count"] == 3
    md = brief_markdown(b)
    assert "Agni-5" in md and "Key points" in md


def test_api_end_to_end(tx, db):
    from osint.app import create_app
    Collector(db, tx, {"settings": {}}).ingest(parse_feed(fixture_feed()), source="fixture", source_type="rss")
    client = TestClient(create_app(db, start_scheduler=False))
    assert client.get("/").status_code == 200
    assert set(client.get("/api/meta").json()["countries"]) == {"IN", "CN", "AF", "IR"}
    items = client.get("/api/items?country=IN").json()
    assert len(items) == 1 and items[0]["place"] == "Abdul Kalam Island"
    assert len(client.get("/api/items?pak=true").json()) == 3
    ov = client.get("/api/overview").json()
    assert ov["total"] == 3
    assert {c["code"]: c["count"] for c in ov["countries"]}["AF"] == 1
    assert len(client.get("/api/trends?days=7").json()["dates"]) == 7
    m = client.get("/api/map").json()
    assert len(m["items"]) == 3 and m["sites"]
    t = client.get("/api/trackers").json()
    assert t["weapons_tests"]["items"]
    assert client.get("/api/brief.md?country=IN").text.startswith("# Daily OSINT brief: India")
    # watchlist + reanalyse
    client.post("/api/watchlist", json={"term": "Chabahar"})
    assert client.post("/api/reanalyse").json()["updated"] == 3
    assert len(client.get("/api/items?alerts=true").json()) == 1
    # star
    iid = items[0]["id"]
    client.post(f"/api/items/{iid}/star", json={"starred": True})
    assert client.get("/api/items?starred=true").json()[0]["id"] == iid
