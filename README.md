# Multi-Source Web Scraper

A clean, configurable Python scraper that extracts and normalises data from multiple websites — both static HTML and JavaScript-rendered pages.

## Quick Start

```bash
pip install requests beautifulsoup4 pyyaml
python multi_scraper.py --config sources_example.yaml
```

For JS-rendered (dynamic) sites:
```bash
pip install playwright
playwright install chromium
```

## Features

| Feature | Details |
|---------|---------|
| **Static scraping** | `requests` + `BeautifulSoup` for standard HTML |
| **Dynamic scraping** | Playwright headless Chromium for JS-rendered SPAs |
| **Pagination** | Next-link following OR page-parameter incrementing |
| **Rate limiting** | Configurable delay between requests |
| **Retries** | Exponential backoff (configurable max retries) |
| **Deduplication** | Content-hash based — no duplicate records |
| **Output formats** | JSON, CSV, or both (per-source + combined) |
| **Data cleaning** | Whitespace normalisation, empty-string handling |
| **Error handling** | Graceful failures — one bad page won't stop the run |
| **Dry run** | Preview what would be scraped without fetching |

## Configuration

Define sources in YAML or JSON. Each source specifies:

```yaml
sources:
  - name: "My Site"
    url: "https://example.com/page-{n}.html"
    method: static          # or "dynamic" for JS pages
    item_selector: ".item"  # CSS selector for each record
    fields:
      title: "h2.title"              # text content
      link:
        selector: "a"
        attribute: "href"            # extract attribute
      price: "span.price"
    pagination:
      max_pages: 5
      next_selector: "a.next"        # OR use page_param
      page_param: "?page={n}"        # URL parameter pattern
```

## CLI Options

```
--config, -c     Config file path (required)
--output, -o     json | csv | both (default: json)
--output-dir     Output directory (default: ./output)
--dry-run        Preview without fetching
--log-file       Log file path (default: scraper.log)
--log-level      DEBUG | INFO | WARNING | ERROR
```

## Output Structure

```
output/
├── books_to_scrape.json      # Per-source
├── books_to_scrape.csv
├── quotes_to_scrape.json
├── quotes_to_scrape.csv
└── combined.json              # All sources merged
```

## Requirements

- Python 3.8+
- `requests`, `beautifulsoup4`, `pyyaml`
- `playwright` (optional, for dynamic sites only)
