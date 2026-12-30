import pytest
from test_ai import RUBRIC, outcomes
from test_ingest import drain, upload

from app import db
from evals import synthetic
from evals.check_redaction import survives

KEY = {"Authorization": "Bearer test-token"}


@pytest.fixture
def job(client, clean):
    """Three fake resumes, scored by the offline model."""
    files, _ = synthetic.build(synthetic.PEOPLE[:3])
    jd = client.post("/api/jobs", json={"title": "Dev", "body": "Python", "requirements": RUBRIC}).json()["id"]
    upload(client, jd, files)
    drain()
    return jd


def candidates(client, job):
    return client.get(f"/api/jobs/{job}/candidates").json()


def test_ranking_has_factors_and_no_identity(client, job):
    rows = candidates(client, job)
    assert len(rows) == 3 and rows == sorted(rows, key=lambda r: -r["total"])
    text = client.get(f"/api/jobs/{job}/candidates").text + "".join(client.get(f"/api/candidates/{r['id']}").text for r in rows)
    for person in synthetic.PEOPLE[:3]:
        # Bare years are skipped: one person's job year can equal another one's graduation year.
        assert not [v for v in person["pii"] if not v.isdigit() and survives(v, text)]


def test_every_citation_points_to_a_real_block(client, job):
    for row in candidates(client, job):
        detail = client.get(f"/api/candidates/{row['id']}").json()
        blocks = {b["id"]: b["text"] for b in detail["blocks"]}
        for requirement in detail["scorecard"]["requirements"]:
            assert (requirement["status"] == "missing") == (not requirement["evidence"])
            assert all(e["quote"] in blocks[e["block"]] for e in requirement["evidence"])


def test_weights_rerank_without_ai_calls_and_rubric_keeps_history(client, job):
    calls = len(outcomes())
    only = {"must_have": 0, "experience": 0, "nice_to_have": 1, "education": 0}
    assert client.put(f"/api/jobs/{job}/weights", json=only).status_code == 200
    assert all(r["total"] == r["factors"]["nice_to_have"] for r in candidates(client, job))
    assert len(outcomes()) == calls
    assert client.put(f"/api/jobs/{job}/rubric", json={"requirements": RUBRIC[:1]}).json() == {"requeued": 3}
    drain()
    assert [p for _, p in outcomes()][calls:] == ["ok"] * 3, "only the match step runs again"
    assert len(client.get(f"/api/candidates/{candidates(client, job)[0]['id']}").json()["history"]) == 2


@pytest.mark.parametrize("path", ["reveal", "original"])
def test_identity_needs_key_and_shortlist(client, job, path):
    one = candidates(client, job)[0]["id"]
    url = f"/api/candidates/{one}/{path}"
    assert client.post(url).status_code == 403
    assert client.post(url, headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert client.post(url, headers=KEY).status_code == 403, "not shortlisted yet"
    assert client.put(f"/api/candidates/{one}/shortlist", json={"shortlisted": True}).status_code == 403
    assert client.put(f"/api/candidates/{one}/shortlist", json={"shortlisted": True}, headers=KEY).status_code == 200
    assert client.post(url, headers=KEY).status_code == 200
    with db.pool.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM identity_reveals").fetchone()["n"] == 1
    client.put(f"/api/candidates/{one}/shortlist", json={"shortlisted": False}, headers=KEY)
    assert client.post(url, headers=KEY).status_code == 403


def test_unknown_ids_are_404(client, clean):
    zero = "00000000-0000-0000-0000-000000000000"
    assert {client.get(f"/api/{p}/{zero}").status_code for p in ("jobs", "candidates", "batches")} == {404}
    assert client.get("/api/stats").json()["calls"] == []
