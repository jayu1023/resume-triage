"""Background worker: claims applications from Postgres and runs the pipeline.

A claim is a lease. While a job runs, a heartbeat extends it. If the process dies, the
lease expires and another worker picks the job up.
"""

import logging
import random
import signal
import threading
from uuid import UUID, uuid4

import psycopg
from psycopg_pool import PoolTimeout

from . import db, pipeline
from .config import settings

log = logging.getLogger("worker")
_active: set[UUID] = set()
_DB_ERRORS = (psycopg.OperationalError, PoolTimeout)


def claim() -> dict | None:
    with db.pool.connection() as conn:
        return conn.execute(
            """
            UPDATE applications
            SET status = 'processing', attempts = attempts + 1, lock_token = %(token)s,
                locked_until = now() + make_interval(secs => %(lease)s), updated_at = now()
            WHERE id = (
                SELECT id FROM applications
                WHERE (status = 'queued' AND next_attempt_at <= now())
                   OR (status = 'processing' AND locked_until < now())
                ORDER BY next_attempt_at
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id, jd_id, document_id, attempts, lock_token
            """,
            {"token": uuid4(), "lease": settings.lease_seconds},
        ).fetchone()


def _update(job: dict, assignments: str, **values) -> bool:
    """Write only while we still own the lease. `assignments` is always a literal from this file."""
    with db.pool.connection() as conn:
        return conn.execute(
            f"UPDATE applications SET {assignments}, updated_at = now()"
            " WHERE id = %(id)s AND lock_token = %(token)s",
            {**values, "id": job["id"], "token": job["lock_token"]},
        ).rowcount == 1


_RELEASE = "lock_token = NULL, locked_until = NULL"


def run_once() -> bool:
    """Process one job. Returns False when the queue has nothing ready."""
    job = claim()
    if job is None:
        return False
    _active.add(job["lock_token"])
    try:
        _run(job)
    finally:
        _active.discard(job["lock_token"])
    return True


def _run(job: dict) -> None:
    if job["attempts"] > settings.max_attempts:
        # Only reached when the worker keeps dying on this file, for example out of memory.
        _fail(job, "Processing stopped repeatedly on this file")
        return
    try:
        pipeline.process(job, lambda stage: _update(job, "stage = %(stage)s", stage=stage))
    except pipeline.Defer as wait:
        _update(
            job,
            "status = 'queued', attempts = attempts - 1,"
            f" next_attempt_at = now() + make_interval(secs => %(delay)s), {_RELEASE}",
            delay=wait.seconds,
        )
    except pipeline.PermanentError as error:
        _fail(job, str(error))
    except _DB_ERRORS:
        raise  # the lease will expire and the job will be picked up again
    except Exception as error:
        # Type only: the message or traceback could contain resume text.
        name = type(error).__name__
        log.warning("application %s attempt %s: %s", job["id"], job["attempts"], name)
        if job["attempts"] >= settings.max_attempts:
            _fail(job, f"Unexpected error ({name})")
            return
        _update(
            job,
            "status = 'queued', error = %(error)s,"
            f" next_attempt_at = now() + make_interval(secs => %(delay)s), {_RELEASE}",
            error=f"Retrying after {name}",
            delay=min(60, 2 ** job["attempts"]) * random.uniform(0.5, 1),
        )
    else:
        _update(job, f"status = 'completed', error = NULL, {_RELEASE}")


def _fail(job: dict, message: str) -> None:
    _update(job, f"status = 'failed', error = %(error)s, {_RELEASE}", error=message)


def extend_leases() -> None:
    tokens = list(_active)
    if tokens:
        with db.pool.connection() as conn:
            conn.execute(
                "UPDATE applications SET locked_until = now() + make_interval(secs => %s)"
                " WHERE lock_token = ANY(%s)",
                (settings.lease_seconds, tokens),
            )


def _loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            if not run_once():
                stop.wait(0.5)
        except _DB_ERRORS:
            log.warning("database unavailable, waiting")
            stop.wait(2)


def _heartbeat(stop: threading.Event) -> None:
    while not stop.wait(settings.lease_seconds / 3):
        try:
            extend_leases()
        except _DB_ERRORS:
            log.warning("could not extend leases")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())

    db.pool.open(wait=True, timeout=30)
    db.init_schema()
    # The heartbeat outlives `stop`, so jobs finishing during shutdown keep their lease.
    threading.Thread(target=_heartbeat, args=(threading.Event(),), daemon=True).start()
    workers = [
        threading.Thread(target=_loop, args=(stop,)) for _ in range(settings.worker_threads)
    ]
    for thread in workers:
        thread.start()
    log.info("worker ready with %s threads", len(workers))
    for thread in workers:
        thread.join()
    db.pool.close()


if __name__ == "__main__":
    main()
