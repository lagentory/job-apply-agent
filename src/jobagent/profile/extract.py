"""Plain-text extraction from resume files (design §4.2). No LLM here."""

from __future__ import annotations

from pathlib import Path

SUPPORTED = (".docx", ".pdf", ".txt", ".md")


def _docx_text(path: Path) -> str:
    import docx  # python-docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(str(path))
    lines: list[str] = []

    def add_block(block: Paragraph | Table) -> None:
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if text:
                style = (block.style.name or "") if block.style is not None else ""
                bullet = style.lower().startswith("list") or block._p.pPr is not None and block._p.pPr.numPr is not None
                lines.append(("- " if bullet else "") + text)
        else:
            for row in block.rows:
                cells: list[str] = []
                for cell in row.cells:
                    t = " ".join(p.text.strip() for p in cell.paragraphs if p.text.strip())
                    if t and (not cells or cells[-1] != t):  # merged cells repeat their text
                        cells.append(t)
                if cells:
                    lines.append(" | ".join(cells))

    for section in doc.sections:  # headers often hold name and contact details
        for p in section.header.paragraphs:
            add_block(p)
    for block in doc.iter_inner_content():
        add_block(block)
    return "\n".join(lines)


def _pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    return "\n".join((page.extract_text() or "").strip() for page in PdfReader(str(path)).pages).strip()


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError(f"Unsupported resume type {suffix!r}. Use one of: {', '.join(SUPPORTED)}")
    if not path.is_file():
        raise ValueError(f"Resume file not found: {path}")
    if suffix == ".docx":
        text = _docx_text(path)
    elif suffix == ".pdf":
        text = _pdf_text(path)
    else:
        text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"No text found in {path.name} (a scanned PDF needs OCR first).")
    return text
