"""PDF/DOCX -> ordered text blocks. Each block has an ID, page and section, so a claim can cite it.

Scans are read by Tesseract on this machine. A vision API would see the name and photo.
"""

import io
import os
import re
import subprocess
import threading
import zipfile
from dataclasses import asdict, dataclass

import docx
import ftfy
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from docx.table import Table

VERSION = "1"
MAX_PAGES = 30
MAX_DOCX_BYTES = 100 * 1024 * 1024
MIN_PAGE_CHARS = 40
OCR_DPI = 300
MAX_OCR_PIXELS = 25_000_000

# PDFium is not thread-safe, not even across different documents.
_pdf_lock = threading.Lock()


class ParseError(Exception):
    """The message is shown to the recruiter."""


@dataclass
class Line:
    text: str
    left: float = 0
    right: float = 0
    y: float = 0
    size: float = 10
    new_paragraph: bool = False


@dataclass
class Block:
    id: str
    page: int | None  # None for DOCX: it has no fixed pages
    section: str
    text: str
    large: bool = False  # biggest text on page 1, which is usually the name


@dataclass
class Parsed:
    blocks: list[Block]
    page_count: int
    used_ocr: bool

    def block_dicts(self) -> list[dict]:
        return [asdict(b) for b in self.blocks]


_SECTIONS = {
    "summary": "summary coreaccomplishments careersummary careerfocus careerhighlights summaryofqualifications professionalsummary careersummary executivesummary careeroverview overview profile"
               " professionalprofile objective careerobjective aboutme about",
    "experience": "experience workexperience professionalexperience employmenthistory workhistory employment"
                  " internships internship careerhistory relevantexperience professionalbackground",
    "education": "education educationandtraining educationtraining academicbackground academicqualifications"
                 " academicqualification academics educationalqualifications educationalqualification"
                 " educationandcertifications academicdetails",
    "skills": "skills corequalifications skillset technicalproficiencies technicalexpertise expertise technicalqualifications keycompetencies technicalskills keyskills coreskills corecompetencies skillhighlights areasofexpertise"
              " technologies highlights relatedskills skillsandtools professionalskills computerskills",
    "projects": "projects personalprojects academicprojects keyprojects",
    "certifications": "certifications certificates licenses certificationsandlicenses courses training",
    "personal": "personaldetails personalinformation personalprofile personaldata personal",
    "contact": "contact contactdetails contactinformation contactme",
    "references": "references reference referees",
    "other": "languages interests hobbies awards achievements accomplishments publications affiliations"
             " activities volunteering volunteerexperience additionalinformation declaration qualifications"
             " strengths honors professionalaffiliations militaryexperience keyachievements",
}
_HEADINGS = {word: section for section, words in _SECTIONS.items() for word in words.split()}
_BULLET = re.compile(r"^\s*(?:[•●▪■◦○‣*·➢✓]|[-–—]\s|\(?\d{1,2}[.)]\s|o\s(?=[A-Z]))")


def heading(text: str) -> str | None:
    """Section name if this line is a heading. Letters only, so 'WORK  EXPERIENCE:' still matches."""
    if len(text) > 45:
        return None
    letters = re.sub(r"[^a-z]", "", text.lower().replace("&", "and"))
    return _HEADINGS.get(letters)


def clean(text: str) -> str:
    text = ftfy.fix_text(text)
    # Broken bullets and commas that lost a byte inside the PDF, so ftfy cannot restore them.
    text = re.sub(r"â—\S?(?=\s|$)|â—", "●", text).replace("ï¼", ", ").replace("Â", " ")
    return re.sub(r"\s+", " ", text.replace("\ufffe", "-").replace("\x02", "-")).strip()


def parse(kind: str, data: bytes) -> Parsed:
    pages, used_ocr = _docx_pages(data) if kind == "docx" else _pdf_pages(data)
    blocks = _to_blocks(pages)
    if sum(len(b.text) for b in blocks) < MIN_PAGE_CHARS:
        raise ParseError("No readable text found in this file")
    return Parsed(blocks, len(pages), used_ocr)


# ---------- PDF ----------

def _pdf_pages(data: bytes) -> tuple[list[tuple[int, list[Line]]], bool]:
    pages, scans = [], {}
    with _pdf_lock:
        try:
            document = pdfium.PdfDocument(data)
        except pdfium.PdfiumError:
            raise ParseError("This PDF is damaged or password-protected") from None
        try:
            if len(document) > MAX_PAGES:
                raise ParseError(f"This PDF has more than {MAX_PAGES} pages")
            for number, page in enumerate(document, start=1):
                lines = _pdf_lines(page)
                pages.append((number, lines))
                if sum(len(line.text) for line in lines) < MIN_PAGE_CHARS:
                    scans[number] = _render(page)
        except pdfium.PdfiumError:
            raise ParseError("This PDF is damaged") from None
        finally:
            document.close()
    # OCR is slow, so it runs outside the lock.
    if scans:
        pages = [(n, _ocr(scans[n]) or lines if n in scans else lines) for n, lines in pages]
    return pages, bool(scans)


def _pdf_lines(page) -> list[Line]:
    """Read characters with positions. Many PDFs store no space, only a gap between letters."""
    textpage = page.get_textpage()
    lines, chars, start, end, y, size = [], [], None, None, 0.0, 10.0

    def flush():
        nonlocal chars, start, end
        text = clean("".join(chars))
        if text:
            lines.append(Line(text, start or 0, end or 0, y, size))
        chars, start, end = [], None, None

    for index in range(textpage.count_chars()):
        char = chr(pdfium_c.FPDFText_GetUnicode(textpage, index))
        if char in "\r\n":
            flush()
            continue
        if char.isspace():
            chars.append(" ")
            continue
        left, bottom, right, _ = textpage.get_charbox(index)
        if start is None:
            start, y = left, bottom
            # Box height, because the stored font size ignores page scaling.
            box = textpage.get_charbox(index, loose=True)
            size = (box[3] - box[1]) or 10.0
        elif chars and chars[-1] != " " and end is not None:
            # Digits and punctuation sit in wider boxes than letters.
            letters = char.isalpha() and chars[-1].isalpha()
            if left - end > (0.15 if letters else 0.35) * size:
                chars.append(" ")
        chars.append(char)
        end = right
    flush()
    return lines


def _render(page) -> bytes:
    width, height = page.get_size()
    scale = min(OCR_DPI / 72, (MAX_OCR_PIXELS / max(width * height, 1)) ** 0.5)
    image = page.render(scale=scale, grayscale=True).to_pil()
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _ocr(png: bytes) -> list[Line]:
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--dpi", str(OCR_DPI)],
            input=png, capture_output=True, timeout=90, check=True,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except subprocess.TimeoutExpired:
        raise ParseError("Reading this scan took too long") from None
    lines, gap = [], False
    for raw in result.stdout.decode("utf-8", "replace").splitlines():
        text = clean(raw)
        if text:
            lines.append(Line(text, right=len(text), new_paragraph=gap))
        gap = not text
    return lines


# ---------- DOCX ----------

def _docx_pages(data: bytes) -> tuple[list[tuple[None, list[Line]]], bool]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_DOCX_BYTES:
                raise ParseError("This DOCX is too large when unpacked")
        document = docx.Document(io.BytesIO(data))
        texts = []
        # Names are often placed in the page header, which the document body does not include.
        for section in document.sections[:1]:
            texts += _docx_texts(section.header)
        texts += _docx_texts(document)
        for section in document.sections[:1]:
            texts += _docx_texts(section.footer)
    except ParseError:
        raise
    except Exception:  # python-docx raises many different types on damaged files
        raise ParseError("This DOCX is damaged") from None
    lines = [Line(t, new_paragraph=True) for t in map(clean, texts) if t]
    return [(None, lines)], False


def _docx_texts(container) -> list[str]:
    texts = []
    for item in container.iter_inner_content():
        if isinstance(item, Table):
            seen = set()
            for row in item.rows:
                for cell in row.cells:
                    if cell._tc not in seen:  # merged cells repeat
                        seen.add(cell._tc)
                        texts += _docx_texts(cell)
        else:
            texts += item.text.split("\n")
    return texts


# ---------- lines -> blocks ----------

def _to_blocks(pages: list[tuple[int | None, list[Line]]]) -> list[Block]:
    blocks, section = [], "header"
    sizes = sorted(line.size for line in pages[0][1]) if pages else []
    large = max(sizes) if sizes and max(sizes) > 1.2 * sizes[len(sizes) // 2] else float("inf")
    for index, (page, lines) in enumerate(pages):
        widest: dict[int, float] = {}
        for line in lines:
            column = round(line.left / 40)
            widest[column] = max(widest.get(column, 0), line.right)
        previous = None
        for line in lines:
            found = heading(line.text)
            if found:
                section = found
            # Header lines stay separate: the name must not be glued to its neighbours.
            joins = (
                previous is not None and not found and section != "header" and not blocks[-1].large
                and not heading(previous.text)
                and _continues(previous, line, widest[round(previous.left / 40)])
            )
            if joins and len(blocks[-1].text) + len(line.text) < 700:
                blocks[-1].text += " " + line.text
            else:
                is_large = index == 0 and line.size >= 0.98 * large
                blocks.append(Block(f"b{len(blocks) + 1}", page, section, line.text, is_large))
            previous = line
    return blocks


def _continues(previous: Line, line: Line, widest: float) -> bool:
    """Is `line` the wrapped rest of `previous`?"""
    if line.new_paragraph or _BULLET.match(line.text):
        return False
    if abs(previous.y - line.y) > 1.9 * previous.size:
        return False
    return line.text[0].islower() or previous.right >= 0.88 * widest
