"""One command that measures the whole system. Run: python -m evals.run [--all] [--offline]

It uses its own database, so real data is never touched. With GEMINI_API_KEY set it calls the real API.
Exit code 1 means a promise was broken: a leak, an unproven claim or a lost file.
"""

import json
import sys
import threading
import time
from datetime import date
from statistics import median

import psycopg

from app.config import settings

ADMIN_URL = settings.database_url
settings.database_url = ADMIN_URL.rsplit("/", 1)[0] + "/triage_eval"
if "--offline" in sys.argv:
    settings.gemini_api_key = ""

from app import ai, db, ingest, pipeline, worker  # noqa: E402
from app.dates import to_month  # noqa: E402
from evals import check_redaction, synthetic  # noqa: E402
from evals.check_redaction import squash, survives  # noqa: E402
from evals.fake_gemini import FakeGemini  # noqa: E402

# Mixed on purpose: scans, two columns, Word files, overlapping dates and a resume that gives orders to the AI.
SHORT = {"s01", "s02", "s03", "s04", "s05", "s12", "h01", "h02", "h03", "h04", "h05", "h06"}
RUBRIC = [
    {"text": "Python", "kind": "skill", "must_have": True, "min_years": None},
    {"text": "SQL", "kind": "skill", "must_have": True, "min_years": None},
    {"text": "COBOL mainframe programming", "kind": "skill", "must_have": False, "min_years": None},  # nobody has it
    {"text": "Software development work", "kind": "experience", "must_have": True, "min_years": 3},
    {"text": "Degree in computer science or IT", "kind": "education", "must_have": True, "min_years": None},
]
problems: list[str] = []


def promise(ok: bool, text: str) -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {text}")
    if not ok:
        problems.append(text)


def share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.1%})" if whole else "0/0"


def rows(sql: str, *values) -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute(sql, values).fetchall()


def new_job() -> dict:
    return rows("INSERT INTO job_descriptions (title, body, mask_institutions, mask_graduation_year, rubric)"
                " VALUES ('Python Developer', 'Python Developer', true, true, %s) RETURNING *",
                psycopg.types.json.Jsonb(RUBRIC))[0]


def process(files: dict[str, bytes], limit: float) -> tuple[dict, float]:
    """Upload and work through the queue with the real worker loop. Returns the job and the seconds used."""
    job, started, stop = new_job(), time.monotonic(), threading.Event()
    ingest_files(job["id"], files)
    threads = [threading.Thread(target=worker._loop, args=(stop,), daemon=True) for _ in range(settings.worker_threads)]
    for thread in threads:
        thread.start()
    while time.monotonic() - started < limit and rows(
            "SELECT 1 FROM applications WHERE jd_id = %s AND status IN ('queued', 'processing') LIMIT 1", job["id"]):
        time.sleep(0.2)
    seconds = time.monotonic() - started
    stop.set()
    for thread in threads:
        thread.join(settings.ai_timeout_seconds)
    return job, seconds


def ingest_files(jd_id, files: dict[str, bytes]) -> None:
    from fastapi.testclient import TestClient

    from app.main import app
    # No `with`: the pool is already open.
    answer = TestClient(app).post(f"/api/jobs/{jd_id}/batches", files=[("files", f) for f in files.items()])
    assert answer.status_code == 202, answer.text


def status_counts(job: dict) -> dict[str, int]:
    return {r["status"]: r["n"] for r in rows("SELECT status, count(*) AS n FROM applications WHERE jd_id = %s GROUP BY 1", job["id"])}


def identity_in(requests: list[dict], truth: dict) -> tuple[int, int]:
    """(known identity values found in outgoing requests, values checked)."""
    bodies = [json.dumps(r, ensure_ascii=False) for r in requests]
    found = checked = 0
    for facts in truth.values():
        own = [b for b in bodies if facts["jobs"][0][3][0][:25] in b]
        for value in facts["pii"] if own else []:
            checked += 1
            found += any(survives(value, b) for b in own)
    return found, checked


def redaction() -> None:
    print("\n1. REDACTION (local, no AI)")
    for title, people in (("development set, rules were tuned on it", synthetic.PEOPLE), ("holdout set", synthetic.HOLDOUT)):
        results = check_redaction.run(people)
        total = {k: sum(len(r[k]) for r in results) for k in ("pii", "leaked", "keep", "lost", "unread")}
        print(f"  {title}: {len(results)} resumes, {sum(r['ocr'] for r in results)} scanned")
        print(f"    identity values hidden   {share(total['pii'] - total['leaked'], total['pii'])}")
        print(f"    useful facts kept        {share(total['keep'] - total['lost'], total['keep'])}")
        print(f"    not scored, OCR misread  {total['unread']}")
        promise(not total["leaked"], "no known identity value survives")


def live(files: dict, truth: dict) -> None:
    real = bool(settings.gemini_api_key)
    print(f"\n2. EXTRACTION AND SCORING ({settings.gemini_models if real else 'offline fake model: numbers do not show AI quality'})")
    sent, original = [], ai.httpx.post

    def record(url, **options):
        sent.append(options["json"])
        return original(url, **options)

    ai.httpx.post = record
    try:
        job, seconds = process(files, 240)
    finally:
        ai.httpx.post = original
    counts = status_counts(job)
    print(f"  {len(files)} resumes in {seconds:.0f} s, including waits for the free-tier limit: {counts}")
    promise(counts == {"completed": len(files)}, "every file completed")

    done = rows("SELECT d.filename_enc, r.blocks, e.data, s.factors FROM applications a JOIN documents d ON d.id = a.document_id"
                " JOIN redacted_documents r ON r.document_id = d.id JOIN extractions e ON e.redacted_id = r.id"
                " JOIN scores s ON s.application_id = a.id WHERE a.jd_id = %s", job["id"])
    calls = rows("SELECT * FROM ai_calls")
    answered = [c for c in calls if c["outcome"] in ("ok", "invalid_output")]
    print(f"  answers with valid JSON    {share(sum(c['outcome'] == 'ok' for c in answered), len(answered))}")

    jobs = right_jobs = skills = right_skills = quotes = real_quotes = rejected = unproven = invented = 0
    for row in done:
        facts = truth[pipeline.decrypt(bytes(row["filename_enc"])).decode()]
        blocks = {b["id"]: squash(b["text"]) for b in row["blocks"]}
        for _, company, dates, _ in facts["jobs"]:
            jobs += 1
            right_jobs += any(squash(company) in squash(j["company"]) and same_dates(dates, j) for j in row["data"]["jobs"])
        named = " ".join(squash(s["name"]) for s in row["data"]["skills"]).split()
        skills += len(facts["skills"])
        right_skills += sum(any(squash(s) in n for n in named) for s in facts["skills"])
        requirements = row["factors"]["requirements"]
        cites = [e for r in requirements for e in r["evidence"]] + [c for k in ("jobs", "education", "skills") for c in row["data"][k]]
        quotes += len(cites)
        real_quotes += sum(squash(c["quote"]) in blocks.get(c["block"], "") for c in cites)
        rejected += row["data"]["rejected"] + row["factors"]["rejected_quotes"]
        unproven += sum(r["status"] != "missing" and not r["evidence"] for r in requirements)
        invented += requirements[2]["status"] != "missing"
    print(f"  jobs with right company and dates  {share(right_jobs, jobs)}")
    print(f"  listed skills found                {share(right_skills, skills)}")
    print(f"  AI claims rejected by quote check  {rejected}")
    promise(real_quotes == quotes, f"shown quotes that are really in the cited block: {share(real_quotes, quotes)}")
    promise(not unproven, f"matches shown without proof: {unproven}")
    promise(not invented, f"resumes credited with COBOL, which none of them has: {invented}")
    if real:
        found, checked = identity_in(sent, truth)
        promise(not found and checked > 0, f"identity values found in {len(sent)} real outgoing requests: {found} of {checked} checked")

    print("  AI calls          outcome          calls   median ms   slowest ms")
    for purpose, outcome in sorted({(c["purpose"], c["outcome"]) for c in calls}):
        times = [c["latency_ms"] for c in calls if (c["purpose"], c["outcome"]) == (purpose, outcome)]
        print(f"    {purpose:15} {outcome:16} {len(times):5} {median(times):11.0f} {max(times):12}")


def same_dates(written: str, job: dict) -> bool:
    def months(texts):
        return [found and found[0] for found in (to_month(t, date.today()) for t in texts)]

    wanted = months(split_dates(written))
    return None not in wanted and wanted == months([job["start"], job["end"]])


def split_dates(written: str) -> list[str]:
    for mark in (" - ", " – ", " to ", "-", "–"):
        if mark in written:
            return written.split(mark, 1)
    return [written, written]


def faults(files: dict, truth: dict) -> None:
    print("\n3. RECOVERY FROM FAILURES (simulated API)")
    script = [(429, '{"retryDelay": "2s"}'), "timeout", '{"jobs": [', (503, ""), (429, '{"retryDelay": "1s"}'), "not json", (500, ""), "timeout"]
    server = FakeGemini(script)
    settings.gemini_api_key, settings.gemini_models, settings.requests_per_minute = "eval", "primary,backup", 1000
    original, ai.httpx.post = ai.httpx.post, server
    before = rows("SELECT coalesce(max(id), 0) AS id FROM ai_calls")[0]["id"]
    try:
        job, seconds = process(files, 60)
        outcomes = [r["outcome"] for r in rows("SELECT outcome FROM ai_calls WHERE id > %s", before)]
        print(f"  injected 2x 429, 2x timeout, 2x 5xx, 2x broken JSON into {len(files)} resumes, finished in {seconds:.0f} s")
        print("  calls by outcome: " + ", ".join(f"{o} {outcomes.count(o)}" for o in sorted(set(outcomes))))
        promise(status_counts(job) == {"completed": len(files)}, "every file completed")
        promise(outcomes.count("ok") == 2 * len(files), "no finished AI step was paid for twice")
        found, checked = identity_in([r["body"] for r in server.requests], truth)
        promise(not found and checked > 0, f"identity values found in {len(server.requests)} outgoing requests: {found} of {checked} checked")
        sent = len(server.requests)
        ingest_files(job["id"], files)
        while worker.run_once():
            pass
        promise(len(server.requests) == sent and status_counts(job) == {"completed": len(files)},
                "uploading the same files again: no new records, no AI calls")
    finally:
        ai.httpx.post = original


def main() -> int:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS triage_eval WITH (FORCE)")
        conn.execute("CREATE DATABASE triage_eval")
    db.pool.open(wait=True, timeout=30)
    db.init_schema()
    people = [p for p in synthetic.PEOPLE + synthetic.HOLDOUT if "--all" in sys.argv or p["id"] in SHORT]
    files, truth = synthetic.build(people)
    redaction()
    live(files, truth)
    faults(files, truth)
    db.pool.close()
    print(f"\n{'ALL PROMISES KEPT' if not problems else f'{len(problems)} BROKEN: ' + '; '.join(problems)}")
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())
