import os
import subprocess
import sys
import threading
import time
from collections import Counter

import pytest
from test_ingest import drain, pdf, upload

from app import db, pipeline, worker
from app.config import settings


def rows():
    with db.pool.connection() as conn:
        return conn.execute("SELECT * FROM applications ORDER BY created_at").fetchall()


def sql(statement):
    with db.pool.connection() as conn:
        conn.execute(statement)


def raising(error):
    def process(*_):
        raise error

    return process


def test_many_workers_never_take_the_same_job(client, jd, monkeypatch):
    upload(client, jd, {f"{i}.pdf": pdf(str(i)) for i in range(30)})
    seen = Counter()

    def process(job, _):
        seen[job["id"]] += 1
        time.sleep(0.005)

    monkeypatch.setattr(pipeline, "process", process)
    threads = [threading.Thread(target=drain) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(seen) == 30 and set(seen.values()) == {1}


def test_one_bad_file_does_not_stop_the_batch(client, jd, monkeypatch):
    batch = upload(client, jd, {f"{i}.pdf": pdf(str(i)) for i in range(3)})["batch_id"]
    bad = rows()[1]["id"]

    def process(job, _):
        if job["id"] == bad:
            raise pipeline.PermanentError("Cannot read this file")

    monkeypatch.setattr(pipeline, "process", process)
    drain()
    assert [r["status"] for r in rows()] == ["completed", "failed", "completed"]

    monkeypatch.setattr(pipeline, "process", lambda *_: None)
    assert client.post(f"/api/batches/{batch}/retry").json() == {"requeued": 1}
    drain()
    assert {r["status"] for r in rows()} == {"completed"}


def test_rate_limit_waits_without_using_an_attempt(client, jd, monkeypatch):
    upload(client, jd, {"a.pdf": pdf("a")})
    monkeypatch.setattr(pipeline, "process", raising(pipeline.Defer(30)))
    assert worker.run_once()
    assert not worker.run_once(), "a deferred job must not be ready yet"
    row = rows()[0]
    assert (row["status"], row["attempts"]) == ("queued", 0)


def test_unexpected_errors_retry_then_fail_without_leaking_text(client, jd, monkeypatch):
    upload(client, jd, {"a.pdf": pdf("a")})
    monkeypatch.setattr(pipeline, "process", raising(ValueError("Asha Verma, 98765")))
    for _ in range(settings.max_attempts):
        assert worker.run_once()
        sql("UPDATE applications SET next_attempt_at = now()")
    assert not worker.run_once()
    assert (rows()[0]["status"], rows()[0]["error"]) == ("failed", "Unexpected error (ValueError)")


def test_worker_that_lost_its_lease_cannot_write(client, jd):
    upload(client, jd, {"a.pdf": pdf("a")})
    slow = worker.claim()
    sql("UPDATE applications SET locked_until = now() - interval '1 second'")
    current = worker.claim()
    assert current["id"] == slow["id"]
    worker._fail(slow, "late write")
    assert rows()[0]["status"] == "processing"


def test_heartbeat_keeps_a_long_job(client, jd):
    upload(client, jd, {"a.pdf": pdf("a")})
    job = worker.claim()
    sql("UPDATE applications SET locked_until = now() - interval '1 second'")
    worker._active.add(job["lock_token"])
    try:
        worker.extend_leases()
    finally:
        worker._active.discard(job["lock_token"])
    assert worker.claim() is None


def test_killed_worker_process_loses_nothing(client, jd):
    """A real SIGKILL in the middle of a batch, then a fresh worker."""
    upload(client, jd, {f"{i}.pdf": pdf(str(i)) for i in range(12)})
    code = (
        "import time; from app import pipeline, worker;"
        "pipeline.process = lambda *_: time.sleep(0.3); worker.main()"
    )
    env = {**os.environ, "LEASE_SECONDS": "2", "WORKER_THREADS": "2"}
    start = lambda: subprocess.Popen([sys.executable, "-c", code], env=env, stderr=subprocess.DEVNULL)

    def wait_until(check):
        deadline = time.monotonic() + 20
        while not check(Counter(r["status"] for r in rows())):
            assert time.monotonic() < deadline, "timed out"
            time.sleep(0.05)

    first = start()
    wait_until(lambda c: c["completed"] >= 3 and c["processing"])
    first.kill()
    first.wait()
    at_kill = {r["id"]: r["updated_at"] for r in rows() if r["status"] == "completed"}
    assert 3 <= len(at_kill) < 12

    second = start()
    try:
        wait_until(lambda c: c["completed"] == 12)
    finally:
        second.terminate()
        assert second.wait(timeout=10) == 0
    after = {r["id"]: r["updated_at"] for r in rows()}
    assert all(after[i] == t for i, t in at_kill.items()), "finished work was repeated"
