"""Judicial analytics helpers for Ontario Superior Court decisions."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from difflib import SequenceMatcher
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROSTER_URL = "https://www.ontariocourts.ca/scj/about-the-court-2/overview/judiciary/"
DEFAULT_START_DATE = "2000-01-01"
LOCAL_JUSTICE_DATASETS = {"onsc", "onscdc"}

STOPWORDS = {
    "about",
    "after",
    "against",
    "also",
    "and",
    "application",
    "argument",
    "because",
    "before",
    "between",
    "case",
    "court",
    "decision",
    "does",
    "from",
    "have",
    "judge",
    "legal",
    "more",
    "must",
    "not",
    "order",
    "party",
    "respond",
    "should",
    "that",
    "their",
    "there",
    "this",
    "under",
    "what",
    "when",
    "where",
    "whether",
    "will",
    "with",
    "would",
}


@dataclass(frozen=True)
class JudicialOfficer:
    canonical_name: str
    role: str
    region: str
    source_url: str = ROSTER_URL


class RosterParser(HTMLParser):
    """Small parser for the Ontario SCJ judiciary listing tab panes."""

    def __init__(self) -> None:
        super().__init__()
        self.in_target_pane = False
        self.pane_role = ""
        self.current_region = ""
        self.in_region_li = False
        self.region_depth = 0
        self.in_strong = False
        self.strong_chunks: list[str] = []
        self.rows: list[JudicialOfficer] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        tag_id = attrs_dict.get("id", "")
        classes = set((attrs_dict.get("class") or "").split())

        if tag == "div" and tag_id in {"ex1-tabs-1", "ex1-tabs-2"}:
            self.in_target_pane = True
            self.pane_role = "judge" if tag_id == "ex1-tabs-1" else "associate_judge"
            return

        if not self.in_target_pane:
            return

        if tag == "div" and tag_id.startswith("ex1-tabs-") and tag_id not in {"ex1-tabs-1", "ex1-tabs-2"}:
            self.in_target_pane = False
            self.pane_role = ""
            return

        if tag == "li" and "collapse-icon" in classes:
            self.in_region_li = True
            self.region_depth = 1
            self.current_region = ""
        elif self.in_region_li:
            self.region_depth += 1

        if tag == "strong" and self.current_region:
            self.in_strong = True
            self.strong_chunks = []

    def handle_endtag(self, tag: str) -> None:
        if self.in_target_pane and tag == "strong" and self.in_strong:
            name = clean_roster_name(" ".join(self.strong_chunks))
            if name and self.current_region:
                self.rows.append(
                    JudicialOfficer(
                        canonical_name=name,
                        role=self.pane_role,
                        region=self.current_region,
                    )
                )
            self.in_strong = False
            self.strong_chunks = []

        if self.in_region_li and tag != "br":
            self.region_depth -= 1
            if self.region_depth <= 0:
                self.in_region_li = False
                self.current_region = ""

        if tag == "div" and self.in_target_pane and self.pane_role and self.region_depth < 0:
            self.in_target_pane = False
            self.pane_role = ""

    def handle_data(self, data: str) -> None:
        if not self.in_target_pane:
            return
        text = " ".join(data.split())
        if not text:
            return
        if self.in_region_li and not self.current_region and text.endswith("Region"):
            self.current_region = text
        if self.in_strong:
            self.strong_chunks.append(text)


def clean_roster_name(name: str) -> str:
    name = re.sub(r"\bThe Honourable\b", "", name, flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" \t:-")
    return name


def fetch_current_onsc_roster(url: str = ROSTER_URL, timeout: int = 30) -> list[JudicialOfficer]:
    req = Request(url, headers={"User-Agent": "OpenLaw judicial analytics roster refresh"})
    with urlopen(req, timeout=timeout) as response:
        html = response.read().decode("utf-8", errors="replace")
    return parse_current_onsc_roster(html, source_url=url)


def parse_current_onsc_roster(html: str, source_url: str = ROSTER_URL) -> list[JudicialOfficer]:
    parser = RosterParser()
    parser.feed(html)

    seen: set[tuple[str, str, str]] = set()
    rows: list[JudicialOfficer] = []
    for row in parser.rows:
        row = JudicialOfficer(row.canonical_name, row.role, row.region, source_url)
        key = (row.canonical_name, row.role, row.region)
        if row.canonical_name and key not in seen:
            rows.append(row)
            seen.add(key)
    return rows


def ensure_schema(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(cases)").fetchall()}
    columns = {
        "justice": "TEXT",
        "justice_role": "TEXT",
        "justice_region": "TEXT",
        "justice_confidence": "REAL",
        "justice_extracted": "TEXT",
        "justice_source": "TEXT",
    }
    for name, col_type in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE cases ADD COLUMN {name} {col_type}")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS judicial_officers (
            id INTEGER PRIMARY KEY,
            canonical_name TEXT NOT NULL,
            role TEXT NOT NULL,
            region TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            source_url TEXT NOT NULL,
            source_seen_at TEXT NOT NULL,
            UNIQUE(canonical_name, role)
        );

        CREATE TABLE IF NOT EXISTS judicial_officer_aliases (
            officer_id INTEGER NOT NULL,
            alias TEXT NOT NULL,
            normalized_alias TEXT NOT NULL,
            confidence REAL NOT NULL,
            source TEXT NOT NULL,
            PRIMARY KEY(officer_id, normalized_alias),
            FOREIGN KEY(officer_id) REFERENCES judicial_officers(id)
        );

        CREATE INDEX IF NOT EXISTS idx_cases_justice ON cases(justice);
        CREATE INDEX IF NOT EXISTS idx_cases_justice_date ON cases(justice, document_date_en);
        CREATE INDEX IF NOT EXISTS idx_judicial_alias_norm ON judicial_officer_aliases(normalized_alias);

        CREATE TABLE IF NOT EXISTS case_justices (
            case_id TEXT NOT NULL,
            justice TEXT NOT NULL,
            justice_role TEXT,
            justice_region TEXT,
            justice_confidence REAL,
            justice_extracted TEXT,
            justice_source TEXT,
            position INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(case_id, justice),
            FOREIGN KEY(case_id) REFERENCES cases(id)
        );

        CREATE INDEX IF NOT EXISTS idx_case_justices_justice ON case_justices(justice);
        CREATE INDEX IF NOT EXISTS idx_case_justices_case ON case_justices(case_id);

        CREATE TABLE IF NOT EXISTS decision_analysis (
            id INTEGER PRIMARY KEY,
            case_id TEXT NOT NULL,
            justice TEXT NOT NULL,
            citation_en TEXT,
            name_en TEXT,
            document_date_en TEXT,
            motion_type TEXT,
            procedural_posture TEXT,
            outcome TEXT,
            relief_sought TEXT,
            relief_granted TEXT,
            arguments_raised TEXT,
            arguments_accepted TEXT,
            arguments_rejected TEXT,
            legal_tests_applied TEXT,
            key_evidence_factors TEXT,
            authorities_relied_on TEXT,
            analysis_method TEXT NOT NULL DEFAULT 'heuristic_v1',
            analysis_model TEXT NOT NULL DEFAULT 'deterministic',
            analyzed_at TEXT NOT NULL,
            confidence REAL,
            source_excerpt TEXT,
            warnings TEXT,
            UNIQUE(case_id, justice),
            FOREIGN KEY(case_id) REFERENCES cases(id)
        );

        CREATE INDEX IF NOT EXISTS idx_decision_analysis_justice ON decision_analysis(justice);
        CREATE INDEX IF NOT EXISTS idx_decision_analysis_motion ON decision_analysis(motion_type);
        CREATE INDEX IF NOT EXISTS idx_decision_analysis_outcome ON decision_analysis(outcome);
        CREATE INDEX IF NOT EXISTS idx_decision_analysis_date ON decision_analysis(document_date_en);

        CREATE TABLE IF NOT EXISTS analysis_jobs (
            id INTEGER PRIMARY KEY,
            scope TEXT NOT NULL,
            justice TEXT,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            analysis_method TEXT NOT NULL DEFAULT 'heuristic_v1',
            processed INTEGER NOT NULL DEFAULT 0,
            matched INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            details TEXT
        );
        """
    )


def refresh_roster(conn: sqlite3.Connection, roster: list[JudicialOfficer]) -> int:
    ensure_schema(conn)
    seen_at = datetime.now(UTC).isoformat(timespec="seconds")
    conn.execute("UPDATE judicial_officers SET active = 0")
    count = 0
    for officer in roster:
        cur = conn.execute(
            """
            INSERT INTO judicial_officers
                (canonical_name, role, region, active, source_url, source_seen_at)
            VALUES (?, ?, ?, 1, ?, ?)
            ON CONFLICT(canonical_name, role) DO UPDATE SET
                region=excluded.region,
                active=1,
                source_url=excluded.source_url,
                source_seen_at=excluded.source_seen_at
            RETURNING id
            """,
            (
                officer.canonical_name,
                officer.role,
                officer.region,
                officer.source_url,
                seen_at,
            ),
        )
        officer_id = cur.fetchone()[0]
        conn.execute("DELETE FROM judicial_officer_aliases WHERE officer_id = ?", (officer_id,))
        for alias, confidence in aliases_for_officer(officer):
            normalized = normalize_name(alias)
            if normalized:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO judicial_officer_aliases
                        (officer_id, alias, normalized_alias, confidence, source)
                    VALUES (?, ?, ?, ?, 'generated')
                    """,
                    (officer_id, alias, normalized, confidence),
                )
        count += 1
    return count


def aliases_for_officer(officer: JudicialOfficer) -> list[tuple[str, float]]:
    name = officer.canonical_name
    parts = name.split()
    surname = display_surname(name)
    initials = "".join(part[0] for part in parts[:-1] if part and part[0].isalpha())
    first_initial = parts[0][0] if parts and parts[0][0].isalpha() else ""
    first_last = f"{parts[0]} {surname}" if len(parts) > 1 else name
    middle_last = " ".join(parts[1:]) if len(parts) > 2 else surname
    role_title = "Associate Justice" if officer.role == "associate_judge" else "Justice"

    aliases = {
        name: 1.0,
        f"The Honourable {name}": 1.0,
        f"{role_title} {name}": 0.99,
        f"{name} J.": 0.98,
        f"{surname} J.": 0.92,
        f"{first_last}": 0.9,
    }
    if initials:
        dotted = ".".join(initials) + "."
        aliases[f"{dotted} {surname}"] = 0.94
        aliases[f"{dotted} {surname} J."] = 0.94
        aliases[f"{initials} {surname}"] = 0.93
        aliases[f"{initials} {surname} J."] = 0.93
        aliases[f"{surname}, {dotted}"] = 0.9
    if first_initial:
        aliases[f"{first_initial}. {surname}"] = 0.91
        aliases[f"{first_initial} {surname}"] = 0.9
        aliases[f"{first_initial}. {surname} J."] = 0.91
        aliases[f"{first_initial}. {middle_last}"] = 0.92
        aliases[f"{first_initial} {middle_last}"] = 0.91
        aliases[f"{first_initial}. {middle_last} J."] = 0.92
        aliases[f"{role_title} {first_initial}. {middle_last}"] = 0.93
    for token in parts[1:-1]:
        if token and token[0].isalpha() and not re.fullmatch(r"[A-Z]\.?", token):
            aliases[f"{token[0]}. {surname}"] = 0.88
            aliases[f"{token} {surname}"] = 0.89
            aliases[f"{role_title} {token[0]}. {surname}"] = 0.89
    if middle_last != surname:
        aliases[f"{middle_last} J."] = 0.88
        aliases[f"{role_title} {middle_last}"] = 0.89
    if officer.role == "associate_judge":
        aliases[f"Associate Justice {name}"] = 0.99
        aliases[f"Associate Judge {name}"] = 0.99
        aliases[f"Master {name}"] = 0.96
        aliases[f"Case Management Master {name}"] = 0.96
        aliases[f"Master {surname}"] = 0.89
        aliases[f"Case Management Master {surname}"] = 0.89
        aliases[f"Associate Judge {surname}"] = 0.93
        aliases[f"Associate Justice {surname}"] = 0.93
    else:
        aliases[f"Justice {surname}"] = 0.9

    return sorted(aliases.items())


def display_surname(name: str) -> str:
    parts = name.split()
    if len(parts) >= 2 and parts[-2].lower() in {"de", "di", "du", "la", "le", "ten", "van", "von"}:
        return f"{parts[-2]} {parts[-1]}"
    return parts[-1] if parts else name


def load_active_officers(conn: sqlite3.Connection) -> list[dict]:
    try:
        rows = conn.execute(
            """
            SELECT id, canonical_name, role, region
            FROM judicial_officers
            WHERE active = 1
            ORDER BY canonical_name
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(row) for row in rows]


def load_alias_index(conn: sqlite3.Connection) -> tuple[dict[str, list[dict]], dict[str, list[dict]], list[dict]]:
    officers = load_active_officers(conn)
    if not officers:
        return {}, {}, []
    by_id = {row["id"]: row for row in officers}
    aliases: dict[str, list[dict]] = {}
    try:
        alias_rows = conn.execute(
            """
            SELECT officer_id, alias, normalized_alias, confidence
            FROM judicial_officer_aliases
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}, {}, officers

    for row in alias_rows:
        officer = by_id.get(row["officer_id"])
        if not officer:
            continue
        item = dict(officer)
        item.update(alias=row["alias"], alias_confidence=row["confidence"])
        aliases.setdefault(row["normalized_alias"], []).append(item)

    by_surname: dict[str, list[dict]] = {}
    for officer in officers:
        surname = normalize_name(display_surname(officer["canonical_name"]))
        by_surname.setdefault(surname, []).append(officer)
    return aliases, by_surname, officers


def normalize_name(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.lower()
    value = re.sub(r"\b[ar]\.?\s*s\.?\s*j\.?\b", " ", value)
    value = re.sub(r"\ba\.?\s*c\.?\s*j\.?\b", " ", value)
    value = re.sub(r"\b(the|la|le|honourable|honourable|honorable|madam|mr|mrs|ms|judge|juge|justice|associate justice|associate|master|case management master|regional senior judge|rsj|j|aj|cj|scj|onsc)\b", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def extract_justice_candidate(text: str) -> tuple[str, str]:
    candidates = extract_justice_candidates(text)
    return candidates[0] if candidates else ("", "")


def extract_justice_candidates(text: str) -> list[tuple[str, str]]:
    raw = text or ""
    sample = raw[:10000]
    if len(raw) > 10000:
        sample += "\n" + raw[-5000:]
    lines = [re.sub(r"\s+", " ", line).strip() for line in sample.splitlines()]
    lines = [line for line in lines if line]
    candidates: list[tuple[str, str]] = []

    stop = re.compile(r"^(counsel|heard|date|date heard|decision released|written submissions|endorsement|costs endorsement|reasons|between|applicant|respondent|plaintiff|defendant|court file|citation)\b", re.I)
    for line in lines[:100]:
        if len(line) <= 140 and re.search(r"\bJ\.?J?\.?\s*$", line, flags=re.I) and "," in line and " and " in line:
            for panel_candidate in split_panel_candidate(line):
                candidates.append((panel_candidate, "panel_line"))
        match = re.search(
            r"^BEFORE\s+(?:THE\s+)?(?:HON(?:OURABLE|\.)?\s+)?(?:REGIONAL\s+SENIOR\s+)?JUSTICE\s+([A-Z][A-Za-zÀ-ÿ.'’ -]{1,80})$",
            line,
            flags=re.I,
        )
        if match:
            candidates.append((match.group(0).replace("BEFORE ", ""), "before_title_line"))
    for i, line in enumerate(lines[:180]):
        if re.match(r"^before\s*:", line, flags=re.I):
            chunk = re.sub(r"^before\s*:\s*", "", line, flags=re.I).strip()
            for nxt in lines[i + 1 : i + 4]:
                if stop.search(nxt):
                    break
                chunk = f"{chunk} {nxt}".strip()
            if chunk:
                for panel_candidate in split_panel_candidate(chunk):
                    candidates.append((panel_candidate, "before_header"))

    signature_patterns = [
        (r"^([A-Z][A-Za-zÀ-ÿ.'’ -]{1,80}),?\s+A\.?J\.?\s*$", "associate_signature_line"),
        (r"^([A-Z][A-Za-zÀ-ÿ.'’ -]{1,80}),?\s+J\.A?\.?:?\s*$", "signature_line"),
        (r"^([A-Z](?:\.\s*)?(?:[A-Z](?:\.\s*)?){0,4}[A-Za-zÀ-ÿ.'’ -]{1,70}),?\s+J\.A?\.?:?\s*$", "initial_signature_line"),
    ]
    title_patterns = [
        (r"^(?:The\s+Hon(?:ourable|\.)?\s+)?(?:Regional\s+Senior\s+Justice|Mr\.?\s+Justice|Madam\s+Justice|Judge|Justice\.?|Associate\s+(?:Judge|Justice)|Case\s+Management\s+Master|Master)\s+([A-Z][A-Za-zÀ-ÿ.'’ -]{1,80})$", "title_line"),
        (r"^(?:La|Le)\s+juge\s+([A-Z][A-Za-zÀ-ÿ.'’ -]{1,80})$", "french_title_line"),
    ]
    for pattern_group in (signature_patterns, title_patterns):
        for line in lines:
            if len(line) > 120:
                continue
            for pattern, source in pattern_group:
                match = re.search(pattern, line, flags=re.I)
                if match:
                    candidates.append((match.group(0), source))

    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for candidate, source in candidates:
        cleaned = clean_candidate(candidate)
        key = normalize_name(cleaned)
        if key and key not in seen:
            unique.append((cleaned, source))
            seen.add(key)
    return unique


def split_panel_candidate(candidate: str) -> list[str]:
    if not (re.search(r"\bJ\.?J?\.?\s*$", candidate, flags=re.I) and "," in candidate):
        return [candidate]
    candidate = re.sub(r"\bJ\.?J?\.?\s*$", "", candidate, flags=re.I)
    candidate = candidate.replace(" and ", ", ")
    parts = [re.sub(r"\s+\.$", "", clean_candidate(part)) for part in candidate.split(",")]
    return [part + " J." for part in parts if normalize_name(part)]


def clean_candidate(candidate: str) -> str:
    candidate = re.sub(r"\s+", " ", candidate).strip(" \t:-_“”\"")
    candidate = re.sub(r"\b(COUNSEL|HEARD|WRITTEN SUBMISSIONS BY|DATE HEARD|DECISION RELEASED)\b.*$", "", candidate, flags=re.I)
    candidate = re.sub(r"\b\d{4}\s+ONSC\b.*$", "", candidate, flags=re.I)
    candidate = re.sub(r"\b\d{4}\s+ONCS\b.*$", "", candidate, flags=re.I)
    return candidate.strip(" \t:-_“”\"")


def resolve_justice(
    candidate: str,
    aliases: dict[str, list[dict]],
    by_surname: dict[str, list[dict]],
    officers: list[dict],
) -> tuple[dict | None, float]:
    normalized = normalize_name(candidate)
    if not normalized:
        return None, 0.0

    direct = aliases.get(normalized)
    if direct and len(direct) == 1:
        return direct[0], float(direct[0].get("alias_confidence", 1.0))

    words = normalized.split()
    if words:
        surname_matches = by_surname.get(words[-1], [])
        has_title = bool(re.search(r"\b(judge|justice|master|j\.?|associate)\b", candidate, flags=re.I))
        initials = candidate_initials(candidate)
        if len(surname_matches) == 1 and (has_title or initials):
            return surname_matches[0], 0.86
        if len(surname_matches) > 1:
            if initials:
                filtered = [
                    officer for officer in surname_matches
                    if initials[0] in canonical_initials(officer["canonical_name"])
                ]
                if len(filtered) == 1:
                    return filtered[0], 0.84 + min(len(initials), 2) * 0.03

    scored: list[tuple[float, dict]] = []
    for officer in officers:
        target = normalize_name(officer["canonical_name"])
        score = SequenceMatcher(None, normalized, target).ratio()
        if words and words[-1] == target.split()[-1]:
            score += 0.05
        scored.append((score, officer))
    scored.sort(key=lambda item: item[0], reverse=True)
    if scored and scored[0][0] >= 0.88 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05):
        return scored[0][1], min(scored[0][0], 0.95)
    return None, 0.0


def candidate_initials(candidate: str) -> str:
    cleaned = unicodedata.normalize("NFKD", candidate)
    cleaned = "".join(ch for ch in cleaned if not unicodedata.combining(ch))
    cleaned = re.sub(r"\b(?:the|honourable|honorable|hon|madam|mr|mrs|ms|judge|justice|associate|master|regional|senior|rsj|acj|aj|cj|scj|onsc)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\b[ar]\.?\s*s\.?\s*j\.?\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\ba\.?\s*c\.?\s*j\.?\b", " ", cleaned, flags=re.I)
    parts = re.findall(r"[A-Za-z]+", cleaned.lower())
    if len(parts) < 2:
        return ""
    return "".join(part[0] for part in parts[:-1] if part and len(part) <= 2)


def canonical_initials(name: str) -> str:
    return "".join(part[0].lower() for part in name.split()[:-1] if part and part[0].isalpha())


def backfill_justice_fields(
    conn: sqlite3.Connection,
    start_date: str = DEFAULT_START_DATE,
    limit: int | None = None,
    force: bool = False,
) -> dict:
    ensure_schema(conn)
    aliases, by_surname, officers = load_alias_index(conn)
    if not officers:
        return {"error": "No active judicial officers loaded. Refresh the roster first."}

    where = """
        court IN ('onsc', 'onscdc')
        AND processed = 1
        AND document_date_en >= ?
    """
    params: list[object] = [start_date]
    if not force:
        where += " AND justice IS NULL"
    sql = f"""
        SELECT id,
               citation_en,
               CASE
                   WHEN length(unofficial_text_en) > 15000
                   THEN substr(unofficial_text_en, 1, 10000) || char(10) || substr(unofficial_text_en, -5000)
                   ELSE unofficial_text_en
               END AS unofficial_text_en
        FROM cases
        WHERE {where}
        ORDER BY document_date_en DESC
    """
    if limit:
        sql += " LIMIT ?"
        params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    stats = Counter()
    source = f"current_onsc_roster:{datetime.now(UTC).date().isoformat()}"
    for row in rows:
        stats["scanned"] += 1
        if force:
            conn.execute("DELETE FROM case_justices WHERE case_id = ?", (row["id"],))
            conn.execute(
                """
                UPDATE cases
                SET justice = NULL,
                    justice_role = NULL,
                    justice_region = NULL,
                    justice_confidence = NULL,
                    justice_extracted = NULL,
                    justice_source = NULL
                WHERE id = ?
                """,
                (row["id"],),
            )
        candidates = extract_justice_candidates(row["unofficial_text_en"] or "")
        if not candidates:
            stats["no_candidate"] += 1
            continue
        resolved: list[tuple[dict, float, str, str]] = []
        seen_officers: set[str] = set()
        for candidate, extract_source in candidates:
            officer, confidence = resolve_justice(candidate, aliases, by_surname, officers)
            if officer and officer["canonical_name"] not in seen_officers:
                resolved.append((officer, confidence, candidate, extract_source))
                seen_officers.add(officer["canonical_name"])
        if not resolved:
            stats["unresolved"] += 1
            continue
        conn.execute("DELETE FROM case_justices WHERE case_id = ?", (row["id"],))
        for position, (officer, confidence, candidate, extract_source) in enumerate(resolved):
            conn.execute(
                """
                INSERT OR REPLACE INTO case_justices
                    (case_id, justice, justice_role, justice_region, justice_confidence,
                     justice_extracted, justice_source, position)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    officer["canonical_name"],
                    officer["role"],
                    officer["region"],
                    round(confidence, 4),
                    candidate[:250],
                    f"{source}:{extract_source}",
                    position,
                ),
            )
        names = [item[0]["canonical_name"] for item in resolved]
        roles = [item[0]["role"] for item in resolved]
        regions = [item[0]["region"] for item in resolved]
        confidence = min(item[1] for item in resolved)
        extracted = "; ".join(item[2] for item in resolved)
        conn.execute(
            """
            UPDATE cases
            SET justice = ?,
                justice_role = ?,
                justice_region = ?,
                justice_confidence = ?,
                justice_extracted = ?,
                justice_source = ?
            WHERE id = ?
            """,
            (
                "; ".join(names),
                "; ".join(roles),
                "; ".join(regions),
                round(confidence, 4),
                extracted[:250],
                f"{source}:multi" if len(resolved) > 1 else f"{source}:{resolved[0][3]}",
                row["id"],
            ),
        )
        stats["matched"] += 1
        if len(resolved) > 1:
            stats["multi_judge"] += 1
    return dict(stats)


def list_justices(
    conn: sqlite3.Connection,
    role: str = "",
    region: str = "",
    query: str = "",
) -> list[dict]:
    if role == "associate_justice":
        role = "associate_judge"
    try:
        sql = """
            SELECT o.canonical_name, o.role, o.region, o.source_seen_at,
                   COUNT(DISTINCT cj.case_id) AS matched_cases,
                   MIN(c.document_date_en) AS earliest_case,
                   MAX(c.document_date_en) AS latest_case
            FROM judicial_officers o
            LEFT JOIN case_justices cj ON cj.justice = o.canonical_name
            LEFT JOIN cases c ON c.id = cj.case_id
                 AND c.document_date_en >= ?
                 AND c.processed = 1
            WHERE o.active = 1
        """
        params: list[object] = [DEFAULT_START_DATE]
        if role:
            sql += " AND o.role = ?"
            params.append(role)
        if region:
            sql += " AND o.region LIKE ?"
            params.append(f"%{region}%")
        if query:
            sql += " AND o.canonical_name LIKE ?"
            params.append(f"%{query}%")
        sql += " GROUP BY o.id ORDER BY o.region, o.role, o.canonical_name"
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError as exc:
        return [{"error": f"Judicial analytics schema is not initialized: {exc}"}]


def judicial_analytics_status(conn: sqlite3.Connection) -> dict:
    try:
        scope = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM cases
            WHERE court IN ('onsc', 'onscdc')
              AND processed = 1
              AND document_date_en >= ?
            """,
            (DEFAULT_START_DATE,),
        ).fetchone()["n"]
        matched_cases = conn.execute(
            """
            SELECT COUNT(DISTINCT case_id) AS n
            FROM case_justices
            """
        ).fetchone()["n"]
        matched_links = conn.execute("SELECT COUNT(*) AS n FROM case_justices").fetchone()["n"]
        roles = [
            dict(row)
            for row in conn.execute(
                """
                SELECT role, COUNT(*) AS active_officers
                FROM judicial_officers
                WHERE active = 1
                GROUP BY role
                ORDER BY role
                """
            ).fetchall()
        ]
    except sqlite3.OperationalError as exc:
        return {
            "error": f"Judicial analytics schema is not initialized: {exc}",
            "scope": "Current practicing ONSC judges and associate judges, matched against ONSC and Divisional Court decisions from 2000-01-01 onward.",
        }
    return {
        "scope": "Current practicing ONSC judges and associate judges, matched against ONSC and Divisional Court decisions from 2000-01-01 onward.",
        "in_scope_cases": scope,
        "matched_cases": matched_cases,
        "unmatched_cases": max(scope - matched_cases, 0),
        "case_justice_links": matched_links,
        "active_officer_roles": roles,
        "coverage_ratio": round(matched_cases / scope, 4) if scope else 0,
    }


def resolve_justice_name(conn: sqlite3.Connection, justice: str) -> str | None:
    aliases, by_surname, officers = load_alias_index(conn)
    officer, _ = resolve_justice(justice, aliases, by_surname, officers)
    if officer:
        return officer["canonical_name"]
    row = conn.execute(
        "SELECT DISTINCT justice FROM case_justices WHERE justice LIKE ? ORDER BY justice LIMIT 1",
        (f"%{justice}%",),
    ).fetchone()
    return row["justice"] if row else None


def judge_cases(
    conn: sqlite3.Connection,
    justice: str,
    query: str = "",
    size: int = 20,
    start_date: str = DEFAULT_START_DATE,
    end_date: str | None = None,
    sort_results: str = "newest_first",
) -> dict:
    canonical = resolve_justice_name(conn, justice)
    if not canonical:
        return {"error": f"No active ONSC judicial officer matched: {justice}"}

    size = max(1, min(size, 100))
    params: list[object] = [canonical, start_date]
    if query:
        fts_query = build_fts_query(query)
        sql = """
            SELECT DISTINCT c.citation_en, c.name_en, c.document_date_en, c.url_en, c.court,
                   cj.justice, cj.justice_role, cj.justice_region, cj.justice_confidence,
                   snippet(cases_fts, 2, '<b>', '</b>', '...', 72) AS snippet
            FROM cases_fts
            JOIN cases c ON c.rowid = cases_fts.rowid
            JOIN case_justices cj ON cj.case_id = c.id
            WHERE cj.justice = ?
              AND c.document_date_en >= ?
              AND c.processed = 1
              AND cases_fts MATCH ?
        """
        params.append(fts_query)
    else:
        sql = """
            SELECT DISTINCT c.citation_en, c.name_en, c.document_date_en, c.url_en, c.court,
                   cj.justice, cj.justice_role, cj.justice_region, cj.justice_confidence,
                   substr(c.unofficial_text_en, 1, 900) AS snippet
            FROM cases c
            JOIN case_justices cj ON cj.case_id = c.id
            WHERE cj.justice = ?
              AND c.document_date_en >= ?
              AND c.processed = 1
        """
    if end_date:
        sql += " AND c.document_date_en <= ?"
        params.append(end_date)
    sql += " ORDER BY c.document_date_en ASC" if sort_results == "oldest_first" else " ORDER BY c.document_date_en DESC"
    sql += " LIMIT ?"
    params.append(size)

    try:
        rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        if not query:
            raise
        rows = [dict(row) for row in conn.execute(sql.replace("AND cases_fts MATCH ?", ""), params[:-2] + params[-1:]).fetchall()]

    return {
        "justice": canonical,
        "query": query,
        "count": len(rows),
        "cases": rows,
    }


def judge_style_packet(
    conn: sqlite3.Connection,
    justice: str,
    area_of_law: str = "",
    size: int = 50,
) -> dict:
    data = judge_cases(conn, justice, query=area_of_law, size=size, sort_results="newest_first") if area_of_law else judge_cases(conn, justice, size=size, sort_results="newest_first")
    if "error" in data:
        return data
    canonical = data["justice"]

    rows = conn.execute(
        """
        SELECT c.citation_en, c.name_en, c.document_date_en, c.unofficial_text_en
        FROM cases c
        JOIN case_justices cj ON cj.case_id = c.id
        WHERE cj.justice = ?
          AND c.processed = 1
          AND c.document_date_en >= ?
        ORDER BY c.document_date_en DESC
        LIMIT ?
        """,
        (canonical, DEFAULT_START_DATE, max(5, min(size, 100))),
    ).fetchall()

    word_counts: list[int] = []
    issue_counter: Counter[str] = Counter()
    signal_counter: Counter[str] = Counter()
    representative: list[dict] = []
    for row in rows:
        text = row["unofficial_text_en"] or ""
        word_counts.append(len(re.findall(r"\w+", text)))
        for issue in classify_areas(row["name_en"] or "", text):
            issue_counter[issue] += 1
        lower = text.lower()
        for signal in [
            "credibility",
            "proportionality",
            "fairness",
            "deference",
            "access to justice",
            "best interests",
            "reasonableness",
            "public interest",
            "efficiency",
            "prejudice",
            "discretion",
        ]:
            count = lower.count(signal)
            if count:
                signal_counter[signal] += count
        if len(representative) < 8:
            representative.append(
                {
                    "citation_en": row["citation_en"],
                    "name_en": row["name_en"],
                    "document_date_en": row["document_date_en"],
                    "opening_excerpt": excerpt(text, "", 900),
                }
            )

    total_matched = conn.execute(
        "SELECT COUNT(DISTINCT case_id) AS n FROM case_justices WHERE justice = ?",
        (canonical,),
    ).fetchone()["n"]

    return {
        "justice": canonical,
        "scope": "Current practicing ONSC judges and associate judges; matched cases from 2000 onward. Historical source titles such as Master and Associate Justice are normalized to associate_judge.",
        "total_matched_cases": total_matched,
        "cases_sampled": len(rows),
        "sample_ratio": round(len(rows) / total_matched, 3) if total_matched else 0,
        "median_decision_words": int(statistics.median(word_counts)) if word_counts else 0,
        "average_decision_words": int(sum(word_counts) / len(word_counts)) if word_counts else 0,
        "area_signals": issue_counter.most_common(12),
        "area_signals_caveat": "Area classification is regex-based and noisy. 'Civil motion' matches most ONSC decisions and is not distinctive. Treat as rough indicators, not a reliable docket profile.",
        "reasoning_language_signals": signal_counter.most_common(12),
        "reasoning_language_caveat": (
            "These are raw keyword frequency counts across sampled decisions. They do NOT indicate: "
            "(1) whether the judge used the term in their own reasoning vs. quoting a party's argument or a legal test; "
            "(2) whether the term was used to grant or deny relief; "
            "(3) whether the frequency is above or below the bench-wide average. "
            "Do not characterize a judge's philosophy or orientation from keyword counts alone. "
            "A word appearing frequently may reflect the types of motions heard, not a judicial preference."
        ),
        "recent_representative_cases": representative,
        "limitations": [
            f"Only {len(rows)} of {total_matched} matched decisions were sampled ({round(len(rows) / total_matched * 100, 1) if total_matched else 0}%). The sample is biased toward recent decisions.",
            "Matched cases represent ~50% of all in-scope ONSC/Divisional Court decisions. Unmatched cases may skew the profile.",
            "Language signals are raw keyword counts without context, speaker attribution, or bench-wide baselines.",
            "Area signals use simple regex rules and will over-count broad categories like 'civil motion' and 'costs'.",
            "This packet does not include outcome data (grant/dismiss rates), citation patterns, or argument-treatment analysis.",
            "Do not present keyword frequencies as evidence of judicial philosophy, orientation, or style without reading the underlying decisions.",
        ],
        "usage_guidance": (
            "Present the data honestly as what it is: keyword frequencies and case metadata. "
            "Hypotheses about style or orientation should be clearly labeled as hypotheses, not findings. "
            "For actual argument-style analysis, use judge_argument_history to examine how the judge treated specific legal issues in context."
        ),
    }


def decision_analysis_status(conn: sqlite3.Connection, justice: str = "") -> dict:
    try:
        if justice:
            canonical = resolve_justice_name(conn, justice)
            if not canonical:
                return {"error": f"No active ONSC judicial officer matched: {justice}"}
            analyzed = conn.execute(
                "SELECT COUNT(*) AS n FROM decision_analysis WHERE justice = ?",
                (canonical,),
            ).fetchone()["n"]
            matched = conn.execute(
                "SELECT COUNT(DISTINCT case_id) AS n FROM case_justices WHERE justice = ?",
                (canonical,),
            ).fetchone()["n"]
            top_motion_types = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT motion_type, COUNT(*) AS n
                    FROM decision_analysis
                    WHERE justice = ?
                    GROUP BY motion_type
                    ORDER BY n DESC
                    LIMIT 12
                    """,
                    (canonical,),
                ).fetchall()
            ]
            top_outcomes = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT outcome, COUNT(*) AS n
                    FROM decision_analysis
                    WHERE justice = ?
                    GROUP BY outcome
                    ORDER BY n DESC
                    LIMIT 12
                    """,
                    (canonical,),
                ).fetchall()
            ]
            methods = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT analysis_method, analysis_model, COUNT(*) AS n
                    FROM decision_analysis
                    WHERE justice = ?
                    GROUP BY analysis_method, analysis_model
                    ORDER BY n DESC
                    LIMIT 12
                    """,
                    (canonical,),
                ).fetchall()
            ]
            return {
                "justice": canonical,
                "matched_cases": matched,
                "analyzed_cases": analyzed,
                "unanalyzed_cases": max(matched - analyzed, 0),
                "coverage_ratio": round(analyzed / matched, 4) if matched else 0,
                "analysis_methods": methods,
                "top_motion_types": top_motion_types,
                "top_outcomes": top_outcomes,
            }
        analyzed = conn.execute("SELECT COUNT(*) AS n FROM decision_analysis").fetchone()["n"]
        matched = conn.execute("SELECT COUNT(DISTINCT case_id) AS n FROM case_justices").fetchone()["n"]
        return {
            "scope": "Structured decision analysis for normalized current ONSC judge-case links.",
            "matched_cases": matched,
            "analyzed_rows": analyzed,
            "coverage_ratio": round(analyzed / matched, 4) if matched else 0,
            "methods": [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT analysis_method, analysis_model, COUNT(*) AS n
                    FROM decision_analysis
                    GROUP BY analysis_method, analysis_model
                    ORDER BY n DESC
                    LIMIT 12
                    """
                ).fetchall()
            ],
            "limitations": [
                "Heuristic rows are research leads only; LLM rows are contextual extraction but still require lawyer verification.",
                "Publication bias, OCR/text quality, and unmatched cases may affect any judge-level pattern.",
                "Use cited source excerpts and full decisions before making substantive claims.",
            ],
        }
    except sqlite3.OperationalError as exc:
        return {"error": f"Decision analysis schema is not initialized: {exc}"}


def analyze_decision(
    conn: sqlite3.Connection,
    citation: str = "",
    case_id: str = "",
    justice: str = "",
    persist: bool = False,
) -> dict:
    row = fetch_case_for_analysis(conn, citation=citation, case_id=case_id)
    if not row:
        return {"error": f"No local case found for citation/case_id: {citation or case_id}"}

    target_justices = linked_justices_for_case(conn, row["id"], justice=justice)
    if not target_justices:
        if justice:
            return {"error": f"Case found, but no linked current ONSC judicial officer matched: {justice}"}
        return {"error": "Case found, but it has no normalized current ONSC judicial officer link."}

    analyses = []
    for linked in target_justices:
        existing = None
        if not persist:
            try:
                existing = conn.execute(
                    "SELECT * FROM decision_analysis WHERE case_id = ? AND justice = ?",
                    (row["id"], linked["justice"]),
                ).fetchone()
            except sqlite3.OperationalError:
                existing = None
        if existing:
            analyses.append(decision_analysis_row_to_dict(existing))
            continue
        analysis = extract_decision_analysis(row, linked)
        if persist:
            upsert_decision_analysis(conn, analysis)
        analyses.append(analysis)

    return {
        "case_id": row["id"],
        "citation_en": row["citation_en"],
        "name_en": row["name_en"],
        "document_date_en": row["document_date_en"],
        "analyses": analyses,
    }


def backfill_decision_analysis(
    conn: sqlite3.Connection,
    justice: str = "",
    limit: int | None = None,
    force: bool = False,
    query: str = "",
    method: str = "heuristic_v1",
    model: str = "deterministic",
    openai_api_key: str = "",
    openai_base_url: str = "",
    max_chars: int = 60000,
) -> dict:
    ensure_schema(conn)
    canonical = resolve_justice_name(conn, justice) if justice else ""
    if justice and not canonical:
        return {"error": f"No active ONSC judicial officer matched: {justice}"}

    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    scope = f"justice:{canonical}" if canonical else "all_linked_current_onsc"
    job_id = conn.execute(
        """
        INSERT INTO analysis_jobs(scope, justice, status, started_at, analysis_method, details)
        VALUES (?, ?, 'running', ?, ?, ?)
        """,
        (
            scope,
            canonical or None,
            started_at,
            method,
            json.dumps(
                {
                    "force": force,
                    "limit": limit,
                    "query": query,
                    "model": model,
                    "max_chars": max_chars,
                }
            ),
        ),
    ).lastrowid

    sql = """
        SELECT c.id, c.citation_en, c.name_en, c.document_date_en, c.url_en, c.unofficial_text_en,
               cj.justice, cj.justice_role, cj.justice_region, cj.justice_confidence
        FROM case_justices cj
        JOIN cases c ON c.id = cj.case_id
        {fts_join}
        LEFT JOIN decision_analysis da
            ON da.case_id = cj.case_id AND da.justice = cj.justice
        WHERE c.processed = 1
          AND c.document_date_en >= ?
          {fts_where}
    """
    params: list[object] = [DEFAULT_START_DATE]
    fts_query = ""
    fts_join = ""
    fts_where = ""
    if query:
        fts_query = build_fts_query(query)
        fts_join = "JOIN cases_fts ON cases_fts.rowid = c.rowid"
        fts_where = "AND cases_fts MATCH ?"
        params.append(fts_query)
    if canonical:
        sql += " AND cj.justice = ?"
        params.append(canonical)
    if not force:
        sql += " AND da.id IS NULL"
    sql = sql.format(fts_join=fts_join, fts_where=fts_where)
    sql += " ORDER BY c.document_date_en DESC, c.citation_en"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)

    stats = Counter()
    try:
        for row in conn.execute(sql, params):
            stats["processed"] += 1
            try:
                if method.startswith("llm"):
                    analysis = extract_decision_analysis_with_openai(
                        row,
                        row,
                        model=model,
                        api_key=openai_api_key,
                        base_url=openai_base_url,
                        max_chars=max_chars,
                    )
                else:
                    analysis = extract_decision_analysis(row, row)
                upsert_decision_analysis(conn, analysis)
                stats["matched"] += 1
            except Exception as exc:  # pragma: no cover - defensive batch accounting
                stats["failed"] += 1
                stats[f"error:{type(exc).__name__}"] += 1
        completed_at = datetime.now(UTC).isoformat(timespec="seconds")
        conn.execute(
            """
            UPDATE analysis_jobs
            SET status = 'completed',
                completed_at = ?,
                processed = ?,
                matched = ?,
                failed = ?,
                details = ?
            WHERE id = ?
            """,
            (
                completed_at,
                stats["processed"],
                stats["matched"],
                stats["failed"],
                json.dumps(dict(stats)),
                job_id,
            ),
        )
        result = dict(stats)
        result.update({"job_id": job_id, "status": "completed"})
        return result
    except Exception:
        completed_at = datetime.now(UTC).isoformat(timespec="seconds")
        conn.execute(
            """
            UPDATE analysis_jobs
            SET status = 'failed', completed_at = ?, processed = ?, matched = ?, failed = ?, details = ?
            WHERE id = ?
            """,
            (completed_at, stats["processed"], stats["matched"], stats["failed"], json.dumps(dict(stats)), job_id),
        )
        raise


def judge_deep_profile(
    conn: sqlite3.Connection,
    justice: str,
    motion_type: str = "",
    size: int = 20,
) -> dict:
    canonical = resolve_justice_name(conn, justice)
    if not canonical:
        return {"error": f"No active ONSC judicial officer matched: {justice}"}

    params: list[object] = [canonical]
    where = "WHERE justice = ?"
    if motion_type:
        where += " AND motion_type LIKE ?"
        params.append(f"%{motion_type}%")

    rows = conn.execute(
        f"""
        SELECT *
        FROM decision_analysis
        {where}
        ORDER BY document_date_en DESC
        LIMIT ?
        """,
        params + [max(1, min(size, 100))],
    ).fetchall()

    total = conn.execute(
        f"SELECT COUNT(*) AS n FROM decision_analysis {where}",
        params,
    ).fetchone()["n"]
    motion_counts = [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT motion_type, COUNT(*) AS n
            FROM decision_analysis
            {where}
            GROUP BY motion_type
            ORDER BY n DESC
            LIMIT 12
            """,
            params,
        ).fetchall()
    ]
    outcome_counts = [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT outcome, COUNT(*) AS n
            FROM decision_analysis
            {where}
            GROUP BY outcome
            ORDER BY n DESC
            LIMIT 12
            """,
            params,
        ).fetchall()
    ]
    method_counts = [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT analysis_method, analysis_model, COUNT(*) AS n
            FROM decision_analysis
            {where}
            GROUP BY analysis_method, analysis_model
            ORDER BY n DESC
            LIMIT 12
            """,
            params,
        ).fetchall()
    ]

    test_counter: Counter[str] = Counter()
    evidence_counter: Counter[str] = Counter()
    authority_counter: Counter[str] = Counter()
    examples = []
    for row in rows:
        item = decision_analysis_row_to_dict(row)
        for test in item.get("legal_tests_applied", []):
            test_counter[test.get("test") or test.get("text") or "unknown"] += 1
        for factor in item.get("key_evidence_factors", []):
            evidence_counter[factor.get("signal") or factor.get("factor") or factor.get("treatment") or factor.get("text") or "unknown"] += 1
        for authority in item.get("authorities_relied_on", []):
            authority_counter[authority.get("citation") or authority.get("name") or "unknown"] += 1
        examples.append(
            {
                "citation_en": item["citation_en"],
                "name_en": item["name_en"],
                "document_date_en": item["document_date_en"],
                "motion_type": item["motion_type"],
                "outcome": item["outcome"],
                "arguments_accepted": item["arguments_accepted"][:3],
                "arguments_rejected": item["arguments_rejected"][:3],
                "analysis_method": item["analysis_method"],
                "analysis_model": item["analysis_model"],
                "confidence": item["confidence"],
            }
        )

    return {
        "justice": canonical,
        "motion_type_filter": motion_type,
        "analyzed_cases": total,
        "sampled_cases": len(rows),
        "analysis_method_counts": method_counts,
        "motion_type_counts": motion_counts,
        "outcome_counts": outcome_counts,
        "recurring_legal_tests": test_counter.most_common(12),
        "recurring_evidence_signals": evidence_counter.most_common(12),
        "recurring_authorities": authority_counter.most_common(12),
        "recent_examples": examples,
        "limitations": [
            "LLM rows are contextual extraction; heuristic rows are research leads only.",
            "Use cited examples and full decisions before making substantive claims.",
            "Publication bias and unmatched historical cases may affect the profile.",
        ],
    }


def assess_judge_argument_response(
    conn: sqlite3.Connection,
    justice: str,
    legal_argument: str,
    motion_type: str = "",
    size: int = 10,
) -> dict:
    canonical = resolve_justice_name(conn, justice)
    if not canonical:
        return {"error": f"No active ONSC judicial officer matched: {justice}"}

    terms = extract_terms(legal_argument)
    like_terms = terms[:8] or [legal_argument]
    params: list[object] = [canonical]
    where = "justice = ?"
    if motion_type:
        where += " AND motion_type LIKE ?"
        params.append(f"%{motion_type}%")
    term_clauses = []
    for term in like_terms:
        term_clauses.append(
            "(arguments_raised LIKE ? OR arguments_accepted LIKE ? OR arguments_rejected LIKE ? OR legal_tests_applied LIKE ? OR key_evidence_factors LIKE ? OR source_excerpt LIKE ?)"
        )
        wildcard = f"%{term}%"
        params.extend([wildcard, wildcard, wildcard, wildcard, wildcard, wildcard])
    if term_clauses:
        where += " AND (" + " OR ".join(term_clauses) + ")"

    rows = conn.execute(
        f"""
        SELECT *
        FROM decision_analysis
        WHERE {where}
        ORDER BY document_date_en DESC
        LIMIT ?
        """,
        params + [max(1, min(size, 50))],
    ).fetchall()
    analyses = [decision_analysis_row_to_dict(row) for row in rows]
    method_counts = Counter((item.get("analysis_method"), item.get("analysis_model")) for item in analyses)

    accepted = []
    rejected = []
    evidence = []
    tests = []
    authorities = []
    for item in analyses:
        accepted.extend(item.get("arguments_accepted", []))
        rejected.extend(item.get("arguments_rejected", []))
        evidence.extend(item.get("key_evidence_factors", []))
        tests.extend(item.get("legal_tests_applied", []))
        authorities.extend(item.get("authorities_relied_on", []))

    return {
        "justice": canonical,
        "legal_argument": legal_argument,
        "motion_type_filter": motion_type,
        "matched_analyzed_cases": len(analyses),
        "analysis_method_counts": [
            {"analysis_method": method[0], "analysis_model": method[1], "n": count}
            for method, count in method_counts.most_common()
        ],
        "query_terms_used": terms,
        "likely_pressure_points": summarize_pressure_points(accepted, rejected, evidence, tests),
        "accepted_argument_examples": accepted[:8],
        "rejected_argument_examples": rejected[:8],
        "evidence_factors": evidence[:10],
        "legal_tests": tests[:10],
        "authorities": authorities[:10],
        "supporting_cases": [
            {
                "citation_en": item["citation_en"],
                "name_en": item["name_en"],
                "document_date_en": item["document_date_en"],
                "motion_type": item["motion_type"],
                "outcome": item["outcome"],
                "source_excerpt": item["source_excerpt"],
                "analysis_method": item["analysis_method"],
                "analysis_model": item["analysis_model"],
                "confidence": item["confidence"],
            }
            for item in analyses
        ],
        "limitations": [
            "This assessment is based on stored structured extraction from analyzed decisions.",
            "LLM rows support stronger contextual summaries than heuristic rows, but both require verification against the decision.",
            "It identifies likely analytical pressure points, not a predicted outcome.",
            "Read the supporting cases and verify paragraphs before relying on the assessment.",
        ],
    }


def fetch_case_for_analysis(conn: sqlite3.Connection, citation: str = "", case_id: str = "") -> sqlite3.Row | None:
    if case_id:
        return conn.execute("SELECT * FROM cases WHERE id = ? AND processed = 1", (case_id,)).fetchone()
    normalized = re.sub(r"\s+", " ", citation.strip()).upper()
    row = conn.execute(
        "SELECT * FROM cases WHERE UPPER(REPLACE(citation_en, '  ', ' ')) = ? AND processed = 1",
        (normalized,),
    ).fetchone()
    if row:
        return row
    return conn.execute(
        "SELECT * FROM cases WHERE citation_en LIKE ? AND processed = 1 LIMIT 1",
        (f"%{citation.strip()}%",),
    ).fetchone()


def linked_justices_for_case(conn: sqlite3.Connection, case_id: str, justice: str = "") -> list[dict]:
    params: list[object] = [case_id]
    sql = "SELECT * FROM case_justices WHERE case_id = ?"
    canonical = ""
    if justice:
        canonical = resolve_justice_name(conn, justice) or justice
        sql += " AND justice = ?"
        params.append(canonical)
    sql += " ORDER BY position, justice"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def extract_decision_analysis(case_row: sqlite3.Row, linked_justice: sqlite3.Row | dict) -> dict:
    text = case_row["unofficial_text_en"] or ""
    paragraphs = split_paragraphs(text)
    lower = text.lower()
    motion_type = detect_motion_type(case_row["name_en"] or "", text)
    outcome, relief_granted = detect_outcome(text)
    relief_sought = detect_relief_sought(text)
    raised = extract_argument_snippets(paragraphs, "raised")
    accepted = extract_argument_snippets(paragraphs, "accepted")
    rejected = extract_argument_snippets(paragraphs, "rejected")
    tests = extract_legal_tests(paragraphs, lower)
    evidence = extract_evidence_factors(paragraphs)
    authorities = extract_authorities(text)
    warnings = []
    if outcome == "unknown":
        warnings.append("Outcome could not be confidently classified.")
    if not raised:
        warnings.append("No party argument snippets were detected by heuristics.")

    confidence = 0.35
    if motion_type != "unknown":
        confidence += 0.15
    if outcome != "unknown":
        confidence += 0.2
    if accepted or rejected:
        confidence += 0.15
    if tests:
        confidence += 0.1
    if evidence:
        confidence += 0.05

    return {
        "case_id": case_row["id"],
        "justice": linked_justice["justice"],
        "citation_en": case_row["citation_en"],
        "name_en": case_row["name_en"],
        "document_date_en": case_row["document_date_en"],
        "motion_type": motion_type,
        "procedural_posture": detect_procedural_posture(text, motion_type),
        "outcome": outcome,
        "relief_sought": relief_sought,
        "relief_granted": relief_granted,
        "arguments_raised": raised,
        "arguments_accepted": accepted,
        "arguments_rejected": rejected,
        "legal_tests_applied": tests,
        "key_evidence_factors": evidence,
        "authorities_relied_on": authorities,
        "analysis_method": "heuristic_v1",
        "analysis_model": "deterministic",
        "analyzed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "confidence": round(min(confidence, 0.9), 2),
        "source_excerpt": excerpt(text, " ".join([motion_type, outcome]), 1400),
        "warnings": warnings,
    }


def extract_decision_analysis_with_openai(
    case_row: sqlite3.Row,
    linked_justice: sqlite3.Row | dict,
    model: str = "",
    api_key: str = "",
    base_url: str = "",
    max_chars: int = 60000,
) -> dict:
    """Use an OpenAI-compatible chat-completions API for contextual extraction.

    The deterministic extractor is still used as a fallback and as metadata
    scaffolding. This keeps batch jobs useful when an individual API call fails
    without hiding which rows are heuristic rather than LLM-derived.
    """
    fallback = extract_decision_analysis(case_row, linked_justice)
    api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
    model = model or os.environ.get("OPENLAW_ANALYSIS_MODEL", "")
    if not api_key:
        fallback["warnings"].append("OPENAI_API_KEY was not set; heuristic fallback was used.")
        return fallback
    if not model:
        fallback["warnings"].append("No model was provided; set --model or OPENLAW_ANALYSIS_MODEL. Heuristic fallback was used.")
        return fallback

    text = trim_decision_for_llm(case_row["unofficial_text_en"] or "", max_chars=max_chars)
    payload = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "You extract structured legal analytics from Ontario Superior Court decisions. "
                    "Return only JSON. Do not infer judicial philosophy. Extract what the decision says, "
                    "including paragraph references when available. If a field is not supported by the text, "
                    "use an empty string, empty array, or outcome 'unknown'."
                ),
            },
            {
                "role": "user",
                "content": build_decision_analysis_prompt(case_row, linked_justice, text),
            },
        ],
    }
    endpoint = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    request = Request(
        f"{endpoint}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=120) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:800]
        fallback["warnings"].append(f"OpenAI API error {exc.code}: {body}")
        return fallback
    except Exception as exc:
        fallback["warnings"].append(f"OpenAI API extraction failed: {type(exc).__name__}: {exc}")
        return fallback

    try:
        content = raw["choices"][0]["message"]["content"]
        extracted = json.loads(content)
    except Exception as exc:
        fallback["warnings"].append(f"OpenAI API returned unparsable JSON: {type(exc).__name__}")
        return fallback

    analysis = merge_llm_decision_analysis(fallback, extracted)
    analysis["analysis_method"] = "llm_v1"
    analysis["analysis_model"] = model
    analysis["analyzed_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    analysis["warnings"] = normalize_string_list(extracted.get("warnings")) + fallback.get("warnings", [])
    analysis["confidence"] = normalize_confidence(extracted.get("confidence"), default=0.75)
    return analysis


def trim_decision_for_llm(text: str, max_chars: int = 60000) -> str:
    compact = re.sub(r"\n{3,}", "\n\n", text or "").strip()
    if len(compact) <= max_chars:
        return compact
    head = compact[: max_chars // 2]
    tail = compact[-(max_chars // 2) :]
    return f"{head}\n\n[... middle of decision omitted for cost control ...]\n\n{tail}"


def build_decision_analysis_prompt(case_row: sqlite3.Row, linked_justice: sqlite3.Row | dict, text: str) -> str:
    schema = {
        "motion_type": "short label, e.g. summary judgment, costs, leave to appeal",
        "procedural_posture": "short label",
        "outcome": "granted, dismissed, granted in part, allowed, denied, stayed, adjourned, unknown, or a short equivalent",
        "relief_sought": "what the moving/applying/appealing party sought",
        "relief_granted": "what the court ordered or refused",
        "arguments_raised": [
            {
                "party": "moving party/responding party/appellant/respondent/etc.",
                "argument": "argument summary",
                "paragraph_refs": ["1", "2"],
                "text": "short supporting excerpt",
            }
        ],
        "arguments_accepted": [
            {
                "party": "party if known",
                "argument": "accepted argument summary",
                "reasoning": "why it was accepted",
                "paragraph_refs": ["1"],
                "text": "short supporting excerpt",
            }
        ],
        "arguments_rejected": [
            {
                "party": "party if known",
                "argument": "rejected argument summary",
                "reasoning": "why it was rejected",
                "paragraph_refs": ["1"],
                "text": "short supporting excerpt",
            }
        ],
        "legal_tests_applied": [
            {
                "test": "name of test/framework",
                "authority": "case/statute/rule if stated",
                "application": "how the judge applied it",
                "paragraph_refs": ["1"],
            }
        ],
        "key_evidence_factors": [
            {
                "factor": "evidence or evidentiary gap treated as important",
                "treatment": "persuasive/not persuasive/insufficient/etc.",
                "paragraph_refs": ["1"],
                "text": "short supporting excerpt",
            }
        ],
        "authorities_relied_on": [
            {
                "citation": "neutral citation or statute/rule",
                "name": "case/statute name if available",
                "use": "what proposition it supported",
                "paragraph_refs": ["1"],
            }
        ],
        "source_excerpt": "best compact excerpt supporting the outcome and main reasoning",
        "confidence": 0.0,
        "warnings": ["short caveats about ambiguity, OCR, missing disposition, etc."],
    }
    return (
        f"Case: {case_row['citation_en']} -- {case_row['name_en']}\n"
        f"Date: {case_row['document_date_en']}\n"
        f"Judicial officer to analyze: {linked_justice['justice']}\n\n"
        "Extract this JSON schema. Keep excerpts short and quote only the minimum needed. "
        "Do not include legal advice or predictions.\n\n"
        f"Schema:\n{json.dumps(schema, indent=2)}\n\n"
        f"Decision text:\n{text}"
    )


def merge_llm_decision_analysis(fallback: dict, extracted: dict) -> dict:
    merged = dict(fallback)
    for key in [
        "motion_type",
        "procedural_posture",
        "outcome",
        "relief_sought",
        "relief_granted",
        "source_excerpt",
    ]:
        value = extracted.get(key)
        if isinstance(value, str) and value.strip():
            merged[key] = value.strip()
    for key in [
        "arguments_raised",
        "arguments_accepted",
        "arguments_rejected",
        "legal_tests_applied",
        "key_evidence_factors",
        "authorities_relied_on",
    ]:
        merged[key] = normalize_object_list(extracted.get(key))
    return merged


def normalize_object_list(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    normalized = []
    for item in value:
        if isinstance(item, dict):
            normalized.append({str(k): v for k, v in item.items() if v not in (None, "", [], {})})
        elif isinstance(item, str) and item.strip():
            normalized.append({"text": item.strip()})
    return normalized[:25]


def normalize_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()][:20]


def normalize_confidence(value: object, default: float = 0.7) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        confidence = default
    return round(max(0.0, min(confidence, 1.0)), 2)


def upsert_decision_analysis(conn: sqlite3.Connection, analysis: dict) -> None:
    conn.execute(
        """
        INSERT INTO decision_analysis (
            case_id, justice, citation_en, name_en, document_date_en, motion_type,
            procedural_posture, outcome, relief_sought, relief_granted,
            arguments_raised, arguments_accepted, arguments_rejected,
            legal_tests_applied, key_evidence_factors, authorities_relied_on,
            analysis_method, analysis_model, analyzed_at, confidence, source_excerpt, warnings
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(case_id, justice) DO UPDATE SET
            citation_en=excluded.citation_en,
            name_en=excluded.name_en,
            document_date_en=excluded.document_date_en,
            motion_type=excluded.motion_type,
            procedural_posture=excluded.procedural_posture,
            outcome=excluded.outcome,
            relief_sought=excluded.relief_sought,
            relief_granted=excluded.relief_granted,
            arguments_raised=excluded.arguments_raised,
            arguments_accepted=excluded.arguments_accepted,
            arguments_rejected=excluded.arguments_rejected,
            legal_tests_applied=excluded.legal_tests_applied,
            key_evidence_factors=excluded.key_evidence_factors,
            authorities_relied_on=excluded.authorities_relied_on,
            analysis_method=excluded.analysis_method,
            analysis_model=excluded.analysis_model,
            analyzed_at=excluded.analyzed_at,
            confidence=excluded.confidence,
            source_excerpt=excluded.source_excerpt,
            warnings=excluded.warnings
        """,
        (
            analysis["case_id"],
            analysis["justice"],
            analysis.get("citation_en"),
            analysis.get("name_en"),
            analysis.get("document_date_en"),
            analysis.get("motion_type"),
            analysis.get("procedural_posture"),
            analysis.get("outcome"),
            analysis.get("relief_sought"),
            analysis.get("relief_granted"),
            json.dumps(analysis.get("arguments_raised", []), ensure_ascii=False),
            json.dumps(analysis.get("arguments_accepted", []), ensure_ascii=False),
            json.dumps(analysis.get("arguments_rejected", []), ensure_ascii=False),
            json.dumps(analysis.get("legal_tests_applied", []), ensure_ascii=False),
            json.dumps(analysis.get("key_evidence_factors", []), ensure_ascii=False),
            json.dumps(analysis.get("authorities_relied_on", []), ensure_ascii=False),
            analysis.get("analysis_method", "heuristic_v1"),
            analysis.get("analysis_model", "deterministic"),
            analysis.get("analyzed_at"),
            analysis.get("confidence"),
            analysis.get("source_excerpt"),
            json.dumps(analysis.get("warnings", []), ensure_ascii=False),
        ),
    )


def decision_analysis_row_to_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    for key in [
        "arguments_raised",
        "arguments_accepted",
        "arguments_rejected",
        "legal_tests_applied",
        "key_evidence_factors",
        "authorities_relied_on",
        "warnings",
    ]:
        data[key] = json.loads(data[key] or "[]")
    return data


def split_paragraphs(text: str) -> list[dict]:
    blocks = [re.sub(r"\s+", " ", block).strip() for block in re.split(r"\n\s*\n|\r\n\s*\r\n", text or "")]
    paragraphs = []
    for idx, block in enumerate(block for block in blocks if block):
        number_match = re.match(r"^\[?(\d{1,4})\]?\s+", block)
        paragraphs.append(
            {
                "number": number_match.group(1) if number_match else "",
                "index": idx,
                "text": block,
            }
        )
    return paragraphs


def detect_motion_type(name: str, text: str) -> str:
    sample = f"{name}\n{text[:9000]}".lower()
    rules = [
        ("summary judgment", r"\bsummary judgment\b"),
        ("leave to appeal", r"\bleave to appeal\b"),
        ("costs", r"\bcosts endorsement\b|\bcosts submissions\b|\bcosts of (this|the)"),
        ("injunction", r"\binjunction\b"),
        ("motion to strike", r"\bstrike\b|\brule 21\b|\bno reasonable cause of action\b"),
        ("dismissal for delay", r"\bdismiss(al)? for delay\b|\brule 24\b"),
        ("judicial review", r"\bjudicial review\b|\bdivisional court\b"),
        ("appeal", r"\bappeal\b|\bappellant\b|\brespondent\b"),
        ("family motion", r"\bfamily law rules\b|\bparenting\b|\bchild support\b|\bspousal support\b"),
        ("criminal sentencing", r"\breasons for sentence\b|\bsentence\b|\boffender\b"),
        ("criminal trial", r"\breasonable doubt\b|\bvoir dire\b|\baccused\b"),
        ("certification", r"\bcertification\b|\bclass proceeding\b|\bclass action\b"),
        ("certificate of pending litigation", r"\bcertificate of pending litigation\b|\bcpl\b"),
        ("receivership/insolvency", r"\breceiver\b|\binsolvency\b|\bcompanies' creditors arrangement\b|\bccaa\b"),
    ]
    for label, pattern in rules:
        if re.search(pattern, sample):
            return label
    if re.search(r"\bmotion\b", sample):
        return "motion"
    if re.search(r"\bapplication\b", sample):
        return "application"
    return "unknown"


def detect_procedural_posture(text: str, motion_type: str) -> str:
    lower = text[:9000].lower()
    if "endorsement" in lower:
        return "endorsement"
    if "reasons for decision" in lower:
        return "reasons for decision"
    if "reasons for judgment" in lower:
        return "reasons for judgment"
    if motion_type != "unknown":
        return motion_type
    return "unknown"


def detect_outcome(text: str) -> tuple[str, str]:
    tail = re.sub(r"\s+", " ", (text or "")[-7000:]).lower()
    patterns = [
        ("granted in part", r"\b(granted|allowed)\s+in\s+part\b|\bpartially\s+(granted|allowed)\b"),
        ("dismissed", r"\b(motion|application|appeal|claim|action)\s+is\s+dismissed\b|\bi\s+dismiss\b|\bshall be dismissed\b"),
        ("granted", r"\b(motion|application|appeal|order|relief)\s+is\s+granted\b|\bi\s+grant\b|\bshall be granted\b"),
        ("allowed", r"\bappeal\s+is\s+allowed\b|\bapplication\s+is\s+allowed\b|\bi\s+would\s+allow\b"),
        ("denied", r"\bclaim\s+for\s+.*\s+is\s+denied\b|\brelief\s+.*\s+is\s+denied\b"),
        ("stayed", r"\b(stay|stayed)\b"),
        ("adjourned", r"\badjourned\b"),
    ]
    for label, pattern in patterns:
        match = re.search(pattern, tail)
        if match:
            return label, sentence_around(tail, match.start(), 500)
    return "unknown", ""


def detect_relief_sought(text: str) -> str:
    paragraphs = split_paragraphs((text or "")[:12000])
    for para in paragraphs[:20]:
        if re.search(r"\b(seeks?|requests?|asks?|moves?|applies?)\b", para["text"], flags=re.I):
            return para["text"][:1000]
    return ""


def extract_argument_snippets(paragraphs: list[dict], mode: str) -> list[dict]:
    if mode == "raised":
        pattern = r"\b(submits?|argues?|contends?|position is|says|asserts?)\b"
    elif mode == "accepted":
        pattern = r"\b(i accept|i agree|i am satisfied|i find|i conclude|i would accept|persuaded)\b"
    else:
        pattern = r"\b(i do not accept|i reject|i disagree|not persuaded|no merit|fails?|untenable|insufficient)\b"
    items = []
    for para in paragraphs:
        text = para["text"]
        if len(text) > 1800:
            continue
        if re.search(pattern, text, flags=re.I):
            items.append(
                {
                    "paragraph": para["number"],
                    "text": text[:1000],
                    "signal": mode,
                }
            )
        if len(items) >= 12:
            break
    return items


def extract_legal_tests(paragraphs: list[dict], lower_text: str) -> list[dict]:
    tests = [
        ("RJR-MacDonald injunction test", r"\brjr-?macdonald\b|\bserious issue\b|\birreparable harm\b|\bbalance of convenience\b"),
        ("Hryniak summary judgment framework", r"\bhryniak\b|\bno genuine issue requiring a trial\b"),
        ("Vavilov reasonableness review", r"\bvavilov\b|\breasonableness review\b"),
        ("Palmer fresh evidence test", r"\bpalmer\b|\bfresh evidence\b"),
        ("Grant exclusion of evidence test", r"\br\.?\s*v\.?\s*grant\b|\bs\.?\s*24\(2\)\b"),
        ("Rule 21 pleadings test", r"\brule 21\b|\bplain and obvious\b"),
        ("Costs discretion/proportionality", r"\bsection 131\b|\bcourts of justice act\b|\bpartial indemnity\b|\bsubstantial indemnity\b|\bproportionality\b"),
        ("Family Law Rules costs", r"\bfamily law rules\b|\brule 24\b"),
        ("Leave to appeal test", r"\bleave to appeal\b|\bconflicting decision\b|\bgood reason to doubt\b"),
        ("Certificate of pending litigation test", r"\bcertificate of pending litigation\b|\bcpl\b"),
    ]
    found = []
    for label, pattern in tests:
        if re.search(pattern, lower_text, flags=re.I):
            snippet = ""
            paragraph = ""
            for para in paragraphs:
                if re.search(pattern, para["text"], flags=re.I):
                    snippet = para["text"][:800]
                    paragraph = para["number"]
                    break
            found.append({"test": label, "paragraph": paragraph, "text": snippet})
    return found[:12]


def extract_evidence_factors(paragraphs: list[dict]) -> list[dict]:
    pattern = r"\b(no evidence|insufficient evidence|evidence shows|record shows|affidavit|cross-examination|credibility|expert evidence|documentary evidence|onus|burden)\b"
    items = []
    for para in paragraphs:
        text = para["text"]
        if len(text) <= 1800 and re.search(pattern, text, flags=re.I):
            signal = re.search(pattern, text, flags=re.I)
            items.append(
                {
                    "paragraph": para["number"],
                    "signal": signal.group(0).lower() if signal else "evidence",
                    "text": text[:900],
                }
            )
        if len(items) >= 12:
            break
    return items


def extract_authorities(text: str) -> list[dict]:
    citations = []
    seen = set()
    patterns = [
        r"\b\d{4}\s+(?:SCC|ONCA|ONSC|ONCJ|ONSC\s*Div\s*Ct|FC|FCA|CanLII)\s+\d+\b",
        r"\b[A-Z][A-Za-z.'’ -]+\s+v\.?\s+[A-Z][A-Za-z0-9().'’& -]+,\s+\d{4}\s+[A-Z]{2,6}\s+\d+\b",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text or ""):
            value = re.sub(r"\s+", " ", match.group(0)).strip()
            key = value.lower()
            if key in seen:
                continue
            seen.add(key)
            citations.append({"citation": value, "context": sentence_around(text, match.start(), 450)})
            if len(citations) >= 25:
                return citations
    return citations


def sentence_around(text: str, pos: int, length: int = 500) -> str:
    compact = re.sub(r"\s+", " ", text or "").strip()
    pos = max(0, min(pos, len(compact)))
    start = max(0, compact.rfind(". ", 0, pos - 1))
    end = compact.find(". ", pos + 1)
    if end < 0:
        end = min(len(compact), pos + length)
    return compact[start:end].strip(" .")[:length]


def summarize_pressure_points(
    accepted: list[dict],
    rejected: list[dict],
    evidence: list[dict],
    tests: list[dict],
) -> list[str]:
    points = []
    if rejected:
        points.append("Prior extracted decisions include rejection-language near similar argument terms; inspect rejected_argument_examples for evidentiary or doctrinal gaps.")
    if accepted:
        points.append("Prior extracted decisions include acceptance-language near similar argument terms; inspect accepted_argument_examples for successful framing.")
    evidence_signals = Counter(
        item.get("signal") or item.get("factor") or item.get("treatment") or "evidence"
        for item in evidence
    )
    for signal, _ in evidence_signals.most_common(3):
        points.append(f"Evidence signal to check: {signal}.")
    for test in tests[:3]:
        label = test.get("test") or "legal test"
        points.append(f"Likely legal framework to address: {label}.")
    if not points:
        points.append("No strong structured treatment pattern was found; broaden the query or run more decision analysis for this judge.")
    return points[:8]


def argument_history(
    conn: sqlite3.Connection,
    justice: str,
    legal_argument: str,
    size: int = 20,
) -> dict:
    data = judge_cases(conn, justice, query=legal_argument, size=size, sort_results="newest_first")
    if "error" in data:
        return data
    canonical = data["justice"]
    evidence: list[dict] = []
    for case in data["cases"]:
        full = conn.execute(
            "SELECT unofficial_text_en FROM cases WHERE citation_en = ? LIMIT 1",
            (case["citation_en"],),
        ).fetchone()
        text = full["unofficial_text_en"] if full else ""
        evidence.append(
            {
                "citation_en": case["citation_en"],
                "name_en": case["name_en"],
                "document_date_en": case["document_date_en"],
                "url_en": case["url_en"],
                "responsive_excerpt": excerpt(text, legal_argument, 1400),
            }
        )
    return {
        "justice": canonical,
        "legal_argument": legal_argument,
        "matched_cases": len(evidence),
        "evidence": evidence,
    }


def forecast_argument_response(
    conn: sqlite3.Connection,
    justice: str,
    legal_argument: str,
    size: int = 12,
) -> dict:
    history = argument_history(conn, justice, legal_argument, size)
    if "error" in history:
        return history
    cases = history.get("evidence", [])
    terms = extract_terms(legal_argument)
    recurring = Counter()
    for case in cases:
        text = case.get("responsive_excerpt", "").lower()
        for signal in [
            "burden",
            "evidence",
            "discretion",
            "prejudice",
            "proportionality",
            "fairness",
            "credibility",
            "reasonableness",
            "public interest",
            "delay",
            "costs",
            "jurisdiction",
        ]:
            if signal in text:
                recurring[signal] += 1
    confidence = 0.0 if not cases else min(0.85, 0.25 + math.log(len(cases) + 1, 10))
    return {
        "justice": history["justice"],
        "legal_argument": legal_argument,
        "forecast_type": "evidence_based_argument_response",
        "confidence": round(confidence, 2),
        "likely_response_framework": [
            item
            for item, _ in recurring.most_common(8)
        ],
        "query_terms_used": terms,
        "supporting_cases": cases,
        "limitations": [
            "This forecasts analytical themes from published reasons, not an outcome.",
            "Publication bias, record differences, procedural posture, and later law can change the response.",
            "Use this as a research aid requiring lawyer review, not as legal advice.",
        ],
    }


def build_fts_query(query: str) -> str:
    terms = extract_terms(query)
    if not terms:
        return '""'
    return " OR ".join(f'"{term}"' for term in terms[:12])


def extract_terms(query: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z'-]{2,}", query.lower())
    terms: list[str] = []
    for word in words:
        word = word.strip("'")
        if word not in STOPWORDS and word not in terms:
            terms.append(word)
    return terms


def excerpt(text: str, query: str = "", length: int = 1000) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    terms = extract_terms(query)
    lower = text.lower()
    pos = 0
    for term in terms:
        found = lower.find(term)
        if found >= 0:
            pos = max(0, found - length // 3)
            break
    return text[pos : pos + length]


def classify_areas(name: str, text: str) -> list[str]:
    sample = f"{name}\n{text[:6000]}".lower()
    rules = {
        "family": r"\bfamily|divorce|parenting|child support|spousal|custody|access\b",
        "criminal": r"\bcriminal|charter|sentence|bail|accused|crown|reasonable doubt\b",
        "civil motion": r"\bsummary judgment|motion|injunction|dismiss|strike\b",
        "commercial": r"\bcontract|shareholder|oppression|receivership|bankruptcy|insolvency|franchise\b",
        "estates": r"\bestate|will|trustee|capacity|probate\b",
        "employment": r"\bemployment|wrongful dismissal|termination|workplace\b",
        "tort": r"\bnegligence|duty of care|damages|liability|motor vehicle\b",
        "class actions": r"\bclass action|certification|common issues\b",
        "judicial review": r"\bjudicial review|administrative|tribunal|reasonableness\b",
        "costs": r"\bcosts|substantial indemnity|partial indemnity\b",
    }
    return [label for label, pattern in rules.items() if re.search(pattern, sample)]


def rows_to_json(data: object) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)
