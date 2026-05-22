"""SQLite FTS5 interface for local court decisions (Ontario trial courts)."""

from __future__ import annotations

import re
import sqlite3
import threading
from pathlib import Path

from . import judicial_analytics
from .citations import (
    assess_good_law,
    build_citation_search_variants,
    build_legislation_search_variants,
    normalize_citation_for_lookup,
)

_local = threading.local()
_db_path: str = ""


def configure(db_path: str | Path) -> None:
    global _db_path
    _db_path = str(db_path)


def _conn() -> sqlite3.Connection:
    if not hasattr(_local, "conn") or _local.conn is None:
        _local.conn = sqlite3.connect(_db_path)
        _local.conn.row_factory = sqlite3.Row
        _local.conn.execute("PRAGMA query_only=ON")
    return _local.conn


def current_onsc_justices(role: str = "", region: str = "", query: str = "") -> list[dict]:
    return judicial_analytics.list_justices(_conn(), role=role, region=region, query=query)


def judicial_analytics_status() -> dict:
    return judicial_analytics.judicial_analytics_status(_conn())


def judge_cases(
    justice: str,
    query: str = "",
    size: int = 20,
    start_date: str = judicial_analytics.DEFAULT_START_DATE,
    end_date: str | None = None,
    sort_results: str = "newest_first",
) -> dict:
    return judicial_analytics.judge_cases(
        _conn(),
        justice=justice,
        query=query,
        size=size,
        start_date=start_date,
        end_date=end_date,
        sort_results=sort_results,
    )


def judge_style_packet(justice: str, area_of_law: str = "", size: int = 50) -> dict:
    return judicial_analytics.judge_style_packet(
        _conn(),
        justice=justice,
        area_of_law=area_of_law,
        size=size,
    )


def judge_argument_history(justice: str, legal_argument: str, size: int = 20) -> dict:
    return judicial_analytics.argument_history(
        _conn(),
        justice=justice,
        legal_argument=legal_argument,
        size=size,
    )


def judge_argument_forecast(justice: str, legal_argument: str, size: int = 12) -> dict:
    return judicial_analytics.forecast_argument_response(
        _conn(),
        justice=justice,
        legal_argument=legal_argument,
        size=size,
    )


def decision_analysis_status(justice: str = "") -> dict:
    return judicial_analytics.decision_analysis_status(_conn(), justice=justice)


def analyze_decision(citation: str = "", case_id: str = "", justice: str = "") -> dict:
    return judicial_analytics.analyze_decision(
        _conn(),
        citation=citation,
        case_id=case_id,
        justice=justice,
        persist=False,
    )


def judge_deep_profile(justice: str, motion_type: str = "", size: int = 20) -> dict:
    return judicial_analytics.judge_deep_profile(
        _conn(),
        justice=justice,
        motion_type=motion_type,
        size=size,
    )


def assess_judge_argument_response(
    justice: str,
    legal_argument: str,
    motion_type: str = "",
    size: int = 10,
) -> dict:
    return judicial_analytics.assess_judge_argument_response(
        _conn(),
        justice=justice,
        legal_argument=legal_argument,
        motion_type=motion_type,
        size=size,
    )


def coverage(doc_type: str = "cases") -> list[dict]:
    conn = _conn()
    if doc_type == "laws":
        rows = conn.execute("""
            SELECT dataset, COUNT(*) as n,
                   MIN(document_date_en) as earliest,
                   MAX(document_date_en) as latest
            FROM laws
            GROUP BY dataset ORDER BY dataset
        """).fetchall()
        return [{
            "dataset": row["dataset"],
            "earliest_document_date": row["earliest"],
            "latest_document_date": row["latest"],
            "number_of_documents": row["n"],
        } for row in rows]

    rows = conn.execute("""
        SELECT court, COUNT(*) as n,
               MIN(document_date_en) as earliest,
               MAX(document_date_en) as latest
        FROM cases WHERE processed = 1
        GROUP BY court ORDER BY court
    """).fetchall()

    court_names = {
        "oncj": "Ontario Court of Justice",
        "onsc": "Ontario Superior Court of Justice",
        "onscdc": "Ontario Superior Court of Justice — Divisional Court",
        "onscsm": "Ontario Superior Court of Justice — Small Claims Court",
        "onipc": "Ontario Information and Privacy Commissioner",
        "onhrt": "Human Rights Tribunal of Ontario",
        "scc": "Supreme Court of Canada",
        "onca": "Ontario Court of Appeal",
        "fca": "Federal Court of Appeal",
        "fc": "Federal Court",
        "tcc": "Tax Court of Canada",
        "cmac": "Court Martial Appeal Court",
        "bcca": "British Columbia Court of Appeal",
        "bcsc": "British Columbia Supreme Court",
        "nsca": "Nova Scotia Court of Appeal",
        "nssc": "Nova Scotia Supreme Court",
        "nspc": "Nova Scotia Provincial Court",
        "nsfc": "Nova Scotia Family Court",
        "nssm": "Nova Scotia Small Claims Court",
        "chrt": "Canadian Human Rights Tribunal",
        "sst": "Social Security Tribunal",
        "rpd": "Refugee Protection Division",
        "rad": "Refugee Appeal Division",
        "rllr": "Refugee Law Lab Reporter",
        "ykca": "Yukon Court of Appeal",
    }
    return [{
        "dataset": row["court"].upper(),
        "description_en": court_names.get(row["court"], row["court"]),
        "earliest_document_date": row["earliest"],
        "latest_document_date": row["latest"],
        "number_of_documents": row["n"],
    } for row in rows]


def fetch(citation: str, start_char: int = 0, end_char: int = -1) -> dict | None:
    normalized = re.sub(r"\s+", " ", citation.strip()).upper()

    row = _conn().execute(
        "SELECT * FROM cases WHERE UPPER(REPLACE(citation_en, '  ', ' ')) = ? AND processed = 1",
        (normalized,)
    ).fetchone()

    if not row:
        # Try with (CanLII) suffix or trailing whitespace — but require end-of-citation boundary
        row = _conn().execute(
            "SELECT * FROM cases WHERE (citation_en LIKE ? OR citation_en LIKE ?) AND processed = 1",
            (f"{citation.strip()} %", f"{citation.strip()}")
        ).fetchone()

    if not row:
        stem_match = re.sub(r"[^a-z0-9]", "", citation.lower())
        if len(stem_match) >= 12:
            row = _conn().execute(
                "SELECT * FROM cases WHERE REPLACE(LOWER(stem), ' ', '') = ? AND processed = 1",
                (stem_match,)
            ).fetchone()

    if not row:
        return None

    text = row["unofficial_text_en"] or ""
    if end_char == -1:
        end_char = len(text)
    text = text[start_char:end_char]

    return {
        "dataset": row["court"].upper(),
        "citation_en": row["citation_en"],
        "name_en": row["name_en"],
        "document_date_en": row["document_date_en"],
        "url_en": row["url_en"],
        "justice": row["justice"] if "justice" in row.keys() else None,
        "justice_role": row["justice_role"] if "justice_role" in row.keys() else None,
        "justice_region": row["justice_region"] if "justice_region" in row.keys() else None,
        "justice_confidence": row["justice_confidence"] if "justice_confidence" in row.keys() else None,
        "unofficial_text_en": text,
        "scraped_timestamp_en": row["scraped_timestamp_en"],
        "upstream_license": row["upstream_license"],
    }


def search(
    query: str,
    search_type: str = "full_text",
    size: int = 10,
    sort_results: str = "default",
    start_date: str | None = None,
    end_date: str | None = None,
    datasets: list[str] | None = None,
) -> list[dict]:
    size = max(1, min(size, 50))
    conn = _conn()

    if search_type == "name":
        fts_query = f'name_en:{_prepare_fts_query(query)}'
    else:
        fts_query = _prepare_fts_query(query)

    if sort_results in {"newest_first", "oldest_first"}:
        direction = "DESC" if sort_results == "newest_first" else "ASC"
        sql = f"""
            WITH matched(rowid) AS (
                SELECT rowid FROM cases_fts WHERE cases_fts MATCH ?
            ),
            selected AS (
                SELECT c.rowid, c.citation_en, c.name_en, c.document_date_en,
                       c.url_en, c.court, c.justice, c.justice_role,
                       c.justice_region, c.justice_confidence,
                       c.unofficial_text_en
                FROM cases c INDEXED BY idx_cases_date
                WHERE c.processed = 1
                  AND c.rowid IN matched
        """
        params: list = [fts_query]

        if datasets:
            placeholders = ",".join("?" for _ in datasets)
            sql += f" AND UPPER(c.court) IN ({placeholders})"
            params.extend(d.upper() for d in datasets)

        if start_date:
            sql += " AND c.document_date_en >= ?"
            params.append(start_date)

        if end_date:
            sql += " AND c.document_date_en <= ?"
            params.append(end_date)

        sql += f"""
                ORDER BY c.document_date_en {direction}, c.citation_en {direction}
                LIMIT ?
            )
            SELECT selected.citation_en, selected.name_en,
                   selected.document_date_en, selected.url_en, selected.court,
                   selected.justice, selected.justice_role,
                   selected.justice_region, selected.justice_confidence,
                   selected.unofficial_text_en
            FROM selected
            ORDER BY selected.document_date_en {direction}, selected.citation_en {direction}
        """
        params.append(size)
    else:
        sql = """
            SELECT c.citation_en, c.name_en, c.document_date_en, c.url_en, c.court,
                   c.justice, c.justice_role, c.justice_region, c.justice_confidence,
                   snippet(cases_fts, 2, '<b>', '</b>', '...', 64) as snippet,
                   rank
            FROM cases_fts
            JOIN cases c ON c.rowid = cases_fts.rowid
            WHERE cases_fts MATCH ?
              AND c.processed = 1
        """
        params = [fts_query]

        if datasets:
            placeholders = ",".join("?" for _ in datasets)
            sql += f" AND UPPER(c.court) IN ({placeholders})"
            params.extend(d.upper() for d in datasets)

        if start_date:
            sql += " AND c.document_date_en >= ?"
            params.append(start_date)

        if end_date:
            sql += " AND c.document_date_en <= ?"
            params.append(end_date)

        sql += " ORDER BY rank LIMIT ?"
        params.append(size)

    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        return [_fts_error(query, fts_query, exc)]

    return [{
        "dataset": row["court"].upper(),
        "citation_en": row["citation_en"],
        "name_en": row["name_en"],
        "document_date_en": row["document_date_en"],
        "url_en": row["url_en"],
        "justice": row["justice"] if "justice" in row.keys() else None,
        "justice_role": row["justice_role"] if "justice_role" in row.keys() else None,
        "justice_region": row["justice_region"] if "justice_region" in row.keys() else None,
        "justice_confidence": row["justice_confidence"] if "justice_confidence" in row.keys() else None,
        "snippet": row["snippet"] if "snippet" in row.keys() else _highlighted_excerpt(row["unofficial_text_en"], query),
    } for row in rows]


_LUCENE_PROXIMITY_RE = re.compile(r'"([^"]+)"~(\d+)')


def _prepare_fts_query(query: str) -> str:
    """Translate common search syntax to SQLite FTS5 syntax."""
    query = query.strip()
    if not query:
        return '""'
    return _translate_lucene_proximity(query)


def _translate_lucene_proximity(query: str) -> str:
    """Translate Lucene-style "word1 word2"~N to SQLite FTS5 NEAR(..., N)."""

    def replace(match: re.Match[str]) -> str:
        phrase = match.group(1)
        distance = match.group(2)
        terms = re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", phrase)
        if len(terms) < 2:
            return f'"{phrase}"'
        quoted_terms = " ".join(f'"{term}"' for term in terms)
        return f"NEAR({quoted_terms}, {distance})"

    return _LUCENE_PROXIMITY_RE.sub(replace, query)


def _fts_error(original_query: str, translated_query: str, exc: sqlite3.OperationalError) -> dict:
    return {
        "error": "Invalid full-text search query",
        "query": original_query,
        "translated_query": translated_query,
        "detail": str(exc),
        "hint": (
            'Use SQLite FTS5 syntax: AND/OR/NOT, quoted phrases, wildcards, '
            'or Lucene-style proximity such as "duty care"~3, which OpenLaw translates to NEAR(...).'
        ),
    }


def _highlighted_excerpt(text: str | None, query: str, length: int = 700) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    terms = _snippet_terms(query)
    lower = text.lower()
    pos = 0
    for term in terms:
        found = lower.find(term.lower())
        if found >= 0:
            pos = max(0, found - length // 3)
            break
    fragment = text[pos:pos + length].strip()
    if pos > 0:
        fragment = "..." + fragment
    if pos + length < len(text):
        fragment += "..."
    if not terms:
        return fragment
    pattern = re.compile(
        r"(?<!\w)(" + "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True)) + r")(?!\w)",
        re.IGNORECASE,
    )
    return pattern.sub(r"<b>\1</b>", fragment)


def _snippet_terms(query: str) -> list[str]:
    ignored = {"and", "or", "not", "near"}
    terms: list[str] = []
    for term in re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", query):
        lowered = term.lower()
        if lowered in ignored or lowered.isdigit() or lowered in terms:
            continue
        terms.append(lowered)
    return terms[:12]


# ---------------------------------------------------------------------------
# Law search and fetch
# ---------------------------------------------------------------------------

def fetch_law(citation: str, start_char: int = 0, end_char: int = -1) -> dict | None:
    conn = _conn()
    normalized = re.sub(r"\s+", " ", citation.strip())

    row = conn.execute(
        "SELECT * FROM laws WHERE citation_en LIKE ? LIMIT 1",
        (f"%{normalized}%",),
    ).fetchone()

    if not row:
        row = conn.execute(
            "SELECT * FROM laws WHERE name_en LIKE ? LIMIT 1",
            (f"%{citation.strip()}%",),
        ).fetchone()

    if not row:
        return None

    text = row["unofficial_text_en"] or ""
    if end_char == -1:
        end_char = len(text)
    text = text[start_char:end_char]

    return {
        "dataset": row["dataset"],
        "citation_en": row["citation_en"],
        "name_en": row["name_en"],
        "document_date_en": row["document_date_en"],
        "source_url_en": row["source_url_en"],
        "unofficial_text_en": text,
        "unofficial_sections_en": row["unofficial_sections_en"],
        "num_sections_en": row["num_sections_en"],
        "upstream_license": row["upstream_license"],
    }


def search_laws(
    query: str,
    search_type: str = "full_text",
    size: int = 10,
    sort_results: str = "default",
    dataset: str = "",
) -> list[dict]:
    size = max(1, min(size, 50))
    conn = _conn()

    if search_type == "name":
        fts_query = f'name_en:{_prepare_fts_query(query)}'
    else:
        fts_query = _prepare_fts_query(query)

    sql = """
        SELECT l.citation_en, l.name_en, l.document_date_en, l.source_url_en,
               l.dataset, l.num_sections_en,
               snippet(laws_fts, 2, '<b>', '</b>', '...', 64) as snippet,
               rank
        FROM laws_fts
        JOIN laws l ON l.rowid = laws_fts.rowid
        WHERE laws_fts MATCH ?
    """
    params: list = [fts_query]

    if dataset:
        datasets = [d.strip().upper() for d in dataset.split(",") if d.strip()]
        if datasets:
            placeholders = ",".join("?" for _ in datasets)
            sql += f" AND l.dataset IN ({placeholders})"
            params.extend(datasets)

    if sort_results == "newest_first":
        sql += " ORDER BY l.document_date_en DESC"
    elif sort_results == "oldest_first":
        sql += " ORDER BY l.document_date_en ASC"
    else:
        sql += " ORDER BY rank"

    sql += " LIMIT ?"
    params.append(size)

    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        return [_fts_error(query, fts_query, exc)]

    return [{
        "dataset": row["dataset"],
        "citation_en": row["citation_en"],
        "name_en": row["name_en"],
        "document_date_en": row["document_date_en"],
        "url_en": row["source_url_en"],
        "num_sections": row["num_sections_en"],
        "snippet": row["snippet"],
    } for row in rows]


# ---------------------------------------------------------------------------
# Noteup queries
# ---------------------------------------------------------------------------

def _has_noteup_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='case_citations'"
    ).fetchone()
    return row[0] > 0


def noteup_case(
    citation: str,
    size: int = 50,
    treatment_filter: str = "",
    sort_results: str = "newest_first",
) -> dict:
    conn = _conn()
    if not _has_noteup_tables(conn):
        return {"error": "Noteup tables not found. Run tools/migrate_noteup_tables.py and tools/extract_citations.py first."}

    variants = build_citation_search_variants(citation)
    placeholders = ",".join("?" for _ in variants)

    norm = normalize_citation_for_lookup(citation)

    # Find all citing cases — exact variants first, then bounded LIKE (no substring matches)
    sql = f"""
        SELECT cc.citing_case_id, cc.cited_citation, cc.cited_normalized,
               cc.treatment, cc.context, cc.style_of_cause, cc.paragraph_ref,
               c.citation_en, c.name_en, c.document_date_en, c.url_en, c.court,
               c.justice, c.justice_role
        FROM case_citations cc
        JOIN cases c ON c.id = cc.citing_case_id
        WHERE (
            cc.cited_normalized IN ({placeholders})
            OR cc.cited_normalized = ?
        )
    """
    params: list = list(variants) + [norm]

    if treatment_filter:
        sql += " AND cc.treatment = ?"
        params.append(treatment_filter)

    if sort_results == "newest_first":
        sql += " ORDER BY c.document_date_en DESC"
    elif sort_results == "oldest_first":
        sql += " ORDER BY c.document_date_en ASC"
    else:
        sql += " ORDER BY c.document_date_en DESC"

    sql += " LIMIT ?"
    params.append(min(size, 200))

    rows = conn.execute(sql, params).fetchall()

    # Deduplicate by citing_case_id (a case might cite the target multiple times)
    seen: set[str] = set()
    citing_cases: list[dict] = []
    treatments_for_assessment: list[dict] = []

    for row in rows:
        cid = row["citing_case_id"]
        if cid in seen:
            continue
        seen.add(cid)
        entry = {
            "citing_citation": row["citation_en"],
            "citing_name": row["name_en"],
            "citing_date": row["document_date_en"],
            "citing_url": row["url_en"],
            "citing_court": row["court"].upper() if row["court"] else "",
            "treatment": row["treatment"],
            "context_snippet": row["context"][:500] if row["context"] else "",
            "paragraph_ref": row["paragraph_ref"] or "",
            "justice": row["justice"] or "",
        }
        citing_cases.append(entry)
        treatments_for_assessment.append({
            "treatment": row["treatment"],
            "citing_citation": row["citation_en"],
            "citing_court": row["court"].upper() if row["court"] else "",
            "citing_date": row["document_date_en"],
        })

    # Get total count (without limit but with treatment filter)
    count_sql = f"""
        SELECT COUNT(DISTINCT cc.citing_case_id)
        FROM case_citations cc
        WHERE (
            cc.cited_normalized IN ({placeholders})
            OR cc.cited_normalized = ?
        )
    """
    base_count_params = list(variants) + [norm]
    count_params = list(base_count_params)
    if treatment_filter:
        count_sql += " AND cc.treatment = ?"
        count_params.append(treatment_filter)
    total = conn.execute(count_sql, count_params).fetchone()[0]

    # Treatment breakdown (always unfiltered so you see the full picture)
    breakdown_sql = f"""
        SELECT cc.treatment, COUNT(DISTINCT cc.citing_case_id) as n
        FROM case_citations cc
        WHERE (
            cc.cited_normalized IN ({placeholders})
            OR cc.cited_normalized = ?
        )
        GROUP BY cc.treatment ORDER BY n DESC
    """
    breakdown_rows = conn.execute(breakdown_sql, base_count_params).fetchall()
    treatment_breakdown = {row["treatment"]: row["n"] for row in breakdown_rows}

    # Good-law assessment
    # For a proper assessment, get ALL treatments (not just the limited page)
    all_treatments_sql = f"""
        SELECT cc.treatment, c.citation_en as citing_citation,
               c.court as citing_court, c.document_date_en as citing_date
        FROM case_citations cc
        JOIN cases c ON c.id = cc.citing_case_id
        WHERE (
            cc.cited_normalized IN ({placeholders})
            OR cc.cited_normalized = ?
        )
    """
    all_rows = conn.execute(all_treatments_sql, base_count_params).fetchall()
    all_treatments = [{
        "treatment": r["treatment"],
        "citing_citation": r["citing_citation"],
        "citing_court": r["citing_court"].upper() if r["citing_court"] else "",
        "citing_date": r["citing_date"],
    } for r in all_rows]

    good_law = assess_good_law(all_treatments)

    # Try to fetch the target case info
    target_info = fetch(citation)
    target_summary = None
    if target_info:
        target_summary = {
            "citation": target_info["citation_en"],
            "name": target_info["name_en"],
            "date": target_info["document_date_en"],
            "url": target_info["url_en"],
            "court": target_info["dataset"],
        }

    return {
        "target_citation": citation,
        "target_case": target_summary,
        "total_citing_cases": total,
        "treatment_breakdown": treatment_breakdown,
        "good_law_assessment": good_law,
        "citing_cases": citing_cases,
        "results_shown": len(citing_cases),
    }


def noteup_legislation(
    query: str,
    size: int = 50,
    section_filter: str = "",
    jurisdiction: str = "",
    sort_results: str = "newest_first",
) -> dict:
    conn = _conn()
    if not _has_noteup_tables(conn):
        return {"error": "Noteup tables not found. Run tools/migrate_noteup_tables.py and tools/extract_citations.py first."}

    variants = build_legislation_search_variants(query)
    placeholders = ",".join("?" for _ in variants)

    sql = f"""
        SELECT lc.case_id, lc.title, lc.normalized, lc.consolidated_citation,
               lc.section_ref, lc.context,
               c.citation_en, c.name_en, c.document_date_en, c.url_en, c.court,
               c.justice
        FROM legislation_citations lc
        JOIN cases c ON c.id = lc.case_id
        WHERE (
            lc.normalized IN ({placeholders})
            OR lc.title IN ({placeholders})
            OR lc.normalized LIKE ?
            OR lc.title LIKE ?
        )
    """
    params: list = list(variants) + list(variants) + [f"%{query.strip()}%", f"%{query.strip()}%"]

    # Jurisdiction filter: matches the statute prefix (R.S.O. for Ontario, R.S.C. for federal, etc.)
    _JURISDICTION_PREFIXES = {
        "ontario": "R.S.O.", "on": "R.S.O.",
        "federal": "R.S.C.", "canada": "R.S.C.", "ca": "R.S.C.",
        "alberta": "R.S.A.", "ab": "R.S.A.",
        "british columbia": "R.S.B.C.", "bc": "R.S.B.C.",
        "manitoba": "R.S.M.", "mb": "R.S.M.",
        "saskatchewan": "R.S.S.", "sk": "R.S.S.",
        "nova scotia": "R.S.N.S.", "ns": "R.S.N.S.",
        "new brunswick": "R.S.N.B.", "nb": "R.S.N.B.",
        "newfoundland": "R.S.N.L.", "nl": "R.S.N.L.",
        "pei": "R.S.P.E.I.", "pe": "R.S.P.E.I.",
        "quebec": "R.S.Q.", "qc": "R.S.Q.",
        "yukon": "R.S.Y.", "yk": "R.S.Y.",
        "northwest territories": "R.S.N.W.T.", "nt": "R.S.N.W.T.",
        "nunavut": "R.S.Nu.", "nu": "R.S.Nu.",
    }
    if jurisdiction:
        prefix = _JURISDICTION_PREFIXES.get(jurisdiction.lower().strip(), jurisdiction.strip())
        sql += " AND (lc.consolidated_citation LIKE ? OR lc.normalized LIKE ?)"
        params.extend([f"%{prefix}%", f"%{prefix}%"])

    if section_filter:
        sql += " AND lc.section_ref LIKE ?"
        params.append(f"%{section_filter}%")

    if sort_results == "newest_first":
        sql += " ORDER BY c.document_date_en DESC"
    elif sort_results == "oldest_first":
        sql += " ORDER BY c.document_date_en ASC"
    else:
        sql += " ORDER BY c.document_date_en DESC"

    sql += " LIMIT ?"
    params.append(min(size, 200))

    rows = conn.execute(sql, params).fetchall()

    seen: set[str] = set()
    citing_cases: list[dict] = []
    section_breakdown: dict[str, int] = {}

    for row in rows:
        cid = row["case_id"]
        if cid in seen:
            continue
        seen.add(cid)
        sec = row["section_ref"] or ""
        if sec:
            section_breakdown[sec] = section_breakdown.get(sec, 0) + 1
        citing_cases.append({
            "citing_citation": row["citation_en"],
            "citing_name": row["name_en"],
            "citing_date": row["document_date_en"],
            "citing_url": row["url_en"],
            "citing_court": row["court"].upper() if row["court"] else "",
            "section_ref": sec,
            "context_snippet": row["context"][:500] if row["context"] else "",
            "justice": row["justice"] or "",
        })

    # Total count
    count_sql = f"""
        SELECT COUNT(DISTINCT lc.case_id)
        FROM legislation_citations lc
        WHERE (
            lc.normalized IN ({placeholders})
            OR lc.title IN ({placeholders})
            OR lc.normalized LIKE ?
            OR lc.title LIKE ?
        )
    """
    count_params = list(variants) + list(variants) + [f"%{query.strip()}%", f"%{query.strip()}%"]
    if section_filter:
        count_sql += " AND lc.section_ref LIKE ?"
        count_params.append(f"%{section_filter}%")
    total = conn.execute(count_sql, count_params).fetchone()[0]

    # Full section breakdown
    sec_sql = f"""
        SELECT lc.section_ref, COUNT(DISTINCT lc.case_id) as n
        FROM legislation_citations lc
        WHERE (
            lc.normalized IN ({placeholders})
            OR lc.title IN ({placeholders})
            OR lc.normalized LIKE ?
            OR lc.title LIKE ?
        )
        AND lc.section_ref != ''
        GROUP BY lc.section_ref ORDER BY n DESC
        LIMIT 50
    """
    sec_params = list(variants) + list(variants) + [f"%{query.strip()}%", f"%{query.strip()}%"]
    sec_rows = conn.execute(sec_sql, sec_params).fetchall()
    full_section_breakdown = {row["section_ref"]: row["n"] for row in sec_rows}

    return {
        "target_legislation": query,
        "total_citing_cases": total,
        "section_breakdown": full_section_breakdown,
        "citing_cases": citing_cases,
        "results_shown": len(citing_cases),
    }


def noteup_coverage() -> dict:
    conn = _conn()
    if not _has_noteup_tables(conn):
        return {"error": "Noteup tables not found."}

    total_cases = conn.execute("SELECT COUNT(*) FROM cases WHERE processed = 1").fetchone()[0]
    extracted = conn.execute("SELECT COUNT(*) FROM citation_extraction_log").fetchone()[0]
    total_case_cites = conn.execute("SELECT COUNT(*) FROM case_citations").fetchone()[0]
    total_leg_cites = conn.execute("SELECT COUNT(*) FROM legislation_citations").fetchone()[0]
    resolved = conn.execute("SELECT COUNT(*) FROM case_citations WHERE cited_case_id IS NOT NULL").fetchone()[0]

    # Most cited cases
    top_cited = conn.execute("""
        SELECT cited_normalized, COUNT(DISTINCT citing_case_id) as n
        FROM case_citations
        GROUP BY cited_normalized
        ORDER BY n DESC LIMIT 20
    """).fetchall()

    # Most cited legislation
    top_leg = conn.execute("""
        SELECT COALESCE(NULLIF(title, ''), normalized) as leg, COUNT(DISTINCT case_id) as n
        FROM legislation_citations
        GROUP BY leg
        ORDER BY n DESC LIMIT 20
    """).fetchall()

    return {
        "total_decisions": total_cases,
        "decisions_extracted": extracted,
        "extraction_percentage": round(100 * extracted / total_cases, 1) if total_cases else 0,
        "total_case_citations": total_case_cites,
        "total_legislation_citations": total_leg_cites,
        "case_citations_resolved_locally": resolved,
        "resolution_rate": round(100 * resolved / total_case_cites, 1) if total_case_cites else 0,
        "most_cited_cases": [{"citation": r[0], "count": r[1]} for r in top_cited],
        "most_cited_legislation": [{"legislation": r[0], "count": r[1]} for r in top_leg],
    }
