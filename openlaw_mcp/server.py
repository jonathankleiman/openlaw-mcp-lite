#!/usr/bin/env python3
"""
OpenLaw MCP Server — all of Canadian law in one place.

Everything served from a local SQLite database: Ontario trial courts,
appellate courts, federal courts, tribunals, and legislation.

Usage:
    python -m openlaw_mcp                    # stdio (Claude Code)
    python -m openlaw_mcp --transport http   # HTTP server on port 8001
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import db
from .docgen import create_memo, create_research_log, update_research_log


def configured_allowed_hosts() -> list[str]:
    raw = os.environ.get(
        "OPENLAW_MCP_ALLOWED_HOSTS",
        "openlaw-mcp.railway.internal:*,127.0.0.1:*,localhost:*",
    )
    return [host.strip() for host in raw.split(",") if host.strip()]


mcp = FastMCP(
    "OpenLaw — Canadian Legal Data",
    instructions=(
        "All of Canadian law in one place. "
        "Search and retrieve court decisions and legislation across every jurisdiction, all served from a local database. "
        "Cases: Ontario trial courts (ONCJ, ONSC, ONSCDC, ONSCSM), Ontario IPC (ONIPC), plus SCC, ONCA, FCA, FC, BCCA, BCSC, NSCA, NSSC, TCC, and more from A2AJ's open data. "
        "Laws: Federal, Ontario, and BC statutes and regulations with structured sections. "
        "Run `python tools/sync_a2aj.py` to pull the latest data. "
        "For judicial analytics about current Ontario Superior Court judicial officers, use the dedicated ONSC tools instead of broad search. "
        "Start with judicial_analytics_status when coverage matters, then list_current_onsc_justices to resolve a name, get_judge_cases to retrieve that judge's matched cases, judge_argument_history to find direct treatment of an issue, and analyze_judge_style for a raw evidence packet. "
        "CRITICAL: analyze_judge_style returns keyword frequencies and case metadata, NOT contextual analysis. Never characterize a judge's philosophy, orientation, or style from keyword counts alone (e.g., do not say a judge is 'fairness-oriented' because the word 'fairness' appears often). Present frequencies as frequencies and label any inferences as hypotheses. For actual argument-style analysis, use judge_argument_history to see how the judge engaged with specific issues in context. "
        "For deeper judicial analytics, first call decision_analysis_status. If structured rows exist for the judge, use get_judge_deep_profile for outcome/test/evidence/authority patterns and assess_judge_argument_response for a specific legal argument. These deeper tools read stored case-by-case extraction. Rows marked llm_v1 support stronger contextual summaries than keyword counts; rows marked heuristic_v1 are research leads only. If deep coverage is thin, tell the user to run the offline tools/analyze_judge_decisions.py batch extractor against the most recent or most relevant cases. "
        "Use forecast_judge_argument_response only as a cautious, evidence-based forecast of likely analytical themes, not as an outcome prediction or legal advice. "
        "Associate judge is the normalized role for current ONSC associate judges; older source text may say Master, Case Management Master, Associate Justice, or A.J. and should be treated as historical aliases. "
        "For noteup research (checking if a case is still good law, finding citing cases, or finding cases that cite legislation), "
        "use noteup_case or noteup_legislation. Start with noteup_status to check index coverage. "
        "noteup_case returns a good-law assessment (good law / caution / negative treatment / overruled), "
        "a treatment breakdown, and the full list of citing cases with treatment context. "
        "noteup_legislation returns all cases citing a statute with a section-by-section breakdown. "
        "Both tools handle imperfect citations — variant spacing, punctuation, abbreviations, and (CanLII) suffixes are normalized automatically. "
        "Search results, snippets, and rankings are research leads, not authority for a proposition. Fetch and read the document before relying on or citing a proposition. "
        "If a search result contains an error, fix or reformulate the query; do not treat it as no results. If a search returns no results, try reasonable variants, broader terms, or name search before concluding no authority exists. "
        "When the user asks for deep, fulsome, comprehensive, or thorough legal analysis, take initiative: fetch and read candidate authorities, note up central cases or legislation, try reasonable search variants, and look for analogous fact patterns or adjacent doctrines where direct authority is thin. Keep ordinary quick-answer requests proportionate. "
        "Citation formatting is mandatory: every authority reference should be hyperlinked whenever a source URL is available, and every proposition should be pinpointed wherever paragraph/source anchors are actually available. Do not leave bare case citations, legislation citations, or authority names when the tool output provides a URL; if a URL is not in the current result but can be found with another OpenLaw fetch/search, get it before answering. Never invent URLs. Italicize legislation titles and case styles of cause. For legislation, hyperlink the statutory citation, e.g. *Excellent Care for All Act, 2010*, [SO 2010, c 14](URL). For decisions, hyperlink the neutral citation, e.g. *Governing Council of the Salvation Army in Canada v Patient Ombudsman*, [2022 ONSC 6563](URL). Pinpoints apply only where paragraph numbers are actually available in the source/tool output or known CanLII paragraph anchors. If paragraph numbers are unavailable or uncertain, never add, infer, or fabricate them. When paragraph pinpoints are available, write para or paras with no period, hyperlink the paragraph number itself rather than the word para, and construct CanLII paragraph links by appending #par plus the number to the CanLII URL, e.g. para [19](URL#par19). For ranges, hyperlink each number independently, e.g. paras [26](URL#par26)–[27](URL#par27)."
    ),
    transport_security=TransportSecuritySettings(
        allowed_hosts=configured_allowed_hosts(),
    ),
)

db_path = os.environ.get(
    "OPENLAW_DB",
    str(Path(__file__).parent.parent / "ontario_cases.db"),
)
def seed_database_if_needed(path: str) -> None:
    target = Path(path)
    if target.exists():
        return

    bucket = os.environ.get("OPENLAW_DB_SEED_S3_BUCKET")
    key = os.environ.get("OPENLAW_DB_SEED_S3_KEY")
    endpoint = os.environ.get("OPENLAW_DB_SEED_S3_ENDPOINT")
    if not bucket or not key:
        return

    import boto3

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(f"{target.suffix}.tmp")
    client = boto3.client(
        "s3",
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY"),
        endpoint_url=endpoint,
        region_name=os.environ.get("AWS_REGION") or os.environ.get("S3_REGION"),
    )
    client.download_file(bucket, key, str(tmp_path))
    tmp_path.replace(target)


seed_database_if_needed(db_path)
db.configure(db_path)


class BearerTokenMiddleware(BaseHTTPMiddleware):
    """Small deployment guard for private hosted MCP use."""

    def __init__(self, app, token: str):
        super().__init__(app)
        self.token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/healthz":
            return await call_next(request)

        expected = f"Bearer {self.token}"
        supplied = request.headers.get("authorization", "")
        if not hmac.compare_digest(supplied, expected):
            return JSONResponse(
                {"error": "Unauthorized"},
                headers={"WWW-Authenticate": "Bearer"},
                status_code=401,
            )

        return await call_next(request)


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_: Request) -> Response:
    return JSONResponse(
        {
            "status": "ok",
            "db_exists": Path(db_path).exists(),
            "db_path": db_path,
        }
    )


@mcp.tool()
async def coverage(doc_type: str = "cases") -> str:
    """Get statistics on available courts, date ranges, and document counts.

    Args:
        doc_type: "cases" for court decisions, "laws" for legislation
    """
    return json.dumps(db.coverage(doc_type), indent=2)


@mcp.tool()
async def fetch_document(
    citation: str,
    doc_type: str = "cases",
    start_char: int = 0,
    end_char: int = -1,
) -> str:
    """Retrieve the full text of a court decision or law by citation.

    Args:
        citation: Document citation (e.g. "2024 ONSC 7382", "2023 SCC 17", or "Criminal Code")
        doc_type: "cases" or "laws"
        start_char: Starting character position (default 0)
        end_char: Ending character position (default -1 for end)
    """
    if doc_type == "laws":
        result = db.fetch_law(citation, start_char, end_char)
    else:
        result = db.fetch(citation, start_char, end_char)

    if result:
        return json.dumps(result, indent=2)
    return json.dumps({"error": f"No document found for citation: {citation}"})


@mcp.tool()
async def search_legal_documents(
    query: str,
    search_type: str = "full_text",
    doc_type: str = "cases",
    size: int = 10,
    sort_results: str = "default",
    dataset: str = "",
    start_date: str | None = None,
    end_date: str | None = None,
) -> str:
    """Search across Canadian court decisions and legislation.

    All data is served from the local database. Run `python tools/sync_a2aj.py`
    to pull the latest from A2AJ's HuggingFace datasets.

    Args:
        query: Search terms. Supports AND, OR, NOT, quotes, wildcards (*), and proximity ("A B"~3, translated to SQLite FTS5 NEAR syntax). Invalid full-text syntax returns a structured error instead of an empty result set.
        search_type: "full_text" or "name"
        doc_type: "cases" or "laws"
        size: Number of results (max 50)
        sort_results: "default", "newest_first", or "oldest_first"
        dataset: Comma-separated court codes to filter (e.g. "ONSC,SCC"). Empty = all courts. For laws: "LEGISLATION-FED", "REGULATIONS-ON", etc.
        start_date: Filter start date (YYYY-MM-DD)
        end_date: Filter end date (YYYY-MM-DD)
    """
    if doc_type == "laws":
        results = db.search_laws(
            query=query,
            search_type=search_type,
            size=size,
            sort_results=sort_results,
            dataset=dataset,
        )
        return json.dumps(results, indent=2)

    datasets = [d.strip().upper() for d in dataset.split(",") if d.strip()] if dataset else None
    results = db.search(
        query=query,
        search_type=search_type,
        size=size,
        sort_results=sort_results,
        start_date=start_date,
        end_date=end_date,
        datasets=datasets,
    )

    if sort_results == "newest_first":
        results.sort(key=lambda r: r.get("document_date_en", ""), reverse=True)
    elif sort_results == "oldest_first":
        results.sort(key=lambda r: r.get("document_date_en", ""))

    return json.dumps(results[:size], indent=2)


@mcp.tool()
async def judicial_analytics_status() -> str:
    """Check the current ONSC judicial analytics index coverage.

    Use this before judge-specific analytics when it matters whether the local
    database has been enriched with normalized current ONSC judges and associate
    judges. The scope is ONSC and Divisional Court cases from 2000 onward.
    """
    return json.dumps(db.judicial_analytics_status(), indent=2)


@mcp.tool()
async def list_current_onsc_justices(
    role: str = "",
    region: str = "",
    query: str = "",
) -> str:
    """List current practicing ONSC judges and associate judges.

    Associate judge is the normalized statutory role. Older decisions may use
    "Master", "Case Management Master", "Associate Justice", or "A.J."; those
    titles are aliases for matching and are preserved in extracted-source fields.

    Args:
        role: Optional role filter: "judge" or "associate_judge"; "associate_justice" is accepted as a legacy alias
        region: Optional region filter (e.g. "Toronto", "Central East")
        query: Optional name search
    """
    return json.dumps(db.current_onsc_justices(role=role, region=region, query=query), indent=2)


@mcp.tool()
async def get_judge_cases(
    justice: str,
    query: str = "",
    size: int = 20,
    start_date: str = "2000-01-01",
    end_date: str | None = None,
    sort_results: str = "newest_first",
) -> str:
    """Pull ONSC/Divisional Court cases matched to a current ONSC judicial officer.

    Use this when the user asks for all/recent cases by a judge or associate
    judge, or when you need source cases before doing judicial analytics.

    Args:
        justice: Judge or associate judge name or alias, including historical "Master" or "Associate Justice" forms
        query: Optional full-text filter inside that judge's matched cases
        size: Number of cases to return (max 100)
        start_date: Earliest decision date, default 2000-01-01
        end_date: Optional latest decision date
        sort_results: "newest_first" or "oldest_first"
    """
    return json.dumps(
        db.judge_cases(
            justice=justice,
            query=query,
            size=size,
            start_date=start_date,
            end_date=end_date,
            sort_results=sort_results,
        ),
        indent=2,
    )


@mcp.tool()
async def analyze_judge_style(
    justice: str,
    area_of_law: str = "",
    size: int = 50,
) -> str:
    """Return an evidence packet with case metadata and keyword frequencies for a judge.

    IMPORTANT: This packet contains raw keyword counts and regex-based area
    classifications, NOT contextual analysis. Keyword frequency does not reveal
    judicial philosophy, orientation, or style. Do not characterize a judge as
    "fairness-oriented" or "efficiency-focused" based on word counts — a word
    appearing often may reflect case types heard, not judicial preference. Present
    the data as what it is (frequencies and metadata) and label any inferences as
    hypotheses requiring verification against the actual decisions. For argument-
    level analysis, use judge_argument_history instead.

    Args:
        justice: Judge or associate judge name or alias
        area_of_law: Optional topic filter such as "summary judgment" or "family costs"
        size: Number of recent matched decisions to sample (max 100)
    """
    return json.dumps(db.judge_style_packet(justice=justice, area_of_law=area_of_law, size=size), indent=2)


@mcp.tool()
async def judge_argument_history(
    justice: str,
    legal_argument: str,
    size: int = 20,
) -> str:
    """Find whether and how a judge has addressed a legal argument in matched cases.

    Use this before forecasting. The response excerpts are the primary evidence
    for whether the judge has actually engaged with the argument or issue.

    Args:
        justice: Judge or associate judge name or alias
        legal_argument: Legal argument, issue, doctrine, or phrase to search
        size: Number of evidence cases to return (max 100)
    """
    return json.dumps(
        db.judge_argument_history(justice=justice, legal_argument=legal_argument, size=size),
        indent=2,
    )


@mcp.tool()
async def decision_analysis_status(justice: str = "") -> str:
    """Check stored structured decision-analysis coverage.

    Use this before deeper analytics. If the analyzed coverage for a judge is
    low, tell the user that a batch extraction should be run first. LLM-backed
    rows (`analysis_method="llm_v1"`) can support contextual summaries of
    outcomes, argument treatment, legal tests, evidence factors, and authorities.
    Heuristic rows are useful research leads but should be described more
    cautiously.

    Args:
        justice: Optional judge or associate judge name/alias to scope coverage
    """
    return json.dumps(db.decision_analysis_status(justice=justice), indent=2)


@mcp.tool()
async def analyze_decision(
    citation: str = "",
    case_id: str = "",
    justice: str = "",
) -> str:
    """Extract a single decision into structured analytics without persisting it.

    This is useful for spot-checking one case. The MCP server uses deterministic
    extraction for live single-case analysis; persistent LLM extraction should be
    run offline with tools/analyze_judge_decisions.py so cost and coverage can be
    controlled.

    Args:
        citation: Neutral citation, e.g. "2024 ONSC 1234"
        case_id: Internal case id, if known
        justice: Optional judge/associate judge filter for multi-judge cases
    """
    return json.dumps(db.analyze_decision(citation=citation, case_id=case_id, justice=justice), indent=2)


@mcp.tool()
async def get_judge_deep_profile(
    justice: str,
    motion_type: str = "",
    size: int = 20,
) -> str:
    """Summarize stored case-by-case structured analysis for a judge.

    Use this for questions like "how does Justice X handle summary judgment
    motions?" after decision_analysis_status confirms coverage. Prefer LLM rows
    where available. Ground the answer in returned examples and avoid importing
    keyword-count caveats from analyze_judge_style unless the data actually came
    from keyword counts.

    Args:
        justice: Judge or associate judge name or alias
        motion_type: Optional motion/posture filter, e.g. "summary judgment" or "costs"
        size: Number of recent analyzed examples to include
    """
    return json.dumps(db.judge_deep_profile(justice=justice, motion_type=motion_type, size=size), indent=2)


@mcp.tool()
async def assess_judge_argument_response(
    justice: str,
    legal_argument: str,
    motion_type: str = "",
    size: int = 10,
) -> str:
    """Assess how a judge has treated a specific legal argument using structured extraction.

    Use this instead of analyze_judge_style when the user asks about argument
    style, likely pressure points, whether an argument has worked before, or how
    a judge may respond. It searches stored argument-treatment, test,
    evidence-factor, authority, and excerpt fields. Present the result as a
    grounded assessment, not a guaranteed prediction.

    Args:
        justice: Judge or associate judge name or alias
        legal_argument: Argument, doctrine, test, fact pattern, or issue
        motion_type: Optional motion/posture filter
        size: Number of supporting analyzed cases to include
    """
    return json.dumps(
        db.assess_judge_argument_response(
            justice=justice,
            legal_argument=legal_argument,
            motion_type=motion_type,
            size=size,
        ),
        indent=2,
    )


@mcp.tool()
async def forecast_judge_argument_response(
    justice: str,
    legal_argument: str,
    size: int = 12,
) -> str:
    """Forecast how a judge may analyze an argument based on matched published reasons.

    This tool returns evidence, recurring analytical themes, and explicit limits. It does
    not predict a case outcome and is not legal advice.

    Args:
        justice: Judge or associate judge name or alias
        legal_argument: Legal argument or position to test against the judge's reasons
        size: Number of supporting evidence cases to return
    """
    return json.dumps(
        db.judge_argument_forecast(justice=justice, legal_argument=legal_argument, size=size),
        indent=2,
    )


@mcp.tool()
async def noteup_case(
    citation: str,
    size: int = 50,
    treatment_filter: str = "",
    sort_results: str = "newest_first",
) -> str:
    """Find all cases that cite a given case and assess whether it is still good law.

    Returns the total count of citing cases, a treatment breakdown (followed,
    distinguished, overruled, etc.), a good-law assessment, and the list of
    citing cases with treatment and context. Handles imperfect citations —
    variant spacing, punctuation, and court abbreviations are normalized
    automatically.

    Args:
        citation: Case citation to note up (e.g. "2024 ONSC 7382", "2023 SCC 17", "[2001] 3 SCR 158")
        size: Number of citing cases to return (max 200)
        treatment_filter: Optional filter for a specific treatment (e.g. "overruled", "distinguished", "followed", "affirmed", "applied", "considered", "cited")
        sort_results: "newest_first" or "oldest_first"
    """
    return json.dumps(
        db.noteup_case(
            citation=citation,
            size=size,
            treatment_filter=treatment_filter,
            sort_results=sort_results,
        ),
        indent=2,
    )


@mcp.tool()
async def noteup_legislation(
    query: str,
    size: int = 50,
    section_filter: str = "",
    jurisdiction: str = "",
    sort_results: str = "newest_first",
) -> str:
    """Find all cases that cite a given statute, regulation, or legislative provision.

    Accepts full statutory citations (e.g. "R.S.O. 1990, c. C.43"), short
    names (e.g. "Courts of Justice Act"), or abbreviations (e.g. "CJA").
    Returns citing cases and a section-by-section breakdown showing which
    provisions are most frequently litigated.

    When the same short name exists in multiple jurisdictions (e.g. "Insurance Act"
    in both Ontario and Alberta), use the jurisdiction parameter to disambiguate.

    Args:
        query: Legislation name, abbreviation, or citation (e.g. "Criminal Code", "Family Law Act", "R.S.O. 1990, c. F.3", "CLRA")
        size: Number of citing cases to return (max 200)
        section_filter: Optional section filter (e.g. "s. 11", "s. 24(2)")
        jurisdiction: Optional jurisdiction filter (e.g. "Ontario", "Alberta", "Federal", "BC", or province code like "ON", "AB")
        sort_results: "newest_first" or "oldest_first"
    """
    return json.dumps(
        db.noteup_legislation(
            query=query,
            size=size,
            section_filter=section_filter,
            jurisdiction=jurisdiction,
            sort_results=sort_results,
        ),
        indent=2,
    )


@mcp.tool()
async def noteup_status() -> str:
    """Check the current noteup citation-index coverage.

    Use this to verify how many decisions have been scanned for citations
    and what percentage of the database is indexed. If coverage is low,
    the user should run the offline tools/extract_citations.py batch
    extractor.
    """
    return json.dumps(db.noteup_coverage(), indent=2)


@mcp.tool()
async def generate_memo(
    date_str: str,
    to: str,
    from_name: str,
    subject: str,
    body: str,
    footnotes: str = "[]",
    cc: str = "",
    client_matter_no: str = "",
    output_path: str = "",
) -> str:
    """Generate a .docx legal memorandum from session context.

    Produces a memo matching the firm's standard format: letterhead with
    mithril logo, metadata block (Date/To/CC/From/Subject), numbered
    headings, justified body text, real Word footnotes with hyperlinked
    sources, and page-numbered footer.

    Args:
        date_str: Memo date, e.g. "May 12, 2026"
        to: Recipient(s)
        from_name: Author name(s)
        subject: Memo subject line
        body: JSON array of content blocks. Each block is an object with "type" and "text". Types: "heading1" (roman-numeral sections like "I. Issue"), "heading2" (sub-sections), "paragraph" (body text), "list_item" (bullet point), "block_quote" (indented quotation). Text supports inline **bold**, *italic*, and [^N] footnote references (1-indexed into the footnotes array).
        footnotes: JSON array of footnote objects with "text" (citation text) and optional "url" (hyperlinked as [source] in the footnote). Example: [{"text": "FIPPA, RSO 1990, c F.31, s 38(2).", "url": "https://..."}]
        cc: CC line (optional)
        client_matter_no: Client/matter number (optional)
        output_path: Where to save the .docx. Defaults to ~/Downloads/memo_YYYY-MM-DD.docx
    """
    body_blocks = json.loads(body) if isinstance(body, str) else body
    fn_list = json.loads(footnotes) if isinstance(footnotes, str) else footnotes

    path = create_memo(
        date_str=date_str,
        to=to,
        from_name=from_name,
        subject=subject,
        body=body_blocks,
        footnotes=fn_list,
        cc=cc,
        client_matter_no=client_matter_no,
        output_path=output_path,
    )
    return json.dumps({"status": "ok", "path": path, "footnote_count": len(fn_list)})


@mcp.tool()
async def generate_research_log(
    issues: str,
    canvassed_sources: str = "{}",
    body: str = "[]",
    footnotes: str = "[]",
    output_path: str = "",
) -> str:
    """Generate a .docx research log from session context.

    Produces a research log matching the firm's standard format: centered
    "RESEARCH LOG" title, bold ISSUE(S) section with bulleted issues,
    CANVASSED SOURCES section with categorized sources (Legislation,
    Jurisprudence, Secondary Sources, etc.), and analysis body.

    Args:
        issues: JSON array of issue strings
        canvassed_sources: JSON object mapping category names to arrays of source strings. Standard categories: "Secondary Sources", "Legislation", "Jurisprudence", "Parliamentary Papers"
        body: JSON array of content blocks (same format as memo body). Supports types: "heading"/"section_heading" (bold section header like "RECOMMENDED ARGUMENT"), "paragraph", "list_item", "block_quote". Text supports **bold**, *italic*, [^N].
        footnotes: JSON array of footnote objects with "text" and optional "url"
        output_path: Where to save. Defaults to ~/Downloads/research_log_YYYY-MM-DD.docx
    """
    issues_list = json.loads(issues) if isinstance(issues, str) else issues
    sources_dict = json.loads(canvassed_sources) if isinstance(canvassed_sources, str) else canvassed_sources
    body_blocks = json.loads(body) if isinstance(body, str) else body
    fn_list = json.loads(footnotes) if isinstance(footnotes, str) else footnotes

    path = create_research_log(
        issues=issues_list,
        canvassed_sources=sources_dict,
        body=body_blocks,
        footnotes=fn_list,
        output_path=output_path,
    )
    return json.dumps({"status": "ok", "path": path})


@mcp.tool()
async def append_to_research_log(
    existing_path: str,
    append_body: str = "[]",
    append_sources: str = "{}",
    append_issues: str = "[]",
    footnotes: str = "[]",
    output_path: str = "",
) -> str:
    """Append content to an existing .docx research log.

    Adds new issues, sources, and/or body content to a previously
    generated research log without overwriting existing content.

    Args:
        existing_path: Absolute path to the existing research log .docx
        append_body: JSON array of content blocks to append at the end
        append_sources: JSON object mapping category names to arrays of source strings to add
        append_issues: JSON array of issue strings to add under ISSUE(S)
        footnotes: JSON array of footnote objects for any [^N] refs in appended content
        output_path: Where to save. Defaults to overwriting existing_path
    """
    body_blocks = json.loads(append_body) if isinstance(append_body, str) else append_body
    sources_dict = json.loads(append_sources) if isinstance(append_sources, str) else append_sources
    issues_list = json.loads(append_issues) if isinstance(append_issues, str) else append_issues
    fn_list = json.loads(footnotes) if isinstance(footnotes, str) else footnotes

    path = update_research_log(
        existing_path=existing_path,
        append_body=body_blocks,
        append_sources=sources_dict,
        append_issues=issues_list,
        footnotes=fn_list,
        output_path=output_path,
    )
    return json.dumps({"status": "ok", "path": path})


def main():
    import sys
    transport = "stdio"
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", os.environ.get("OPENLAW_PORT", "8001")))

    args = sys.argv[1:]
    if "--transport" in args:
        idx = args.index("--transport")
        if idx + 1 < len(args):
            transport = args[idx + 1]
    if "--host" in args:
        idx = args.index("--host")
        if idx + 1 < len(args):
            host = args[idx + 1]
    if "--port" in args:
        idx = args.index("--port")
        if idx + 1 < len(args):
            port = int(args[idx + 1])

    if transport == "http":
        mcp.settings.host = host
        mcp.settings.port = port
        bearer_token = os.environ.get("OPENLAW_MCP_BEARER_TOKEN")
        if bearer_token:
            import uvicorn

            app = mcp.streamable_http_app()
            app.add_middleware(BearerTokenMiddleware, token=bearer_token)
            uvicorn.run(app, host=host, port=port, log_level="info")
        else:
            mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
