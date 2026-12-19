"""Collectors for free, key-less open sources: RSS, Google News search RSS,
the GDELT DOC 2.0 API and USGS earthquakes. Each source is isolated: one
failing feed is recorded on the Sources tab and never stops the others."""
from __future__ import annotations

import calendar
import hashlib
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

import feedparser
import requests
import yaml

from .analyzer import Taxonomy, analyze, clean_text
from .db import Database, iso, utcnow
from .translate import Translator, make_translator

log = logging.getLogger("osint.collect")
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "sources.yaml"
MAX_AGE_DAYS = 14          # ignore feed entries older than this on ingest
GDELT_PAUSE_SECONDS = 6    # GDELT asks for at most one request every 5 s
# Google News editions by language: (hl, gl, ceid)
GOOGLE_NEWS_EDITIONS = {"en": ("en-US", "US", "US:en"), "ur": ("ur", "PK", "PK:ur"), "hi": ("hi", "IN", "IN:hi")}


def load_sources(path: Path | None = None) -> dict:
    return yaml.safe_load((path or CONFIG_PATH).read_text(encoding="utf-8"))


def _entry_time(entry) -> datetime:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            try:
                return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
            except (OverflowError, ValueError, TypeError):
                pass
    return utcnow()


def parse_feed(content: bytes | str, google_news: bool = False) -> list[dict]:
    """Turn RSS/Atom content into raw entries {title, summary, url, published, publisher}."""
    parsed = feedparser.parse(content)
    out = []
    for e in parsed.entries:
        title = clean_text(e.get("title"))
        if not title:
            continue
        summary = clean_text(e.get("summary") or e.get("description"))
        publisher = ""
        if google_news:
            src = e.get("source") or {}
            publisher = src.get("title", "") if isinstance(src, dict) else ""
            if " - " in title:
                head, tail = title.rsplit(" - ", 1)
                if len(tail) <= 60:
                    title, publisher = head.strip(), publisher or tail.strip()
            # Google's summary just repeats the headline and publisher
            if summary.lower().startswith(title.lower()[:40]):
                summary = ""
        out.append({"title": title, "summary": summary, "url": e.get("link", ""),
                    "published": _entry_time(e), "publisher": publisher})
    return out


def parse_gdelt(payload: dict) -> list[dict]:
    out = []
    for a in payload.get("articles", []) or []:
        title = clean_text(a.get("title"))
        if not title:
            continue
        try:
            published = datetime.strptime(a.get("seendate", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            published = utcnow()
        out.append({"title": title, "summary": "", "url": a.get("url", ""), "published": published,
                    "publisher": a.get("domain", "")})
    return out


def parse_usgs(payload: dict) -> list[dict]:
    out = []
    for f in payload.get("features", []) or []:
        p, g = f.get("properties", {}), f.get("geometry", {})
        coords = g.get("coordinates") or []
        if len(coords) < 2 or p.get("time") is None:
            continue
        out.append({"uid": f"usgs:{f.get('id')}", "kind": "earthquake",
                    "title": f"M{p.get('mag')} earthquake - {p.get('place', '')}",
                    "lat": coords[1], "lon": coords[0], "magnitude": p.get("mag"),
                    "time": iso(datetime.fromtimestamp(p["time"] / 1000, tz=timezone.utc)),
                    "url": p.get("url", "")})
    return out


class Collector:
    def __init__(self, db: Database, tx: Taxonomy, sources: dict | None = None,
                 translator: Translator | None = None):
        self.db, self.tx = db, tx
        self.sources = sources or load_sources()
        st = self.sources.get("settings", {})
        tcfg = st.get("translation", {}) or {}
        self.translator = translator or make_translator(tcfg)
        self.translate_summaries = tcfg.get("translate_summaries", True)
        self.max_summary_chars = int(tcfg.get("max_summary_chars", 400))
        self.timeout = st.get("request_timeout", 20)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = st.get("user_agent", "RegionalWatch/1.0")
        self._run_lock = threading.Lock()
        self.last_run: str | None = None
        self.running = False

    # ---------------------------------------------------------------- ingest
    def _translate(self, text: str, lang: str) -> str | None:
        """Translate with a persistent cache, so a text is never translated twice."""
        text = clean_text(text)
        if not text or not self.translator.supports(lang):
            return None
        key = hashlib.sha1(f"{lang}|{text}".encode("utf-8")).hexdigest()
        cached = self.db.cached_translation(key)
        if cached is not None:
            return cached
        out = self.translator.translate(text, lang)
        if out:
            self.db.cache_translation(key, lang, self.translator.name, out)
        return out

    def localise(self, title: str, summary: str, lang: str) -> dict:
        """English title/summary for analysis and display, plus the originals.

        Returns title, summary (what is shown), analysis_summary (what is analysed),
        title_orig, summary_orig, translated_by, english."""
        title, summary = clean_text(title), clean_text(summary)
        if lang == "en":
            return {"title": title, "summary": summary, "analysis_summary": summary, "title_orig": None,
                    "summary_orig": None, "translated_by": None, "english": True}
        out = {"title": title, "summary": summary, "analysis_summary": summary, "title_orig": title,
               "summary_orig": summary, "translated_by": None, "english": False}
        t_title = self._translate(title, lang)
        if t_title:
            out.update(title=t_title, translated_by=self.translator.name, english=True)
            t_sum = None
            if summary and self.translate_summaries:
                t_sum = self._translate(summary[:self.max_summary_chars], lang)
            # untranslated summary: keep it for keyword matching, but show only the original
            out.update(summary=t_sum or "", analysis_summary=t_sum or summary)
        return out

    def ingest(self, entries: list[dict], *, source: str, source_type: str,
               country: str = "", weight: int = 0, lang: str = "en") -> int:
        cutoff = utcnow() - timedelta(days=MAX_AGE_DAYS)
        terms = self.db.watch_terms()
        lang = lang or "en"
        added = 0
        for e in entries:
            if e["published"] < cutoff or self.db.has_uid(e["url"], e["title"]):
                continue
            loc = self.localise(e["title"], e["summary"], lang)
            a = analyze(self.tx, loc["title"], loc["analysis_summary"], country, weight, terms,
                        english=loc["english"])
            if a is None:
                continue
            a.update(url=e["url"], source=source, source_type=source_type,
                     publisher=e.get("publisher") or source, published=iso(e["published"]),
                     source_country=country, source_weight=weight, lang=lang,
                     summary=loc["summary"][:600], title_orig=loc["title_orig"],
                     summary_orig=(loc["summary_orig"] or "")[:600] or None, translated_by=loc["translated_by"])
            if self.db.insert_item(a):
                added += 1
        return added

    def _get(self, url: str, **kw) -> requests.Response:
        r = self.session.get(url, timeout=self.timeout, **kw)
        r.raise_for_status()
        return r

    def _run_source(self, name: str, kind: str, fn) -> int:
        try:
            fetched, added = fn()
            self.db.set_source_status(name, kind, True, fetched, added)
            log.info("%-28s %4d fetched %4d new", name, fetched, added)
            return added
        except Exception as exc:  # noqa: BLE001 - one bad source must not stop the run
            self.db.set_source_status(name, kind, False, 0, 0, f"{type(exc).__name__}: {exc}")
            log.warning("%s failed: %s", name, exc)
            return 0

    # --------------------------------------------------------------- sources
    def _rss(self, s: dict):
        entries = parse_feed(self._get(s["url"]).content)
        return len(entries), self.ingest(entries, source=s["name"], source_type="rss",
                                         country=s.get("country", ""), weight=s.get("weight", 0),
                                         lang=s.get("lang", "en"))

    def _google_news(self, s: dict):
        lang = s.get("lang", "en")
        hl, gl, ceid = GOOGLE_NEWS_EDITIONS.get(lang, GOOGLE_NEWS_EDITIONS["en"])
        url = f"https://news.google.com/rss/search?q={quote_plus(s['query'])}&hl={hl}&gl={gl}&ceid={ceid}"
        entries = parse_feed(self._get(url).content, google_news=True)
        return len(entries), self.ingest(entries, source=s["name"], source_type="google_news",
                                         country=s.get("country", ""), weight=s.get("weight", 0), lang=lang)

    def _gdelt(self, s: dict):
        params = {"query": s["query"], "mode": "artlist", "format": "json", "maxrecords": 75,
                  "timespan": "2d", "sort": "datedesc"}
        r = self._get("https://api.gdeltproject.org/api/v2/doc/doc", params=params)
        try:
            payload = r.json()
        except ValueError:
            raise RuntimeError(f"GDELT returned non-JSON: {r.text[:120]}") from None
        entries = parse_gdelt(payload)
        return len(entries), self.ingest(entries, source=s["name"], source_type="gdelt",
                                         country=s.get("country", ""), weight=s.get("weight", 0))

    def _usgs(self, cfg: dict):
        b = cfg.get("bbox", {})
        params = {"format": "geojson", "starttime": iso(utcnow() - timedelta(days=30)),
                  "minmagnitude": cfg.get("min_magnitude", 4.0),
                  "minlatitude": b.get("min_lat", 20), "maxlatitude": b.get("max_lat", 45),
                  "minlongitude": b.get("min_lon", 55), "maxlongitude": b.get("max_lon", 100)}
        events = parse_usgs(self._get("https://earthquake.usgs.gov/fdsnws/event/1/query", params=params).json())
        for ev in events:
            self.db.upsert_geo_event(ev)
        return len(events), len(events)

    # ------------------------------------------------------------------- run
    def run_all(self) -> dict:
        """Collect from every configured source. Skips if a run is already in progress."""
        if not self._run_lock.acquire(blocking=False):
            return {"status": "already running"}
        self.running = True
        started = time.time()
        total = 0
        try:
            for s in self.sources.get("rss", []) or []:
                total += self._run_source(s["name"], "rss", lambda s=s: self._rss(s))
            for s in self.sources.get("google_news", []) or []:
                total += self._run_source(s["name"], "google_news", lambda s=s: self._google_news(s))
            for i, s in enumerate(self.sources.get("gdelt", []) or []):
                if i:
                    time.sleep(GDELT_PAUSE_SECONDS)
                total += self._run_source(s["name"], "gdelt", lambda s=s: self._gdelt(s))
            usgs = self.sources.get("usgs", {}) or {}
            if usgs.get("enabled"):
                self._run_source("USGS earthquakes", "usgs", lambda: self._usgs(usgs))
            pruned = self.db.prune(self.sources.get("settings", {}).get("retention_days", 120))
            self.last_run = iso(utcnow())
            return {"status": "ok", "added": total, "pruned": pruned, "seconds": round(time.time() - started, 1)}
        finally:
            self.running = False
            self._run_lock.release()

    def reanalyse_all(self) -> int:
        """Re-run analysis on stored items (after editing taxonomy.yaml or the watchlist).
        Local-language items that were stored untranslated are translated now if an
        engine has become available."""
        terms = self.db.watch_terms()
        n = 0
        for r in self.db.all_items_raw():
            lang = r["lang"] or "en"
            english = lang == "en" or bool(r["translated_by"])
            summary = r["summary"] or ""
            if not english and self.translator.supports(lang):
                loc = self.localise(r["title_orig"] or r["title"], r["summary_orig"] or "", lang)
                if loc["translated_by"]:
                    self.db.update_translation(r["id"], loc["title"], loc["summary"][:600], loc["translated_by"])
                    r["title"], summary, english = loc["title"], loc["analysis_summary"], True
            elif english and lang != "en" and not summary:
                summary = r["summary_orig"] or ""  # summary left untranslated: match keywords in it
            a = analyze(self.tx, r["title"], summary, r["source_country"] or "",
                        r["source_weight"] or 0, terms, english=english)
            if a is None:
                self.db.delete_item(r["id"])
            else:
                a.pop("title"), a.pop("summary")  # keep stored display text as is
                self.db.update_analysis(r["id"], a)
                n += 1
        return n


class Scheduler(threading.Thread):
    """Background thread: collect now, then every `refresh_minutes`."""

    def __init__(self, collector: Collector, minutes: int):
        super().__init__(daemon=True, name="osint-scheduler")
        self.collector, self.minutes = collector, max(5, int(minutes))
        self._stop = threading.Event()

    def run(self):
        while not self._stop.is_set():
            try:
                self.collector.run_all()
            except Exception:  # noqa: BLE001
                log.exception("collection run failed")
            self._stop.wait(self.minutes * 60)

    def stop(self):
        self._stop.set()
