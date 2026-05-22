#!/usr/bin/env python3
"""Create the noteup citation-graph tables in ontario_cases.db."""

import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "ontario_cases.db"


def migrate(db_path: str | Path = DB_PATH) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS case_citations (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            citing_case_id  TEXT    NOT NULL,
            cited_citation  TEXT    NOT NULL,
            cited_normalized TEXT   NOT NULL,
            cited_case_id   TEXT,
            style_of_cause  TEXT    DEFAULT '',
            treatment       TEXT    DEFAULT 'cited',
            context         TEXT    DEFAULT '',
            paragraph_ref   TEXT    DEFAULT '',

            FOREIGN KEY (citing_case_id) REFERENCES cases(id),
            FOREIGN KEY (cited_case_id)  REFERENCES cases(id)
        );

        CREATE INDEX IF NOT EXISTS idx_cc_citing       ON case_citations(citing_case_id);
        CREATE INDEX IF NOT EXISTS idx_cc_cited_norm    ON case_citations(cited_normalized);
        CREATE INDEX IF NOT EXISTS idx_cc_cited_case    ON case_citations(cited_case_id);
        CREATE INDEX IF NOT EXISTS idx_cc_treatment     ON case_citations(treatment);
        CREATE INDEX IF NOT EXISTS idx_cc_cited_citing  ON case_citations(cited_normalized, citing_case_id);

        CREATE TABLE IF NOT EXISTS legislation_citations (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            case_id         TEXT    NOT NULL,
            title           TEXT    NOT NULL,
            normalized      TEXT    NOT NULL,
            consolidated_citation TEXT DEFAULT '',
            chapter         TEXT    DEFAULT '',
            section_ref     TEXT    DEFAULT '',
            context         TEXT    DEFAULT '',

            FOREIGN KEY (case_id) REFERENCES cases(id)
        );

        CREATE INDEX IF NOT EXISTS idx_lc_case_id     ON legislation_citations(case_id);
        CREATE INDEX IF NOT EXISTS idx_lc_normalized   ON legislation_citations(normalized);
        CREATE INDEX IF NOT EXISTS idx_lc_title        ON legislation_citations(title);
        CREATE INDEX IF NOT EXISTS idx_lc_norm_case    ON legislation_citations(normalized, case_id);

        CREATE TABLE IF NOT EXISTS citation_extraction_log (
            case_id         TEXT    PRIMARY KEY,
            extracted_at    TEXT    NOT NULL,
            case_count      INTEGER DEFAULT 0,
            legislation_count INTEGER DEFAULT 0
        );
    """)

    conn.commit()
    conn.close()
    print("Noteup tables created successfully.")


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else DB_PATH
    migrate(path)
