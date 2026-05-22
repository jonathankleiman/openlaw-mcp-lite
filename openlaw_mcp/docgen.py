"""
Document generation for memos and research logs.

Produces .docx files that match the exact BLG memo format (with mithril logo)
and the exact research log format used by the firm.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Emu, Inches, Pt, RGBColor
from lxml import etree

TEMPLATES_DIR = Path(__file__).parent / "templates"
MEMO_TEMPLATE = TEMPLATES_DIR / "memo_template.docx"
MITHRIL_LOGO = TEMPLATES_DIR / "mithril_logo.png"

DEFAULT_OUTPUT_DIR = Path.home() / "Downloads"


# ---------------------------------------------------------------------------
# Footnote infrastructure
# ---------------------------------------------------------------------------

def _ensure_footnotes_part(doc):
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part

    for rel in doc.part.rels.values():
        if rel.reltype == "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes":
            return rel.target_part

    footnotes_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<w:footnote w:type="separator" w:id="-1">'
        "<w:p><w:r><w:separator/></w:r></w:p>"
        "</w:footnote>"
        '<w:footnote w:type="continuationSeparator" w:id="0">'
        "<w:p><w:r><w:continuationSeparator/></w:r></w:p>"
        "</w:footnote>"
        "</w:footnotes>"
    )

    footnotes_part = Part(
        PackURI("/word/footnotes.xml"),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
        footnotes_xml.encode("utf-8"),
        doc.part.package,
    )
    doc.part.relate_to(
        footnotes_part,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
    )
    return footnotes_part


class _FootnoteManager:
    def __init__(self, doc):
        self.doc = doc
        self.counter = 0
        self.footnotes_part = _ensure_footnotes_part(doc)

    def add(self, paragraph, text: str, url: str | None = None):
        self.counter += 1
        fn_id = self.counter

        footnotes_element = etree.fromstring(self.footnotes_part.blob)

        footnote_el = etree.SubElement(footnotes_element, qn("w:footnote"))
        footnote_el.set(qn("w:id"), str(fn_id))

        fn_p = etree.SubElement(footnote_el, qn("w:p"))
        fn_pPr = etree.SubElement(fn_p, qn("w:pPr"))
        fn_pStyle = etree.SubElement(fn_pPr, qn("w:pStyle"))
        fn_pStyle.set(qn("w:val"), "FootnoteText")

        # Footnote reference mark (superscript number inside the footnote)
        fn_ref_run = etree.SubElement(fn_p, qn("w:r"))
        fn_ref_rPr = etree.SubElement(fn_ref_run, qn("w:rPr"))
        fn_ref_style = etree.SubElement(fn_ref_rPr, qn("w:rStyle"))
        fn_ref_style.set(qn("w:val"), "FootnoteReference")
        etree.SubElement(fn_ref_run, qn("w:footnoteRef"))

        # Space after reference
        fn_space_run = etree.SubElement(fn_p, qn("w:r"))
        fn_space_t = etree.SubElement(fn_space_run, qn("w:t"))
        fn_space_t.set(qn("xml:space"), "preserve")
        fn_space_t.text = " "

        if url:
            # Hyperlink the full citation text (italic, blue, underlined)
            rel_id = self.footnotes_part.relate_to(
                url,
                "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                is_external=True,
            )
            hyperlink_el = etree.SubElement(fn_p, qn("w:hyperlink"))
            hyperlink_el.set(qn("r:id"), rel_id)

            hl_run = etree.SubElement(hyperlink_el, qn("w:r"))
            hl_rPr = etree.SubElement(hl_run, qn("w:rPr"))
            hl_color = etree.SubElement(hl_rPr, qn("w:color"))
            hl_color.set(qn("w:val"), "0563C1")
            hl_u = etree.SubElement(hl_rPr, qn("w:u"))
            hl_u.set(qn("w:val"), "single")
            hl_i = etree.SubElement(hl_rPr, qn("w:i"))
            hl_t = etree.SubElement(hl_run, qn("w:t"))
            hl_t.set(qn("xml:space"), "preserve")
            hl_t.text = text
        else:
            # Plain text footnote (italic, no hyperlink)
            fn_text_run = etree.SubElement(fn_p, qn("w:r"))
            fn_text_rPr = etree.SubElement(fn_text_run, qn("w:rPr"))
            fn_text_i = etree.SubElement(fn_text_rPr, qn("w:i"))
            fn_text_t = etree.SubElement(fn_text_run, qn("w:t"))
            fn_text_t.set(qn("xml:space"), "preserve")
            fn_text_t.text = text

        self.footnotes_part._blob = etree.tostring(
            footnotes_element, xml_declaration=True, encoding="UTF-8", standalone=True
        )

        # Superscript reference in the main document body
        ref_run = OxmlElement("w:r")
        ref_rPr = OxmlElement("w:rPr")
        ref_style = OxmlElement("w:rStyle")
        ref_style.set(qn("w:val"), "FootnoteReference")
        ref_rPr.append(ref_style)
        ref_run.append(ref_rPr)

        footnote_ref = OxmlElement("w:footnoteReference")
        footnote_ref.set(qn("w:id"), str(fn_id))
        ref_run.append(footnote_ref)

        paragraph._p.append(ref_run)


# ---------------------------------------------------------------------------
# Inline-formatting parser  (**bold**, *italic*, [^N] footnotes)
# ---------------------------------------------------------------------------

_INLINE_RE = re.compile(r"(\*\*(.+?)\*\*|\*(.+?)\*|\[\^(\d+)\])")


def _parse_inline(paragraph, text: str, fn_mgr: _FootnoteManager, footnotes: list[dict]):
    pos = 0
    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos : m.start()])
        if m.group(2):
            paragraph.add_run(m.group(2)).bold = True
        elif m.group(3):
            paragraph.add_run(m.group(3)).italic = True
        elif m.group(4):
            idx = int(m.group(4)) - 1
            if 0 <= idx < len(footnotes):
                fn = footnotes[idx]
                fn_mgr.add(paragraph, fn.get("text", ""), fn.get("url"))
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


# ---------------------------------------------------------------------------
# Memo builder
# ---------------------------------------------------------------------------

def _populate_letterhead(doc, meta: dict):
    """Fill the letterhead table in the template with metadata values.

    The template table has 7 XML rows:
      Row 0: [contact info span=2] [spacer span=1] [logo span=1]
      Row 1: [Memorandum span=3] [Date: ... span=1]
      Rows 2-6: single cell (span=1, narrow label column) for To/CC/From/etc.
    Values are appended after the label text in the same cell.
    """
    wns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    table = doc.tables[0]
    tbl = table._tbl
    rows = tbl.findall(f"{{{wns}}}tr")

    def _replace_cell_runs(cell_el, text):
        """Clear existing runs in the first paragraph and add a new one."""
        for p_el in cell_el.findall(f"{{{wns}}}p"):
            for r_el in list(p_el.findall(f"{{{wns}}}r")):
                p_el.remove(r_el)
            for hl in list(p_el.findall(f"{{{wns}}}hyperlink")):
                p_el.remove(hl)
            new_r = etree.SubElement(p_el, qn("w:r"))
            new_t = etree.SubElement(new_r, qn("w:t"))
            new_t.set(qn("xml:space"), "preserve")
            new_t.text = text
            return

    # Row 1, last cell: "Date: [value]"
    row1_cells = rows[1].findall(f"{{{wns}}}tc")
    _replace_cell_runs(row1_cells[-1], f"Date:   {meta.get('date', '')}    ")

    # Rows 2-6: each is a single narrow cell with label + value
    field_map = [
        (2, "To:", meta.get("to", "")),
        (3, "CC:", meta.get("cc", "")),
        (4, "From:", meta.get("from_name", "")),
        (5, "Client/Matter No:", meta.get("client_matter_no", "")),
        (6, "Subject:", meta.get("subject", "")),
    ]
    for row_idx, label, value in field_map:
        if row_idx >= len(rows):
            continue
        cells = rows[row_idx].findall(f"{{{wns}}}tc")
        cell = cells[0]
        # Widen the cell to span all 4 grid columns so the value text fits
        tcPr = cell.find(f"{{{wns}}}tcPr")
        if tcPr is None:
            tcPr = etree.SubElement(cell, qn("w:tcPr"))
            cell.insert(0, tcPr)
        gs = tcPr.find(f"{{{wns}}}gridSpan")
        if gs is None:
            gs = etree.SubElement(tcPr, qn("w:gridSpan"))
        gs.set(qn("w:val"), "4")
        # Update cell width to full table width
        tcW = tcPr.find(f"{{{wns}}}tcW")
        if tcW is None:
            tcW = etree.SubElement(tcPr, qn("w:tcW"))
        tcW.set(qn("w:w"), "9432")
        tcW.set(qn("w:type"), "dxa")

        combined = f"{label}  {value}" if value else label
        _replace_cell_runs(cell, combined)


def create_memo(
    date_str: str,
    to: str,
    from_name: str,
    subject: str,
    body: list[dict],
    footnotes: list[dict] | None = None,
    cc: str = "",
    client_matter_no: str = "",
    output_path: str = "",
) -> str:
    """Create a .docx memo from the BLG template with mithril branding.

    Parameters
    ----------
    date_str : Memo date, e.g. "May 12, 2026"
    to : Recipient(s)
    from_name : Author name(s)
    subject : Memo subject line
    body : List of content blocks, each a dict with:
        - type: "heading1" | "heading2" | "paragraph" | "list_item" | "block_quote"
        - text: Block text. Supports inline **bold**, *italic*, [^N] footnote refs.
    footnotes : List of footnote dicts with "text" and optional "url" keys.
        Referenced from body text as [^1], [^2], etc. (1-indexed).
    cc : CC line (optional)
    client_matter_no : Client/matter number (optional)
    output_path : Where to save. Defaults to ~/Downloads/memo_YYYY-MM-DD.docx

    Returns
    -------
    Absolute path to the saved .docx file.
    """
    if not output_path:
        output_path = str(DEFAULT_OUTPUT_DIR / f"memo_{date.today().isoformat()}.docx")
    footnotes = footnotes or []

    doc = Document(str(MEMO_TEMPLATE))

    # Fill letterhead metadata
    _populate_letterhead(doc, {
        "date": date_str,
        "to": to,
        "cc": cc,
        "from_name": from_name,
        "client_matter_no": client_matter_no,
        "subject": subject,
    })

    fn_mgr = _FootnoteManager(doc)

    for block in body:
        btype = block.get("type", "paragraph")
        text = block.get("text", "")

        if btype == "heading1":
            p = doc.add_heading(level=1)
            _parse_inline(p, text, fn_mgr, footnotes)
        elif btype == "heading2":
            p = doc.add_heading(level=2)
            _parse_inline(p, text, fn_mgr, footnotes)
        elif btype == "list_item":
            p = doc.add_paragraph(style="List Paragraph")
            _parse_inline(p, text, fn_mgr, footnotes)
        elif btype == "block_quote":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.5)
            _parse_inline(p, text, fn_mgr, footnotes)
        else:
            p = doc.add_paragraph()
            _parse_inline(p, text, fn_mgr, footnotes)

    doc.save(output_path)
    return os.path.abspath(output_path)


# ---------------------------------------------------------------------------
# Research log builder
# ---------------------------------------------------------------------------

def create_research_log(
    issues: list[str],
    canvassed_sources: dict[str, list[str]] | None = None,
    body: list[dict] | None = None,
    footnotes: list[dict] | None = None,
    output_path: str = "",
) -> str:
    """Create a .docx research log matching the exact firm format.

    Parameters
    ----------
    issues : List of issue strings (rendered as numbered bullets).
    canvassed_sources : Dict mapping category names to lists of source strings.
        Standard categories: "Secondary Sources", "Legislation",
        "Jurisprudence", "Parliamentary Papers". Any key is accepted.
    body : Optional list of content blocks (same format as memo body).
        Rendered after canvassed sources. Supports headings, paragraphs,
        list_items, block_quotes with inline **bold**, *italic*, [^N].
    footnotes : Footnote definitions for [^N] refs in body text.
    output_path : Where to save. Defaults to ~/Downloads/research_log_YYYY-MM-DD.docx.

    Returns
    -------
    Absolute path to the saved .docx file.
    """
    if not output_path:
        output_path = str(DEFAULT_OUTPUT_DIR / f"research_log_{date.today().isoformat()}.docx")
    canvassed_sources = canvassed_sources or {}
    body = body or []
    footnotes = footnotes or []

    doc = Document()

    # Page setup — 1-inch margins all around (914400 EMU)
    for section in doc.sections:
        section.top_margin = Emu(914400)
        section.bottom_margin = Emu(914400)
        section.left_margin = Emu(914400)
        section.right_margin = Emu(914400)

    # Normal style — match the research log defaults
    style = doc.styles["Normal"]
    style.paragraph_format.space_after = Pt(0)

    fn_mgr = _FootnoteManager(doc)

    # Title: "RESEARCH LOG" centered
    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.add_run("RESEARCH LOG")

    # Blank line
    doc.add_paragraph()

    # ISSUE(S) heading
    issues_heading = doc.add_paragraph()
    issues_heading.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    issues_heading.add_run("ISSUE(S)").bold = True

    # Issues as List Paragraph bullets
    for issue_text in issues:
        p = doc.add_paragraph(style="List Paragraph")
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        _parse_inline(p, issue_text, fn_mgr, footnotes)

    # Blank line
    doc.add_paragraph()

    # CANVASSED SOURCES heading
    sources_heading = doc.add_paragraph()
    sources_heading.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    sources_heading.add_run("CANVASSED SOURCES").bold = True

    # Source categories in "No Spacing" style with Arial 12pt subheadings
    for category, sources in canvassed_sources.items():
        cat_p = doc.add_paragraph(style="No Spacing")
        cat_p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        run = cat_p.add_run(category)
        run.font.size = Pt(12)
        run.font.name = "Arial"

        for src in sources:
            src_p = doc.add_paragraph(style="No Spacing")
            src_p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _parse_inline(src_p, src, fn_mgr, footnotes)

        # Blank line after category
        doc.add_paragraph(style="No Spacing")

    # Blank separator
    doc.add_paragraph()

    # Body content (analysis, recommended arguments, etc.)
    for block in body:
        btype = block.get("type", "paragraph")
        text = block.get("text", "")

        if btype in ("heading", "section_heading"):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            run = p.add_run(text)
            run.bold = True
        elif btype == "list_item":
            p = doc.add_paragraph(style="List Paragraph")
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _parse_inline(p, text, fn_mgr, footnotes)
        elif btype == "block_quote":
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.left_indent = Inches(0.5)
            _parse_inline(p, text, fn_mgr, footnotes)
        else:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _parse_inline(p, text, fn_mgr, footnotes)

    doc.save(output_path)
    return os.path.abspath(output_path)


def update_research_log(
    existing_path: str,
    append_body: list[dict] | None = None,
    append_sources: dict[str, list[str]] | None = None,
    append_issues: list[str] | None = None,
    footnotes: list[dict] | None = None,
    output_path: str = "",
) -> str:
    """Update an existing research log by appending content.

    Parameters
    ----------
    existing_path : Path to the existing .docx research log.
    append_body : Content blocks to append at the end of the document.
    append_sources : Additional sources to append under canvassed sources.
    append_issues : Additional issues to append under ISSUE(S).
    footnotes : Footnote definitions for any [^N] refs in appended content.
    output_path : Where to save. Defaults to overwriting existing_path.

    Returns
    -------
    Absolute path to the saved .docx file.
    """
    if not output_path:
        output_path = existing_path
    append_body = append_body or []
    append_sources = append_sources or {}
    append_issues = append_issues or []
    footnotes = footnotes or []

    doc = Document(existing_path)
    fn_mgr = _FootnoteManager(doc)

    # Append additional issues after the last List Paragraph before CANVASSED SOURCES
    if append_issues:
        insert_before_idx = None
        for i, p in enumerate(doc.paragraphs):
            if p.text.strip() == "CANVASSED SOURCES":
                insert_before_idx = i
                break

        if insert_before_idx is not None:
            ref_element = doc.paragraphs[insert_before_idx]._p
            for issue_text in append_issues:
                new_p = OxmlElement("w:p")
                pPr = OxmlElement("w:pPr")
                pStyle = OxmlElement("w:pStyle")
                pStyle.set(qn("w:val"), "ListParagraph")
                pPr.append(pStyle)
                jc = OxmlElement("w:jc")
                jc.set(qn("w:val"), "both")
                pPr.append(jc)
                new_p.append(pPr)
                r = OxmlElement("w:r")
                t = OxmlElement("w:t")
                t.set(qn("xml:space"), "preserve")
                t.text = issue_text
                r.append(t)
                new_p.append(r)
                ref_element.addprevious(new_p)

    # Append additional sources
    if append_sources:
        # Find the last "No Spacing" paragraph or CANVASSED SOURCES section
        last_no_spacing_idx = None
        for i, p in enumerate(doc.paragraphs):
            if p.style.name == "No Spacing":
                last_no_spacing_idx = i

        if last_no_spacing_idx is not None:
            ref_el = doc.paragraphs[last_no_spacing_idx]._p
            for category, sources in append_sources.items():
                # Category heading
                cat_p = OxmlElement("w:p")
                cat_pPr = OxmlElement("w:pPr")
                cat_pStyle = OxmlElement("w:pStyle")
                cat_pStyle.set(qn("w:val"), "NoSpacing")
                cat_pPr.append(cat_pStyle)
                cat_p.append(cat_pPr)
                cat_r = OxmlElement("w:r")
                cat_rPr = OxmlElement("w:rPr")
                cat_sz = OxmlElement("w:sz")
                cat_sz.set(qn("w:val"), "24")
                cat_rPr.append(cat_sz)
                cat_font = OxmlElement("w:rFonts")
                cat_font.set(qn("w:ascii"), "Arial")
                cat_font.set(qn("w:hAnsi"), "Arial")
                cat_rPr.append(cat_font)
                cat_r.append(cat_rPr)
                cat_t = OxmlElement("w:t")
                cat_t.text = category
                cat_r.append(cat_t)
                cat_p.append(cat_r)
                ref_el.addnext(cat_p)
                ref_el = cat_p

                for src in sources:
                    src_p = OxmlElement("w:p")
                    src_pPr = OxmlElement("w:pPr")
                    src_pStyle = OxmlElement("w:pStyle")
                    src_pStyle.set(qn("w:val"), "NoSpacing")
                    src_pPr.append(src_pStyle)
                    src_p.append(src_pPr)
                    src_r = OxmlElement("w:r")
                    src_t = OxmlElement("w:t")
                    src_t.set(qn("xml:space"), "preserve")
                    src_t.text = src
                    src_r.append(src_t)
                    src_p.append(src_r)
                    ref_el.addnext(src_p)
                    ref_el = src_p

    # Append body content at the end
    for block in append_body:
        btype = block.get("type", "paragraph")
        text = block.get("text", "")

        if btype in ("heading", "section_heading"):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.add_run(text).bold = True
        elif btype == "list_item":
            p = doc.add_paragraph(style="List Paragraph")
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _parse_inline(p, text, fn_mgr, footnotes)
        elif btype == "block_quote":
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.left_indent = Inches(0.5)
            _parse_inline(p, text, fn_mgr, footnotes)
        else:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _parse_inline(p, text, fn_mgr, footnotes)

    doc.save(output_path)
    return os.path.abspath(output_path)
