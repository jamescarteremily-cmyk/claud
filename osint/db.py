"""SQLite storage. One file (data/osint.db), no server needed."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT UNIQUE NOT NULL,
    title_fp TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    url TEXT,
    source TEXT,
    source_type TEXT,
    publisher TEXT,
    published TEXT NOT NULL,
    fetched TEXT NOT NULL,
    countries TEXT,
    primary_country TEXT,
    pak_related INTEGER DEFAULT 0,
    topics TEXT,
    trackers TEXT,
    alerts TEXT,
    score INTEGER,
    severity TEXT,
    tone REAL,
    place TEXT,
    lat REAL,
    lon REAL,
    source_country TEXT,
    source_weight INTEGER DEFAULT 0,
    starred INTEGER DEFAULT 0,
    lang TEXT DEFAULT 'en',
    title_orig TEXT,
    summary_orig TEXT,
    translated_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_items_pub ON items(published);
CREATE INDEX IF NOT EXISTS ix_items_country ON items(primary_country);
CREATE INDEX IF NOT EXISTS ix_items_fp ON items(title_fp);

CREATE TABLE IF NOT EXISTS geo_events (
    uid TEXT PRIMARY KEY,
    kind TEXT,
    title TEXT,
    lat REAL, lon REAL,
    magnitude REAL,
    time TEXT,
    url TEXT
);

CREATE TABLE IF NOT EXISTS source_status (
    name TEXT PRIMARY KEY,
    kind TEXT,
    last_run TEXT,
    ok INTEGER,
    fetched INTEGER,
    added INTEGER,
    error TEXT
);

CREATE TABLE IF NOT EXISTS translations (
    key TEXT PRIMARY KEY,
    lang TEXT,
    engine TEXT,
    text TEXT
);

CREATE TABLE IF NOT EXISTS watchlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    term TEXT UNIQUE NOT NULL,
    created TEXT NOT NULL
);
"""

JSON_FIELDS = ("countries", "topics", "trackers", "alerts")

# Columns added after v1: (name, SQL type). Older databases are upgraded on start.
ADDED_COLUMNS = [("lang", "TEXT DEFAULT 'en'"), ("title_orig", "TEXT"), ("summary_orig", "TEXT"),
                 ("translated_by", "TEXT")]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def title_fingerprint(title: str) -> str:
    """Normalised title, used to drop the same story arriving via several feeds."""
    t = re.sub(r"\s+-\s+[^-]{2,60}$", "", title.lower())  # trailing " - Publisher"
    t = re.sub(r"[^\w ]", "", t)  # Unicode-aware: keeps Urdu, Hindi, Persian, Chinese letters
    t = re.sub(r"\s+", " ", t).strip()
    return hashlib.sha1(t[:90].encode("utf-8")).hexdigest()


def url_uid(url: str, title: str) -> str:
    return hashlib.sha1((url or title).encode("utf-8")).hexdigest()


class Database:
    def __init__(self, path: Path | str | None = None):
        if path is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            path = DATA_DIR / "osint.db"
        self.path = str(path)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA.split("CREATE INDEX")[0])  # tables first
        existing = {r["name"] for r in self.conn.execute("PRAGMA table_info(items)")}
        for name, typ in ADDED_COLUMNS:
            if name not in existing:
                self.conn.execute(f"ALTER TABLE items ADD COLUMN {name} {typ}")
        self.conn.executescript(SCHEMA)
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_items_lang ON items(lang)")
        self.conn.commit()

    # ------------------------------------------------------------------ items
    def insert_item(self, item: dict) -> bool:
        """Insert an analysed item; False if it is a duplicate."""
        fp = title_fingerprint(item.get("title_orig") or item["title"])
        uid = url_uid(item.get("url"), item.get("title_orig") or item["title"])
        with self._lock:
            # same story seen in the last 3 days from another feed -> skip
            since = iso(utcnow() - timedelta(days=3))
            dup = self.conn.execute(
                "SELECT 1 FROM items WHERE title_fp=? AND published>=? LIMIT 1", (fp, since)).fetchone()
            if dup:
                return False
            row = {k: (json.dumps(item.get(k, [])) if k in JSON_FIELDS else item.get(k)) for k in (
                "title", "summary", "url", "source", "source_type", "publisher", "published",
                "countries", "primary_country", "pak_related", "topics", "trackers", "alerts", "score",
                "severity", "tone", "place", "lat", "lon", "source_country", "source_weight",
                "lang", "title_orig", "summary_orig", "translated_by")}
            row["lang"] = row["lang"] or "en"
            row.update(uid=uid, title_fp=fp, fetched=iso(utcnow()))
            cols = ",".join(row)
            qs = ",".join("?" for _ in row)
            cur = self.conn.execute(f"INSERT OR IGNORE INTO items ({cols}) VALUES ({qs})", tuple(row.values()))
            self.conn.commit()
            return cur.rowcount > 0

    def update_analysis(self, item_id: int, a: dict) -> None:
        with self._lock:
            self.conn.execute(
                """UPDATE items SET countries=?, primary_country=?, pak_related=?, topics=?, trackers=?,
                   alerts=?, score=?, severity=?, tone=?, place=?, lat=?, lon=? WHERE id=?""",
                (json.dumps(a["countries"]), a["primary_country"], a["pak_related"], json.dumps(a["topics"]),
                 json.dumps(a["trackers"]), json.dumps(a["alerts"]), a["score"], a["severity"], a["tone"],
                 a["place"], a["lat"], a["lon"], item_id))
            self.conn.commit()

    def has_uid(self, url: str, title: str) -> bool:
        """True if this URL is already stored (skips re-translating old feed entries)."""
        with self._lock:
            return self.conn.execute("SELECT 1 FROM items WHERE uid=?", (url_uid(url, title),)).fetchone() is not None

    def update_translation(self, item_id: int, title: str, summary: str, engine: str) -> None:
        with self._lock:
            self.conn.execute("UPDATE items SET title=?, summary=?, translated_by=? WHERE id=?",
                              (title, summary, engine, item_id))
            self.conn.commit()

    # -------------------------------------------------------- translation cache
    def cached_translation(self, key: str) -> str | None:
        with self._lock:
            r = self.conn.execute("SELECT text FROM translations WHERE key=?", (key,)).fetchone()
        return r["text"] if r else None

    def cache_translation(self, key: str, lang: str, engine: str, text: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO translations (key, lang, engine, text) VALUES (?,?,?,?)",
                              (key, lang, engine, text))
            self.conn.commit()

    def language_counts(self, since: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT lang, COUNT(*) AS n, SUM(translated_by IS NOT NULL) AS translated FROM items "
                "WHERE published >= ? GROUP BY lang ORDER BY n DESC", (since,)).fetchall()
        return [dict(r) for r in rows]

    def delete_item(self, item_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM items WHERE id=?", (item_id,))
            self.conn.commit()

    def set_star(self, item_id: int, starred: bool) -> None:
        with self._lock:
            self.conn.execute("UPDATE items SET starred=? WHERE id=?", (1 if starred else 0, item_id))
            self.conn.commit()

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = dict(r)
        for k in JSON_FIELDS:
            d[k] = json.loads(d[k]) if d.get(k) else []
        return d

    def query_items(self, *, country: str = "", topic: str = "", tracker: str = "", severity: str = "",
                    q: str = "", since: str | None = None, until: str | None = None, pak: bool = False,
                    alerts: bool = False, starred: bool = False, geo: bool = False, lang: str = "",
                    order: str = "published", limit: int = 100, offset: int = 0) -> list[dict]:
        where, args = [], []
        if country:
            where.append("countries LIKE ?")
            args.append(f'%"{country}"%')
        if topic:
            where.append("topics LIKE ?")
            args.append(f'%"{topic}"%')
        if tracker:
            where.append("trackers LIKE ?")
            args.append(f'%"{tracker}"%')
        if severity:
            sev = [s for s in severity.split(",") if s]
            where.append(f"severity IN ({','.join('?' for _ in sev)})")
            args += sev
        if q:
            where.append("(title LIKE ? OR summary LIKE ? OR title_orig LIKE ? OR summary_orig LIKE ?)")
            args += [f"%{q}%"] * 4
        if since:
            where.append("published >= ?")
            args.append(since)
        if until:
            where.append("published < ?")
            args.append(until)
        if lang:
            where.append("lang = ?")
            args.append(lang)
        if pak:
            where.append("pak_related = 1")
        if alerts:
            where.append("alerts != '[]'")
        if starred:
            where.append("starred = 1")
        if geo:
            where.append("lat IS NOT NULL")
        order_sql = "score DESC, published DESC" if order == "score" else "published DESC"
        sql = "SELECT * FROM items"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order_sql} LIMIT ? OFFSET ?"
        args += [int(limit), int(offset)]
        with self._lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    def all_items_raw(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, title, summary, source_country, source_weight, lang, title_orig, summary_orig, "
                "translated_by FROM items").fetchall()
        return [dict(r) for r in rows]

    def prune(self, retention_days: int) -> int:
        cutoff = iso(utcnow() - timedelta(days=retention_days))
        with self._lock:
            cur = self.conn.execute("DELETE FROM items WHERE published < ? AND starred = 0", (cutoff,))
            self.conn.execute("DELETE FROM geo_events WHERE time < ?", (cutoff,))
            self.conn.commit()
            return cur.rowcount

    # ------------------------------------------------------------- geo events
    def upsert_geo_event(self, ev: dict) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO geo_events (uid, kind, title, lat, lon, magnitude, time, url) "
                "VALUES (:uid, :kind, :title, :lat, :lon, :magnitude, :time, :url)", ev)
            self.conn.commit()

    def geo_events(self, since: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM geo_events WHERE time >= ? ORDER BY time DESC",
                                     (since,)).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------- source status
    def set_source_status(self, name: str, kind: str, ok: bool, fetched: int, added: int, error: str = "") -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO source_status (name, kind, last_run, ok, fetched, added, error) "
                "VALUES (?,?,?,?,?,?,?)", (name, kind, iso(utcnow()), 1 if ok else 0, fetched, added, error[:300]))
            self.conn.commit()

    def source_status(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM source_status ORDER BY kind, name").fetchall()
        return [dict(r) for r in rows]

    # -------------------------------------------------------------- watchlist
    def watch_terms(self) -> list[str]:
        with self._lock:
            return [r["term"] for r in self.conn.execute("SELECT term FROM watchlist ORDER BY term")]

    def watchlist(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM watchlist ORDER BY term")]

    def add_watch(self, term: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR IGNORE INTO watchlist (term, created) VALUES (?, ?)",
                              (term.strip(), iso(utcnow())))
            self.conn.commit()

    def remove_watch(self, watch_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM watchlist WHERE id=?", (watch_id,))
            self.conn.commit()
