"""Measure redaction on the synthetic set. Run: python -m evals.check_redaction [-v]"""

import re
import sys
import unicodedata
from concurrent.futures import ProcessPoolExecutor

from app import parse, redact
from evals import synthetic


def squash(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).casefold()
    return "".join(c for c in plain if c.isalnum())


def survives(value: str, text: str) -> bool:
    # Short words need word boundaries: "She" must not match "shell".
    # Letters may be spaced out: "A N I T A".
    if len(squash(value)) <= 5:
        forms = "|".join(r"\s*".join(map(re.escape, form)) for form in (value, value.upper()))
        return bool(re.search(rf"(?<!\w)(?:{forms})(?!\w)", text))
    return squash(value) in squash(text)


def check(item):
    name, data, truth = item
    parsed = parse.parse(name.rsplit(".", 1)[-1], data)
    original = "\n".join(b.text for b in parsed.blocks)
    result = redact.redact(parsed.block_dicts(), name)
    text = "\n".join(b["text"] for b in result.blocks)
    return {
        "name": name, "layout": truth["layout"], "ocr": parsed.used_ocr, "leaks": result.leaks, "text": text,
        # OCR can misread a value. Then it is absent from the input and cannot be scored.
        "pii": [v for v in truth["pii"] if survives(v, original)], "unread": [v for v in truth["pii"] if not survives(v, original)],
        "leaked": [v for v in truth["pii"] if survives(v, text)],
        "keep": [v for v in truth["keep"] if survives(v, original)],
        "lost": [v for v in truth["keep"] if survives(v, original) and not survives(v, text)],
    }


def run(people) -> list[dict]:
    files, truth = synthetic.build(people)
    with ProcessPoolExecutor(4) as pool:
        return list(pool.map(check, [(n, d, truth[n]) for n, d in files.items()]))


def report(title: str, results: list[dict]) -> None:
    print(f"== {title}")
    for r in results:
        print(f"{r['name'][:34]:34} {r['layout']:11} hidden {len(r['pii']) - len(r['leaked'])}/{len(r['pii'])}"
              f"  kept {len(r['keep']) - len(r['lost'])}/{len(r['keep'])}  leak-check {r['leaks']}"
              + (f"  LEAKED {r['leaked']}" if r["leaked"] else "") + (f"  LOST {r['lost']}" if r["lost"] else "")
              + (f"  unread {r['unread']}" if r["unread"] else ""))
        if "-v" in sys.argv:
            print(r["text"], "\n")
    pii, leaked = sum(len(r["pii"]) for r in results), sum(len(r["leaked"]) for r in results)
    keep, lost = sum(len(r["keep"]) for r in results), sum(len(r["lost"]) for r in results)
    print(f"PII hidden {pii - leaked}/{pii} ({(pii - leaked) / pii:.1%}), useful facts kept {keep - lost}/{keep} ({(keep - lost) / keep:.1%})\n")


def main() -> None:
    report("development set (rules were tuned on it)", run(synthetic.PEOPLE))
    report("holdout set", run(synthetic.HOLDOUT))


if __name__ == "__main__":
    main()
