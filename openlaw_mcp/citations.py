"""Citation extraction, normalization, and treatment detection for noteup."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Canonical court code map — covers every CanLII neutral-citation prefix
# ---------------------------------------------------------------------------

COURT_ALIASES: dict[str, str] = {
    "SCC": "SCC", "CSC": "SCC",
    "ONCA": "ONCA",
    "ONSC": "ONSC", "ONSC DIV CT": "ONSCDC", "ONSCDC": "ONSCDC",
    "ONSCSM": "ONSCSM",
    "ONCJ": "ONCJ",
    "ONSCDC": "ONSCDC",
    "FC": "FC", "CF": "FC",
    "FCA": "FCA", "CAF": "FCA",
    "BCCA": "BCCA", "BCSC": "BCSC", "BCPC": "BCPC",
    "ABCA": "ABCA", "ABKB": "ABKB", "ABQB": "ABKB", "ABPC": "ABPC",
    "SKCA": "SKCA", "SKKB": "SKKB", "SKQB": "SKKB", "SKPC": "SKPC",
    "MBCA": "MBCA", "MBKB": "MBKB", "MBQB": "MBKB", "MBPC": "MBPC",
    "NSCA": "NSCA", "NSSC": "NSSC", "NSPC": "NSPC",
    "NBCA": "NBCA", "NBKB": "NBKB", "NBQB": "NBKB", "NBPC": "NBPC",
    "PECA": "PECA", "PESC": "PESC",
    "NLCA": "NLCA", "NLSC": "NLSC", "NLTD": "NLTD", "NLPC": "NLPC",
    "YKCA": "YKCA", "YKSC": "YKSC", "YKTC": "YKTC",
    "NTCA": "NTCA", "NTSC": "NTSC", "NTTC": "NTTC",
    "NUCA": "NUCA", "NUCJ": "NUCJ",
    "QCCA": "QCCA", "QCCS": "QCCS", "QCCQ": "QCCQ",
    "CANLII": "CANLII",
    "TCC": "TCC", "CCI": "TCC",
    "CMAC": "CMAC",
}

_COURT_CODES = "|".join(sorted(COURT_ALIASES.keys(), key=len, reverse=True))

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class CaseCitation:
    raw: str
    year: int
    court: str
    number: int
    normalized: str
    style_of_cause: str = ""
    paragraph_ref: str = ""
    position: int = 0

@dataclass
class LegislationCitation:
    raw: str
    title: str
    consolidated_citation: str = ""
    chapter: str = ""
    section_ref: str = ""
    normalized: str = ""
    position: int = 0

@dataclass
class CitationWithTreatment:
    citation: CaseCitation | LegislationCitation
    treatment: str = "cited"
    context: str = ""

# ---------------------------------------------------------------------------
# Case citation extraction
# ---------------------------------------------------------------------------

_NEUTRAL_CITATION = re.compile(
    rf"""
    (?:                                     # optional style of cause
        (?P<soc>
            [A-ZÀ-ſ]             # starts with uppercase letter
            [A-Za-zÀ-ſ.''()\- ]+  # name chars
            \s+v\.?\s+                      # v. or v
            [A-ZÀ-ſ]             # starts with uppercase letter
            [A-Za-z0-9À-ſ.''()&\- ]+  # name chars (allows digits for numbered companies)
        )
        ,?\s*                              # optional comma after style of cause
    )?
    (?P<year>\d{{4}})                      # year
    \s+
    (?P<court>{_COURT_CODES})              # court code
    \s+
    (?P<number>\d+)                        # decision number
    (?:\s*\(CanLII\))?                     # optional (CanLII) suffix
    (?:                                     # optional paragraph reference
        ,?\s+(?:at\s+)?
        (?P<para>
            (?:para?s?\.?\s*\d+(?:\s*[-–]\s*\d+)?)  # para 5, paras 5-10
            |(?:at\s+p(?:p|ages?)?\.?\s*\d+)         # at p. 5, at pp. 5-10
        )
    )?
    """,
    re.VERBOSE | re.UNICODE,
)

_REPORT_CITATION = re.compile(
    r"""
    (?:                                     # optional style of cause
        (?P<soc>
            [A-ZÀ-ſ]
            [A-Za-zÀ-ſ.''()\- ]+
            \s+v\.?\s+
            [A-ZÀ-ſ]
            [A-Za-z0-9À-ſ.''()&\- ]+
        )
        ,?\s*
    )?
    \[(?P<year>\d{4})\]                    # [year]
    \s+
    (?P<vol>\d+)                           # volume
    \s+
    (?P<report>                            # report series
        SCR|OR|DLR|OAC|CCC|CR|WWR|RFL|CBR|FC|AR|BCLR|NBR|NSR|Sask\.?\s*R|Man\.?\s*R|Nfld\.?\s*R
    )
    \s*
    (?:\((?P<series>\d+(?:st|nd|rd|th)?)\))?  # optional series number (3d), (4th)
    \s+
    (?P<page>\d+)
    """,
    re.VERBOSE | re.UNICODE,
)

# ---------------------------------------------------------------------------
# Legislation citation extraction
# ---------------------------------------------------------------------------

_CONSOLIDATED_STATUTES = {
    "RSC": "R.S.C.", "R.S.C.": "R.S.C.", "R.S.C": "R.S.C.",
    "RSO": "R.S.O.", "R.S.O.": "R.S.O.", "R.S.O": "R.S.O.",
    "RSA": "R.S.A.", "RSBC": "R.S.B.C.", "RSN": "R.S.N.",
    "RSNB": "R.S.N.B.", "RSNS": "R.S.N.S.", "RSPEI": "R.S.P.E.I.",
    "RSM": "R.S.M.", "RSS": "R.S.S.", "RSNL": "R.S.N.L.",
    "RSNT": "R.S.N.W.T.", "RSNWT": "R.S.N.W.T.", "RSY": "R.S.Y.",
    "RSQ": "R.S.Q.",
}

_SESSION_STATUTES = {
    "SC": "S.C.", "S.C.": "S.C.", "S.C": "S.C.",
    "SO": "S.O.", "S.O.": "S.O.", "S.O": "S.O.",
    "SA": "S.A.", "SBC": "S.B.C.", "SN": "S.N.",
    "SNB": "S.N.B.", "SNS": "S.N.S.", "SPEI": "S.P.E.I.",
    "SM": "S.M.", "SS": "S.S.", "SNL": "S.N.L.",
    "SNT": "S.N.W.T.", "SNWT": "S.N.W.T.", "SY": "S.Y.",
    "SQ": "S.Q.",
}

_ALL_STATUTE_PREFIXES = {**_CONSOLIDATED_STATUTES, **_SESSION_STATUTES}
_STATUTE_PREFIX_RE = "|".join(
    re.escape(k) for k in sorted(_ALL_STATUTE_PREFIXES.keys(), key=len, reverse=True)
)

_LEGISLATION_FORMAL = re.compile(
    rf"""
    (?<![A-Za-z])                           # must not be preceded by a letter
    (?P<prefix>{_STATUTE_PREFIX_RE})
    \.?\s*
    (?P<year>\d{{4}})
    ,?\s*
    c\.?\s*
    (?P<chapter>[A-Z0-9][\w.-]*)
    """,
    re.VERBOSE | re.IGNORECASE,
)

NAMED_STATUTES: dict[str, str] = {
    "criminal code": "Criminal Code, R.S.C. 1985, c. C-46",
    "canada evidence act": "Canada Evidence Act, R.S.C. 1985, c. C-5",
    "charter": "Canadian Charter of Rights and Freedoms",
    "canadian charter of rights and freedoms": "Canadian Charter of Rights and Freedoms",
    "constitution act, 1982": "Constitution Act, 1982",
    "constitution act, 1867": "Constitution Act, 1867",
    "divorce act": "Divorce Act, R.S.C. 1985, c. 3 (2nd Supp.)",
    "immigration and refugee protection act": "Immigration and Refugee Protection Act, S.C. 2001, c. 27",
    "irpa": "Immigration and Refugee Protection Act, S.C. 2001, c. 27",
    "youth criminal justice act": "Youth Criminal Justice Act, S.C. 2002, c. 1",
    "ycja": "Youth Criminal Justice Act, S.C. 2002, c. 1",
    "controlled drugs and substances act": "Controlled Drugs and Substances Act, S.C. 1996, c. 19",
    "cdsa": "Controlled Drugs and Substances Act, S.C. 1996, c. 19",
    "income tax act": "Income Tax Act, R.S.C. 1985, c. 1 (5th Supp.)",
    "bankruptcy and insolvency act": "Bankruptcy and Insolvency Act, R.S.C. 1985, c. B-3",
    "bia": "Bankruptcy and Insolvency Act, R.S.C. 1985, c. B-3",
    "competition act": "Competition Act, R.S.C. 1985, c. C-34",
    "family law act": "Family Law Act, R.S.O. 1990, c. F.3",
    "children's law reform act": "Children's Law Reform Act, R.S.O. 1990, c. C.12",
    "clra": "Children's Law Reform Act, R.S.O. 1990, c. C.12",
    "courts of justice act": "Courts of Justice Act, R.S.O. 1990, c. C.43",
    "cja": "Courts of Justice Act, R.S.O. 1990, c. C.43",
    "construction act": "Construction Act, R.S.O. 1990, c. C.30",
    "limitations act": "Limitations Act, 2002, S.O. 2002, c. 24, Sched. B",
    "limitations act, 2002": "Limitations Act, 2002, S.O. 2002, c. 24, Sched. B",
    "human rights code": "Human Rights Code, R.S.O. 1990, c. H.19",
    "ontario human rights code": "Human Rights Code, R.S.O. 1990, c. H.19",
    "employment standards act": "Employment Standards Act, 2000, S.O. 2000, c. 41",
    "employment standards act, 2000": "Employment Standards Act, 2000, S.O. 2000, c. 41",
    "esa": "Employment Standards Act, 2000, S.O. 2000, c. 41",
    "occupational health and safety act": "Occupational Health and Safety Act, R.S.O. 1990, c. O.1",
    "ohsa": "Occupational Health and Safety Act, R.S.O. 1990, c. O.1",
    "insurance act": "Insurance Act, R.S.O. 1990, c. I.8",
    "municipal act": "Municipal Act, 2001, S.O. 2001, c. 25",
    "municipal act, 2001": "Municipal Act, 2001, S.O. 2001, c. 25",
    "planning act": "Planning Act, R.S.O. 1990, c. P.13",
    "tenant protection act": "Tenant Protection Act, 1997, S.O. 1997, c. 24",
    "residential tenancies act": "Residential Tenancies Act, 2006, S.O. 2006, c. 17",
    "residential tenancies act, 2006": "Residential Tenancies Act, 2006, S.O. 2006, c. 17",
    "rta": "Residential Tenancies Act, 2006, S.O. 2006, c. 17",
    "evidence act": "Evidence Act, R.S.O. 1990, c. E.23",
    "ontario evidence act": "Evidence Act, R.S.O. 1990, c. E.23",
    "highway traffic act": "Highway Traffic Act, R.S.O. 1990, c. H.8",
    "hta": "Highway Traffic Act, R.S.O. 1990, c. H.8",
    "landlord and tenant act": "Landlord and Tenant Act, R.S.O. 1990, c. L.7",
    "class proceedings act": "Class Proceedings Act, 1992, S.O. 1992, c. 6",
    "class proceedings act, 1992": "Class Proceedings Act, 1992, S.O. 1992, c. 6",
    "cpa": "Class Proceedings Act, 1992, S.O. 1992, c. 6",
    "child, youth and family services act": "Child, Youth and Family Services Act, 2017, S.O. 2017, c. 14, Sched. 1",
    "child, youth and family services act, 2017": "Child, Youth and Family Services Act, 2017, S.O. 2017, c. 14, Sched. 1",
    "cyfsa": "Child, Youth and Family Services Act, 2017, S.O. 2017, c. 14, Sched. 1",
    "fippa": "Freedom of Information and Protection of Privacy Act, R.S.O. 1990, c. F.31",
    "freedom of information and protection of privacy act": "Freedom of Information and Protection of Privacy Act, R.S.O. 1990, c. F.31",
    "mfippa": "Municipal Freedom of Information and Protection of Privacy Act, R.S.O. 1990, c. M.56",
    "municipal freedom of information and protection of privacy act": "Municipal Freedom of Information and Protection of Privacy Act, R.S.O. 1990, c. M.56",
    "phipa": "Personal Health Information Protection Act, 2004, S.O. 2004, c. 3, Sched. A",
    "personal health information protection act": "Personal Health Information Protection Act, 2004, S.O. 2004, c. 3, Sched. A",
    "personal health information protection act, 2004": "Personal Health Information Protection Act, 2004, S.O. 2004, c. 3, Sched. A",
    "rules of civil procedure": "Rules of Civil Procedure, R.R.O. 1990, Reg. 194",
    "family law rules": "Family Law Rules, O. Reg. 114/99",
    "rules of criminal procedure": "Rules of Criminal Procedure",
    "excellent care for all act": "Excellent Care for All Act, 2010, S.O. 2010, c. 14",
    "excellent care for all act, 2010": "Excellent Care for All Act, 2010, S.O. 2010, c. 14",
    "mental health act": "Mental Health Act, R.S.O. 1990, c. M.7",
    "health care consent act": "Health Care Consent Act, 1996, S.O. 1996, c. 2, Sched. A",
    "health care consent act, 1996": "Health Care Consent Act, 1996, S.O. 1996, c. 2, Sched. A",
    "substitute decisions act": "Substitute Decisions Act, 1992, S.O. 1992, c. 30",
    "substitute decisions act, 1992": "Substitute Decisions Act, 1992, S.O. 1992, c. 30",
    "succession law reform act": "Succession Law Reform Act, R.S.O. 1990, c. S.26",
    "trustee act": "Trustee Act, R.S.O. 1990, c. T.23",
    "estates administration act": "Estates Administration Act, R.S.O. 1990, c. E.22",
    "mortgages act": "Mortgages Act, R.S.O. 1990, c. M.40",
    "conveyancing and law of property act": "Conveyancing and Law of Property Act, R.S.O. 1990, c. C.34",
    "land titles act": "Land Titles Act, R.S.O. 1990, c. L.5",
    "registry act": "Registry Act, R.S.O. 1990, c. R.20",
    "business corporations act": "Business Corporations Act, R.S.O. 1990, c. B.16",
    "obca": "Business Corporations Act, R.S.O. 1990, c. B.16",
    "canada business corporations act": "Canada Business Corporations Act, R.S.C. 1985, c. C-44",
    "cbca": "Canada Business Corporations Act, R.S.C. 1985, c. C-44",
    "securities act": "Securities Act, R.S.O. 1990, c. S.5",
    "environmental protection act": "Environmental Protection Act, R.S.O. 1990, c. E.19",
    "epa": "Environmental Protection Act, R.S.O. 1990, c. E.19",
    "occupiers' liability act": "Occupiers' Liability Act, R.S.O. 1990, c. O.2",
    "negligence act": "Negligence Act, R.S.O. 1990, c. N.1",
    "arbitration act": "Arbitration Act, 1991, S.O. 1991, c. 17",
    "arbitration act, 1991": "Arbitration Act, 1991, S.O. 1991, c. 17",
    "international commercial arbitration act": "International Commercial Arbitration Act, R.S.O. 1990, c. I.9",
    "victims' bill of rights": "Victims' Bill of Rights, 1995, S.O. 1995, c. 6",
    "provincial offences act": "Provincial Offences Act, R.S.O. 1990, c. P.33",
    "poa": "Provincial Offences Act, R.S.O. 1990, c. P.33",
    "sale of goods act": "Sale of Goods Act, R.S.O. 1990, c. S.1",
    "consumer protection act": "Consumer Protection Act, 2002, S.O. 2002, c. 30, Sched. A",
    "consumer protection act, 2002": "Consumer Protection Act, 2002, S.O. 2002, c. 30, Sched. A",
    "regulated health professions act": "Regulated Health Professions Act, 1991, S.O. 1991, c. 18",
    "regulated health professions act, 1991": "Regulated Health Professions Act, 1991, S.O. 1991, c. 18",
    "rhpa": "Regulated Health Professions Act, 1991, S.O. 1991, c. 18",
    "legal aid services act": "Legal Aid Services Act, 2020, S.O. 2020, c. 11, Sched. 15",
    "solicitors act": "Solicitors Act, R.S.O. 1990, c. S.15",
    "law society act": "Law Society Act, R.S.O. 1990, c. L.8",
    "workplace safety and insurance act": "Workplace Safety and Insurance Act, 1997, S.O. 1997, c. 16, Sched. A",
    "workplace safety and insurance act, 1997": "Workplace Safety and Insurance Act, 1997, S.O. 1997, c. 16, Sched. A",
    "wsia": "Workplace Safety and Insurance Act, 1997, S.O. 1997, c. 16, Sched. A",
    "labour relations act": "Labour Relations Act, 1995, S.O. 1995, c. 1, Sched. A",
    "labour relations act, 1995": "Labour Relations Act, 1995, S.O. 1995, c. 1, Sched. A",
    "lra": "Labour Relations Act, 1995, S.O. 1995, c. 1, Sched. A",
    "pay equity act": "Pay Equity Act, R.S.O. 1990, c. P.7",
    "accessibility for ontarians with disabilities act": "Accessibility for Ontarians with Disabilities Act, 2005, S.O. 2005, c. 11",
    "accessibility for ontarians with disabilities act, 2005": "Accessibility for Ontarians with Disabilities Act, 2005, S.O. 2005, c. 11",
    "aoda": "Accessibility for Ontarians with Disabilities Act, 2005, S.O. 2005, c. 11",
}

_NAMED_STATUTE_RE = re.compile(
    r"\b(?:" + "|".join(
        re.escape(name) for name in sorted(NAMED_STATUTES.keys(), key=len, reverse=True)
    ) + r")\b",
    re.IGNORECASE,
)

_SECTION_REF = re.compile(
    r"""
    (?:                                     # section reference after statute name or citation
        (?:,?\s*)
        (?:
            (?:ss?\.?\s*\d+[\w.()]*(?:\s*(?:[-–]|(?:and|to|,)\s*)\s*(?:\(?\w+\)?)?)*)  # s. 11(b), ss. 11(b) and (d)
            |(?:section\s+\d+[\w.]*)        # section 11
            |(?:art(?:icle)?\.?\s+\d+[\w.]*)  # art. 5
        )
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Treatment detection
# ---------------------------------------------------------------------------

TREATMENT_NEGATIVE = {"overruled", "reversed", "not followed", "declined to follow", "departed from", "set aside", "vacated"}
TREATMENT_CAUTION = {"distinguished", "varied", "qualified", "questioned", "doubted", "criticized"}
TREATMENT_POSITIVE = {"affirmed", "followed", "applied", "approved", "adopted", "upheld", "endorsed"}
TREATMENT_NEUTRAL = {"cited", "considered", "referred to", "see also", "see generally", "mentioned", "noted", "discussed"}

_TREATMENT_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\boverrul(?:ed|ing|es?)\b", re.I), "overruled"),
    (re.compile(r"\brevers(?:ed|ing|es?)\b(?:\s+(?:on\s+appeal|by|in))?", re.I), "reversed"),
    (re.compile(r"\bset\s+aside\b", re.I), "set aside"),
    (re.compile(r"\bvacat(?:ed|ing|es?)\b", re.I), "vacated"),
    (re.compile(r"\bnot\s+follow(?:ed|ing)\b", re.I), "not followed"),
    (re.compile(r"\bdeclin(?:ed|ing|es?)\s+to\s+follow\b", re.I), "declined to follow"),
    (re.compile(r"\bdepart(?:ed|ing|s|ure)?\s+from\b", re.I), "departed from"),
    (re.compile(r"\bdistinguish(?:ed|ing|es?)(?:\s+(?:from|in|by))?\b", re.I), "distinguished"),
    (re.compile(r"\bvari(?:ed|ying|ies?)\b(?:\s+(?:by|in))?", re.I), "varied"),
    (re.compile(r"\bqualifi(?:ed|ying|ies?)\b", re.I), "qualified"),
    (re.compile(r"\bquestion(?:ed|ing|s?)\b", re.I), "questioned"),
    (re.compile(r"\bdoubt(?:ed|ing|s?)\b", re.I), "doubted"),
    (re.compile(r"\bcriticiz(?:ed|ing|es?)\b", re.I), "criticized"),
    (re.compile(r"\baffirm(?:ed|ing|s?)\b(?:\s+(?:on\s+appeal|by|in))?", re.I), "affirmed"),
    (re.compile(r"\bfollow(?:ed|ing|s?)\b(?:\s+(?:by|in))?", re.I), "followed"),
    (re.compile(r"\bappl(?:ied|ying|ies?)\b(?:\s+(?:by|in))?", re.I), "applied"),
    (re.compile(r"\bapprov(?:ed|ing|es?)\b", re.I), "approved"),
    (re.compile(r"\badopt(?:ed|ing|s?)\b", re.I), "adopted"),
    (re.compile(r"\buph(?:eld|olding|olds?)\b", re.I), "upheld"),
    (re.compile(r"\bendors(?:ed|ing|es?)\b", re.I), "endorsed"),
    (re.compile(r"\bconsider(?:ed|ing|s?)\b(?:\s+(?:by|in))?", re.I), "considered"),
    (re.compile(r"\bcit(?:ed|ing|es?)\b", re.I), "cited"),
    (re.compile(r"\brefer(?:red|ring|s?)\s+to\b(?:\s+(?:by|in))?", re.I), "referred to"),
    (re.compile(r"\bsee\s+also\b", re.I), "see also"),
    (re.compile(r"\bsee\s+generally\b", re.I), "see generally"),
    (re.compile(r"\bnot(?:ed|ing|es?)\b(?:\s+(?:by|in))?", re.I), "noted"),
    (re.compile(r"\bdiscuss(?:ed|ing|es?)\b(?:\s+(?:by|in))?", re.I), "discussed"),
    (re.compile(r"\bmention(?:ed|ing|s?)\b(?:\s+(?:by|in))?", re.I), "mentioned"),
]

# Window (chars) before and after a citation to search for treatment language
_TREATMENT_WINDOW_BEFORE = 120
_TREATMENT_WINDOW_AFTER = 60

# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def normalize_neutral_citation(year: int, court: str, number: int) -> str:
    canon = COURT_ALIASES.get(court.upper().replace(" ", ""), court.upper())
    return f"{year} {canon} {number}"


def normalize_legislation(prefix: str, year: str, chapter: str) -> str:
    canon = _ALL_STATUTE_PREFIXES.get(prefix.replace(".", "").replace(" ", "").upper(), prefix)
    if not canon:
        canon = _ALL_STATUTE_PREFIXES.get(prefix, prefix)
    return f"{canon} {year}, c. {chapter}"


def normalize_citation_for_lookup(citation: str) -> str:
    """Collapse a citation string to a canonical key for matching.

    Strips (CanLII), normalizes whitespace, removes trailing punctuation,
    uppercases, and collapses dots in court codes.
    """
    s = citation.strip()
    s = re.sub(r"\s*\(CanLII\)\s*", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.rstrip(".,;:")
    s = s.upper()
    # Collapse periods in court codes: O.N.S.C. -> ONSC
    parts = s.split()
    if len(parts) >= 3:
        court_part = parts[1]
        if re.match(r"^[A-Z.]+$", court_part):
            parts[1] = court_part.replace(".", "")
        s = " ".join(parts)
    return s

# ---------------------------------------------------------------------------
# Extraction functions
# ---------------------------------------------------------------------------

def _sentence_around(text: str, pos: int, length: int = 500) -> str:
    start = max(0, pos - length // 2)
    end = min(len(text), pos + length // 2)
    fragment = text[start:end]
    return re.sub(r"\s+", " ", fragment).strip()


def _detect_treatment(text: str, cite_start: int, cite_end: int) -> str:
    """Detect treatment language near a citation.

    Searches a window before and after the citation for the strongest
    treatment signal. Returns the most specific/strongest match — negative
    treatments take priority over positive, which take priority over neutral.
    """
    before_start = max(0, cite_start - _TREATMENT_WINDOW_BEFORE)
    after_end = min(len(text), cite_end + _TREATMENT_WINDOW_AFTER)
    window = text[before_start:after_end]

    for pattern, treatment in _TREATMENT_PATTERNS:
        if pattern.search(window):
            # Filter false positives: "Distinguished Professor" is not a treatment
            if treatment == "distinguished":
                m = pattern.search(window)
                if m:
                    after = window[m.end():m.end() + 30].lstrip()
                    if after.lower().startswith(("professor", "member", "scholar", "fellow", "chair", "service")):
                        continue
            # "followed by" in narrative context (not citation treatment)
            if treatment == "followed" and "followed by a" in window.lower():
                continue
            # "applied for" is not a treatment signal
            if treatment == "applied":
                m = pattern.search(window)
                if m:
                    after = window[m.end():m.end() + 15].lstrip()
                    if after.lower().startswith(("for", "to the")):
                        continue
            # "considered" in many non-treatment contexts
            if treatment == "considered":
                m = pattern.search(window)
                if m:
                    before = window[max(0, m.start() - 20):m.start()]
                    if "to be" in before.lower() or "must be" in before.lower() or "should be" in before.lower() or "not be" in before.lower():
                        continue
            return treatment
    return "cited"


def _is_self_citation(cite_normalized: str, source_citation: str | None) -> bool:
    if not source_citation:
        return False
    return normalize_citation_for_lookup(source_citation) == normalize_citation_for_lookup(cite_normalized)


def extract_case_citations(
    text: str,
    source_citation: str | None = None,
    max_citations: int = 500,
) -> list[CitationWithTreatment]:
    """Extract all case citations from decision text with treatment detection."""
    results: list[CitationWithTreatment] = []
    seen: set[str] = set()

    if not text:
        return results

    for match in _NEUTRAL_CITATION.finditer(text):
        if len(results) >= max_citations:
            break
        year = int(match.group("year"))
        court = match.group("court").upper().replace(" ", "")
        number = int(match.group("number"))
        normalized = normalize_neutral_citation(year, court, number)

        if _is_self_citation(normalized, source_citation):
            continue

        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)

        soc = (match.group("soc") or "").strip().rstrip(",").strip()
        para = (match.group("para") or "").strip()
        treatment = _detect_treatment(text, match.start(), match.end())
        context = _sentence_around(text, match.start(), 500)

        cite = CaseCitation(
            raw=re.sub(r"\s+", " ", match.group(0)).strip(),
            year=year,
            court=COURT_ALIASES.get(court, court),
            number=number,
            normalized=normalized,
            style_of_cause=soc,
            paragraph_ref=para,
            position=match.start(),
        )
        results.append(CitationWithTreatment(citation=cite, treatment=treatment, context=context))

    for match in _REPORT_CITATION.finditer(text):
        if len(results) >= max_citations:
            break
        year = int(match.group("year"))
        vol = match.group("vol")
        report = match.group("report")
        series = match.group("series") or ""
        page = match.group("page")

        series_str = f" ({series})" if series else ""
        normalized = f"[{year}] {vol} {report}{series_str} {page}"
        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)

        soc = (match.group("soc") or "").strip().rstrip(",").strip()
        treatment = _detect_treatment(text, match.start(), match.end())
        context = _sentence_around(text, match.start(), 500)

        cite = CaseCitation(
            raw=re.sub(r"\s+", " ", match.group(0)).strip(),
            year=year,
            court=report,
            number=int(page),
            normalized=normalized,
            style_of_cause=soc,
            position=match.start(),
        )
        results.append(CitationWithTreatment(citation=cite, treatment=treatment, context=context))

    results.sort(key=lambda r: r.citation.position)
    return results


def extract_legislation_citations(
    text: str,
    max_citations: int = 200,
) -> list[CitationWithTreatment]:
    """Extract all legislation citations from decision text."""
    results: list[CitationWithTreatment] = []
    seen: set[str] = set()

    if not text:
        return results

    for match in _LEGISLATION_FORMAL.finditer(text):
        if len(results) >= max_citations:
            break
        prefix = match.group("prefix")
        year = match.group("year")
        chapter = match.group("chapter")
        normalized = normalize_legislation(prefix, year, chapter)

        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)

        # Look for a title before the statutory citation — must end with a statute-like word
        title = ""
        before = text[max(0, match.start() - 120):match.start()]
        title_match = re.search(
            r"(?:the\s+)?([A-Z][A-Za-zÀ-ſ''(),\- ]{3,80}?"
            r"(?:Act|Code|Rules|Regulation|Regulations|Charter|Constitution|Ordinance|Law|Statute|Order))"
            r"(?:[,\s]|$)",
            before.rstrip(),
        )
        if title_match:
            candidate = title_match.group(1).strip().rstrip(",")
            if len(candidate) > 5:
                title = candidate

        # Look for section reference after
        section_ref = ""
        after = text[match.end():match.end() + 80]
        sec_match = _SECTION_REF.match(after)
        if sec_match:
            section_ref = sec_match.group(0).strip().lstrip(",").strip()

        treatment = _detect_treatment(text, match.start(), match.end())
        context = _sentence_around(text, match.start(), 500)

        cite = LegislationCitation(
            raw=re.sub(r"\s+", " ", match.group(0)).strip(),
            title=title,
            consolidated_citation=normalized,
            chapter=chapter,
            section_ref=section_ref,
            normalized=normalized,
            position=match.start(),
        )
        results.append(CitationWithTreatment(citation=cite, treatment=treatment, context=context))

    for match in _NAMED_STATUTE_RE.finditer(text):
        if len(results) >= max_citations:
            break
        name = match.group(0).strip()
        canonical = NAMED_STATUTES.get(name.lower(), name)

        key = canonical.lower()
        if key in seen:
            continue
        seen.add(key)

        # Look for section reference after
        section_ref = ""
        after = text[match.end():match.end() + 80]
        sec_match = _SECTION_REF.match(after)
        if not sec_match:
            comma_sec = re.match(r",?\s*", after)
            if comma_sec:
                after2 = after[comma_sec.end():]
                sec_match = _SECTION_REF.match(after2)
        if sec_match:
            section_ref = sec_match.group(0).strip().lstrip(",").strip()

        treatment = _detect_treatment(text, match.start(), match.end())
        context = _sentence_around(text, match.start(), 500)

        cite = LegislationCitation(
            raw=name,
            title=canonical,
            consolidated_citation="",
            chapter="",
            section_ref=section_ref,
            normalized=canonical,
            position=match.start(),
        )
        results.append(CitationWithTreatment(citation=cite, treatment=treatment, context=context))

    results.sort(key=lambda r: r.citation.position)
    return results


# ---------------------------------------------------------------------------
# Good-law assessment
# ---------------------------------------------------------------------------

def assess_good_law(treatments: list[dict]) -> dict:
    """Analyze treatment history to determine if a case is still good law.

    Returns a dict with:
    - status: "good law", "caution", "negative treatment", "overruled/reversed"
    - explanation: human-readable summary
    - negative_treatments: list of negative citing cases
    - positive_count, neutral_count, caution_count, negative_count
    """
    negative = []
    caution_list = []
    positive_count = 0
    neutral_count = 0

    for t in treatments:
        treatment = t.get("treatment", "cited")
        if treatment in TREATMENT_NEGATIVE:
            negative.append(t)
        elif treatment in TREATMENT_CAUTION:
            caution_list.append(t)
        elif treatment in TREATMENT_POSITIVE:
            positive_count += 1
        else:
            neutral_count += 1

    if negative:
        overruled = [t for t in negative if t["treatment"] in ("overruled", "reversed", "set aside", "vacated")]
        if overruled:
            courts = [t.get("citing_court", "") for t in overruled]
            appeal_courts = {"SCC", "ONCA", "FCA", "BCCA", "ABCA", "SKCA", "MBCA", "NSCA", "NBCA", "NLCA", "PECA", "QCCA"}
            by_higher_court = any(c in appeal_courts for c in courts)
            return {
                "status": "overruled/reversed",
                "explanation": (
                    f"This case has been {'overruled or reversed by a higher court' if by_higher_court else 'overruled or reversed'}. "
                    f"It should NOT be relied upon as good law without careful analysis of what was overruled."
                ),
                "negative_treatments": negative,
                "caution_treatments": caution_list,
                "positive_count": positive_count,
                "neutral_count": neutral_count,
                "caution_count": len(caution_list),
                "negative_count": len(negative),
            }
        return {
            "status": "negative treatment",
            "explanation": (
                f"This case has received negative treatment ({len(negative)} instance(s): "
                f"{', '.join(set(t['treatment'] for t in negative))}). "
                f"Review the negative treatments carefully before relying on this case."
            ),
            "negative_treatments": negative,
            "caution_treatments": caution_list,
            "positive_count": positive_count,
            "neutral_count": neutral_count,
            "caution_count": len(caution_list),
            "negative_count": len(negative),
        }

    if caution_list:
        return {
            "status": "caution",
            "explanation": (
                f"This case has been distinguished or otherwise qualified {len(caution_list)} time(s). "
                f"It is likely still good law on its core holdings, but its application may be narrower than stated."
            ),
            "negative_treatments": [],
            "caution_treatments": caution_list,
            "positive_count": positive_count,
            "neutral_count": neutral_count,
            "caution_count": len(caution_list),
            "negative_count": 0,
        }

    if positive_count > 0:
        return {
            "status": "good law",
            "explanation": (
                f"This case appears to be good law. It has been positively treated "
                f"(followed/affirmed/applied) {positive_count} time(s) with no negative treatment."
            ),
            "negative_treatments": [],
            "caution_treatments": [],
            "positive_count": positive_count,
            "neutral_count": neutral_count,
            "caution_count": 0,
            "negative_count": 0,
        }

    return {
        "status": "good law",
        "explanation": (
            f"No negative or cautionary treatment found. "
            f"Cited {neutral_count} time(s) without adverse comment."
        ),
        "negative_treatments": [],
        "caution_treatments": [],
        "positive_count": 0,
        "neutral_count": neutral_count,
        "caution_count": 0,
        "negative_count": 0,
    }


# ---------------------------------------------------------------------------
# Citation matching helpers for noteup queries
# ---------------------------------------------------------------------------

def build_citation_search_variants(citation: str) -> list[str]:
    """Generate variant forms of a citation for fuzzy matching.

    Handles common imperfections: missing/extra spaces, missing periods,
    (CanLII) suffix, different court abbreviation forms.
    """
    variants = set()
    citation = citation.strip()
    variants.add(citation)

    # Normalize and generate
    norm = normalize_citation_for_lookup(citation)
    variants.add(norm)

    # Try parsing as neutral citation
    m = re.match(rf"(\d{{4}})\s*({_COURT_CODES})\s*(\d+)", norm.replace(".", ""), re.I)
    if m:
        year, court, number = m.group(1), m.group(2).upper(), m.group(3)
        canon = COURT_ALIASES.get(court.replace(" ", ""), court)

        # Standard form
        variants.add(f"{year} {canon} {number}")
        # With (CanLII)
        variants.add(f"{year} {canon} {number} (CanLII)")
        # No space variants
        variants.add(f"{year}{canon}{number}")
        # Lowercase stem
        variants.add(f"{year}{canon.lower()}{number}")

        # Court code aliases (e.g. ABQB -> ABKB)
        for alias, canonical in COURT_ALIASES.items():
            if canonical == canon and alias != canon:
                variants.add(f"{year} {alias} {number}")

    # Report citation variants
    report_m = re.match(r"\[(\d{4})\]\s*(\d+)\s*(\w+)\s*(?:\((\w+)\))?\s*(\d+)", norm)
    if report_m:
        y, v, r, s, p = report_m.groups()
        s_str = f" ({s})" if s else ""
        variants.add(f"[{y}] {v} {r}{s_str} {p}")
        variants.add(f"[{y}] {v} {r} {p}")

    return list(variants)


def build_legislation_search_variants(title_or_citation: str) -> list[str]:
    """Generate variant forms of a legislation reference for fuzzy matching."""
    variants = set()
    s = title_or_citation.strip()
    variants.add(s)
    variants.add(s.lower())

    # Check named statutes
    for name, canonical in NAMED_STATUTES.items():
        if name in s.lower() or s.lower() in name:
            variants.add(canonical)
            variants.add(name)

    # Parse formal citation
    m = _LEGISLATION_FORMAL.search(s)
    if m:
        normalized = normalize_legislation(m.group("prefix"), m.group("year"), m.group("chapter"))
        variants.add(normalized)

    return list(variants)
