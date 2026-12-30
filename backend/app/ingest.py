"""Turn an upload into stored documents and queued applications.

Nothing is ever extracted to disk, so a path such as ../../x inside a ZIP is harmless.
"""

import hashlib
import io
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import BinaryIO
from uuid import UUID

from . import db
from .config import settings
from .crypto import encrypt

NOT_SUPPORTED = "Not a PDF or DOCX file"
TOO_LARGE = "File is too large"
UNREADABLE = "Damaged or password-protected file"
TOO_MANY = "Too many files in one upload"

_ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError)


@dataclass
class Upload:
    name: str
    data: bytes = b""
    kind: str = ""
    rejected: str | None = None


def expand(files: list[tuple[str, BinaryIO]]) -> Iterator[Upload]:
    """Yield one Upload per resume, opening archives. Holds one file in memory at a time."""
    count = unpacked = 0
    for name, stream in files:
        for upload in _open(name, stream):
            count += 1
            if count > settings.max_files:
                yield Upload(name, rejected=TOO_MANY)
                return
            unpacked += len(upload.data)
            if unpacked > settings.max_unpacked_bytes:
                yield Upload(name, rejected=TOO_LARGE)
                return
            yield upload


def _open(name: str, stream: BinaryIO) -> Iterator[Upload]:
    if not zipfile.is_zipfile(stream):
        stream.seek(0)
        yield _classify(name, stream)
        return
    stream.seek(0)
    try:
        with zipfile.ZipFile(stream) as archive:
            if _is_docx(archive):
                stream.seek(0)
                yield _classify(name, stream)
                return
            for entry in archive.infolist():
                path = PurePosixPath(entry.filename)
                if entry.is_dir() or path.name.startswith(".") or "__MACOSX" in path.parts:
                    continue
                try:
                    with archive.open(entry) as member:
                        yield _classify(path.name, member)
                except _ZIP_ERRORS:
                    yield Upload(path.name, rejected=UNREADABLE)
    except _ZIP_ERRORS:
        yield Upload(name, rejected=UNREADABLE)


def _is_docx(archive: zipfile.ZipFile) -> bool:
    return "word/document.xml" in archive.namelist()


def _classify(name: str, stream: BinaryIO) -> Upload:
    # Read one byte past the limit. The size in a ZIP header can lie, so it is not used.
    data = stream.read(settings.max_file_bytes + 1)
    if len(data) > settings.max_file_bytes:
        return Upload(name, rejected=TOO_LARGE)
    kind = _sniff(data)
    return Upload(name, data, kind) if kind else Upload(name, rejected=NOT_SUPPORTED)


def _sniff(data: bytes) -> str | None:
    """Decide by content. The extension is only a claim."""
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                return "docx" if _is_docx(archive) else None
        except _ZIP_ERRORS:
            return None
    return None


def create_batch(jd_id: UUID, files: list[tuple[str, BinaryIO]]) -> tuple[UUID, list[dict]]:
    """Commit file by file, so an interrupted upload keeps what arrived. Re-sending is safe."""
    with db.pool.connection() as conn:
        batch_id = conn.execute(
            "INSERT INTO batches (jd_id) VALUES (%s) RETURNING id", (jd_id,)
        ).fetchone()["id"]

    rejected = []
    for position, upload in enumerate(expand(files), start=1):
        with db.pool.connection() as conn:
            application_id, duplicate = None, False
            if upload.rejected:
                # The name goes back to the uploader once and is not stored.
                rejected.append(
                    {"position": position, "name": upload.name, "reason": upload.rejected}
                )
            else:
                application_id, duplicate = _enqueue(conn, jd_id, upload)
            conn.execute(
                "INSERT INTO batch_items (batch_id, position, application_id, duplicate, rejected)"
                " VALUES (%s, %s, %s, %s, %s)",
                (batch_id, position, application_id, duplicate, upload.rejected),
            )
    return batch_id, rejected


def _enqueue(conn, jd_id: UUID, upload: Upload) -> tuple[UUID, bool]:
    sha256 = hashlib.sha256(upload.data).hexdigest()
    known = conn.execute("SELECT id FROM documents WHERE sha256 = %s", (sha256,)).fetchone()
    if not known:
        # Two uploads can both reach this line. The unique constraint decides which one inserts.
        conn.execute(
            "INSERT INTO documents (sha256, kind, size_bytes, raw_enc, filename_enc)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING",
            (sha256, upload.kind, len(upload.data), encrypt(upload.data),
             encrypt(upload.name.encode("utf-8", "replace"))),
        )
        known = conn.execute("SELECT id FROM documents WHERE sha256 = %s", (sha256,)).fetchone()

    created = conn.execute(
        "INSERT INTO applications (jd_id, document_id) VALUES (%s, %s)"
        " ON CONFLICT (jd_id, document_id) DO NOTHING RETURNING id",
        (jd_id, known["id"]),
    ).fetchone()
    if created:
        return created["id"], False
    existing = conn.execute(
        "SELECT id FROM applications WHERE jd_id = %s AND document_id = %s", (jd_id, known["id"])
    ).fetchone()
    requeue_failed(conn, [existing["id"]])
    return existing["id"], True


def requeue_failed(conn, application_ids: list[UUID]) -> int:
    """Only failed rows move. Finished steps stay saved, so a retry does not repeat them."""
    return conn.execute(
        "UPDATE applications SET status = 'queued', error = NULL, attempts = 0,"
        " next_attempt_at = now(), updated_at = now()"
        " WHERE id = ANY(%s) AND status = 'failed'",
        (application_ids,),
    ).rowcount


def batch_progress(batch_id: UUID) -> dict | None:
    with db.pool.connection() as conn:
        if not conn.execute("SELECT 1 FROM batches WHERE id = %s", (batch_id,)).fetchone():
            return None
        items = conn.execute(
            """
            SELECT i.position, i.application_id, i.duplicate,
                   coalesce(a.status, 'failed') AS status,
                   a.stage,
                   coalesce(i.rejected, a.error) AS error,
                   CASE WHEN a.status = 'queued' AND a.next_attempt_at > now()
                        THEN a.next_attempt_at END AS retry_at
            FROM batch_items i LEFT JOIN applications a ON a.id = i.application_id
            WHERE i.batch_id = %s ORDER BY i.position
            """,
            (batch_id,),
        ).fetchall()
    counts = dict.fromkeys(("queued", "processing", "completed", "failed"), 0)
    for item in items:
        counts[item["status"]] += 1
    return {
        "batch_id": batch_id,
        "total": len(items),
        "counts": counts,
        "done": counts["queued"] + counts["processing"] == 0,
        "items": items,
    }
