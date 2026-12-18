"""ATS-friendly resume from profile.json: one layout, two outputs (DOCX and PDF) (tech-design 12 §6).

ATS rules applied: a single column in reading order; standard section headings; real text only (no tables, text
boxes, images, columns, or body text in headers/footers); one common font; dates written as in the profile.
Every fact is copied from the profile without rewording. `check_rendered` extracts the text back out of each file
and confirms nothing was lost, the way an ATS parser would read it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from jobagent.config import ResumeSettings
from jobagent.profile.schema import ParsedResume, Profile
from jobagent.profile.verify import VerifyReport, norm, verify_resume

Kind = Literal["name", "headline", "contact", "heading", "role", "meta", "para", "bullet", "label"]
DASH = "\u2013"


@dataclass(frozen=True)
class Block:
    kind: Kind
    text: str
    label: str = ""  # bold lead-in for kind="label" ("Technologies: ")


@dataclass
class RenderResult:
    docx: Path
    pdf: Path | None
    reports: dict[str, VerifyReport] = field(default_factory=dict)  # file name -> check of its extracted text
    missing_skills: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(not r.not_in_text for r in self.reports.values()) and not any(self.missing_skills.values())


def _dates(start: str | None, end: str | None) -> str:
    if start and end:
        return f"{start} {DASH} {end}"
    return start or end or ""


def _join(*parts: str | None, sep: str = " | ") -> str:
    return sep.join(p for p in parts if p)


def layout(profile: Profile, settings: ResumeSettings | None = None) -> list[Block]:
    """The resume as an ordered list of blocks; both renderers draw exactly these."""
    settings = settings or ResumeSettings()
    c = profile.contact
    out: list[Block] = [Block("name", profile.name)]
    if profile.headline:
        out.append(Block("headline", profile.headline))
    contact = _join(c.location, c.phone, c.email, c.linkedin_url, *c.other_urls)
    if contact:
        out.append(Block("contact", contact))
    if c.work_status:
        out.append(Block("contact", c.work_status))

    if profile.summary:
        out.append(Block("heading", "Summary"))
        out += [Block("para", s) for s in profile.summary]

    if profile.skills:
        out.append(Block("heading", "Skills"))
        out.append(Block("para", ", ".join(profile.skills)))

    if profile.experience:
        out.append(Block("heading", "Experience"))
        for e in profile.experience:
            out.append(Block("role", e.title))
            out.append(Block("meta", _join(e.company, e.location, _dates(e.start, e.end))))
            if e.summary:
                out.append(Block("para", e.summary))
            out += [Block("bullet", b) for b in e.bullets]
            if e.skills:
                out.append(Block("label", ", ".join(e.skills), label="Technologies: "))

    if profile.education:
        out.append(Block("heading", "Education"))
        for ed in profile.education:
            out.append(Block("role", ed.degree or ed.school))
            out.append(Block("meta", _join(ed.school if ed.degree else None, _dates(ed.start, ed.end))))

    if profile.certifications:
        out.append(Block("heading", settings.certifications_heading))
        out += [Block("bullet", x) for x in profile.certifications]

    if profile.languages:
        out.append(Block("heading", "Languages"))
        out.append(Block("para", ", ".join(profile.languages)))

    if profile.activities:
        out.append(Block("heading", "Activities"))
        for a in profile.activities:
            out.append(Block("role", _join(a.role, a.organization, sep=", ")))
            if a.start or a.end:
                out.append(Block("meta", _dates(a.start, a.end)))
            if a.description:
                out.append(Block("para", a.description))

    for heading, lines in profile.other_sections.items():
        out.append(Block("heading", heading))
        out += [Block("bullet", x) for x in lines]
    return out


def file_stem(profile: Profile, settings: ResumeSettings) -> str:
    if settings.file_stem:
        return settings.file_stem
    return re.sub(r"[^A-Za-z0-9]+", "-", profile.name).strip("-") + "-Resume"


# ------------------------------------------------------------------ DOCX


def to_docx(blocks: list[Block], path: Path, settings: ResumeSettings) -> Path:
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    doc = docx.Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Inches(settings.margin_in))

    def font(style, size: float, bold: bool = False) -> None:
        style.font.name = settings.font
        style.font.size = Pt(size)
        style.font.bold = bold
        style.font.color.rgb = RGBColor(0, 0, 0)
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = rpr.makeelement(qn("w:rFonts"), {})
            rpr.append(rfonts)
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            rfonts.set(qn(attr), settings.font)

    size = settings.font_size
    normal = doc.styles["Normal"]
    font(normal, size)
    normal.paragraph_format.space_after = Pt(2)
    normal.paragraph_format.space_before = Pt(0)
    font(doc.styles["Title"], size * 2, bold=True)
    font(doc.styles["Heading 1"], size + 2, bold=True)
    font(doc.styles["Heading 2"], size + 0.5, bold=True)
    font(doc.styles["List Bullet"], size)
    doc.styles["Heading 1"].paragraph_format.space_before = Pt(10)
    doc.styles["Heading 1"].paragraph_format.space_after = Pt(3)
    doc.styles["Heading 2"].paragraph_format.space_before = Pt(6)
    doc.styles["Heading 2"].paragraph_format.space_after = Pt(0)
    doc.styles["List Bullet"].paragraph_format.space_after = Pt(1)

    for b in blocks:
        if b.kind == "name":
            p = doc.add_paragraph(b.text, style="Title")
        elif b.kind == "headline":
            p = doc.add_paragraph()
            run = p.add_run(b.text)
            run.bold = True
            run.font.size = Pt(size + 1.5)
        elif b.kind == "contact":
            p = doc.add_paragraph(b.text)
        elif b.kind == "heading":
            p = doc.add_paragraph(b.text, style="Heading 1")  # a real heading style: ATS parsers look for these
        elif b.kind == "role":
            p = doc.add_paragraph(b.text, style="Heading 2")
        elif b.kind == "meta":
            p = doc.add_paragraph()
            p.add_run(b.text).italic = True
        elif b.kind == "bullet":
            p = doc.add_paragraph(b.text, style="List Bullet")
        elif b.kind == "label":
            p = doc.add_paragraph()
            p.add_run(b.label).bold = True
            p.add_run(b.text)
        else:
            p = doc.add_paragraph(b.text)
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        if b.kind in ("heading", "role", "meta", "name", "headline"):
            p.paragraph_format.keep_with_next = True

    doc.core_properties.title = blocks[0].text + " - Resume" if blocks else "Resume"
    doc.core_properties.author = blocks[0].text if blocks else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


# ------------------------------------------------------------------ PDF

_FONT_DIRS = (
    Path("C:/Windows/Fonts"),
    Path("/Library/Fonts"),
    Path("/usr/share/fonts/truetype"),  # Linux keeps each family in a subfolder (searched below)
    Path("/usr/share/fonts"),
)
_FONT_FILES = {
    "calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf"),
    "arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf"),
    # Linux stand-ins: Liberation Sans has Arial's measurements (Debian/Ubuntu fonts-liberation, in the Docker image).
    "liberation sans": ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", "LiberationSans-Italic.ttf"),
    "dejavu sans": ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf"),
}
# Without any of those fonts the PDF uses the core Helvetica font, which has Latin-1 only; these keep the text
# readable instead of turning into "?".
_LATIN1 = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2022": "\u00b7",
        "\u2026": "...",
        "\u00a0": " ",
        "\u2212": "-",
    }
)


def _font_file(folder: Path, name: str) -> Path | None:
    direct = folder / name
    if direct.is_file():
        return direct
    if folder.as_posix().startswith("/usr/share/fonts") and folder.is_dir():
        return next(folder.rglob(name), None)
    return None


def _find_font(name: str) -> tuple[Path, Path, Path] | None:
    for family in dict.fromkeys((name.lower(), "arial", "liberation sans", "dejavu sans")):
        files = _FONT_FILES.get(family)
        if not files:
            continue
        for d in _FONT_DIRS:
            paths = tuple(_font_file(d, f) for f in files)
            if all(paths):
                return paths  # type: ignore[return-value]
    return None


def to_pdf(blocks: list[Block], path: Path, settings: ResumeSettings) -> Path:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    pdf = FPDF(unit="pt", format="letter")
    margin = settings.margin_in * 72
    pdf.set_margins(margin, margin, margin)
    pdf.set_auto_page_break(True, margin)
    found = _find_font(settings.font)
    if found:
        regular, bold, italic = found
        pdf.add_font("body", "", str(regular))
        pdf.add_font("body", "B", str(bold))
        pdf.add_font("body", "I", str(italic))
        family = "body"
    else:  # core font: Latin-1 only
        family = "Helvetica"
    pdf.set_title(blocks[0].text + " - Resume" if blocks else "Resume")
    pdf.set_author(blocks[0].text if blocks else "")
    pdf.add_page()

    size = settings.font_size
    line = size * 1.25
    width = pdf.w - 2 * margin
    nl = {"new_x": XPos.LMARGIN, "new_y": YPos.NEXT, "align": "L"}

    def text(s: str) -> str:
        return s if found else s.translate(_LATIN1).encode("latin-1", "replace").decode("latin-1")

    def keep(lines: float) -> None:
        """Start a new page rather than leave a heading or role title alone at the bottom."""
        if pdf.get_y() + lines * line > pdf.h - margin:
            pdf.add_page()

    def rule() -> None:
        y = pdf.get_y() + 1
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.5)
        pdf.line(margin, y, margin + width, y)
        pdf.ln(3)

    for b in blocks:
        if b.kind == "name":
            pdf.set_font(family, "B", size * 2)
            pdf.multi_cell(width, size * 2.3, text(b.text), **nl)
        elif b.kind == "headline":
            pdf.set_font(family, "B", size + 1.5)
            pdf.multi_cell(width, line * 1.1, text(b.text), **nl)
        elif b.kind == "contact":
            pdf.set_font(family, "", size)
            pdf.multi_cell(width, line, text(b.text), **nl)
        elif b.kind == "heading":
            keep(5)
            pdf.ln(size * 0.8)
            pdf.set_font(family, "B", size + 2)
            pdf.multi_cell(width, line * 1.1, text(b.text.upper()), **nl)
            rule()
        elif b.kind == "role":
            keep(4)
            pdf.ln(size * 0.4)
            pdf.set_font(family, "B", size + 0.5)
            pdf.multi_cell(width, line, text(b.text), **nl)
        elif b.kind == "meta":
            pdf.set_font(family, "I", size)
            pdf.multi_cell(width, line, text(b.text), **nl)
        elif b.kind == "bullet":
            pdf.set_font(family, "", size)
            indent = size * 1.2
            keep(1)  # mark and first line on the same page (else the mark alone triggers a page break)
            y = pdf.get_y()
            pdf.set_x(margin + size * 0.3)
            pdf.cell(indent - size * 0.3, line, text("\u2022"))
            pdf.set_xy(margin + indent, y)
            pdf.multi_cell(width - indent, line, text(b.text), **nl)
        elif b.kind == "label":
            pdf.set_font(family, "B", size)
            pdf.write(line, text(b.label))
            pdf.set_font(family, "", size)
            pdf.write(line, text(b.text))
            pdf.ln(line)
        else:
            pdf.set_font(family, "", size)
            pdf.multi_cell(width, line, text(b.text), **nl)
            pdf.ln(1)

    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path


# ------------------------------------------------------------------ check + entry point


def extracted_text(path: Path) -> str:
    """Text as an ATS would read it from the file."""
    from jobagent.profile.extract import extract_text

    return extract_text(path)


def check_rendered(profile: Profile, path: Path) -> tuple[VerifyReport, list[str]]:
    """Every profile fact must be readable, verbatim, from the rendered file; also every skill."""
    text = extracted_text(path)
    parsed = ParsedResume.model_validate(profile.content())
    report = verify_resume(parsed, text)
    source = norm(text)
    skills = [*profile.skills, *(s for e in profile.experience for s in e.skills)]
    missing = sorted({s for s in skills if norm(s) not in source})
    return report, missing


def render_resume(
    profile: Profile, out_dir: Path, settings: ResumeSettings | None = None, *, pdf: bool = True
) -> RenderResult:
    settings = settings or ResumeSettings()
    blocks = layout(profile, settings)
    stem = file_stem(profile, settings)
    result = RenderResult(docx=to_docx(blocks, out_dir / f"{stem}.docx", settings), pdf=None)
    if pdf:
        result.pdf = to_pdf(blocks, out_dir / f"{stem}.pdf", settings)
    for path in (result.docx, result.pdf):
        if path is not None:
            report, missing = check_rendered(profile, path)
            result.reports[path.name] = report
            result.missing_skills[path.name] = missing
    return result
