import io
import json
import zipfile

import pytest

from app import db, ingest, pipeline, worker
from app.config import settings


@pytest.fixture(autouse=True)
def no_pipeline(monkeypatch):
    """These tests are about the upload. Their files hold no real pages."""
    monkeypatch.setattr(pipeline, "process", lambda *_: None)


def pdf(tag):
    return b"%PDF-1.4\n" + tag.encode()


def make_zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def docx(tag):
    return make_zip({"word/document.xml": tag})


def upload(client, jd, files):
    response = client.post(
        f"/api/jobs/{jd}/batches", files=[("files", (n, d)) for n, d in files.items()]
    )
    assert response.status_code == 202, response.text
    return response.json()


def drain():
    while worker.run_once():
        pass


def count(table):
    with db.pool.connection() as conn:
        return conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]


def test_mixed_batch_keeps_good_files_and_reports_bad_ones(client, jd):
    body = upload(client, jd, {
        "a.pdf": pdf("a"),
        "b.docx": docx("b"),
        "notes.txt": b"hello",
        "fake.pdf": b"MZ this is a program",
        "more.zip": make_zip({"../../evil.pdf": pdf("c"), "__MACOSX/x.pdf": b"junk", "d.png": b"x"}),
    })
    assert [r["name"] for r in body["rejected"]] == ["notes.txt", "fake.pdf", "d.png"]
    drain()
    progress = client.get(f"/api/batches/{body['batch_id']}").json()
    assert progress["counts"] == {"queued": 0, "processing": 0, "completed": 3, "failed": 3}
    assert progress["done"]


def test_damaged_zip_is_rejected_not_a_crash(client, jd):
    good = make_zip({"a.pdf": pdf("a" * 500)})
    broken = good[:40] + b"\x00" * 10 + good[50:]
    assert upload(client, jd, {"x.zip": broken})["rejected"][0]["reason"] == ingest.UNREADABLE


def test_zip_entry_over_the_limit_is_rejected(client, jd, monkeypatch):
    monkeypatch.setattr(settings, "max_file_bytes", 1000)
    body = upload(client, jd, {"x.zip": make_zip({"big.pdf": pdf("0" * 5000), "ok.pdf": pdf("k")})})
    assert [(r["name"], r["reason"]) for r in body["rejected"]] == [("big.pdf", ingest.TOO_LARGE)]


def test_unpacked_total_and_file_count_are_limited(client, jd, monkeypatch):
    files = {f"{i}.pdf": pdf(str(i) * 100) for i in range(5)}
    monkeypatch.setattr(settings, "max_unpacked_bytes", 250)
    assert upload(client, jd, files)["rejected"][0]["reason"] == ingest.TOO_LARGE
    monkeypatch.setattr(settings, "max_unpacked_bytes", 10**6)
    monkeypatch.setattr(settings, "max_files", 3)
    assert upload(client, jd, files)["rejected"][0]["reason"] == ingest.TOO_MANY


def test_oversized_request_is_refused_early(client, jd, monkeypatch):
    monkeypatch.setattr(settings, "max_request_bytes", 100)
    response = client.post(f"/api/jobs/{jd}/batches", files={"files": ("a.pdf", pdf("a" * 200))})
    assert response.status_code == 413


def test_upload_to_unknown_job_is_404(client, clean):
    response = client.post(
        "/api/jobs/00000000-0000-0000-0000-000000000000/batches", files={"files": ("a.pdf", pdf("a"))}
    )
    assert response.status_code == 404


def test_uploading_again_creates_nothing_new(client, jd):
    upload(client, jd, {"a.pdf": pdf("a"), "b.pdf": pdf("b")})
    drain()
    second = upload(client, jd, {"renamed.pdf": pdf("a"), "b.pdf": pdf("b")})
    progress = client.get(f"/api/batches/{second['batch_id']}").json()
    assert (count("documents"), count("applications")) == (2, 2)
    assert all(i["duplicate"] and i["status"] == "completed" for i in progress["items"])


def test_files_and_names_are_encrypted_and_names_stay_out_of_progress(client, jd):
    body = upload(client, jd, {"Asha_Verma.pdf": pdf("secret text")})
    with db.pool.connection() as conn:
        row = conn.execute("SELECT raw_enc, filename_enc FROM documents").fetchone()
    assert b"secret" not in bytes(row["raw_enc"]) and b"Asha" not in bytes(row["filename_enc"])
    assert "Asha" not in client.get(f"/api/batches/{body['batch_id']}").text


def test_event_stream_ends_when_the_batch_is_done(client, jd):
    batch_id = upload(client, jd, {"a.pdf": pdf("a")})["batch_id"]
    drain()
    text = client.get(f"/api/batches/{batch_id}/events").text
    assert text.startswith("event: progress")
    data = next(line for line in text.splitlines() if line.startswith("data: "))
    assert json.loads(data[6:])["counts"]["completed"] == 1
    assert "event: done" in text
