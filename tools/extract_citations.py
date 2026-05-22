#!/usr/bin/env python3
"""Batch-extract case and legislation citations from all decisions.

Populates the case_citations and legislation_citations tables.
Resumable: skips cases already in citation_extraction_log.

Usage:
    python tools/extract_citations.py [--db PATH] [--batch-size N] [--court COURT] [--limit N]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from openlaw_mcp.citations import (
    CaseCitation,
    LegislationCitation,
    extract_case_citations,
    extract_legislation_citations,
    normalize_citation_for_lookup,
)

DB_PATH = Path(__file__).parent.parent / "ontario_cases.db"


def build_citation_lookup(conn: sqlite3.Connection) -> dict[str, str]:
    """Build an in-memory lookup from normalized citation -> case id.

    Much faster than per-citation LIKE queries against 143K rows.
    """
    print("Building citation lookup index...", end=" ", flush=True)
    t0 = time.time()
    lookup: dict[str, str] = {}

    rows = conn.execute(
        "SELECT id, citation_en, stem FROM cases WHERE processed = 1"
    ).fetchall()

    for row in rows:
        case_id = row["id"]
        citation = row["citation_en"] or ""
        stem = row["stem"] or ""

        # Normalized citation key
        if citation:
            norm = normalize_citation_for_lookup(citation)
            lookup[norm] = case_id
            # Also without (CanLII)
            bare = norm.replace(" (CANLII)", "").strip()
            if bare != norm:
                lookup[bare] = case_id

        # Stem key (e.g. "2024onsc7382")
        if stem:
            lookup[stem.lower().replace(" ", "")] = case_id

    print(f"{len(lookup):,} keys in {time.time() - t0:.1f}s")
    return lookup


def resolve_cited_case_id(lookup: dict[str, str], normalized: str) -> str | None:
    """O(1) lookup instead of O(n) LIKE scan."""
    norm = normalize_citation_for_lookup(normalized)
    if norm in lookup:
        return lookup[norm]

    bare = norm.replace(" (CANLII)", "").strip()
    if bare in lookup:
        return lookup[bare]

    stem = normalized.lower().replace(" ", "")
    return lookup.get(stem)


def process_case(
    conn: sqlite3.Connection,
    lookup: dict[str, str],
    case_id: str,
    citation_en: str | None,
    text: str | None,
) -> tuple[int, int]:
    """Extract and insert citations for one case. Returns (case_count, leg_count)."""
    case_cites = extract_case_citations(text, source_citation=citation_en)
    leg_cites = extract_legislation_citations(text)

    for ct in case_cites:
        cite = ct.citation
        assert isinstance(cite, CaseCitation)
        cited_case_id = resolve_cited_case_id(lookup, cite.normalized)
        conn.execute(
            """INSERT INTO case_citations
               (citing_case_id, cited_citation, cited_normalized, cited_case_id,
                style_of_cause, treatment, context, paragraph_ref)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                case_id,
                cite.raw,
                cite.normalized,
                cited_case_id,
                cite.style_of_cause,
                ct.treatment,
                ct.context[:1000],
                cite.paragraph_ref,
            ),
        )

    for ct in leg_cites:
        cite = ct.citation
        assert isinstance(cite, LegislationCitation)
        conn.execute(
            """INSERT INTO legislation_citations
               (case_id, title, normalized, consolidated_citation,
                chapter, section_ref, context)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                case_id,
                cite.title,
                cite.normalized,
                cite.consolidated_citation,
                cite.chapter,
                cite.section_ref,
                ct.context[:1000],
            ),
        )

    conn.execute(
        """INSERT OR REPLACE INTO citation_extraction_log
           (case_id, extracted_at, case_count, legislation_count)
           VALUES (?, ?, ?, ?)""",
        (case_id, datetime.now(timezone.utc).isoformat(), len(case_cites), len(leg_cites)),
    )

    return len(case_cites), len(leg_cites)


def main():
    parser = argparse.ArgumentParser(description="Batch-extract citations from decisions.")
    parser.add_argument("--db", default=str(DB_PATH), help="Path to SQLite database")
    parser.add_argument("--batch-size", type=int, default=1000, help="Commit every N cases")
    parser.add_argument("--court", default="", help="Filter to a specific court code (e.g. onsc)")
    parser.add_argument("--limit", type=int, default=0, help="Max cases to process (0 = all)")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-512000")  # 512MB cache

    # Build in-memory lookup for O(1) citation resolution
    lookup = build_citation_lookup(conn)

    # Count total work
    court_filter = ""
    params: list = []
    if args.court:
        court_filter = "AND c.court = ?"
        params.append(args.court.lower())

    total = conn.execute(
        f"""SELECT COUNT(*) FROM cases c
            WHERE c.processed = 1 {court_filter}
              AND c.id NOT IN (SELECT case_id FROM citation_extraction_log)""",
        params,
    ).fetchone()[0]

    if total == 0:
        print("All cases already processed.")
        return

    limit_clause = f"LIMIT {args.limit}" if args.limit else ""
    print(f"Processing {min(total, args.limit) if args.limit else total} of {total} remaining cases...")

    cursor = conn.execute(
        f"""SELECT c.id, c.citation_en, c.unofficial_text_en
            FROM cases c
            WHERE c.processed = 1 {court_filter}
              AND c.id NOT IN (SELECT case_id FROM citation_extraction_log)
            ORDER BY c.document_date_en DESC
            {limit_clause}""",
        params,
    )

    processed = 0
    total_case_cites = 0
    total_leg_cites = 0
    t0 = time.time()
    batch_start = time.time()

    for row in cursor:
        case_count, leg_count = process_case(
            conn, lookup, row["id"], row["citation_en"], row["unofficial_text_en"]
        )
        total_case_cites += case_count
        total_leg_cites += leg_count
        processed += 1

        if processed % args.batch_size == 0:
            conn.commit()
            elapsed = time.time() - t0
            batch_elapsed = time.time() - batch_start
            rate = processed / elapsed if elapsed > 0 else 0
            remaining = (total - processed) / rate if rate > 0 else 0
            print(
                f"  {processed:,}/{total:,} | "
                f"{total_case_cites:,} case cites, {total_leg_cites:,} leg cites | "
                f"{rate:.0f} cases/sec | "
                f"batch {batch_elapsed:.1f}s | "
                f"ETA {remaining / 60:.0f}m"
            )
            batch_start = time.time()

    conn.commit()
    elapsed = time.time() - t0
    print(
        f"\nDone: {processed:,} cases in {elapsed:.0f}s "
        f"({total_case_cites:,} case citations, {total_leg_cites:,} legislation citations)"
    )
    conn.close()


if __name__ == "__main__":
    main()
