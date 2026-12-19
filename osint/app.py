"""FastAPI app: JSON API + the dashboard's static files."""
from __future__ import annotations

import os
import threading
from datetime import timedelta
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import analytics
from .analyzer import Taxonomy
from .collectors import Collector, Scheduler, load_sources
from .db import Database, iso, utcnow
from .translate import LANG_NAMES

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def create_app(db: Database | None = None, start_scheduler: bool = True) -> FastAPI:
    db = db or Database()
    tx = Taxonomy.load()
    sources = load_sources()
    collector = Collector(db, tx, sources)
    app = FastAPI(title="Regional OSINT Watch", docs_url="/api/docs")
    app.state.db, app.state.collector = db, collector

    if start_scheduler and os.environ.get("OSINT_NO_SCHEDULER") != "1":
        @app.on_event("startup")
        def _start():
            minutes = sources.get("settings", {}).get("refresh_minutes", 30)
            app.state.scheduler = Scheduler(collector, minutes)
            app.state.scheduler.start()

    def since_hours(h: float) -> str:
        return iso(utcnow() - timedelta(hours=h))

    # ------------------------------------------------------------- metadata
    @app.get("/api/meta")
    def meta():
        return {
            "countries": {k: v["name"] for k, v in collector.tx.countries.items()},
            "topics": {k: v["label"] for k, v in collector.tx.topics.items()},
            "trackers": {k: v["label"] for k, v in collector.tx.trackers.items()},
            "languages": LANG_NAMES,
            "last_run": collector.last_run, "running": collector.running,
            "refresh_minutes": sources.get("settings", {}).get("refresh_minutes", 30),
        }

    # ---------------------------------------------------------------- items
    @app.get("/api/items")
    def items(country: str = "", topic: str = "", tracker: str = "", severity: str = "", q: str = "",
              hours: float = Query(72, gt=0), pak: bool = False, alerts: bool = False, starred: bool = False,
              lang: str = "", order: str = "published", limit: int = Query(100, le=1000), offset: int = 0):
        return db.query_items(country=country, topic=topic, tracker=tracker, severity=severity, q=q,
                              since=None if starred else since_hours(hours), pak=pak, alerts=alerts,
                              starred=starred, lang=lang, order=order, limit=limit, offset=offset)

    @app.post("/api/items/{item_id}/star")
    def star(item_id: int, starred: bool = Body(True, embed=True)):
        db.set_star(item_id, starred)
        return {"ok": True}

    # ------------------------------------------------------------ analytics
    @app.get("/api/overview")
    def overview(hours: int = Query(24, gt=0, le=24 * 30)):
        return analytics.overview(db, collector.tx, hours)

    @app.get("/api/trends")
    def trends(days: int = Query(14, ge=2, le=90)):
        return analytics.trends(db, collector.tx, days)

    @app.get("/api/map")
    def map_data(hours: float = Query(72, gt=0), country: str = "", severity: str = ""):
        pts = db.query_items(country=country, severity=severity, since=since_hours(hours), geo=True, limit=2000)
        return {
            "items": [{k: i[k] for k in ("id", "title", "url", "publisher", "published", "primary_country",
                                         "severity", "score", "place", "lat", "lon", "topics")} for i in pts],
            "quakes": db.geo_events(since_hours(max(hours, 24 * 7))),
            "sites": collector.tx.reference_sites,
            "centroids": {k: v.get("centroid") for k, v in collector.tx.countries.items()},
        }

    @app.get("/api/trackers")
    def trackers(tracker: str = "", country: str = "", days: int = Query(30, gt=0, le=365)):
        keys = [tracker] if tracker else list(collector.tx.trackers)
        out = {}
        for k in keys:
            if k not in collector.tx.trackers:
                raise HTTPException(404, f"unknown tracker {k}")
            out[k] = {"label": collector.tx.trackers[k]["label"],
                      "items": db.query_items(tracker=k, country=country, since=since_hours(days * 24), limit=300)}
        return out

    @app.get("/api/brief")
    def brief(country: str = "", period: str = "daily"):
        return analytics.brief(db, collector.tx, country, period)

    @app.get("/api/brief.md", response_class=PlainTextResponse)
    def brief_md(country: str = "", period: str = "daily"):
        b = analytics.brief(db, collector.tx, country, period)
        name = f"brief_{country or 'region'}_{period}_{b['generated'][:10]}.md"
        return PlainTextResponse(analytics.brief_markdown(b), media_type="text/markdown",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ------------------------------------------------------ sources / admin
    @app.get("/api/sources")
    def source_status():
        langs = {s["name"]: s.get("lang", "en") for kind in ("rss", "google_news", "gdelt")
                 for s in (sources.get(kind) or [])}
        rows = [dict(r, lang=langs.get(r["name"], "en")) for r in db.source_status()]
        return {"status": rows, "last_run": collector.last_run, "running": collector.running}

    @app.get("/api/translation")
    def translation_status():
        st = collector.translator.status()
        st["items_by_language"] = [dict(r, name=LANG_NAMES.get(r["lang"] or "en", r["lang"]))
                                   for r in db.language_counts(since_hours(24 * 30))]
        return st

    @app.post("/api/refresh")
    def refresh():
        if collector.running:
            return {"status": "already running"}
        threading.Thread(target=collector.run_all, daemon=True).start()
        return {"status": "started"}

    @app.post("/api/reanalyse")
    def reanalyse():
        collector.tx = Taxonomy.load()  # pick up edits to taxonomy.yaml
        return {"updated": collector.reanalyse_all()}

    @app.get("/api/watchlist")
    def watchlist():
        return db.watchlist()

    @app.post("/api/watchlist")
    def add_watch(term: str = Body(..., embed=True)):
        term = term.strip()
        if not term or len(term) > 80:
            raise HTTPException(400, "term must be 1-80 characters")
        db.add_watch(term)
        return db.watchlist()

    @app.delete("/api/watchlist/{watch_id}")
    def del_watch(watch_id: int):
        db.remove_watch(watch_id)
        return db.watchlist()

    # --------------------------------------------------------------- static
    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
