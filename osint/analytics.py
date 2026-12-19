"""Aggregations for the dashboard and the auto-generated brief."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from .analyzer import Taxonomy
from .db import Database, iso, utcnow

WINDOW_LIMIT = 20000
HIGH = {"high", "critical"}


def tone_label(t: float | None) -> str:
    if t is None:
        return "n/a"
    if t <= -0.3:
        return "hostile"
    if t < -0.05:
        return "negative"
    if t <= 0.05:
        return "neutral"
    return "cooperative"


def _avg(vals: list) -> float | None:
    vals = [v for v in vals if v is not None]  # untranslated items carry no tone
    return round(sum(vals) / len(vals), 2) if vals else None


def _window(db: Database, start: datetime, end: datetime | None = None, country: str = "") -> list[dict]:
    return db.query_items(country=country, since=iso(start), until=iso(end) if end else None, limit=WINDOW_LIMIT)


def overview(db: Database, tx: Taxonomy, hours: int = 24) -> dict:
    now = utcnow()
    cur = _window(db, now - timedelta(hours=hours))
    prev = _window(db, now - timedelta(hours=2 * hours), now - timedelta(hours=hours))
    prev_by_c = Counter(i["primary_country"] for i in prev)
    countries = []
    for code in tx.countries:
        items = [i for i in cur if i["primary_country"] == code]
        topics = Counter(t for i in items for t in i["topics"])
        countries.append({
            "code": code, "name": tx.country_name(code), "count": len(items),
            "prev": prev_by_c.get(code, 0),
            "high": sum(1 for i in items if i["severity"] in HIGH),
            "pak": sum(1 for i in items if i["pak_related"]),
            "tone": _avg([i["tone"] for i in items]),
            "top_topics": [{"key": k, "label": tx.topics[k]["label"], "count": n}
                           for k, n in topics.most_common(3)],
        })
    topic_counts = Counter(t for i in cur for t in i["topics"])
    return {
        "hours": hours,
        "generated": iso(now),
        "total": len(cur),
        "prev_total": len(prev),
        "severity": dict(Counter(i["severity"] for i in cur)),
        "countries": countries,
        "topics": [{"key": k, "label": v["label"], "count": topic_counts.get(k, 0)} for k, v in tx.topics.items()],
        "alerts": [i for i in sorted(cur, key=lambda x: -x["score"]) if i["alerts"]][:20],
        "top": sorted(cur, key=lambda x: (-x["score"], x["published"]))[:12],
    }


def trends(db: Database, tx: Taxonomy, days: int = 14) -> dict:
    now = utcnow()
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    items = _window(db, start)
    dates = [(start + timedelta(days=d)).strftime("%Y-%m-%d") for d in range(days)]
    counts = {c: dict.fromkeys(dates, 0) for c in tx.countries}
    tone_pak = defaultdict(list)
    for i in items:
        d = i["published"][:10]
        if i["primary_country"] in counts and d in counts[i["primary_country"]]:
            counts[i["primary_country"]][d] += 1
        if i["pak_related"] and i["tone"] is not None:
            tone_pak[(i["primary_country"], d)].append(i["tone"])
    return {
        "dates": dates,
        "series": [{"code": c, "name": tx.country_name(c), "values": [counts[c][d] for d in dates]}
                   for c in tx.countries],
        # How each country's coverage that mentions Pakistan is trending in tone
        "pak_tone": [{"code": c, "name": tx.country_name(c),
                      "values": [_avg(tone_pak.get((c, d), [])) for d in dates]} for c in tx.countries],
    }


def brief(db: Database, tx: Taxonomy, country: str = "", period: str = "daily") -> dict:
    hours = 168 if period == "weekly" else 24
    now = utcnow()
    cur = _window(db, now - timedelta(hours=hours), country=country)
    prev = _window(db, now - timedelta(hours=2 * hours), now - timedelta(hours=hours), country=country)
    if country:  # brief is about items whose main subject is this country
        cur = [i for i in cur if i["primary_country"] == country]
        prev = [i for i in prev if i["primary_country"] == country]

    tc, tp = Counter(t for i in cur for t in i["topics"]), Counter(t for i in prev for t in i["topics"])
    topics = [{"key": k, "label": v["label"], "count": tc.get(k, 0), "prev": tp.get(k, 0)}
              for k, v in tx.topics.items() if tc.get(k) or tp.get(k)]
    topics.sort(key=lambda x: -x["count"])

    tracker_items = {}
    for k, v in tx.trackers.items():
        hits = sorted([i for i in cur if k in i["trackers"]], key=lambda x: -x["score"])
        if hits:
            tracker_items[k] = {"label": v["label"], "items": hits[:8], "count": len(hits)}

    pak = [i for i in cur if i["pak_related"]]
    pak_tone = _avg([i["tone"] for i in pak])
    places = Counter(i["place"] for i in cur if i["place"]).most_common(8)
    top = sorted(cur, key=lambda x: (-x["score"], x["published"]))[:10]
    sev = Counter(i["severity"] for i in cur)
    change = None if not prev else round(100 * (len(cur) - len(prev)) / len(prev))

    # ---- machine-generated key points (to be validated by the analyst) ----
    pts = []
    window = "24 hours" if hours == 24 else "7 days"
    if change is None:
        pts.append(f"{len(cur)} items collected in the last {window} (no previous period to compare).")
    else:
        pts.append(f"{len(cur)} items in the last {window}, {'+' if change >= 0 else ''}{change}% vs the previous period.")
    surges = [t for t in topics if t["count"] >= 3 and t["count"] >= 1.5 * max(t["prev"], 1)]
    for t in surges[:3]:
        pts.append(f"Coverage surge: {t['label']} ({t['count']} vs {t['prev']} in previous period).")
    n_high = sev.get("high", 0) + sev.get("critical", 0)
    if n_high and top:
        pts.append(f"{n_high} item(s) rated high/critical. Highest: \u201c{top[0]['title']}\u201d ({top[0]['publisher']}).")
    for k, t in tracker_items.items():
        pts.append(f"{t['label']}: {t['count']} new entr{'y' if t['count'] == 1 else 'ies'}.")
    if pak:
        pts.append(f"{len(pak)} item(s) reference Pakistan; average tone {pak_tone:+.2f} ({tone_label(pak_tone)}).")
    if places:
        pts.append("Most-mentioned locations: " + ", ".join(f"{p} ({n})" for p, n in places[:5]) + ".")

    return {
        "country": country, "country_name": tx.country_name(country) if country else "Region (all focus countries)",
        "period": period, "hours": hours, "generated": iso(now),
        "window_start": iso(now - timedelta(hours=hours)), "window_end": iso(now),
        "total": len(cur), "prev_total": len(prev), "change_pct": change,
        "severity": dict(sev), "topics": topics, "trackers": tracker_items,
        "pak_count": len(pak), "pak_tone": pak_tone, "pak_tone_label": tone_label(pak_tone),
        "places": [{"name": p, "count": n} for p, n in places],
        "top": top, "key_points": pts,
    }


def _lang_mark(i: dict) -> str:
    """' [UR→EN, machine]' for translated items, ' [PS, untranslated]' for originals."""
    lang = (i.get("lang") or "en").upper()
    if lang == "EN":
        return ""
    return f" [{lang}\u2192EN, machine]" if i.get("translated_by") else f" [{lang}, untranslated]"


def brief_markdown(b: dict) -> str:
    gen = datetime.strptime(b["generated"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    lines = [
        f"# {'Daily' if b['period'] == 'daily' else 'Weekly'} OSINT brief: {b['country_name']}",
        "",
        f"Generated {gen:%d %b %Y %H:%M} UTC · window {b['window_start']} to {b['window_end']}",
        "",
        "> Machine-generated from open sources. Scores and tone are keyword-based triage aids;",
        "> verify every item against its source before it enters a finished assessment.",
        "> Items marked [XX\u2192EN, machine] were machine-translated: check the original wording.",
        "",
        "## Key points",
        *[f"- {p}" for p in b["key_points"]],
        "",
        "## Most significant items",
    ]
    for i in b["top"]:
        lines.append(f"- **[{i['severity'].upper()} {i['score']}]**{_lang_mark(i)} {i['title']} "
                     f"({i['publisher']}, {i['published'][:16].replace('T', ' ')}) [link]({i['url']})")
    if b["trackers"]:
        lines += ["", "## Tracker entries"]
        for t in b["trackers"].values():
            lines.append(f"### {t['label']} ({t['count']})")
            lines += [f"- {_lang_mark(i).strip()} {i['title']} ({i['publisher']}) [link]({i['url']})".replace("-  ", "- ")
                      for i in t["items"]]
    if b["topics"]:
        lines += ["", "## Topic breakdown", "", "| Topic | This period | Previous |", "|---|---:|---:|"]
        lines += [f"| {t['label']} | {t['count']} | {t['prev']} |" for t in b["topics"]]
    tone = "n/a" if b["pak_tone"] is None else "%+.2f" % b["pak_tone"]
    lines += ["", f"Pakistan-related items: {b['pak_count']} · average tone: {tone} ({b['pak_tone_label']})", ""]
    return "\n".join(lines)
