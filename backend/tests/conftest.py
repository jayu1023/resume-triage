import os

import psycopg
import pytest
from cryptography.fernet import Fernet

# Tests use their own database, so they can never touch real data.
ADMIN_URL = os.environ.get("TEST_ADMIN_URL", "postgresql://triage:triage@localhost:5433/triage")
TEST_DB = "triage_test"
os.environ["DATABASE_URL"] = ADMIN_URL.rsplit("/", 1)[0] + f"/{TEST_DB}"
os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["GEMINI_API_KEY"] = ""  # tests never call the real API
os.environ["RECRUITER_TOKEN"] = "test-token"


@pytest.fixture(scope="session")
def client():
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {TEST_DB}")

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def conn(client):
    from app import db

    with db.pool.connection() as connection:
        yield connection
        connection.rollback()


@pytest.fixture
def clean(client):
    """Empty tables for tests that go through the API and worker, which commit."""
    from app import db

    with db.pool.connection() as connection:
        connection.execute("TRUNCATE job_descriptions, documents, ai_cache, ai_calls CASCADE")


@pytest.fixture
def jd(client, clean):
    return client.post("/api/jobs", json={"title": "Engineer", "body": "Python"}).json()["id"]
