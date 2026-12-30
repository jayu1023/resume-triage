import asyncio
import hmac
import json
from collections.abc import AsyncIterable
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.sse import EventSourceResponse, ServerSentEvent
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import ai, db, evaluate, fake_ai, ingest, pipeline
from .config import settings
from .crypto import decrypt

router = APIRouter(prefix="/api")


class JobIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20_000)
    mask_institutions: bool = True
    mask_graduation_year: bool = True
    requirements: list[evaluate.Requirement] = Field(default=[], max_length=20)  # empty = suggest them


@router.post("/jobs", status_code=201)
def create_job(job: JobIn) -> dict:
    requirements = [r.model_dump() for r in job.requirements]
    if not requirements:
        try:
            requirements = evaluate.suggest_rubric(job.body)
        except (ai.Defer, ai.Unavailable, ai.PermanentError):
            # The AI is busy. Simple rules give a first draft, and the recruiter can edit it.
            requirements = fake_ai.answer("rubric", {"job": job.body})["requirements"]
    if not requirements:
        requirements = [{"text": job.title, "kind": "skill", "must_have": True, "min_years": None}]
    with db.pool.connection() as conn:
        return conn.execute(
            "INSERT INTO job_descriptions (title, body, mask_institutions, mask_graduation_year, rubric, weights)"
            " VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
            (job.title, job.body, job.mask_institutions, job.mask_graduation_year, Jsonb(requirements),
             Jsonb(evaluate.DEFAULT_WEIGHTS)),
        ).fetchone()


@router.get("/jobs")
def list_jobs() -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute(
            """
            SELECT j.id, j.title, j.body, j.created_at, count(a.id) AS candidates
            FROM job_descriptions j LEFT JOIN applications a ON a.jd_id = j.id
            GROUP BY j.id ORDER BY j.created_at DESC
            """
        ).fetchall()


@router.post("/jobs/{jd_id}/batches", status_code=202)
def upload_batch(jd_id: UUID, files: list[UploadFile]) -> dict:
    """Store the files and return. The worker does the slow part."""
    try:
        batch_id, rejected = ingest.create_batch(
            jd_id, [(f.filename or "unnamed", f.file) for f in files]
        )
    except psycopg.errors.ForeignKeyViolation:
        raise HTTPException(404, "Job description not found") from None
    return {"batch_id": batch_id, "rejected": rejected}


def _progress(batch_id: UUID) -> dict:
    progress = ingest.batch_progress(batch_id)
    if progress is None:
        raise HTTPException(404, "Batch not found")
    return progress


@router.get("/batches/{batch_id}")
def get_batch(progress: dict = Depends(_progress)) -> dict:
    return progress


@router.post("/batches/{batch_id}/retry")
def retry_batch(progress: dict = Depends(_progress)) -> dict[str, int]:
    ids = [i["application_id"] for i in progress["items"] if i["application_id"]]
    with db.pool.connection() as conn:
        return {"requeued": ingest.requeue_failed(conn, ids)}


@router.get("/batches/{batch_id}/events", response_class=EventSourceResponse)
async def batch_events(
    batch_id: UUID, progress: dict = Depends(_progress)
) -> AsyncIterable[ServerSentEvent]:
    # ponytail: polls twice a second per open page; use LISTEN/NOTIFY if many people watch
    sent = None
    while progress:
        if progress != sent:
            yield ServerSentEvent(event="progress", data=progress)
            sent = progress
        if progress["done"]:
            yield ServerSentEvent(event="done", data={})
            return
        await asyncio.sleep(0.5)
        progress = await run_in_threadpool(ingest.batch_progress, batch_id)


# ---------- job settings ----------

def _job(jd_id: UUID) -> dict:
    job = pipeline.job_settings(jd_id)
    if job is None:
        raise HTTPException(404, "Job description not found")
    return job


@router.get("/jobs/{jd_id}")
def get_job(job: dict = Depends(_job)) -> dict:
    with db.pool.connection() as conn:
        batch = conn.execute("SELECT id FROM batches WHERE jd_id = %s ORDER BY created_at DESC LIMIT 1", (job["id"],)).fetchone()
    return {**job, "latest_batch": batch and batch["id"], "ai": ai.models()[0]}


class Weights(BaseModel):
    must_have: float = Field(ge=0, le=100)
    experience: float = Field(ge=0, le=100)
    nice_to_have: float = Field(ge=0, le=100)
    education: float = Field(ge=0, le=100)


@router.put("/jobs/{jd_id}/weights")
def set_weights(weights: Weights, job: dict = Depends(_job)) -> dict:
    """Totals are computed on read, so this re-ranks everyone with no AI call."""
    with db.pool.connection() as conn:
        conn.execute("UPDATE job_descriptions SET weights = %s WHERE id = %s", (Jsonb(weights.model_dump()), job["id"]))
    return weights.model_dump()


@router.put("/jobs/{jd_id}/rubric")
def set_rubric(rubric: evaluate.Rubric, job: dict = Depends(_job)) -> dict[str, int]:
    """New requirements need new scores. Reading and extraction are reused; old scores stay as history."""
    requirements = [r.model_dump() for r in rubric.requirements]
    if requirements == job["rubric"]:
        return {"requeued": 0}
    with db.pool.connection() as conn:
        conn.execute("UPDATE job_descriptions SET rubric = %s WHERE id = %s", (Jsonb(requirements), job["id"]))
        # A job being processed right now would score the old rubric, so it is queued again too.
        count = conn.execute(
            "UPDATE applications SET status = 'queued', error = NULL, attempts = 0, next_attempt_at = now(),"
            " lock_token = NULL, locked_until = NULL, updated_at = now()"
            " WHERE jd_id = %s AND status IN ('completed', 'processing')", (job["id"],)).rowcount
    return {"requeued": count}


# ---------- candidates ----------

def _label(application_id: UUID) -> str:
    return f"Candidate {str(application_id)[:4].upper()}"


_LATEST = """
    SELECT a.id, a.status, a.stage, a.error, a.shortlisted_at IS NOT NULL AS shortlisted, a.document_id, a.jd_id, s.factors
    FROM applications a LEFT JOIN LATERAL (
        SELECT factors FROM scores WHERE application_id = a.id AND rubric_hash = %(rubric)s ORDER BY created_at DESC LIMIT 1
    ) s ON true
"""


def _summary(row: dict, job: dict) -> dict:
    card = row["factors"]
    out = {"id": row["id"], "label": _label(row["id"]), "status": row["status"], "error": row["error"], "shortlisted": row["shortlisted"]}
    if card:
        out |= {"total": evaluate.total(card["factors"], job["weights"]), "factors": card["factors"],
                "relevant_years": card["relevant_years"], "total_years": card["total_years"], "gaps": len(card["gaps"]),
                "missing_must": sum(r["status"] == "missing" and r["must_have"] for r in card["requirements"]),
                "requirements": [r["status"] for r in card["requirements"]]}
    return out


@router.get("/jobs/{jd_id}/candidates")
def list_candidates(job: dict = Depends(_job)) -> list[dict]:
    with db.pool.connection() as conn:
        rows = conn.execute(_LATEST + " WHERE a.jd_id = %(jd)s", {"rubric": evaluate.rubric_hash(job["rubric"]), "jd": job["id"]}).fetchall()
    return sorted((_summary(r, job) for r in rows), key=lambda c: (-c.get("total", -1), str(c["id"])))


@router.get("/candidates/{application_id}")
def get_candidate(application_id: UUID) -> dict:
    row, job = _candidate(application_id)
    config = pipeline.redaction_key(job)
    with db.pool.connection() as conn:
        safe = conn.execute(
            "SELECT r.blocks, (SELECT data FROM extractions e WHERE e.redacted_id = r.id ORDER BY created_at DESC LIMIT 1) AS data"
            " FROM redacted_documents r WHERE r.document_id = %s AND r.config_hash = %s AND r.leaks = 0",
            (row["document_id"], config)).fetchone()
        history = conn.execute("SELECT created_at, factors->'factors' AS factors FROM scores WHERE application_id = %s ORDER BY created_at DESC",
                               (application_id,)).fetchall()
    return {**_summary(row, job), "job_id": job["id"], "blocks": safe["blocks"] if safe else [], "extraction": safe and safe["data"],
            "scorecard": row["factors"], "history": history}


def _candidate(application_id: UUID) -> tuple[dict, dict]:
    with db.pool.connection() as conn:
        found = conn.execute("SELECT jd_id FROM applications WHERE id = %s", (application_id,)).fetchone()
        if not found:
            raise HTTPException(404, "Candidate not found")
        job = pipeline.job_settings(found["jd_id"])
        row = conn.execute(_LATEST + " WHERE a.id = %(id)s", {"rubric": evaluate.rubric_hash(job["rubric"]), "id": application_id}).fetchone()
    return row, job


# ---------- identity: recruiter only, and only after shortlisting ----------

def recruiter(authorization: str = Header(default="")) -> None:
    expected = f"Bearer {settings.recruiter_token}"
    if not settings.recruiter_token or not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(403, "Recruiter key is missing or wrong")


class Shortlist(BaseModel):
    shortlisted: bool


@router.put("/candidates/{application_id}/shortlist", dependencies=[Depends(recruiter)])
def shortlist(application_id: UUID, body: Shortlist) -> dict:
    row, _ = _candidate(application_id)
    if body.shortlisted and not row["factors"]:
        raise HTTPException(409, "Only a scored candidate can be shortlisted")
    with db.pool.connection() as conn:
        conn.execute("UPDATE applications SET shortlisted_at = CASE WHEN %s THEN coalesce(shortlisted_at, now()) END WHERE id = %s",
                     (body.shortlisted, application_id))
    return {"shortlisted": body.shortlisted}


def _reveal(application_id: UUID, what: str) -> tuple[dict, dict]:
    row, job = _candidate(application_id)
    if not row["shortlisted"]:
        raise HTTPException(403, "Shortlist this candidate first")
    with db.pool.connection() as conn:
        conn.execute("INSERT INTO identity_reveals (application_id, actor) VALUES (%s, %s)", (application_id, f"recruiter: {what}"))
    return row, job


@router.post("/candidates/{application_id}/reveal", dependencies=[Depends(recruiter)])
def reveal(application_id: UUID) -> dict:
    row, job = _reveal(application_id, "identity")
    with db.pool.connection() as conn:
        found = conn.execute(
            "SELECT r.identity_enc, d.filename_enc FROM redacted_documents r JOIN documents d ON d.id = r.document_id"
            " WHERE r.document_id = %s AND r.config_hash = %s", (row["document_id"], pipeline.redaction_key(job))).fetchone()
    return {"filename": decrypt(bytes(found["filename_enc"])).decode(), "identity": json.loads(decrypt(bytes(found["identity_enc"])))}


@router.post("/candidates/{application_id}/original", dependencies=[Depends(recruiter)])
def original(application_id: UUID) -> Response:
    row, _ = _reveal(application_id, "original file")
    kind, data = pipeline.load_file(row["document_id"])
    # Always a download, never shown inside our own page: the file came from a stranger.
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="resume.{kind}"', "X-Content-Type-Options": "nosniff"})


@router.get("/stats")
def stats() -> dict:
    with db.pool.connection() as conn:
        calls = conn.execute(
            "SELECT purpose, model, outcome, count(*) AS calls, round(avg(latency_ms))::int AS avg_ms,"
            " percentile_disc(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms, sum(input_tokens) AS input_tokens,"
            " sum(output_tokens) AS output_tokens FROM ai_calls GROUP BY 1, 2, 3 ORDER BY 1, 2, 3").fetchall()
        today = conn.execute("SELECT count(*) AS n FROM ai_calls WHERE created_at > now() - interval '1 day' AND model <> 'fake'").fetchone()
    return {"calls": calls, "today": today["n"], "daily_limit": settings.requests_per_day}
