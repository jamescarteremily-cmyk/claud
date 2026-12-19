# Regional OSINT Watch

A local, open-source-intelligence dashboard for a regional desk covering **India, China,
Afghanistan and Iran**, as seen from Pakistan. It collects public news and data automatically,
classifies and scores each item, puts it on a map, keeps running trackers and writes a daily or
weekly brief.

It reads sources in **English, Urdu, Hindi, Persian, Dari, Pashto and Chinese**. Local-language
items are machine-translated to English offline, so they appear in the same feed, map, trackers
and briefs as English items, with the original text one click away.

Everything runs on your own PC. It uses only free sources that need no API key.

## Quick start

Requirements: Python 3.10 or newer.

```bash
python -m venv .venv
```

```bash
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
python run.py
```

To translate local-language sources (optional but recommended):

```bash
pip install -r requirements-translate.txt
```

Open **http://127.0.0.1:8000**. The first collection run starts right away and takes a few
minutes, because GDELT is queried slowly on purpose. After that it repeats every 30 minutes
while the program is open. Data is kept in `data/osint.db`.

To let other PCs on your network open it, run `python run.py --host 0.0.0.0`. This has no
login, so do it only on a network you trust. To collect without opening the dashboard (for
example from Windows Task Scheduler), run `python run.py --collect-once`.

## What's in it

| Tab | What it does |
|---|---|
| **Overview** | One tile per country with item count vs the previous period, high/critical count, Pakistan mentions, tone and top topics. Items-per-day trend, topic breakdown, highest-scoring items, watchlist alerts, and the tone of each country's coverage that mentions Pakistan. Every chart has a table view. |
| **Feed** | All items, with filters for country, topic, severity, time window, Pakistan-related, alerts, starred and free text. Star an item to keep it past the retention period. |
| **Map** | Items placed at the most specific place named in the text (LoC sectors, Torkham, Chabahar, Gwadar, Galwan…), coloured by highest severity. Hotspot list, USGS earthquakes M4+, and a layer of reference sites (crossings, ports, disputed sectors, Indus Waters projects). |
| **Trackers** | Running logs: defence deals and procurement · missile, nuclear and space tests · exercises and deployments · diplomatic visits and talks · water, dams and Indus Waters. |
| **Brief** | Auto-generated daily or weekly brief for one country or the whole region: key points (volume change, topic surges, top items, tracker entries, Pakistan-related tone, hot locations), the most significant items, tracker entries and a topic table. Print to PDF or download as Markdown. |
| **Sources & alerts** | Watchlist terms (each hit is flagged and adds +10 to the score), a "Re-analyse all" button, how scoring works, and source health so you can see which feeds fail. |

## Local languages

| Language | Sources | Handling |
|---|---|---|
| Urdu | BBC Urdu, 3 Google News Urdu searches | translated to English |
| Hindi | BBC Hindi, Dainik Jagran, 3 Google News Hindi searches | translated |
| Persian | BBC Persian, IRNA, Mehr News | translated |
| Dari | Hasht-e Subh, Amu TV Dari | translated with the Persian model |
| Pashto | BBC Pashto, Amu TV Pashto | **original script**: no free Pashto model exists |
| Chinese | BBC Chinese, People's Daily (world, military) | translated |

**Engines.** Set the engine in `config/sources.yaml` under `settings.translation`:
- `argos` (the default) is offline and free. After `pip install -r requirements-translate.txt`, each language model (about 100 MB) downloads automatically the first time that language appears. Translation runs on your CPU, so the first run is slower. Translations are cached, so no text is translated twice.
- `libretranslate` uses a LibreTranslate server, for example one you run with Docker on another machine.
- `none` turns translation off.

If no engine is installed, local-language items are still collected and shown in their
original script.

**Classification.** Translated items are classified from the English translation. Untranslated
items (always Pashto, and every language if translation is off) are classified with the
native-script keyword lists in `config/taxonomy.yaml`, under `local_keywords`. Those lists cover
country names, Pakistan, all topics and the main places, but not the trackers. Untranslated
items get no tone score (shown as "-") rather than a misleading "neutral".

**Mixed scripts.** Urdu, Persian, Pashto and Arabic spell some letters differently (ی/ي, ک/ك,
ہ/ه). Matching normalises these, so one spelling in the keyword list is enough.

**Caution.** Machine translation can get names, negations and numbers wrong. Translated items
carry a "UR → EN · machine" tag, and briefs mark them too. Check the original before quoting.

Feed addresses marked `(verify)` in `sources.yaml` are best guesses for outlets whose RSS links
couldn't be confirmed. If they show as failing on the Sources tab, find the outlet's current
RSS link and replace it.

If you used v1: your existing database upgrades itself on first start. Click
**Re-analyse all items** once the translation engine is installed.

## Sources (free, no keys)

Configured in [`config/sources.yaml`](config/sources.yaml):

- **RSS:** The Hindu, Indian Express, Times of India, Hindustan Times, ThePrint, IDRW, Global Times, SCMP, TOLOnews, Khaama Press, Amu TV, Tehran Times, Press TV, Dawn, Express Tribune, The Diplomat, BBC Asia, Al Jazeera.
- **Google News search feeds:** 12 targeted queries (India-Pakistan, Indian missiles, Kashmir/LoC, Indus Waters, CPEC, LAC, Afghanistan-Pakistan border, Iran-Pakistan…). Each one pulls from hundreds of outlets, so this is the backbone.
- **GDELT DOC 2.0 API:** global news index, 5 queries.
- **USGS:** earthquakes in the region.

News sites change their feed addresses from time to time. When one breaks, the **Source health**
table shows it in red. Replace the URL in `sources.yaml` and restart.

## How items are analysed

All rules live in [`config/taxonomy.yaml`](config/taxonomy.yaml), so you can tune them without coding:

- **Country:** keyword hits, with headline hits counted three times, plus the feed's default country. Items that concern none of the four focus countries are dropped.
- **Topics:** military, strategic weapons, terrorism/militancy, border/LoC/LAC, Kashmir, diplomacy, maritime, water/Indus, space/cyber, economy, internal politics.
- **Score (0-100):** topic weights (up to 60, more if the topic is in the headline) + 15 if Pakistan is mentioned + 12 per tracker (up to 24) + 10 for a watchlist hit + 0-10 source priority. Severity: critical ≥ 70, high ≥ 50, medium ≥ 30.
- **Tone:** a conflict-word lexicon, from -1 (hostile) to +1 (cooperative).
- **Place:** gazetteer of about 90 places. A place named in the headline wins, and specific sites win over regions.

After editing `taxonomy.yaml`, click **Re-analyse all items** on the Sources tab.

**Limits.** This is keyword-based triage that tells you what to read first. It does not
understand context: "India denies missile test" still counts as a missile item, and the tone
score is rough. Check every item against its original source before it goes into an assessment.

## Ideas for later versions

- A Pashto translation route (for example a paid API) and more local-language outlets.
- AI summaries and better classification (needs an API key).
- ACLED conflict events, NASA FIRMS thermal anomalies and other sources that need a free key.
- Logins for a shared team server.
- Email or Telegram push for critical alerts.

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt
```

```bash
python -m pytest -q
```

The tests run offline against a fixture feed.

Layout: `osint/analyzer.py` (rules), `osint/collectors.py` (sources and scheduler),
`osint/db.py` (SQLite), `osint/analytics.py` (overview, trends, brief), `osint/app.py` (API),
`web/` (dashboard, plain HTML/JS with Leaflet). API docs are at `/api/docs` while it runs.
