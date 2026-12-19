"""Rule-based analysis of a news item: countries, topics, trackers, relevance
score, severity, tone and geolocation.

Everything is driven by config/taxonomy.yaml so an analyst can tune it without
touching code. The score is a triage aid (what to read first), not a judgement.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

SEVERITY_LEVELS = [(70, "critical"), (50, "high"), (30, "medium"), (0, "low")]
PLACE_KIND_RANK = {"site": 0, "border": 0, "city": 1, "region": 2, "sea": 3}


def _phrase_regex(words: list[str]) -> re.Pattern | None:
    """One regex matching any of the phrases as whole words, longest first."""
    words = sorted({w.lower().strip() for w in words if w and w.strip()}, key=len, reverse=True)
    if not words:
        return None
    alt = "|".join(re.escape(w) for w in words)
    return re.compile(rf"(?<!\w)(?:{alt})(?!\w)", re.IGNORECASE)


def clean_text(text: str | None) -> str:
    """Strip HTML tags/entities and collapse whitespace."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Taxonomy:
    countries: dict
    country_re: dict = field(default_factory=dict)
    country_exclude_re: dict = field(default_factory=dict)
    pakistan_re: re.Pattern | None = None
    topics: dict = field(default_factory=dict)
    topic_re: dict = field(default_factory=dict)
    trackers: dict = field(default_factory=dict)
    tracker_res: dict = field(default_factory=dict)
    neg_re: re.Pattern | None = None
    pos_re: re.Pattern | None = None
    gazetteer: list = field(default_factory=list)
    gazetteer_re: re.Pattern | None = None
    place_index: dict = field(default_factory=dict)
    reference_sites: list = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | None = None) -> "Taxonomy":
        path = path or CONFIG_DIR / "taxonomy.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        tx = cls(countries=data["countries"])
        for code, c in tx.countries.items():
            tx.country_re[code] = _phrase_regex(c.get("keywords", []))
            tx.country_exclude_re[code] = _phrase_regex(c.get("exclude", []))
        tx.pakistan_re = _phrase_regex(data.get("pakistan_keywords", []))
        tx.topics = data.get("topics", {})
        tx.topic_re = {k: _phrase_regex(v.get("keywords", [])) for k, v in tx.topics.items()}
        tx.trackers = data.get("trackers", {})
        tx.tracker_res = {k: [_phrase_regex(lst) for lst in v.get("all_of", [])] for k, v in tx.trackers.items()}
        tone = data.get("tone", {})
        tx.neg_re = _phrase_regex(tone.get("negative", []))
        tx.pos_re = _phrase_regex(tone.get("positive", []))
        tx.gazetteer = data.get("gazetteer", [])
        tx.place_index = {p["name"].lower(): p for p in tx.gazetteer}
        tx.gazetteer_re = _phrase_regex([p["name"] for p in tx.gazetteer])
        tx.reference_sites = data.get("reference_sites", [])
        return tx

    def country_name(self, code: str) -> str:
        return self.countries.get(code, {}).get("name", code)


def _count(rx: re.Pattern | None, text: str) -> int:
    return len(rx.findall(text)) if rx and text else 0


def severity_for(score: int) -> str:
    for threshold, name in SEVERITY_LEVELS:
        if score >= threshold:
            return name
    return "low"


def analyze(tx: Taxonomy, title: str, summary: str, source_country: str = "",
            source_weight: int = 0, watch_terms: list[str] | None = None) -> dict | None:
    """Return the analysis for one item, or None if it concerns no focus country."""
    title = clean_text(title)
    summary = clean_text(summary)
    full = f"{title}. {summary}"

    # --- countries ---------------------------------------------------------
    country_scores: dict[str, int] = {}
    for code, rx in tx.country_re.items():
        t, s = title, summary
        ex = tx.country_exclude_re.get(code)
        if ex:
            t, s = ex.sub(" ", t), ex.sub(" ", s)
        score = 3 * _count(rx, t) + _count(rx, s)
        if code == source_country:
            score += 2
        if score:
            country_scores[code] = score
    if not country_scores:
        return None
    countries = sorted(country_scores, key=lambda c: -country_scores[c])
    primary = countries[0]

    # --- Pakistan relevance -----------------------------------------------
    pak_hits = _count(tx.pakistan_re, full)

    # --- topics -------------------------------------------------------------
    topics, topic_points = [], 0.0
    for key, rx in tx.topic_re.items():
        if not rx:
            continue
        in_title = bool(rx.search(title))
        if in_title or rx.search(summary):
            topics.append(key)
            w = float(tx.topics[key].get("weight", 5))
            topic_points += w * (1.25 if in_title else 1.0)
    topics.sort(key=lambda k: -tx.topics[k].get("weight", 0))

    # --- trackers -----------------------------------------------------------
    trackers = [k for k, rxs in tx.tracker_res.items()
                if rxs and all(rx and rx.search(full) for rx in rxs)]

    # --- watchlist alerts ---------------------------------------------------
    alerts = []
    for term in watch_terms or []:
        rx = _phrase_regex([term])
        if rx and rx.search(full):
            alerts.append(term)

    # --- score & severity ---------------------------------------------------
    score = min(topic_points, 60)
    score += 15 if pak_hits else 0
    score += min(12 * len(trackers), 24)
    score += 10 if alerts else 0
    score += max(0, min(int(source_weight), 10))
    score = int(round(min(score, 100)))

    # --- tone ---------------------------------------------------------------
    neg, pos = _count(tx.neg_re, full), _count(tx.pos_re, full)
    tone = round((pos - neg) / (pos + neg), 2) if (pos + neg) else 0.0

    # --- geolocation --------------------------------------------------------
    place = None
    if tx.gazetteer_re:
        candidates = []
        for m in tx.gazetteer_re.finditer(full):
            p = tx.place_index.get(m.group(0).lower())
            if p:
                in_title = m.start() < len(title)
                candidates.append((0 if in_title else 1, PLACE_KIND_RANK.get(p.get("kind"), 2), m.start(), p))
        if candidates:
            place = min(candidates, key=lambda c: c[:3])[3]

    return {
        "title": title,
        "summary": summary[:600],
        "countries": countries,
        "primary_country": primary,
        "pak_related": 1 if pak_hits else 0,
        "topics": topics,
        "trackers": trackers,
        "alerts": alerts,
        "score": score,
        "severity": severity_for(score),
        "tone": tone,
        "place": place["name"] if place else None,
        "lat": place["lat"] if place else None,
        "lon": place["lon"] if place else None,
    }
