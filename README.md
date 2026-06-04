# Baseball Reference Aggregator

Scrapes [baseball-reference.com](https://www.baseball-reference.com/players/a/) to find all players whose full names contain **exactly 3 'a's** (case-insensitive), then aggregates the unique FAQ questions and section headers found on those players' individual pages.

## Requirements

- Python 3.10+
- Dependencies listed in `requirements.txt`

## Setup

```bash
pip install -r requirements.txt
```

## Usage

```bash
python scraper.py
```

The script is fully **resume-safe**: all fetched HTML is cached under `./cache/` so re-running after a partial failure or to refine parsing logic will not re-hit the server.

### First run

All 26 directory pages (`/players/a/` → `/players/z/`) are fetched and cached, then each matching player page is fetched and cached individually with a ~1.5 s polite delay between requests.

### Subsequent runs

Everything is read from disk — no network traffic.

## Output

`output.json` is written with the following structure:

```json
{
  "total_players_aggregated": 42,
  "faq_questions": [
    { "question": "when was [player] [player] born?", "count": 38 },
    ...
  ],
  "section_headers": [
    { "header": "standard pitching", "count": 15 },
    ...
  ]
}
```

- **`total_players_aggregated`** — number of players with exactly 3 'a's in their name.
- **`faq_questions`** — unique questions sorted by descending frequency. Player names are replaced with `[player]` so that "When was David Aardsma born?" and "When was Henry Aaron born?" map to the same canonical entry.
- **`section_headers`** — unique page section headings sorted by descending frequency, normalised the same way.

## Approach & Design Notes

### Player filtering

`name.lower().count('a') == 3` — straightforward single-pass check over the full name string.

### Caching strategy

Recommended by the brief. Each HTML file is written once; `fetch_with_cache()` checks for the file before issuing any HTTP request.

### FAQ parsing

`parse_faq_questions()` uses two strategies in order:

1. **Sibling walk**: locates the `<h2>` whose text contains "Frequently Asked Questions", then walks its next siblings collecting any `<h3>`, `<h4>`, or `<dt>` elements that contain a `"?"`. Stops at the next `<h2>`.
2. **Container fallback**: looks for any element with `id` or `class` matching `faq` and collects question-like children from it.

### Section header parsing

All `<h2>` text nodes on the page are collected — these are the section dividers baseball-reference uses consistently across player pages.

### Normalisation

`normalize_text(text, player_name)` lowercases the text, collapses whitespace, then replaces each word of the player's name longer than 2 characters with the literal token `[player]`. This ensures name-specific questions and headers collapse to a single canonical key regardless of which player they came from.

## Possible Improvements (given more time)

- **Parallel fetching** with `asyncio` + `aiohttp` and a semaphore-based rate limiter to bring the full crawl time from ~hours down to minutes.
- **Smarter name replacement** using fuzzy matching or NLP named-entity recognition to handle possessives ("Aardsma's ERA"), abbreviations, and middle names.
- **Structured player metadata output** — the current `records` list in memory already tracks which questions came from which player; this could be serialised to a `players.json` debug file.
- **Retry logic** with exponential back-off for transient HTTP errors.
- **CLI flags** (`--no-cache`, `--letters a b c`, `--output path`) to make the script more flexible without code changes.
