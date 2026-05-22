#!/usr/bin/env python3
"""
Convert scraped CanLII PDFs + HTML index files into a structured SQLite database
with FTS5 full-text search, matching A2AJ's schema.

Usage:
    python convert_to_structured.py --pdf-dir ~/Downloads/canlii_pdfs --html-dir ~/Downloads
    python convert_to_structured.py --resume          # skip already-processed rows
    python convert_to_structured.py --courts onsc,oncj --years 2020-2024
"""

from __future__ import annotations

import argparse
import html.parser
import re
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import fitz  # PyMuPDF


# --- HTML Index Parser ---

INPUT_RE = re.compile(r"^canlii_([a-z]+)_(\d{4})_loaded\.html$")
CITATION_SLUG_RE = re.compile(r"^(\d{4})([a-z]+)(\d+)$")

COURT_DISPLAY = {
    "onsc": "ON SC",
    "oncj": "ON CJ",
    "onscdc": "ON SC DC",
    "onscsm": "ON SC SM",
    "onipc": "ON IPC",
    "onhrt": "ON HRT",
}


class IndexHTMLParser(html.parser.HTMLParser):
    """Parse CanLII year-listing HTML to extract date, name, href, and citation."""

    def __init__(self):
        super().__init__()
        self.entries: list[dict] = []
        self._in_date_td = False
        self._in_link = False
        self._current_date = ""
        self._current_href = ""
        self._current_name_parts: list[str] = []
        self._trailing_parts: list[str] = []
        self._capture_trailing = False

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        if tag == "td" and "decisionDate" in attr_dict.get("class", ""):
            self._in_date_td = True
        elif tag == "a" and self._current_date:
            href = attr_dict.get("href", "")
            if "/doc/" in href:
                self._in_link = True
                self._current_href = urljoin("https://www.canlii.org/", href)
                self._current_name_parts = []

    def handle_data(self, data):
        if self._in_date_td:
            self._current_date = data.strip()
        elif self._in_link:
            self._current_name_parts.append(data)
        elif self._capture_trailing:
            self._trailing_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self._in_date_td:
            self._in_date_td = False
        elif tag == "a" and self._in_link:
            self._in_link = False
            self._capture_trailing = True
            self._trailing_parts = []
        elif tag == "td" and self._capture_trailing:
            self._capture_trailing = False
            if self._current_href:
                name = " ".join("".join(self._current_name_parts).split())
                trailing = " ".join("".join(self._trailing_parts).split()).strip(", ")
                slug = urlparse(self._current_href).path.rstrip("/").split("/")[-1].replace(".html", "")
                self.entries.append({
                    "date": self._current_date,
                    "name": name,
                    "citation_display": trailing,
                    "href": self._current_href,
                    "slug": slug,
                })
            self._current_href = ""
            self._current_date = ""


def parse_html_index(html_path: Path) -> dict[str, dict]:
    """Parse one canlii_*_loaded.html file. Returns {slug: {date, name, citation_display, href}}."""
    parser = IndexHTMLParser()
    parser.feed(html_path.read_text(encoding="utf-8", errors="replace"))
    return {e["slug"]: e for e in parser.entries}


def derive_citation(slug: str, court: str) -> str:
    """Derive neutral citation from URL slug. e.g. '2024onsc7382' -> '2024 ONSC 7382'."""
    m = CITATION_SLUG_RE.match(slug)
    if m:
        year, court_code, num = m.groups()
        if court_code == "canlii":
            display = COURT_DISPLAY.get(court, court.upper())
            return f"{year} CanLII {num} ({display})"
        return f"{year} {court_code.upper()} {num}"
    return slug


def reconstruct_url(court: str, year: int, slug: str) -> str:
    return f"https://www.canlii.org/en/on/{court}/doc/{year}/{slug}/{slug}.html"


# --- PDF Text Extraction ---

def extract_text_fitz(pdf_path: Path) -> str:
    """Extract text from PDF using PyMuPDF. Fast and reliable."""
    try:
        doc = fitz.open(str(pdf_path))
        text_parts = []
        for page in doc:
            text_parts.append(page.get_text())
        doc.close()
        return "\n".join(text_parts).strip()
    except Exception as e:
        return f"[EXTRACTION_ERROR: {e}]"


# --- SQLite Schema ---

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cases (
    id                   TEXT PRIMARY KEY,
    court                TEXT NOT NULL,
    year                 INTEGER NOT NULL,
    stem                 TEXT NOT NULL,
    citation_en          TEXT,
    name_en              TEXT,
    document_date_en     TEXT,
    url_en               TEXT,
    unofficial_text_en   TEXT,
    scraped_timestamp_en TEXT,
    upstream_license     TEXT DEFAULT 'CanLII Non-Commercial Terms',
    pdf_path             TEXT,
    processed            INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_cases_court ON cases(court);
CREATE INDEX IF NOT EXISTS idx_cases_citation ON cases(citation_en);
CREATE INDEX IF NOT EXISTS idx_cases_date ON cases(document_date_en);
"""

FTS_SCHEMA_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS cases_fts USING fts5(
    citation_en,
    name_en,
    unofficial_text_en,
    content=cases,
    content_rowid=rowid
);
"""


def init_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-64000")  # 64MB cache
    conn.executescript(SCHEMA_SQL)
    conn.executescript(FTS_SCHEMA_SQL)
    conn.commit()
    return conn


# --- Main Conversion ---

def find_html_files(html_dir: Path, court_filter: set[str] | None, year_filter: set[int] | None) -> list[tuple[str, int, Path]]:
    found = []
    for path in html_dir.iterdir():
        m = INPUT_RE.match(path.name)
        if not m or not path.is_file():
            continue
        court = m.group(1)
        year = int(m.group(2))
        if court_filter and court not in court_filter:
            continue
        if year_filter and year not in year_filter:
            continue
        found.append((court, year, path))
    return sorted(found, key=lambda x: (x[0], -x[1]))


def find_pdfs(pdf_dir: Path, court_filter: set[str] | None, year_filter: set[int] | None) -> list[tuple[str, int, Path]]:
    """Walk court/year/ directories and yield (court, year, pdf_path)."""
    results = []
    courts = sorted(d.name for d in pdf_dir.iterdir() if d.is_dir() and d.name in {"onsc", "oncj", "onscdc", "onscsm", "onipc", "onhrt"})
    for court in courts:
        if court_filter and court not in court_filter:
            continue
        court_dir = pdf_dir / court
        for year_dir in sorted(court_dir.iterdir(), reverse=True):
            if not year_dir.is_dir():
                continue
            try:
                year = int(year_dir.name)
            except ValueError:
                continue
            if year_filter and year not in year_filter:
                continue
            for pdf in sorted(year_dir.glob("*.pdf")):
                if pdf.stat().st_size > 500:
                    results.append((court, year, pdf))
    return results


def parse_years(value: str) -> set[int] | None:
    if not value:
        return None
    years: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
            step = 1 if start <= end else -1
            years.update(range(start, end + step, step))
        else:
            years.add(int(part))
    return years


def log(msg: str) -> None:
    print(msg, flush=True)


def process_one_pdf(court: str, year: int, pdf_path: Path, index: dict[str, dict]) -> dict | None:
    """Extract text from one PDF and return a row dict."""
    stem = pdf_path.stem
    row_id = f"{court}/{year}/{stem}"

    text = extract_text_fitz(pdf_path)

    meta = index.get(stem, {})
    date = meta.get("date", "")
    name = meta.get("name", "")
    citation_display = meta.get("citation_display", "")

    if not citation_display:
        citation_display = derive_citation(stem, court)
    if not name and text and not text.startswith("[EXTRACTION_ERROR"):
        first_lines = text[:500]
        m = re.search(r"(?:BETWEEN|CITATION).*?\n\s*(.+?)(?:\n|$)", first_lines)
        if m:
            name = m.group(1).strip()

    url = reconstruct_url(court, year, stem)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    return {
        "id": row_id,
        "court": court,
        "year": year,
        "stem": stem,
        "citation_en": citation_display,
        "name_en": name,
        "document_date_en": date,
        "url_en": url,
        "unofficial_text_en": text,
        "scraped_timestamp_en": now,
        "pdf_path": str(pdf_path),
        "processed": 1,
    }


def main() -> int:
    p = argparse.ArgumentParser(description="Convert CanLII PDFs to structured SQLite")
    p.add_argument("--pdf-dir", type=Path, default=Path.home() / "Downloads" / "canlii_pdfs")
    p.add_argument("--html-dir", type=Path, default=Path.home() / "Downloads")
    p.add_argument("--db", type=Path, default=Path.home() / "Downloads" / "canlii_pdfs" / "ontario_cases.db")
    p.add_argument("--courts", default="")
    p.add_argument("--years", default="")
    p.add_argument("--workers", type=int, default=50)
    p.add_argument("--batch-size", type=int, default=500)
    p.add_argument("--resume", action="store_true", help="Skip already-processed rows")
    p.add_argument("--skip-fts-rebuild", action="store_true")
    args = p.parse_args()

    court_filter = {c.strip() for c in args.courts.split(",") if c.strip()} or None
    year_filter = parse_years(args.years)

    # Phase 1: Build HTML index
    log("Phase 1: Parsing HTML index files...")
    html_files = find_html_files(args.html_dir, court_filter, year_filter)
    log(f"  Found {len(html_files)} HTML index files")

    full_index: dict[str, dict] = {}
    for court, year, path in html_files:
        entries = parse_html_index(path)
        full_index.update(entries)
        log(f"  {court} {year}: {len(entries)} entries")
    log(f"  Total index entries: {len(full_index)}")

    # Phase 2: Init DB
    log(f"\nPhase 2: Initializing database at {args.db}")
    conn = init_db(args.db)

    existing: set[str] = set()
    if args.resume:
        cursor = conn.execute("SELECT id FROM cases WHERE processed = 1")
        existing = {row[0] for row in cursor}
        log(f"  Resume mode: {len(existing)} already processed")

    # Phase 3: Find all PDFs
    log("\nPhase 3: Scanning PDFs...")
    all_pdfs = find_pdfs(args.pdf_dir, court_filter, year_filter)
    log(f"  Found {len(all_pdfs)} PDFs")

    if args.resume:
        all_pdfs = [(c, y, p) for c, y, p in all_pdfs if f"{c}/{y}/{p.stem}" not in existing]
        log(f"  After resume filter: {len(all_pdfs)} remaining")

    if not all_pdfs:
        log("Nothing to process!")
        conn.close()
        return 0

    # Phase 4: Extract and insert
    log(f"\nPhase 4: Extracting text from {len(all_pdfs)} PDFs with {args.workers} workers...")
    start = time.time()
    done = 0
    failed = 0
    batch: list[dict] = []

    insert_sql = """
        INSERT OR REPLACE INTO cases
            (id, court, year, stem, citation_en, name_en, document_date_en,
             url_en, unofficial_text_en, scraped_timestamp_en, pdf_path, processed)
        VALUES
            (:id, :court, :year, :stem, :citation_en, :name_en, :document_date_en,
             :url_en, :unofficial_text_en, :scraped_timestamp_en, :pdf_path, :processed)
    """

    def flush_batch():
        nonlocal batch
        if not batch:
            return
        conn.execute("BEGIN")
        conn.executemany(insert_sql, batch)
        conn.commit()
        batch = []

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(process_one_pdf, court, year, pdf, full_index): (court, year, pdf)
            for court, year, pdf in all_pdfs
        }

        for future in as_completed(futures):
            court, year, pdf = futures[future]
            try:
                row = future.result()
                if row:
                    batch.append(row)
                    done += 1
                else:
                    failed += 1
            except Exception as e:
                log(f"  ERROR {court}/{year}/{pdf.name}: {e}")
                failed += 1

            if len(batch) >= args.batch_size:
                flush_batch()

            if done % 5000 == 0 and done > 0:
                elapsed = time.time() - start
                rate = done / elapsed
                remaining = (len(all_pdfs) - done - failed) / rate if rate > 0 else 0
                log(f"  [{done}/{len(all_pdfs)}] {rate:.0f}/s | ETA {remaining/60:.1f}m")

    flush_batch()

    elapsed = time.time() - start
    log(f"\n  Extraction complete: {done} succeeded, {failed} failed in {elapsed:.0f}s ({done/elapsed:.0f}/s)")

    # Phase 5: Rebuild FTS index
    if not args.skip_fts_rebuild:
        log("\nPhase 5: Rebuilding FTS index (this may take a few minutes)...")
        fts_start = time.time()
        conn.execute("INSERT INTO cases_fts(cases_fts) VALUES('rebuild')")
        conn.commit()
        log(f"  FTS rebuild done in {time.time() - fts_start:.0f}s")
    else:
        log("\nPhase 5: Skipping FTS rebuild (use --skip-fts-rebuild=false to rebuild)")

    # Stats
    row = conn.execute("SELECT COUNT(*) FROM cases WHERE processed = 1").fetchone()
    log(f"\nDatabase: {row[0]} total cases")
    for court_row in conn.execute(
        "SELECT court, COUNT(*), MIN(document_date_en), MAX(document_date_en) FROM cases WHERE processed=1 GROUP BY court ORDER BY court"
    ):
        log(f"  {court_row[0]}: {court_row[1]} cases ({court_row[2]} to {court_row[3]})")

    db_size = args.db.stat().st_size / (1024 * 1024)
    log(f"\nDatabase size: {db_size:.1f} MB")
    log(f"Output: {args.db}")

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
