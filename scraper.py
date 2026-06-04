#!/usr/bin/env python3
"""
Baseball Reference Aggregator
==============================
Scrapes baseball-reference.com to find all players whose full names contain
exactly 3 'a's (case-insensitive), then aggregates the unique FAQ questions
and section headers found on those players' pages.

Usage:
    pip install -r requirements.txt
    python scraper.py

Caching:
    All fetched HTML is written to ./cache/ so subsequent runs skip live
    HTTP requests and operate entirely from disk.

Output:
    output.json — total player count, unique FAQ questions with per-question
                  counts, and unique section headers with per-header counts.
"""

import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from fp.fp import FreeProxy

# Ensure stdout/stderr handle non-ASCII player names on Windows terminals
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_URL = "https://www.baseball-reference.com"
CACHE_DIR = Path("cache")
DIRS_CACHE = CACHE_DIR / "dirs"
PLAYERS_CACHE = CACHE_DIR / "players"
OUTPUT_FILE = Path("output.json")

# Polite delay (seconds) between live HTTP requests
REQUEST_DELAY = 3.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; baseball-aggregator/1.0; research project)"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


# ---------------------------------------------------------------------------
# IP rotation
# ---------------------------------------------------------------------------

class ProxyRotator:
    """
    Maintains a pool of free HTTPS proxies and rotates to a new one on demand.
    Falls back to a direct (no-proxy) connection if no working proxy is found.
    """

    def __init__(self) -> None:
        self._proxies: dict | None = None  # None = direct connection

    def rotate(self) -> None:
        """Fetch a fresh proxy from the free-proxy pool and activate it."""
        try:
            proxy_url = FreeProxy(rand=True, timeout=2, https=True, anonym=True).get()
            self._proxies = {"http": proxy_url, "https": proxy_url}
            print(f"    [proxy] rotated to {proxy_url}")
        except Exception as exc:
            self._proxies = None
            print(f"    [proxy] no proxy available ({exc}), using direct connection")

    @property
    def proxies(self) -> dict | None:
        return self._proxies


_rotator = ProxyRotator()


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------

def ensure_cache_dirs() -> None:
    DIRS_CACHE.mkdir(parents=True, exist_ok=True)
    PLAYERS_CACHE.mkdir(parents=True, exist_ok=True)


def fetch_with_cache(url: str, cache_path: Path, max_retries: int = 6) -> str:
    """Return page HTML from disk cache if present, otherwise fetch and save.

    On HTTP 429 (rate-limited), rotates to a new IP and retries.
    On proxy errors, falls back to direct connection automatically.
    """
    if cache_path.exists():
        return cache_path.read_text(encoding="utf-8")
    print(f"    GET {url}")
    for attempt in range(max_retries):
        try:
            resp = requests.get(
                url,
                headers=HEADERS,
                proxies=_rotator.proxies,
                timeout=20,
            )
        except requests.exceptions.ProxyError:
            print(f"    [proxy] connection failed — rotating …")
            _rotator.rotate()
            continue
        except requests.exceptions.ConnectionError:
            print(f"    [proxy] connection error — rotating …")
            _rotator.rotate()
            continue

        if resp.status_code == 429:
            wait = 10 * (2 ** attempt)  # 10s, 20s, 40s, 80s, 160s, 320s
            print(
                f"    429 rate-limited — rotating IP and waiting {wait}s "
                f"(attempt {attempt + 1}/{max_retries}) …"
            )
            _rotator.rotate()
            time.sleep(wait)
            continue

        resp.raise_for_status()
        cache_path.write_text(resp.text, encoding="utf-8")
        time.sleep(REQUEST_DELAY)
        return resp.text

    raise RuntimeError(f"Failed to fetch {url} after {max_retries} retries")


# ---------------------------------------------------------------------------
# Step 1 — Fetch all 26 directory pages and collect player metadata
# ---------------------------------------------------------------------------

def fetch_all_players() -> list[dict]:
    """
    Scrape https://www.baseball-reference.com/players/{a-z}/ for every letter.
    Returns a list of dicts: {"name", "url", "id", "letter"}.
    """
    all_players: list[dict] = []

    for letter in "abcdefghijklmnopqrstuvwxyz":
        url = f"{BASE_URL}/players/{letter}/"
        cache_path = DIRS_CACHE / f"{letter}.html"
        print(f"  [{letter.upper()}] fetching directory …")
        html = fetch_with_cache(url, cache_path)
        soup = BeautifulSoup(html, "lxml")

        # The container ID ends with an underscore: div_players_
        player_div = soup.find("div", id="div_players_")
        if not player_div:
            print(f"    WARNING: #div_players_ not found for letter '{letter}'")
            continue

        for a_tag in player_div.find_all("a"):
            href = a_tag.get("href", "")
            name = a_tag.get_text(strip=True)
            if not name or not href.startswith("/players/"):
                continue
            # e.g. /players/a/aardsda01.shtml → "aardsda01"
            player_id = href.rstrip("/").split("/")[-1].replace(".shtml", "")
            all_players.append(
                {"name": name, "url": BASE_URL + href, "id": player_id, "letter": letter}
            )

    return all_players


# ---------------------------------------------------------------------------
# Step 2 — Filter to players with exactly 3 'a's in their full name
# ---------------------------------------------------------------------------

def count_a(name: str) -> int:
    return name.lower().count("a")


def filter_players(players: list[dict]) -> list[dict]:
    return [p for p in players if count_a(p["name"]) == 3]


# ---------------------------------------------------------------------------
# Step 3+4 — Fetch & parse each player page
# ---------------------------------------------------------------------------

def parse_faq_questions(soup: BeautifulSoup) -> list[str]:
    """
    Extract FAQ question strings from a player page.

    baseball-reference renders FAQ sections after an <h2> whose text contains
    "Frequently Asked Questions".  Questions are typically in <h3> or <strong>
    tags that contain a "?".  Two fallback strategies are also attempted.
    """
    questions: list[str] = []

    # Strategy A: walk siblings after the FAQ <h2>
    for h2 in soup.find_all("h2"):
        if "frequently asked" not in h2.get_text(strip=True).lower():
            continue

        node = h2.find_next_sibling()
        while node and getattr(node, "name", None) != "h2":
            tag_name = getattr(node, "name", None)
            if tag_name in ("h3", "h4", "dt"):
                text = node.get_text(strip=True)
                if "?" in text:
                    questions.append(text)
            elif tag_name in ("div", "section", "ul", "ol"):
                for sub in node.find_all(["h3", "h4", "strong", "dt", "li"]):
                    text = sub.get_text(strip=True)
                    if "?" in text:
                        questions.append(text)
            node = node.find_next_sibling()

        if questions:
            return questions  # found the section; done

    # Strategy B: container with id/class matching "faq"
    faq_container = soup.find(id=re.compile(r"faq", re.I))
    if not faq_container:
        faq_container = soup.find(class_=re.compile(r"faq", re.I))
    if faq_container:
        for tag in faq_container.find_all(["h3", "h4", "strong", "dt", "li"]):
            text = tag.get_text(strip=True)
            if "?" in text:
                questions.append(text)

    return questions


def parse_section_headers(soup: BeautifulSoup) -> list[str]:
    """Return all visible <h2> section heading texts from a player page."""
    headers: list[str] = []
    for h2 in soup.find_all("h2"):
        text = h2.get_text(strip=True)
        if text:
            headers.append(text)
    return headers


def process_player(player: dict) -> dict:
    """Fetch (or load from cache) a player page and extract FAQ + sections."""
    cache_path = PLAYERS_CACHE / f"{player['id']}.html"
    html = fetch_with_cache(player["url"], cache_path)
    soup = BeautifulSoup(html, "lxml")
    return {
        "player": player,
        "faq_questions": parse_faq_questions(soup),
        "section_headers": parse_section_headers(soup),
    }


# ---------------------------------------------------------------------------
# Step 5 — Normalise text for uniqueness comparison
# ---------------------------------------------------------------------------

def normalize_text(text: str, player_name: str) -> str:
    """
    Produce a canonical comparison key by:
      1. Lowercasing and collapsing whitespace.
      2. Replacing each word of the player's name (> 2 chars) with [player].

    E.g. "When was David Aardsma born?" → "when was [player] [player] born?"
         "When was Henry Aaron born?"   → "when was [player] [player] born?"
    Both map to the same key.
    """
    result = re.sub(r"\s+", " ", text.lower().strip())
    for part in player_name.lower().split():
        if len(part) > 2:
            result = result.replace(part, "[player]")
    return result


# ---------------------------------------------------------------------------
# Step 6 — Aggregate across all records
# ---------------------------------------------------------------------------

def aggregate(records: list[dict]) -> dict:
    """
    Build frequency tables for FAQ questions and section headers.
    Each item is counted at most once per player (deduped within a player).
    """
    faq_counts: dict[str, dict] = defaultdict(lambda: {"canonical": "", "count": 0})
    section_counts: dict[str, dict] = defaultdict(lambda: {"canonical": "", "count": 0})

    for rec in records:
        name = rec["player"]["name"]

        seen_faq: set[str] = set()
        for q in rec["faq_questions"]:
            key = normalize_text(q, name)
            if key not in seen_faq:
                faq_counts[key]["count"] += 1
                if not faq_counts[key]["canonical"]:
                    faq_counts[key]["canonical"] = key
                seen_faq.add(key)

        seen_sections: set[str] = set()
        for h in rec["section_headers"]:
            key = normalize_text(h, name)
            if key not in seen_sections:
                section_counts[key]["count"] += 1
                if not section_counts[key]["canonical"]:
                    section_counts[key]["canonical"] = key
                seen_sections.add(key)

    return {
        "total_players_aggregated": len(records),
        "faq_questions": sorted(
            [
                {"question": v["canonical"], "count": v["count"]}
                for v in faq_counts.values()
            ],
            key=lambda x: (-x["count"], x["question"]),
        ),
        "section_headers": sorted(
            [
                {"header": v["canonical"], "count": v["count"]}
                for v in section_counts.values()
            ],
            key=lambda x: (-x["count"], x["header"]),
        ),
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    ensure_cache_dirs()

    # 1. Directories
    print("\n[1/4] Fetching directory pages (a–z) …")
    all_players = fetch_all_players()
    print(f"      Total players found: {len(all_players)}")

    # 2. Filter
    print("\n[2/4] Filtering players with exactly 3 'a's in their name …")
    filtered = filter_players(all_players)
    print(f"      Matching players: {len(filtered)}")
    for p in filtered:
        print(f"        {p['name']}  ({count_a(p['name'])} a's)")

    # 3+4. Fetch & parse player pages
    print(f"\n[3/4] Fetching & parsing {len(filtered)} player pages …")
    records: list[dict] = []
    for i, player in enumerate(filtered, 1):
        print(f"  [{i:>3}/{len(filtered)}] {player['name']}")
        rec = process_player(player)
        records.append(rec)
        print(
            f"         FAQ questions: {len(rec['faq_questions'])}, "
            f"section headers: {len(rec['section_headers'])}"
        )

    # 5+6. Aggregate & write
    print("\n[4/4] Aggregating and writing output …")
    result = aggregate(records)
    OUTPUT_FILE.write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print(f"\n{'=' * 50}")
    print(f"Results written to: {OUTPUT_FILE}")
    print(f"  Total players aggregated : {result['total_players_aggregated']}")
    print(f"  Unique FAQ questions     : {len(result['faq_questions'])}")
    print(f"  Unique section headers   : {len(result['section_headers'])}")
    print("=" * 50)


if __name__ == "__main__":
    main()
