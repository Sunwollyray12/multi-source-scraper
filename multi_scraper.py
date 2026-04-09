#!/usr/bin/env python3
"""
multi_scraper.py — Multi-Source Web Scraper
===========================================
Scrapes data from multiple websites (static + dynamic), normalises
output to JSON/CSV, handles pagination, retries, deduplication,
and rate limiting.

Usage:
    python multi_scraper.py --config sources.yaml
    python multi_scraper.py --config sources.yaml --output csv
    python multi_scraper.py --config sources.yaml --dry-run

Requirements:
    pip install requests beautifulsoup4 playwright pyyaml
    playwright install chromium

Author: Sunwollyray12
"""

import os
import re
import csv
import json
import time
import hashlib
import logging
import argparse
from pathlib import Path
from datetime import datetime
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# Optional: Playwright for JS-rendered pages
try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False

# Optional: YAML config support
try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False


# ── Logging ──────────────────────────────────────────────────────────────────

def setup_logging(log_file: str = "scraper.log", level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger("multi_scraper")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    logger.addHandler(ch)
    return logger


# ── Config ───────────────────────────────────────────────────────────────────

def load_config(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Config not found: {path}")
    text = p.read_text(encoding="utf-8")
    if p.suffix in (".yaml", ".yml"):
        if not HAS_YAML:
            raise ImportError("PyYAML required: pip install pyyaml")
        return yaml.safe_load(text)
    return json.loads(text)


# ── HTTP Session with Retries ────────────────────────────────────────────────

class ResilientSession:
    """Requests session with automatic retries, rate limiting, and headers."""

    def __init__(self, max_retries: int = 3, delay: float = 1.0, timeout: int = 30):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        })
        self.max_retries = max_retries
        self.delay = delay
        self.timeout = timeout
        self._last_request = 0

    def get(self, url: str, **kwargs) -> requests.Response:
        # Rate limiting
        elapsed = time.time() - self._last_request
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)

        kwargs.setdefault("timeout", self.timeout)

        for attempt in range(1, self.max_retries + 1):
            try:
                self._last_request = time.time()
                resp = self.session.get(url, **kwargs)
                resp.raise_for_status()
                return resp
            except requests.RequestException as e:
                if attempt == self.max_retries:
                    raise
                wait = self.delay * (2 ** (attempt - 1))  # Exponential backoff
                logging.getLogger("multi_scraper").warning(
                    f"Retry {attempt}/{self.max_retries} for {url}: {e} (waiting {wait:.1f}s)"
                )
                time.sleep(wait)


# ── Playwright Fetcher (dynamic/JS pages) ────────────────────────────────────

class PlaywrightFetcher:
    """Fetch JS-rendered pages using Playwright headless browser."""

    def __init__(self):
        if not HAS_PLAYWRIGHT:
            raise ImportError("Playwright required: pip install playwright && playwright install chromium")
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        self.context = self.browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )

    def get_html(self, url: str, wait_selector: str = None, wait_ms: int = 3000) -> str:
        page = self.context.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=30000)
            if wait_selector:
                page.wait_for_selector(wait_selector, timeout=10000)
            else:
                page.wait_for_timeout(wait_ms)
            return page.content()
        finally:
            page.close()

    def close(self):
        self.browser.close()
        self.pw.stop()


# ── Deduplication ────────────────────────────────────────────────────────────

class Deduplicator:
    """Track seen records by content hash to prevent duplicates."""

    def __init__(self):
        self.seen: set = set()

    def is_duplicate(self, record: dict) -> bool:
        key = hashlib.md5(json.dumps(record, sort_keys=True).encode()).hexdigest()
        if key in self.seen:
            return True
        self.seen.add(key)
        return False

    @property
    def total_seen(self) -> int:
        return len(self.seen)


# ── Extractors ───────────────────────────────────────────────────────────────

def extract_with_selectors(soup: BeautifulSoup, selectors: dict) -> dict:
    """Extract fields from a BeautifulSoup object using CSS selectors."""
    record = {}
    for field_name, selector_info in selectors.items():
        if isinstance(selector_info, str):
            selector = selector_info
            attribute = None
        else:
            selector = selector_info.get("selector", "")
            attribute = selector_info.get("attribute")

        el = soup.select_one(selector)
        if el:
            if attribute:
                record[field_name] = el.get(attribute, "").strip()
            else:
                record[field_name] = el.get_text(strip=True)
        else:
            record[field_name] = None
    return record


def clean_record(record: dict) -> dict:
    """Basic data cleaning: strip whitespace, normalise empty strings."""
    cleaned = {}
    for k, v in record.items():
        if isinstance(v, str):
            v = re.sub(r"\s+", " ", v).strip()
            if not v:
                v = None
        cleaned[k] = v
    return cleaned


# ── Scraper Engine ───────────────────────────────────────────────────────────

def scrape_source(source: dict, session: ResilientSession,
                  pw_fetcher: PlaywrightFetcher = None,
                  dedup: Deduplicator = None,
                  logger: logging.Logger = None,
                  dry: bool = False) -> list[dict]:
    """Scrape a single source defined in the config."""
    name = source.get("name", "unnamed")
    base_url = source["url"]
    method = source.get("method", "static")  # static or dynamic
    item_selector = source["item_selector"]
    fields = source["fields"]
    pagination = source.get("pagination", {})
    max_pages = pagination.get("max_pages", 1)
    next_selector = pagination.get("next_selector")
    page_param = pagination.get("page_param")  # e.g. "?page={n}"

    all_records = []
    current_url = base_url

    for page_num in range(1, max_pages + 1):
        if page_param and page_num > 1:
            current_url = base_url + page_param.format(n=page_num)

        logger.info(f"[{name}] Page {page_num}/{max_pages}: {current_url}")

        if dry:
            logger.info(f"[{name}] DRY RUN — skipping fetch")
            break

        # Fetch HTML
        try:
            if method == "dynamic" and pw_fetcher:
                wait_sel = source.get("wait_selector")
                html = pw_fetcher.get_html(current_url, wait_selector=wait_sel)
            else:
                resp = session.get(current_url)
                html = resp.text
        except Exception as e:
            logger.error(f"[{name}] Failed to fetch page {page_num}: {e}")
            break

        soup = BeautifulSoup(html, "html.parser")
        items = soup.select(item_selector)
        logger.info(f"[{name}] Found {len(items)} items on page {page_num}")

        if not items:
            break

        for item in items:
            record = extract_with_selectors(item, fields)
            record = clean_record(record)
            record["_source"] = name
            record["_scraped_at"] = datetime.now().isoformat()

            if dedup and dedup.is_duplicate(record):
                continue

            all_records.append(record)

        # Pagination via next link
        if next_selector and page_num < max_pages:
            next_el = soup.select_one(next_selector)
            if next_el and next_el.get("href"):
                current_url = urljoin(base_url, next_el["href"])
            else:
                logger.info(f"[{name}] No next page found — stopping")
                break

    logger.info(f"[{name}] Total records: {len(all_records)}")
    return all_records


# ── Output Writers ───────────────────────────────────────────────────────────

def write_json(records: list[dict], path: str):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)


def write_csv(records: list[dict], path: str):
    if not records:
        return
    fieldnames = list(records[0].keys())
    # Ensure all keys are captured
    for r in records:
        for k in r:
            if k not in fieldnames:
                fieldnames.append(k)

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Multi-Source Web Scraper")
    parser.add_argument("--config", "-c", required=True, help="Config file (JSON/YAML)")
    parser.add_argument("--output", "-o", default="json", choices=["json", "csv", "both"],
                        help="Output format (default: json)")
    parser.add_argument("--output-dir", default="output", help="Output directory")
    parser.add_argument("--dry-run", action="store_true", help="Preview without scraping")
    parser.add_argument("--log-file", default="scraper.log")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logger = setup_logging(args.log_file, args.log_level)
    config = load_config(args.config)

    sources = config.get("sources", [])
    if not sources:
        logger.error("No sources defined in config")
        return

    # Setup
    session = ResilientSession(
        max_retries=config.get("max_retries", 3),
        delay=config.get("rate_limit_seconds", 1.0),
    )
    dedup = Deduplicator()
    pw_fetcher = None
    needs_dynamic = any(s.get("method") == "dynamic" for s in sources)

    if needs_dynamic and HAS_PLAYWRIGHT:
        logger.info("Initialising Playwright for dynamic pages...")
        pw_fetcher = PlaywrightFetcher()

    # Output directory
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Scrape each source
    all_records = []
    summary = []

    for source in sources:
        name = source.get("name", "unnamed")
        logger.info(f"{'='*60}")
        logger.info(f"Scraping: {name}")
        logger.info(f"{'='*60}")

        records = scrape_source(source, session, pw_fetcher, dedup, logger, args.dry_run)
        all_records.extend(records)
        summary.append({"source": name, "records": len(records)})

        # Per-source output
        if records and not args.dry_run:
            safe_name = re.sub(r"[^\w]", "_", name.lower())
            if args.output in ("json", "both"):
                write_json(records, str(out_dir / f"{safe_name}.json"))
            if args.output in ("csv", "both"):
                write_csv(records, str(out_dir / f"{safe_name}.csv"))

    # Combined output
    if all_records and not args.dry_run:
        if args.output in ("json", "both"):
            write_json(all_records, str(out_dir / "combined.json"))
        if args.output in ("csv", "both"):
            write_csv(all_records, str(out_dir / "combined.csv"))

    # Cleanup
    if pw_fetcher:
        pw_fetcher.close()

    # Summary
    logger.info(f"\n{'='*60}")
    logger.info("SCRAPING COMPLETE")
    logger.info(f"{'='*60}")
    for s in summary:
        logger.info(f"  {s['source']}: {s['records']} records")
    logger.info(f"  Total: {len(all_records)} records ({dedup.total_seen} unique)")
    logger.info(f"  Output: {out_dir}/")


if __name__ == "__main__":
    main()
