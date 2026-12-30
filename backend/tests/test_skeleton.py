import psycopg
import pytest
from pydantic import ValidationError
from psycopg_pool import PoolTimeout


def _document(conn, sha="a" * 64):
    return conn.execute(
        "INSERT INTO documents (sha256, kind, size_bytes, raw_enc, filename_enc)"
        " VALUES (%s, 'pdf', 1, 'x', 'x') RETURNING id",
        (sha,),
    ).fetchone()["id"]


def _jd(conn):
    return conn.execute(
        "INSERT INTO job_descriptions (title, body) VALUES ('t', 'b') RETURNING id"
    ).fetchone()["id"]


def test_health_ok(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_is_503_when_database_is_unreachable(client, monkeypatch):
    from app import db

    def unavailable(**_):
        raise PoolTimeout("no connection")

    monkeypatch.setattr(db.pool, "connection", unavailable)
    assert client.get("/api/health").status_code == 503


def test_schema_can_be_applied_twice(client):
    from app import db

    db.init_schema()


def test_same_file_cannot_be_stored_twice(conn):
    _document(conn)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _document(conn)


def test_same_file_cannot_apply_to_one_job_twice(conn):
    jd, document = _jd(conn), _document(conn)
    insert = "INSERT INTO applications (jd_id, document_id) VALUES (%s, %s)"
    conn.execute(insert, (jd, document))
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(insert, (jd, document))


@pytest.mark.parametrize("key", ["", "not-a-key"])
def test_app_refuses_to_start_without_a_valid_key(key):
    from app.config import Settings

    with pytest.raises(ValidationError, match="scripts/setup.sh"):
        Settings(encryption_key=key)
