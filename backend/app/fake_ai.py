"""Offline stand-in for the AI, so the app and tests run without a key. Simple rules, real quotes."""

import re

from .dates import MONTH_WORD, YEAR

_RANGE = re.compile(
    rf"((?:{MONTH_WORD}\s+)?(?:\d{{1,2}}/)?{YEAR}(?:\.\d{{2}})?)\s*(?:-|–|to)\s*"
    rf"((?:{MONTH_WORD}\s+)?(?:\d{{1,2}}/)?{YEAR}(?:\.\d{{2}})?|present|current|now)", re.I)
_STOP = set("and or the a an of in with for to on at is are be we you our your years year experience strong good"
            " knowledge using use work working plus must have ability skills hands".split())


def answer(purpose: str, inputs: dict) -> dict:
    return {"rubric": _rubric, "extract": _extract, "match": _match}[purpose](inputs)


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#]+(?:\.[a-z]+)?", text.lower()) if w not in _STOP}


def _rubric(inputs: dict) -> dict:
    found = []
    for part in re.split(r"[\n;•]|,(?!\d)|\.\s", inputs["job"]):
        text = part.strip(" .-*•")
        if not 1 < len(text) <= 160 or text.endswith(":"):
            continue
        years = re.search(r"(\d+)\+?\s*(?:years|yrs)", text, re.I)
        kind = "experience" if years else "education" if re.search(r"degree|bachelor|master|b\.?tech", text, re.I) else "skill"
        found.append({"text": text, "kind": kind, "must_have": not re.search(r"plus|nice|prefer|bonus", text, re.I),
                      "min_years": float(years.group(1)) if years else None})
    return {"requirements": found[:12]}


def _extract(inputs: dict) -> dict:
    jobs, education, skills, previous = [], [], [], None
    for block in inputs["blocks"]:
        text, source = block["text"], {"block": block["id"], "quote": block["text"][:200]}
        if block["section"] == "experience" and (dates := _RANGE.search(text)):
            title, _, company = (previous or text).partition(",")
            jobs.append({"title": title.strip()[:120], "company": company.strip()[:120], "start": dates.group(1),
                         "end": dates.group(2), "block": block["id"], "quote": dates.group(0)})
        if block["section"] == "education" and len(text) > 12:
            education.append({"degree": text.split(",")[0][:160], "field": "", **source})
        if block["section"] == "skills":
            skills += [{"name": s.strip(), "block": block["id"], "quote": s.strip()}
                       for s in re.split(r"[,•●|]", text) if 1 < len(s.strip()) < 40 and s.strip().lower() != "skills"]
        previous = text
    return {"jobs": jobs[:20], "education": education[:8], "skills": skills[:60]}


def _match(inputs: dict) -> dict:
    results, wanted_all = [], set()
    for index, requirement in enumerate(inputs["requirements"]):
        wanted = words(requirement["text"])
        wanted_all |= wanted
        hits = [(len(wanted & words(b["text"])), b) for b in inputs["blocks"]]
        score, best = max(hits, key=lambda h: h[0], default=(0, None))
        status = "missing" if not score else "met" if score >= max(1, len(wanted) / 2) else "partial"
        evidence = [{"block": best["id"], "quote": best["text"][:200]}] if score else []
        results.append({"index": index, "status": status, "reason": "Keyword match (offline mode)", "evidence": evidence})
    text = " ".join(b["text"] for b in inputs["blocks"])
    relevant = [i for i, _ in enumerate(inputs["jobs"]) if wanted_all & words(text)]
    return {"requirements": results, "relevant_jobs": relevant}
