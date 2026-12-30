import asyncio
from collections.abc import AsyncIterable
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from . import db, ingest

router = APIRouter(prefix="/api")


class JobIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20_000)
    mask_institutions: bool = True
    mask_graduation_year: bool = True


@router.post("/jobs", status_code=201)
def create_job(job: JobIn) -> dict:
    with db.pool.connection() as conn:
        return conn.execute(
            "INSERT INTO job_descriptions (title, body, mask_institutions, mask_graduation_year)"
            " VALUES (%(title)s, %(body)s, %(mask_institutions)s, %(mask_graduation_year)s)"
            " RETURNING id, title, body, mask_institutions, mask_graduation_year, created_at",
            job.model_dump(),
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
