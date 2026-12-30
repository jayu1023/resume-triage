"""Hide identity and bias signals before any text may leave this machine.

Order: patterns (email, phone, ...) -> the candidate's name -> a default-deny rule for the
header -> an independent leak check. Employment dates and employers stay: scoring needs them.
"""

import re
import threading
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePath

from .parse import heading

VERSION = "2"

_TLD = r"(?:com|in|org|net|edu|io|co|gov|info|dev|me|ai|app|uk|us|ca|au|de|fr|es|sg|ae|xyz|tech)"
_YEAR = r"(?:19|20)\d{2}"

_EMAIL = re.compile(
    r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+"
    rf"|[\w+'-]+(?:\s?\.\s?[\w+'-]+)*\s?(?:@|[(\[{{]\s?at\s?[)\]}}]|\sat\s)\s?[\w-]+(?:\s?(?:\.|[(\[{{]\s?dot\s?[)\]}}]|\sdot\s)\s?[\w-]+)*?"
    rf"\s?(?:\.|[(\[{{]\s?dot\s?[)\]}}]|\sdot\s)\s?{_TLD}\b",
    re.I,
)
_PHONE = re.compile(r"(?<![\w.])(?:\+|\()?\d[\d\s().\-–]{6,20}\d(?!\w)")
_PHONE_LABEL = re.compile(r"\b(?:phone|mobile|mob|tel|telephone|cell|contact(?: no)?|ph|whatsapp|fax)\b[\s.:#-]*$", re.I)
_LINK = re.compile(
    r"https?://\s?\S+|www\.\S+"
    r"|\b(?:[\w-]+\.)*(?:linkedin|github|gitlab|behance|dribbble|medium|kaggle|twitter|facebook|instagram"
    r"|stackoverflow|huggingface|leetcode|hackerrank|x)\s?\.\s?(?:com|net|co|io)\s?/\s?[^\s|,;]+"
    rf"|\b[\w-]+(?:\.[\w-]+)*\.{_TLD}/[^\s|,;]+",
    re.I,
)
_HANDLE = re.compile(r"\b(?:linkedin|github|gitlab|skype|twitter|instagram|telegram)\s*(?:id)?\s*[:\-–]\s*([^\s|,;]+)", re.I)
_BARE_DOMAIN = re.compile(rf"\b[\w-]+(?:\.[\w-]+)*\.{_TLD}\b", re.I)
_BORN = re.compile(rf"\b(?:d\.?\s?o\.?\s?b\.?|date of birth|birth ?date|born)\b\s*(?:on|in)?\s*[:\-–]?\s*[^|;]{{0,30}}?{_YEAR}", re.I)
_PERSONAL = re.compile(
    r"\b(?:marital status|nationality|citizenship|gender|sex|religion|caste|age|father'?s name|mother'?s name"
    r"|husband'?s name|spouse|passport(?: no\.?| number)?|place of birth|blood group|visa status)\s*[:\-–]\s*[^|;,]+",
    re.I,
)
_AGE = re.compile(r"\b\d{2}\s*[- ]?(?:years?|yrs?)[ -]old\b", re.I)
_CITIZEN = re.compile(r"\b[A-Z][a-z]+ (?:national|citizen)\b")
_STATUS = re.compile(r"\b(?:unmarried|married|single|divorced|male|female)\b", re.I)
_PRONOUN = re.compile(r"\b(?:he|she|him|his|her|hers|himself|herself|He|She|Him|His|Her|Hers|Himself|Herself)\b")
_HONORIFIC = re.compile(r"\b(?:(?:Mr|Mrs)\b\.?|Miss\b|Ms\.)(?=\s+[A-Z])")
_STREET = re.compile(
    r"(?:\b(?:flat|plot|house|h\.?\s?no|door|apt|apartment|block|unit|suite)\b[\s.:#-]*)?#?\b[\w/-]*\d[\w/-]*,?\s+"
    r"(?:[\w'’.]+,?\s+){0,5}?(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|nagar|colony|society"
    r"|marg|sector|cross|court|ct|way|place|layout|vihar|enclave|chowk|terrace|close|apartments?|heights)\b[^|]*",
    re.I,
)
_ADDRESS_LABEL = re.compile(r"\b(?:(?:current|permanent|home|postal|mailing)\s+)?(?:address|residence|location)\s*[:\-–]\s*[^|]+", re.I)
_POSTCODE = re.compile(r"[A-Z][\w.]*(?:[ ,]+[A-Z][\w.]*){0,4}[\s,–-]+(?:\d{6}|\d{3}\s\d{3}|\d{5}(?:-\d{4})?|[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2})\b")
_OTHER_PERSON = re.compile(
    r"(?i:report(?:ing|ed|s)? (?:directly )?to|supervised by|mentored by|managed by|under (?:the )?(?:guidance|supervision) of)"
    r"\s+((?:(?:Mr|Mrs|Ms|Dr|Prof)\.?\s+)?[A-Z][\w'’-]+(?:\s+[A-Z][\w.'’-]*){1,3})"
)
_GRADUATED = re.compile(rf"\b(?:class of|batch(?: of)?|graduat\w+(?: in)?|passed(?: out)?(?: in)?|passing year)\s*[:\-–]?\s*({_YEAR})", re.I)
_ANY_YEAR = re.compile(rf"(?<!\d){_YEAR}(?!\d)|(?<=\W)'\d{{2}}\b")
_DEGREE = re.compile(
    r"\b(?:bachelor|master|ph\.?d|doctorate|diploma|b\.?\s?tech|m\.?\s?tech|b\.?\s?sc|m\.?\s?sc|b\.?\s?com|m\.?\s?com"
    r"|b\.?c\.?a|m\.?c\.?a|m\.?b\.?a|b\.?e|b\.a|m\.a|hsc|ssc|cgpa|gpa)\b", re.I)

_SMALL = r"(?:of|for|the|and|de|del|la|di|da|at|&)"
_PROPER = r"(?!(?:Bachelor|Master|Diploma|Degree|Science|Arts|Commerce|Engineering|Technology|High|Secondary|B|M|BSc|MSc|BA|MA|MBA|PhD|From)\b)[A-ZÀ-Ý][\w.&'’-]*"
_SCHOOL_WORD = r"(?:Universi\w+|Hochschule|École|Escuela|Instituto|College|Institut\w*|School|Academy|Polytechnic|Vidyalaya|Vidyapeeth|Vishwavidyalaya)"
_SCHOOL = re.compile(
    rf"(?:{_PROPER}\s+(?:{_SMALL}\s+)?){{0,6}}{_SCHOOL_WORD}\b"
    rf"(?:\s+{_SMALL}(?:\s+{_SMALL})?\s+[A-ZÀ-Ý][\w.&'’-]*(?:\s+(?:{_SMALL}\s+)?[A-ZÀ-Ý][\w.&'’-]*){{0,4}})?"
)
_SCHOOL_SHORT = re.compile(
    r"\b(?:IIT|NIT|IIIT|IIM|BITS|MIT|UCLA|USC|NYU|VIT|SRM|LSE|CMU|UCL|NUS|NTU|VNSGU|GTU|VTU|DU|JNTU|SUNY|CUNY|UC)\b"
    r"(?:[ ,-]+(?!\d)[A-Z][a-z]+){0,2}")
_GENERIC_SCHOOL = {"school", "college", "university", "institute", "academy", "high school", "secondary school"}

_STUDY = set(
    "science sciences computer computing information technology engineering mathematics maths statistics physics"
    " chemistry biology economics commerce business administration management accounting finance marketing arts art"
    " design history english literature law legal nursing medicine pharmacy psychology sociology education teaching"
    " electronics electrical mechanical civil communication communications journalism media software data hons honours"
    " honors major minor degree grade percentage percent score first class distinction gpa cgpa city state country"
    " present current expected completed training certificate certification course courses coursework studies general"
    " culinary hospitality health public political human resources applications application masters bachelors associate"
    " associates high school secondary intermediate thesis project year years month jan feb mar apr may jun jul aug sep"
    " sept oct nov dec january february march april june july august september october november december cum laude"
    " it is in of and with the a dean list relevant emphasis concentration".split()
)
_WORDS_NOT_NAMES = set(
    "engineer engineering developer manager management analyst analytics designer design consultant accountant accounting"
    " teacher officer director lead senior junior sr jr intern specialist coordinator administrator admin assistant"
    " associate executive representative architect scientist data software web mobile full stack backend frontend front"
    " back end devops cloud security network systems system support technical technician programmer qa tester test"
    " product project program business sales marketing finance financial human resources hr recruiter chef cook nurse"
    " healthcare medical clinical attorney advocate lawyer legal paralegal artist writer editor media digital public"
    " relations construction supervisor superintendent foreman agent aviation pilot flight fitness trainer instructor"
    " professor lecturer faculty principal vp vice president chief head operating technology information it python java"
    " javascript react node sql aws azure machine learning ai ml resume cv curriculum vitae profile professional summary"
    " experience experienced years year open to remote available availability candidate graduate student worker laborer"
    " operator operations service services customer client clerk banker banking bank teller mortgage loan auditor audit"
    " tax payroll bookkeeper logistics warehouse buyer apparel fashion retail store merchandiser agriculture farm"
    " automobile automotive mechanic driver bpo call center team member name rn cpa owner founder and of for the in with a an at"
    " strategic planning leadership team core qualifications cisco router server servers windows linux mac os ms word"
    " excel office oracle microsoft google domain functional cross skills skill program programs academic knowledge development arts strong database css html"
    " passenger global shelter education educational counseling guidance unit department dept staff secretary".split()
)
_NAME_WORD = r"(?:[^\W\d_][^\W\d_]*(?:['’-][^\W\d_]+)*\.?|[A-Z]\.)"
_NAME = re.compile(rf"^(?:(?:mr|mrs|ms|miss|dr|prof|md)\.?\s+)?({_NAME_WORD}(?:\s+{_NAME_WORD}){{1,4}})$", re.I)
_SPACED = re.compile(r"^(?:[^\W\d_]\s+){3,}[^\W\d_]$")
_NAME_LABEL = re.compile(r"^(?:full\s+|candidate\s+)?name\s*[:\-–]\s*([^|,;]+)", re.I)
_SPLIT = re.compile(r"\s*[|•·●,;/]\s*|\s+[-–—]\s+")
_PRIVATE_SECTIONS = {"contact", "personal"}
_HEADER_BLOCKS = 10  # identity sits in the first lines; a long header is body text without a heading


def _is_private(index: int, block: dict) -> bool:
    return block["section"] in _PRIVATE_SECTIONS or (block["section"] == "header" and index < _HEADER_BLOCKS)


@dataclass
class Redacted:
    blocks: list[dict]
    identity: dict[str, list[str]] = field(default_factory=dict)
    leaks: int = 0


Span = tuple[int, int, str]


def redact(blocks: list[dict], filename: str = "", *, mask_institutions=True, mask_graduation_year=True) -> Redacted:
    spans: list[list[Span]] = [
        _pattern_spans(b, _is_private(i, b), mask_institutions, mask_graduation_year)
        for i, b in enumerate(blocks)
    ]
    names = _find_names(blocks, spans, filename)
    for block, found in zip(blocks, spans):
        found += _name_spans(block["text"], names)
    _deny_header(blocks, spans)

    identity: dict[str, list[str]] = {"NAME": list(names)} if names else {}
    output = [{**b, "text": _apply(b["text"], found, identity)} for b, found in zip(blocks, spans)]
    return Redacted(output, identity, count_leaks(output, identity))


# ---------- patterns ----------

def _pattern_spans(block: dict, private: bool, institutions: bool, graduation_year: bool) -> list[Span]:
    text, section = block["text"], block["section"]
    spans: list[Span] = []

    def add(label, pattern, group=0):
        spans.extend((*m.span(group), label) for m in pattern.finditer(text))

    add("EMAIL", _EMAIL)
    add("LINK", _LINK)
    add("LINK", _HANDLE, 1)
    spans += _phone_spans(text)
    for pattern in (_BORN, _PERSONAL, _AGE, _CITIZEN):
        add("PERSONAL", pattern)
    add("PRONOUN", _PRONOUN)
    add("TITLE", _HONORIFIC)
    add("PERSON", _OTHER_PERSON, 1)
    if private:
        spans += [(*m.span(), "LINK") for m in _BARE_DOMAIN.finditer(text)
                  if not re.match(r"(?:asp|ado|vb|socket|draw)\.", m.group(), re.I)]
        add("PERSONAL", _STATUS)
        for pattern in (_ADDRESS_LABEL, _STREET, _POSTCODE):
            add("ADDRESS", pattern)
        spans += [(s, e, "ADDRESS") for s, e, kind in _entities(text)
                  if kind in ("GPE", "LOC", "FAC") and not _has_known_word(text[s:e])]
    if section == "references":
        spans += [(s, e, "PERSON") for s, e, kind in _entities(text) if kind == "PERSON"]
        spans += [(0, len(text), "PERSON")] if _looks_like_name(text) else []
    if institutions:
        spans += [(*m.span(), "INSTITUTION") for m in _SCHOOL.finditer(text)
                  if m.group().lower() not in _GENERIC_SCHOOL]
        if section == "education":
            add("INSTITUTION", _SCHOOL_SHORT)
            spans += _unknown_schools(text, spans)
    if graduation_year:
        add("YEAR", _GRADUATED, 1)
        if section == "education" or (section != "experience" and _DEGREE.search(text)):
            add("YEAR", _ANY_YEAR)
    return spans


def _unknown_schools(text: str, spans: list[Span]) -> list[Span]:
    """Default-deny in education: a short capitalised part that is no degree or subject, e.g. INSEAD."""
    found = []
    if len(text) > 160 or not (_DEGREE.search(text) or _ANY_YEAR.search(text)):
        return found  # a course list, not a school line
    for part in re.finditer(r"[^,|;()•●]+", _blank(text, spans)):
        words = re.findall(r"[^\W\d_]+", part.group())
        if (0 < len(words) <= 5 and words[0][0].isupper() and not heading(text)
                and not _DEGREE.search(part.group()) and _STUDY.isdisjoint(w.lower() for w in words)):
            start = part.start() + len(part.group()) - len(part.group().lstrip())
            found.append((start, part.start() + len(part.group().rstrip()), "INSTITUTION"))
    return found


def _phone_spans(text: str) -> list[Span]:
    spans = []
    for match in _PHONE.finditer(text):
        value, digits = match.group(), re.sub(r"\D", "", match.group())
        if re.search(rf"{_YEAR}(?:[./]\d{{1,2}})?\s*[-–]\s*{_YEAR}", value):
            continue  # "2015 - 2018" or "2015.03 - 2018.06"
        labelled = bool(_PHONE_LABEL.search(text[:match.start()]))
        needed = 7 if labelled else 8 if value.startswith("+") else 10
        if needed <= len(digits) <= 15:
            spans.append((*match.span(), "PHONE"))
    return spans


# ---------- the candidate's name ----------

def _has_known_word(text: str) -> bool:
    return not _WORDS_NOT_NAMES.isdisjoint(re.findall(r"[^\W\d_]+", text.lower()))


def _looks_like_name(text: str) -> bool:
    match = _NAME.match(text.strip())
    if not match:
        return False
    words = match.group(1).split()
    capitalised = all(w[0].isupper() for w in words if len(w) > 3) and words[0][0].isupper()
    return capitalised and not any(w.strip(".").lower() in _WORDS_NOT_NAMES for w in words)


def _find_names(blocks: list[dict], spans: list[list[Span]], filename: str) -> list[str]:
    names: list[str] = []

    def add(value: str):
        value = re.sub(r"\s+", " ", value).strip(" .,-|")
        if value and value.lower() not in {n.lower() for n in names}:
            names.append(value)

    top = [(b, s) for i, (b, s) in enumerate(zip(blocks, spans)) if _is_private(i, b)]
    for block, _ in top:
        if match := _NAME_LABEL.match(block["text"]):
            add(match.group(1))
    for block, found in top[:12]:
        text = _blank(block["text"], found)
        if _SPACED.match(text.strip()):
            add("".join(text.split()))
        for part in _SPLIT.split(text):
            if _looks_like_name(part):
                add(_NAME.match(part.strip()).group(1))
        for start, end, kind in _entities(text):
            if kind == "PERSON" and _looks_like_name(text[start:end]):
                add(text[start:end])

    # In a two-column page the name can come after other sections. It is still the biggest text.
    for block, found in zip(blocks, spans):
        if block.get("large") and _looks_like_name(text := _blank(block["text"], found)):
            add(_NAME.match(text.strip()).group(1))

    # Email and filename often spell the name. Trust a piece only if the resume shows it too.
    page = " ".join(b["text"] for b in blocks)
    squashed = [_squash(n) for n in names]
    emails = " ".join(m.group().split("@")[0] for b in blocks for m in _EMAIL.finditer(b["text"]))
    for word in re.findall(r"[^\W\d_]{3,}", f"{emails} {PurePath(filename).stem}"):
        known = {p.lower() for n in names for p in n.split()}
        if word.lower() in _WORDS_NOT_NAMES or word.lower() in known:
            continue
        in_spaced_name = any(_squash(word) in n for n in squashed)  # "A N I T A  P A T E L"
        if in_spaced_name or re.search(rf"\b(?:{word.capitalize()}|{word.upper()})\b", page):
            add(word.capitalize())
    return names


def _name_spans(text: str, names: list[str]) -> list[Span]:
    spans = []
    for name in names:
        words = [w.strip(".") for w in name.split()]
        # Whole name with anything between letters: "asha-verma", "ashaverma", "A S H A  V E R M A".
        letters = "".join(words)
        if len(letters) >= 6:
            whole = r"[\W_]*".join(map(re.escape, letters))
            spans += [(*m.span(), "NAME") for m in re.finditer(whole, text, re.I)]
        for word in words:
            if len(word) >= 3 or (len(word) == 2 and len(words) > 1):
                forms = {re.escape(f) for f in (word, word.upper(), word.capitalize())}
                spans += [(*m.span(), "NAME") for m in re.finditer(rf"\b(?:{'|'.join(forms)})\b", text)
                          if m.group()[0].isupper()]
    return spans


def _deny_header(blocks: list[dict], spans: list[list[Span]]) -> None:
    """Default-deny for the top of the page: hide a short line that we cannot explain.

    This catches a city, an unusual name, or the rest of the name's own line, for example a surname
    with a letter the PDF font could not store.
    """
    for index, (block, found) in enumerate(zip(blocks, spans)):
        if not (_is_private(index, block) or block.get("large")):
            continue
        has_name = any(label == "NAME" for *_, label in found)
        if not has_name and block["section"] != "header":
            continue
        rest = re.findall(r"[^\W\d_]{2,}", _blank(block["text"], found).lower())
        if 0 < len(rest) <= 8 and _WORDS_NOT_NAMES.isdisjoint(rest):
            found.append((0, len(block["text"]), "NAME" if has_name else "HEADER"))


# ---------- helpers ----------

_nlp_lock = threading.Lock()


@lru_cache(maxsize=1)
def _model():
    import spacy

    return spacy.load("en_core_web_sm", enable=["tok2vec", "ner"])


def _entities(text: str) -> list[tuple[int, int, str]]:
    with _nlp_lock:
        return [(e.start_char, e.end_char, e.label_) for e in _model()(text).ents]


def _blank(text: str, spans: list[Span]) -> str:
    """Replace found spans with separators of equal length, so positions stay valid."""
    chars = list(text)
    for start, end, _ in spans:
        chars[start:end] = "|" * (end - start)
    return "".join(chars)


def _apply(text: str, spans: list[Span], identity: dict[str, list[str]]) -> str:
    merged: list[list] = []
    for start, end, label in sorted(spans, key=lambda s: (s[0], -s[1])):
        while end > start and text[end - 1] in " ,.":
            end -= 1
        if start >= end:
            continue
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end, label])
    output, position = [], 0
    for start, end, label in merged:
        value = text[start:end]
        values = identity.setdefault(label, [])
        if value not in values:
            values.append(value)
        # Schools keep a number, so the AI can still tell two of them apart.
        tag = f"{label}_{values.index(value) + 1}" if label == "INSTITUTION" else label
        output += [text[position:start], f"[{tag}]"]
        position = end
    return "".join(output) + text[position:]


# ---------- leak check ----------

_PLACEHOLDER = re.compile(r"\[[A-Z]+(?:_\d+)?\]")
_GAP = "\0"  # marks where something was hidden, so the text around it is not joined up
_LEAK_LABELS = ("NAME", "EMAIL", "PHONE", "LINK", "ADDRESS", "PERSON")


def _squash(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).casefold()
    return "".join(c for c in plain if c.isalnum() or c == _GAP)


def count_leaks(blocks: list[dict], identity: dict[str, list[str]]) -> int:
    """Search the output again in a different way: letters and digits only, across line breaks.

    'a s h a . v e r m a' or a phone number split over two lines is caught here.
    """
    text = "\n".join(_PLACEHOLDER.sub(_GAP, b["text"]) for b in blocks)
    joined = _squash(text)
    found = 0
    for label in _LEAK_LABELS:
        for value in identity.get(label, []):
            needle = _squash(value)
            if len(needle) >= 6 and needle in joined:
                found += 1
    found += len(_EMAIL.findall(text)) + sum(len(_phone_spans(line)) for line in re.split(r"[\n\0]", text))
    return found
