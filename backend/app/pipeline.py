"""What happens to one application. Each step saves its result before the next one starts."""

import hashlib
import json
from collections.abc import Callable

from psycopg.types.json import Jsonb

from . import db, parse, redact
from .crypto import decrypt, encrypt


class PermanentError(Exception):
    """Retrying cannot help. The message is shown to the recruiter, so it must hold no PII."""


class Defer(Exception):
    """Not a failure: try again after `seconds`. Used for rate limits."""

    def __init__(self, seconds: float):
        super().__init__(f"deferred for {seconds}s")
        self.seconds = seconds


def process(application: dict, set_stage: Callable[[str], None]) -> None:
    redacted_document(application["document_id"], job_settings(application["jd_id"]), set_stage)


def job_settings(jd_id) -> dict:
    with db.pool.connection() as conn:
        return conn.execute("SELECT * FROM job_descriptions WHERE id = %s", (jd_id,)).fetchone()


def redacted_document(document_id, job: dict, set_stage: Callable[[str], None]) -> dict:
    """The only path to text that may be sent to an AI. Raises if the leak check found anything."""
    options = {k: job[k] for k in ("mask_institutions", "mask_graduation_year")}
    config = json.dumps([parse.VERSION, redact.VERSION, options], sort_keys=True)
    key = (document_id, hashlib.sha256(config.encode()).hexdigest())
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
