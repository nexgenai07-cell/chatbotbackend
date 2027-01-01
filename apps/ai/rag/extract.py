# PATH: apps/ai/rag/extract.py
"""File bytes -> plain text where every heading starts with '#'. The content is data: nothing in it is executed."""
import io
import re
import statistics
import zipfile
from xml.etree import ElementTree

MAX_BYTES = 15 * 1024 * 1024
MAX_UNZIPPED = 60 * 1024 * 1024
MAX_PAGES = 400
TYPES = ("pdf", "docx", "md", "txt")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PAGE_NUMBER = re.compile(r"^\s*(page\s*)?\d{1,4}(\s*(/|of)\s*\d{1,4})?\s*$", re.I)


class ExtractError(ValueError):
    """The file can not be read. str() is safe to show."""


def _pdf(content, first=None, last=None):
    import pdfplumber
    lines = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise ExtractError(f"The PDF has more than {MAX_PAGES} pages.")
        for page in pdf.pages[(first or 1) - 1:last]:
            for line in page.extract_text_lines():
                sizes = [c["size"] for c in line["chars"]]
                bold = sum("bold" in c["fontname"].lower() for c in line["chars"]) > len(line["chars"]) / 2
                lines.append((line["text"].strip(), statistics.median(sizes), bold, line["top"]))
            lines.append(("", 0, False, 0))
    sizes = [size for text, size, _, _ in lines if text]
    if not sizes:
        raise ExtractError("No text found. A scanned PDF needs text recognition (OCR) first.")
    body, out, previous = statistics.mode([round(s, 1) for s in sizes]), [], None
    for text, size, bold, top in lines:
        if not text or _PAGE_NUMBER.match(text):
            continue
        heading = len(text) < 90 and not text.endswith((".", ",", ":", ";")) and (size > body + 0.8 or (bold and size >= body - 0.1))
        gap = previous is not None and (top - previous > size * 1.9)
        out.append(f"\n{'#' if size > body + 5 else '##'} {text}\n" if heading else ("\n" if gap else "") + text)
        previous = top
    return "\n".join(out)


def _docx(content):
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
        info = archive.getinfo("word/document.xml")
        if info.file_size > MAX_UNZIPPED:
            raise ExtractError("The document is too large.")
        raw = archive.read(info)
    except (zipfile.BadZipFile, KeyError):
        raise ExtractError("This is not a valid Word document.")
    if b"<!DOCTYPE" in raw[:2000] or b"<!ENTITY" in raw:
        raise ExtractError("This Word document can not be read.")
    body = ElementTree.fromstring(raw).find(f"{_W}body")
    out = []

    def paragraph(node):
        text = "".join(t.text or "" if t.tag == f"{_W}t" else " " for t in node.iter()
                       if t.tag in (f"{_W}t", f"{_W}tab", f"{_W}br")).strip()
        style = node.find(f"{_W}pPr/{_W}pStyle")
        name = (style.get(f"{_W}val") if style is not None else "") or ""
        found = re.fullmatch(r"(?:Heading|heading)\s?(\d)|Title", name)
        if text and found:
            return f"\n{'#' * min(int(found.group(1) or 1), 4)} {text}\n"
        is_list = node.find(f"{_W}pPr/{_W}numPr") is not None
        return ("- " if is_list and text else "") + text

    for node in (body if body is not None else []):
        if node.tag == f"{_W}p":
            out.append(paragraph(node))
        elif node.tag == f"{_W}tbl":
            for row in node.iter(f"{_W}tr"):
                out.append(" | ".join(" ".join(paragraph(p).strip() for p in cell.iter(f"{_W}p")).strip()
                                      for cell in row.iter(f"{_W}tc")))
            out.append("")
    return "\n".join(out)


def text_of(name, content, first=None, last=None):
    """Text of the file. The real type is checked, not only the name."""
    kind = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if kind not in TYPES:
        raise ExtractError("Only PDF, DOCX, MD and TXT files can be used.")
    if len(content) > MAX_BYTES:
        raise ExtractError("The file is larger than 15 MB.")
    if kind == "pdf":
        if not content.startswith(b"%PDF"):
            raise ExtractError("This is not a valid PDF file.")
        try:
            text = _pdf(content, first, last)
        except ExtractError:
            raise
        except Exception as exc:
            raise ExtractError("This PDF can not be read.") from exc
    elif kind == "docx":
        text = _docx(content)
    else:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ExtractError("Save the text file as UTF-8 and try again.") from exc
    text = text.replace("\x00", "").replace("\r\n", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 20:
        raise ExtractError("No text found in the file.")
    return text
