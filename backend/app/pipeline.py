"""What happens to one application. Each step saves its result before the next one starts."""

import hashlib
import json
from collections.abc import Callable

from psycopg.types.json import Jsonb

from . import db, evaluate, parse, redact
from .ai import Defer, PermanentError  # noqa: F401  (the worker reads them from here)
from .crypto import decrypt, encrypt


def process(application: dict, set_stage: Callable[[str], None]) -> None:
    job = job_settings(application["jd_id"])
    safe = redacted_document(application["document_id"], job, set_stage)
    set_stage("extract")
    extraction = evaluate.extract(safe, application["id"])
    set_stage("score")
    evaluate.score(application, job, safe, extraction)


def job_settings(jd_id) -> dict:
    with db.pool.connection() as conn:
        return conn.execute("SELECT * FROM job_descriptions WHERE id = %s", (jd_id,)).fetchone()


def _mask_options(job: dict) -> dict:
    return {k: job[k] for k in ("mask_institutions", "mask_graduation_year")}


def redaction_key(job: dict) -> str:
    config = json.dumps([parse.VERSION, redact.VERSION, _mask_options(job)], sort_keys=True)
    return hashlib.sha256(config.encode()).hexdigest()


def redacted_document(document_id, job: dict, set_stage: Callable[[str], None]) -> dict:
    """The only path to text that may be sent to an AI. Raises if the leak check found anything."""
    options = _mask_options(job)
    key = (document_id, redaction_key(job))
    select = "SELECT id, blocks, leaks FROM redacted_documents WHERE document_id = %s AND config_hash = %s"
    with db.pool.connection() as conn:
        row = conn.execute(select, key).fetchone()
    if row is None:
        blocks = parsed_blocks(document_id, set_stage)
        set_stage("redact")
        with db.pool.connection() as conn:
            name = conn.execute("SELECT filename_enc FROM documents WHERE id = %s", (document_id,)).fetchone()
        filename = decrypt(bytes(name["filename_enc"])).decode()
        result = redact.redact(blocks, filename, **options)
        with db.pool.connection() as conn:
            # Two jobs may redact the same file at once. The result is identical, so either row is fine.
            conn.execute(
                "INSERT INTO redacted_documents (document_id, config_hash, blocks, identity_enc, leaks)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (*key, Jsonb(result.blocks), encrypt(json.dumps(result.identity).encode()), result.leaks),
            )
            row = conn.execute(select, key).fetchone()
    if row["leaks"]:
        raise PermanentError("Stopped for privacy: identity text may still be visible. Not sent to the AI")
    return row


def parsed_blocks(document_id, set_stage: Callable[[str], None]) -> list[dict]:
    with db.pool.connection() as conn:
        row = conn.execute(
            "SELECT blocks_enc FROM parsed_documents WHERE document_id = %s AND parser_version = %s",
            (document_id, parse.VERSION),
        ).fetchone()
    if row:
        return json.loads(decrypt(bytes(row["blocks_enc"])))
    set_stage("parse")
    try:
        parsed = parse.parse(*load_file(document_id))
    except parse.ParseError as error:
        raise PermanentError(str(error)) from None
    blocks = parsed.block_dicts()
    with db.pool.connection() as conn:
        conn.execute(
            "INSERT INTO parsed_documents (document_id, parser_version, page_count, used_ocr, blocks_enc)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (document_id, parse.VERSION, parsed.page_count, parsed.used_ocr, encrypt(json.dumps(blocks).encode())),
        )
    return blocks


def load_file(document_id) -> tuple[str, bytes]:
    with db.pool.connection() as conn:
        row = conn.execute(
            "SELECT kind, sha256, raw_enc FROM documents WHERE id = %s", (document_id,)
        ).fetchone()
    data = decrypt(bytes(row["raw_enc"]))
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise PermanentError("Stored file does not match its fingerprint")
    return row["kind"], data
