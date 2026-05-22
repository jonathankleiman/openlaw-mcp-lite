#!/usr/bin/env python3
"""
Sync all Canadian case law and legislation from A2AJ's HuggingFace datasets
into the local OpenLaw SQLite database. One command, everything local.

Usage:
    python tools/sync_a2aj.py                        # sync everything
    python tools/sync_a2aj.py --cases-only            # sync cases only
    python tools/sync_a2aj.py --laws-only             # sync laws only
    python tools/sync_a2aj.py --courts SCC,ONCA       # sync specific courts
    python tools/sync_a2aj.py --list                  # list available datasets
    python tools/sync_a2aj.py --extract-citations     # also run citation extraction after sync
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import time
from pathlib import Path

try:
    import pyarrow.parquet as pq
except ImportError:
    print("pyarrow is required. Install with: pip install pyarrow")
    sys.exit(1)

try:
    from huggingface_hub import hf_hub_download
except ImportError:
    print("huggingface_hub is required. Install with: pip install huggingface_hub")
    sys.exit(1)

DB_PATH = Path(__file__).parent.parent / "ontario_cases.db"
MIRROR_DIR = Path(__file__).parent.parent / "a2aj_mirror"

CASES_REPO = "a2aj/canadian-case-law"
LAWS_REPO = "a2aj/canadian-laws"

A2AJ_COURTS = [
    "SCC", "FCA", "FC", "TCC", "CMAC",
    "ONCA", "BCCA", "BCSC",
    "NSCA", "NSSC", "NSPC", "NSFC", "NSSM",
    "CHRT", "RAD", "RPD", "RLLR", "SST",
    "YKCA",
]

A2AJ_LAW_SETS = [
    "LEGISLATION-FED", "REGULATIONS-FED",
    "LEGISLATION-ON", "REGULATIONS-ON",
    "LEGISLATION-BC", "REGULATIONS-BC",
]


def log(msg: str) -> None:
    print(msg, flush=True)


LAWS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS laws (
    id                       TEXT PRIMARY KEY,
    dataset                  TEXT NOT NULL,
    citation_en              TEXT,
    citation_fr              TEXT,
    citation2_en             TEXT,
    citation2_fr             TEXT,
    name_en                  TEXT,
    name_fr                  TEXT,
    document_date_en         TEXT,
    document_date_fr         TEXT,
    source_url_en            TEXT,
    source_url_fr            TEXT,
    unofficial_text_en       TEXT,
    unofficial_text_fr       TEXT,
    unofficial_sections_en   TEXT,
    unofficial_sections_fr   TEXT,
    num_sections_en          INTEGER DEFAULT 0,
    num_sections_fr          INTEGER DEFAULT 0,
    scraped_timestamp_en     TEXT,
    scraped_timestamp_fr     TEXT,
    upstream_license         TEXT DEFAULT 'CanLII Non-Commercial Terms'
);
CREATE INDEX IF NOT EXISTS idx_laws_dataset    ON laws(dataset);
CREATE INDEX IF NOT EXISTS idx_laws_citation   ON laws(citation_en);
CREATE INDEX IF NOT EXISTS idx_laws_name       ON laws(name_en);
"""

CASES_TABLE_SQL = """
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
CREATE INDEX IF NOT EXISTS idx_cases_court    ON cases(court);
CREATE INDEX IF NOT EXISTS idx_cases_citation ON cases(citation_en);
CREATE INDEX IF NOT EXISTS idx_cases_date     ON cases(document_date_en);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(CASES_TABLE_SQL)
    conn.executescript(LAWS_TABLE_SQL)


def download_parquet(repo_id: str, filename: str, mirror_dir: Path) -> str | None:
    """Download a parquet file from HuggingFace, return local path."""
    for pattern in [f"data/{filename}-train.parquet", f"{filename}/train.parquet"]:
        try:
            return hf_hub_download(
                repo_id=repo_id,
                filename=pattern,
                repo_type="dataset",
                local_dir=str(mirror_dir),
                force_download=False,
            )
        except Exception:
            continue
    return None


def col(df: dict, *candidates: str) -> str | None:
    for c in candidates:
        if c in df:
            return c
    return None


def sync_court(court: str, conn: sqlite3.Connection, mirror_dir: Path) -> int:
    log(f"  Syncing {court}...")
    path = download_parquet(CASES_REPO, court, mirror_dir)
    if not path:
        log(f"  SKIP {court}: parquet not found")
        return 0

    table = pq.read_table(path)
    df = table.to_pydict()
    columns = table.column_names

    citation_c = col(df, "citation_en", "citation") or "citation_en"
    name_c = col(df, "name_en", "name") or "name_en"
    date_c = col(df, "document_date_en", "document_date") or "document_date_en"
    url_c = col(df, "url_en", "url") or "url_en"
    text_c = col(df, "unofficial_text_en", "text") or "unofficial_text_en"
    ts_c = col(df, "scraped_timestamp_en")
    lic_c = col(df, "upstream_license")

    n = len(df.get(citation_c, []))
    rows = []
    for i in range(n):
        citation = str(df[citation_c][i] or "") if citation_c in df else ""
        name = str(df[name_c][i] or "") if name_c in df else ""
        date_raw = str(df[date_c][i] or "") if date_c in df else ""
        url = str(df[url_c][i] or "") if url_c in df else ""
        text = str(df[text_c][i] or "") if text_c in df else ""
        ts = str(df[ts_c][i] or "") if ts_c and ts_c in df else ""
        lic = str(df[lic_c][i] or "") if lic_c and lic_c in df else "CanLII Non-Commercial Terms"

        year_m = re.match(r"(\d{4})", citation)
        year = int(year_m.group(1)) if year_m else 0
        stem = re.sub(r"[^a-z0-9]", "", citation.lower())
        row_id = f"a2aj/{court.lower()}/{stem}"

        rows.append((
            row_id, court.lower(), year, stem, citation, name,
            date_raw[:10] if date_raw else "", url, text, ts, lic, None, 1,
        ))

    conn.execute(f"DELETE FROM cases WHERE id LIKE 'a2aj/{court.lower()}/%'")
    conn.executemany(
        """INSERT OR REPLACE INTO cases
           (id, court, year, stem, citation_en, name_en, document_date_en,
            url_en, unofficial_text_en, scraped_timestamp_en, upstream_license, pdf_path, processed)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    log(f"  {court}: {n:,} cases")
    return n


def sync_law_set(law_set: str, conn: sqlite3.Connection, mirror_dir: Path) -> int:
    log(f"  Syncing {law_set}...")
    path = download_parquet(LAWS_REPO, law_set, mirror_dir)
    if not path:
        log(f"  SKIP {law_set}: parquet not found")
        return 0

    table = pq.read_table(path)
    df = table.to_pydict()
    columns = table.column_names
    n = len(df.get("citation_en", df.get("citation", [])))

    def get(column: str, i: int) -> str:
        if column in df:
            val = df[column][i]
            return str(val) if val is not None else ""
        return ""

    def get_int(column: str, i: int) -> int:
        if column in df:
            val = df[column][i]
            return int(val) if val is not None else 0
        return 0

    rows = []
    for i in range(n):
        citation = get("citation_en", i) or get("citation", i)
        stem = re.sub(r"[^a-z0-9]", "", citation.lower())
        row_id = f"a2aj/{law_set.lower()}/{stem}"

        rows.append((
            row_id,
            law_set,
            get("citation_en", i),
            get("citation_fr", i),
            get("citation2_en", i),
            get("citation2_fr", i),
            get("name_en", i) or get("name", i),
            get("name_fr", i),
            get("document_date_en", i)[:10] if get("document_date_en", i) else "",
            get("document_date_fr", i)[:10] if get("document_date_fr", i) else "",
            get("source_url_en", i) or get("url_en", i),
            get("source_url_fr", i) or get("url_fr", i),
            get("unofficial_text_en", i) or get("text", i),
            get("unofficial_text_fr", i),
            get("unofficial_sections_en", i),
            get("unofficial_sections_fr", i),
            get_int("num_sections_en", i),
            get_int("num_sections_fr", i),
            get("scraped_timestamp_en", i),
            get("scraped_timestamp_fr", i),
            get("upstream_license", i) or "CanLII Non-Commercial Terms",
        ))

    conn.execute(f"DELETE FROM laws WHERE dataset = ?", (law_set,))
    conn.executemany(
        """INSERT OR REPLACE INTO laws
           (id, dataset, citation_en, citation_fr, citation2_en, citation2_fr,
            name_en, name_fr, document_date_en, document_date_fr,
            source_url_en, source_url_fr,
            unofficial_text_en, unofficial_text_fr,
            unofficial_sections_en, unofficial_sections_fr,
            num_sections_en, num_sections_fr,
            scraped_timestamp_en, scraped_timestamp_fr, upstream_license)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    log(f"  {law_set}: {n:,} laws")
    return n


def rebuild_fts(conn: sqlite3.Connection) -> None:
    log("Rebuilding FTS indexes...")
    t0 = time.time()

    # Cases FTS — covers all cases (local Ontario + synced A2AJ)
    try:
        conn.execute("INSERT INTO cases_fts(cases_fts) VALUES('rebuild')")
    except sqlite3.OperationalError:
        conn.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS cases_fts
            USING fts5(citation_en, name_en, unofficial_text_en,
                       content=cases, content_rowid=rowid);
            INSERT INTO cases_fts(cases_fts) VALUES('rebuild');
        """)
    log(f"  cases_fts rebuilt in {time.time() - t0:.0f}s")

    # Laws FTS
    t1 = time.time()
    conn.executescript("""
        CREATE VIRTUAL TABLE IF NOT EXISTS laws_fts
        USING fts5(citation_en, name_en, unofficial_text_en,
                   content=laws, content_rowid=rowid);
        INSERT INTO laws_fts(laws_fts) VALUES('rebuild');
    """)
    log(f"  laws_fts rebuilt in {time.time() - t1:.0f}s")
    conn.commit()


def main() -> int:
    p = argparse.ArgumentParser(
        description="Sync A2AJ data into OpenLaw. One command, everything local.",
        epilog="Run without arguments to sync all cases and laws from HuggingFace.",
    )
    p.add_argument("--db", type=Path, default=DB_PATH, help="Path to SQLite database")
    p.add_argument("--mirror-dir", type=Path, default=MIRROR_DIR, help="Local cache for parquet files")
    p.add_argument("--courts", default="", help="Comma-separated court codes (default: all)")
    p.add_argument("--law-sets", default="", help="Comma-separated law set names (default: all)")
    p.add_argument("--cases-only", action="store_true", help="Sync cases only, skip laws")
    p.add_argument("--laws-only", action="store_true", help="Sync laws only, skip cases")
    p.add_argument("--no-fts", action="store_true", help="Skip FTS index rebuild")
    p.add_argument("--extract-citations", action="store_true", help="Run citation extraction after sync")
    p.add_argument("--list", action="store_true", help="List available datasets and exit")
    args = p.parse_args()

    if args.list:
        log("Available case law courts:")
        for c in A2AJ_COURTS:
            log(f"  {c}")
        log("\nAvailable law sets:")
        for s in A2AJ_LAW_SETS:
            log(f"  {s}")
        return 0

    args.mirror_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(args.db))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    ensure_schema(conn)

    start = time.time()
    total_cases = 0
    total_laws = 0

    if not args.laws_only:
        courts = [c.strip().upper() for c in args.courts.split(",") if c.strip()] if args.courts else A2AJ_COURTS
        log(f"Syncing {len(courts)} courts from {CASES_REPO}...")
        for court in courts:
            total_cases += sync_court(court, conn, args.mirror_dir)
        log(f"Cases: {total_cases:,} synced")

    if not args.cases_only:
        law_sets = [s.strip().upper() for s in args.law_sets.split(",") if s.strip()] if args.law_sets else A2AJ_LAW_SETS
        log(f"\nSyncing {len(law_sets)} law sets from {LAWS_REPO}...")
        for law_set in law_sets:
            total_laws += sync_law_set(law_set, conn, args.mirror_dir)
        log(f"Laws: {total_laws:,} synced")

    if not args.no_fts:
        rebuild_fts(conn)

    elapsed = time.time() - start
    log(f"\nDone: {total_cases:,} cases + {total_laws:,} laws in {elapsed:.0f}s")

    conn.close()

    if args.extract_citations:
        log("\nRunning citation extraction...")
        import subprocess
        subprocess.run(
            [sys.executable, str(Path(__file__).parent / "extract_citations.py"),
             "--db", str(args.db), "--batch-size", "2000"],
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
