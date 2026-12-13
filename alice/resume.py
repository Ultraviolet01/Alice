"""Read text out of a CV/resume file (PDF, Word .docx, or plain text)."""
from __future__ import annotations

import io
import re

MAX_BYTES = 10 * 1024 * 1024  # 10 MB
SUPPORTED = (".pdf", ".docx", ".txt", ".md")


class ResumeError(ValueError):
    pass


def extract_text(filename: str, data: bytes, mime: str = "") -> str:
    if len(data) > MAX_BYTES:
        raise ResumeError("That file is over 10 MB. Please send a smaller PDF or Word file.")
    name = (filename or "").lower()
    mime = (mime or "").lower()
    if name.endswith(".pdf") or "pdf" in mime:
        text = _pdf(data)
    elif name.endswith(".docx") or "wordprocessingml" in mime:
        text = _docx(data)
    elif name.endswith(".doc") or mime == "application/msword":
        raise ResumeError("Old .doc files aren't supported. Please save it as PDF or .docx and send again.")
    elif name.endswith((".txt", ".md")) or mime.startswith("text/"):
        text = data.decode("utf-8", errors="ignore")
    else:
        raise ResumeError("I can read PDF and Word (.docx) CVs. Please send it in one of those formats.")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 80:
        raise ResumeError("I couldn't read much text in that file. If it's a scanned image, "
                          "please send a text-based PDF or a Word file instead.")
    return text[:12000]


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as e:
                raise ResumeError("That PDF is password-protected. Please send an unlocked copy.") from e
        return "\n".join((page.extract_text() or "") for page in reader.pages[:10])
    except ResumeError:
        raise
    except Exception as e:
        raise ResumeError("I couldn't open that PDF. Please try another copy or a Word file.") from e


def _docx(data: bytes) -> str:
    from docx import Document

    try:
        doc = Document(io.BytesIO(data))
    except Exception as e:
        raise ResumeError("I couldn't open that Word file. Please try saving it again or send a PDF.") from e
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    return "\n".join(parts)
