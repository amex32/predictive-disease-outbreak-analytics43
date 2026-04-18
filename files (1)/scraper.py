"""
outbreak_scraper.py
-------------------
Pulls outbreak reports from WHO, CDC, ProMED & ECDC RSS/JSON feeds,
normalises them into structured OutbreakEvent objects, and exports
a JSON file consumed by the dashboard frontend.

Usage
-----
    pip install requests beautifulsoup4 feedparser
    python scraper.py                    # run once
    python scraper.py --watch 300        # refresh every 5 min
"""

import json
import re
import time
import hashlib
import argparse
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, asdict
from typing import Optional

import requests
import feedparser
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

# ─── Source definitions ─────────────────────────────────────────────────────
SOURCES = {
    "WHO": {
        "url":    "https://www.who.int/rss-feeds/news-english.xml",
        "type":   "rss",
        "color":  "#3B82F6",
        "icon":   "WHO",
    },
    "CDC": {
        "url":    "https://tools.cdc.gov/api/v2/resources/media/316422.rss",
        "type":   "rss",
        "color":  "#EF4444",
        "icon":   "CDC",
    },
    "ProMED": {
        "url":    "https://promedmail.org/feed/",
        "type":   "rss",
        "color":  "#F59E0B",
        "icon":   "PMD",
    },
    "ECDC": {
        "url":    "https://www.ecdc.europa.eu/en/rss.xml",
        "type":   "rss",
        "color":  "#10B981",
        "icon":   "ECDC",
    },
}

# ─── Pathogen keyword → normalised name map ─────────────────────────────────
PATHOGEN_MAP = {
    r"mpox|monkeypox":                       "Mpox",
    r"influenza|flu\b|h\d+n\d+|h5n1|h3n2":  "Influenza",
    r"covid.19|sars.cov.2|coronavirus":      "COVID-19",
    r"dengue":                               "Dengue",
    r"cholera":                              "Cholera",
    r"ebola":                               "Ebola",
    r"measles|morbilli":                    "Measles",
    r"marburg":                             "Marburg",
    r"yellow fever":                        "Yellow Fever",
    r"plague|yersinia":                     "Plague",
    r"anthrax":                             "Anthrax",
    r"rabies":                              "Rabies",
    r"zika":                                "Zika",
    r"chikungunya":                         "Chikungunya",
    r"lassa":                               "Lassa Fever",
    r"rift valley":                         "Rift Valley Fever",
    r"nipah":                               "Nipah",
    r"hantavirus|hanta":                    "Hantavirus",
    r"west nile":                           "West Nile Virus",
    r"tuberculosis|tb\b":                   "Tuberculosis",
    r"typhoid":                             "Typhoid",
    r"hepatitis":                           "Hepatitis",
    r"meningitis|meningococcal":            "Meningitis",
    r"polio|poliovirus":                    "Polio",
    r"listeria|listeriosis":               "Listeria",
    r"salmonella":                          "Salmonella",
    r"e\.? coli|escherichia":              "E. coli",
    r"shigella|dysentery":                  "Shigella",
    r"botulism":                            "Botulism",
    r"legionella|legionnaires":             "Legionella",
}

# ─── Country → lat/lon lookup (top 80 countries) ────────────────────────────
COUNTRY_COORDS = {
    "Afghanistan": (33.9, 67.7), "Albania": (41.2, 20.2), "Algeria": (28.0, 3.0),
    "Angola": (-11.2, 17.9), "Argentina": (-38.4, -63.6), "Australia": (-25.3, 133.8),
    "Austria": (47.5, 14.6), "Bangladesh": (23.7, 90.4), "Belgium": (50.5, 4.5),
    "Bolivia": (-16.3, -63.6), "Brazil": (-14.2, -51.9), "Cambodia": (12.6, 104.9),
    "Cameroon": (3.8, 11.5), "Canada": (56.1, -106.3), "Chile": (-35.7, -71.5),
    "China": (35.9, 104.2), "Colombia": (4.6, -74.3), "Congo": (-4.0, 21.8),
    "Côte d'Ivoire": (7.5, -5.5), "Cuba": (21.5, -77.8), "DR Congo": (-4.0, 21.8),
    "Democratic Republic of the Congo": (-4.0, 21.8),
    "Ecuador": (-1.8, -78.2), "Egypt": (26.8, 30.8), "Ethiopia": (9.1, 40.5),
    "France": (46.2, 2.2), "Germany": (51.2, 10.5), "Ghana": (7.9, -1.0),
    "Greece": (39.1, 21.8), "Guatemala": (15.8, -90.2), "Guinea": (9.9, -11.4),
    "Haiti": (18.9, -72.3), "Honduras": (15.2, -86.2), "India": (20.6, 78.9),
    "Indonesia": (-0.8, 113.9), "Iran": (32.4, 53.7), "Iraq": (33.2, 43.7),
    "Italy": (41.9, 12.6), "Japan": (36.2, 138.3), "Jordan": (30.6, 36.2),
    "Kazakhstan": (48.0, 66.9), "Kenya": (-0.0, 37.9), "Laos": (19.9, 102.5),
    "Lebanon": (33.9, 35.9), "Liberia": (6.4, -9.4), "Libya": (26.3, 17.2),
    "Madagascar": (-18.8, 46.9), "Malawi": (-13.3, 34.3), "Malaysia": (4.2, 108.0),
    "Mali": (17.6, -4.0), "Mexico": (23.6, -102.6), "Morocco": (31.8, -7.1),
    "Mozambique": (-18.7, 35.5), "Myanmar": (17.0, 96.0), "Nepal": (28.4, 84.1),
    "Netherlands": (52.1, 5.3), "Niger": (17.6, 8.1), "Nigeria": (9.1, 8.7),
    "Pakistan": (30.4, 69.3), "Peru": (-9.2, -75.0), "Philippines": (12.9, 121.8),
    "Poland": (51.9, 19.1), "Russia": (61.5, 105.3), "Rwanda": (-1.9, 29.9),
    "Saudi Arabia": (23.9, 45.1), "Senegal": (14.5, -14.5), "Sierra Leone": (8.5, -11.8),
    "Somalia": (5.2, 46.2), "South Africa": (-30.6, 22.9), "South Sudan": (6.9, 31.3),
    "Spain": (40.5, -3.7), "Sudan": (12.9, 30.2), "Syria": (34.8, 38.9),
    "Tanzania": (-6.4, 34.9), "Thailand": (15.9, 100.9), "Turkey": (38.9, 35.2),
    "Uganda": (1.4, 32.3), "Ukraine": (48.4, 31.2), "United Kingdom": (55.4, -3.4),
    "United States": (37.1, -95.7), "USA": (37.1, -95.7), "US": (37.1, -95.7),
    "Venezuela": (6.4, -66.6), "Vietnam": (14.1, 108.3), "Yemen": (15.6, 48.5),
    "Zambia": (-13.1, 27.8), "Zimbabwe": (-19.0, 29.2),
}

SEVERITY_KEYWORDS = {
    "critical": ["death", "fatal", "killed", "mortality", "emergency", "pandemic",
                 "outbreak declared", "epidemic", "spreading rapidly", "mass casualty"],
    "high":     ["hospitalized", "severe", "confirmed cases", "health alert",
                 "significant", "surge", "rapid increase", "health warning"],
    "medium":   ["cases reported", "under investigation", "monitoring", "detected",
                 "clusters", "potential", "suspected"],
    "low":      ["advisory", "awareness", "precaution", "watch", "update"],
}

AFFECTED_PATTERNS = [
    r"(\d[\d,]+)\s+(?:confirmed\s+)?cases?",
    r"(\d[\d,]+)\s+(?:people|persons|individuals)\s+(?:affected|infected|ill)",
    r"(\d[\d,]+)\s+deaths?",
    r"(\d[\d,]+)\s+hospitali[zs]ed",
]


# ─── Data model ──────────────────────────────────────────────────────────────
@dataclass
class OutbreakEvent:
    id:               str
    source:           str
    title:            str
    summary:          str
    url:              str
    published:        str
    pathogen:         str
    location:         str
    country:          str
    lat:              Optional[float]
    lon:              Optional[float]
    severity:         str          # critical / high / medium / low
    affected_count:   Optional[int]
    tags:             list[str]
    raw_text:         str


# ─── Extraction helpers ───────────────────────────────────────────────────────
def extract_pathogen(text: str) -> str:
    t = text.lower()
    for pattern, name in PATHOGEN_MAP.items():
        if re.search(pattern, t):
            return name
    return "Unknown pathogen"


def extract_location(text: str) -> tuple[str, str, Optional[float], Optional[float]]:
    for country, (lat, lon) in COUNTRY_COORDS.items():
        if re.search(r'\b' + re.escape(country) + r'\b', text, re.IGNORECASE):
            return country, country, lat, lon
    return "Unknown", "Unknown", None, None


def extract_severity(text: str) -> str:
    t = text.lower()
    for level in ["critical", "high", "medium", "low"]:
        for kw in SEVERITY_KEYWORDS[level]:
            if kw in t:
                return level
    return "low"


def extract_affected(text: str) -> Optional[int]:
    for pat in AFFECTED_PATTERNS:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            try:
                return int(m.group(1).replace(",", ""))
            except ValueError:
                pass
    return None


def make_id(source: str, url: str, title: str) -> str:
    raw = f"{source}:{url}:{title}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def entry_to_event(entry: dict, source_name: str) -> OutbreakEvent:
    title   = entry.get("title", "")
    summary = BeautifulSoup(entry.get("summary", ""), "html.parser").get_text(" ")
    url     = entry.get("link", "")
    pub     = entry.get("published", datetime.now(timezone.utc).isoformat())
    raw     = f"{title} {summary}"

    pathogen              = extract_pathogen(raw)
    location, country, lat, lon = extract_location(raw)
    severity              = extract_severity(raw)
    affected              = extract_affected(raw)
    tags                  = list({pathogen, country, severity})

    return OutbreakEvent(
        id=make_id(source_name, url, title),
        source=source_name,
        title=title,
        summary=summary[:400],
        url=url,
        published=pub,
        pathogen=pathogen,
        location=location,
        country=country,
        lat=lat,
        lon=lon,
        severity=severity,
        affected_count=affected,
        tags=tags,
        raw_text=raw[:800],
    )


# ─── Feed fetchers ────────────────────────────────────────────────────────────
def fetch_rss(source_name: str, url: str, timeout: int = 15) -> list[OutbreakEvent]:
    log.info(f"Fetching {source_name} → {url}")
    try:
        resp  = requests.get(url, timeout=timeout, headers={"User-Agent": "OutbreakMonitor/1.0"})
        feed  = feedparser.parse(resp.text)
        events = [entry_to_event(e, source_name) for e in feed.entries[:30]]
        log.info(f"  {source_name}: {len(events)} entries fetched")
        return events
    except Exception as exc:
        log.error(f"  {source_name} fetch failed: {exc}")
        return []


# ─── Deduplication & normalisation ───────────────────────────────────────────
def deduplicate(events: list[OutbreakEvent]) -> list[OutbreakEvent]:
    seen, out = set(), []
    for e in events:
        if e.id not in seen:
            seen.add(e.id)
            out.append(e)
    return out


def filter_outbreak_relevant(events: list[OutbreakEvent]) -> list[OutbreakEvent]:
    """Keep only entries that mention a known pathogen or outbreak keywords."""
    outbreak_kws = {"outbreak", "epidemic", "pandemic", "cases", "disease",
                    "virus", "infection", "pathogen", "public health", "alert"}
    result = []
    for e in events:
        if e.pathogen != "Unknown pathogen":
            result.append(e)
            continue
        if any(kw in e.raw_text.lower() for kw in outbreak_kws):
            result.append(e)
    return result


# ─── Main pipeline ────────────────────────────────────────────────────────────
def run_pipeline(output_path: str = "outbreak_data.json") -> list[dict]:
    all_events = []
    for name, cfg in SOURCES.items():
        events = fetch_rss(name, cfg["url"])
        all_events.extend(events)

    all_events = deduplicate(all_events)
    all_events = filter_outbreak_relevant(all_events)
    all_events.sort(key=lambda e: e.published, reverse=True)

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total":        len(all_events),
        "events":       [asdict(e) for e in all_events],
    }
    with open(output_path, "w") as f:
        json.dump(payload, f, indent=2)

    log.info(f"Pipeline complete: {len(all_events)} events → {output_path}")
    return payload["events"]


def watch(interval_seconds: int = 300, output_path: str = "outbreak_data.json"):
    log.info(f"Watch mode: refreshing every {interval_seconds}s")
    while True:
        run_pipeline(output_path)
        time.sleep(interval_seconds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Outbreak feed scraper")
    parser.add_argument("--watch", type=int, metavar="SECONDS",
                        help="Run continuously, refreshing every N seconds")
    parser.add_argument("--out", default="outbreak_data.json", help="Output JSON path")
    args = parser.parse_args()

    if args.watch:
        watch(args.watch, args.out)
    else:
        run_pipeline(args.out)
