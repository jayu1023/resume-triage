"""Date arithmetic. Done in code, because language models miscount months and add overlaps twice."""

import re
from datetime import date

YEAR = r"(?:19|20)\d{2}"
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_SEASONS = {"winter": 1, "spring": 3, "summer": 6, "autumn": 9, "fall": 9}
MONTH_WORD = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|spring|summer|autumn|fall|winter)[a-z]*\.?"
_NOW = re.compile(r"\b(?:present|current|currently|now|till date|to date|ongoing|today)\b", re.I)
GAP_MONTHS = 3


def to_month(text: str, today: date) -> tuple[int, bool] | None:
    """(months since year 0, exact?). None if no date can be read."""
    text = (text or "").strip().lower()
    if _NOW.search(text):
        return today.year * 12 + today.month - 1, True
    year = re.search(rf"(?<!\d){YEAR}(?!\d)", text)
    if not year:
        short = re.search(r"\b(\d{1,2})/(\d{2})$", text)  # 03/19
        if not short or not 1 <= int(short.group(1)) <= 12:
            return None
        century = 2000 if int(short.group(2)) <= today.year % 100 else 1900
        return (century + int(short.group(2))) * 12 + int(short.group(1)) - 1, True
    base = int(year.group()) * 12
    if word := re.search(rf"\b{MONTH_WORD}", text):
        name = word.group().rstrip(".")
        for season, month in _SEASONS.items():
            if name == season:
                return base + month - 1, False
        return base + _MONTHS.index(name[:3]), True
    numbers = [int(n) for n in re.findall(r"\d{1,2}(?!\d)", text.replace(year.group(), " "))]
    if len(numbers) == 1 and 1 <= numbers[0] <= 12:
        return base + numbers[0] - 1, True
    if len(numbers) == 2 and 1 <= numbers[1] <= 12:  # day/month/year
        return base + numbers[1] - 1, True
    return base, False


def interval(start: str, end: str, today: date) -> tuple[int, int, bool] | None:
    """Half-open month interval. Year-only dates count January to January, so 2016-2022 is 6 years."""
    first, last = to_month(start, today), to_month(end or start, today)
    if not first or not last or last[0] < first[0]:
        return None
    stop = last[0] + 1 if last[1] else max(last[0], first[0] + 1)
    now = today.year * 12 + today.month
    if stop <= first[0] or first[0] >= now:
        return None
    return first[0], min(stop, now), first[1] and last[1]


def timeline(jobs: list[dict], today: date) -> dict:
    """Total months without double counting, plus overlaps and gaps for the recruiter to see."""
    spans = sorted((*i[:2], n) for n, j in enumerate(jobs) if (i := interval(j["start"], j["end"], today)))
    months, overlaps, gaps, reach, holder = 0, [], [], None, None
    for start, stop, number in spans:
        if reach is None or start >= reach:
            if reach is not None and start - reach >= GAP_MONTHS:
                gaps.append({"after": holder, "before": number, "months": start - reach})
            months += stop - start
        else:
            overlaps.append({"jobs": [holder, number], "months": min(stop, reach) - start})
            months += max(0, stop - reach)
        if reach is None or stop > reach:
            reach, holder = stop, number
    return {"months": months, "overlaps": overlaps, "gaps": gaps,
            "unreadable": [n for n, j in enumerate(jobs) if not interval(j["start"], j["end"], today)]}
