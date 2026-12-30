import json

import httpx
import pytest
from test_ingest import drain, upload

from app import ai, db, evaluate
from app.config import settings
from evals import synthetic
from evals.check_redaction import survives

RUBRIC = [{"text": "Python", "kind": "skill", "must_have": True, "min_years": None},
          {"text": "Kubernetes", "kind": "skill", "must_have": False, "min_years": None},
          {"text": "Rust", "kind": "skill", "must_have": True, "min_years": None}]


class FakeGemini:
    """Answers like the real API. `script` holds failures to give first, per call."""

    def __init__(self, script=()):
        self.script, self.requests = list(script), []

    def __call__(self, url, headers, json, timeout):
        self.requests.append({"model": url.split("/")[-1].split(":")[0], "headers": headers, "body": json})
        step = self.script.pop(0) if self.script else "ok"
        if step == "timeout":
            raise httpx.ReadTimeout("slow")
        if isinstance(step, tuple):
            return httpx.Response(step[0], text=step[1])
        text = step if step != "ok" else self.answer(json)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}],
                                         "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}})

    def answer(self, body):
        prompt = body["contents"][0]["parts"][0]["text"]
        if "Extract every" in prompt:
            return json.dumps({"jobs": [], "education": [], "skills": []})
        return json.dumps({"requirements": [], "relevant_jobs": []})


@pytest.fixture
def gemini(monkeypatch, clean):
    monkeypatch.setattr(settings, "gemini_api_key", "secret-key")
    monkeypatch.setattr(settings, "gemini_models", "primary,backup")

    def install(*script):
        server = FakeGemini(script)
        monkeypatch.setattr(ai.httpx, "post", server)
        return server

    return install


def ask():
    return ai.complete("extract", "s", "Extract every p", evaluate.Extraction, {})


def outcomes():
    with db.pool.connection() as conn:
        return [(r["model"], r["outcome"]) for r in conn.execute("SELECT * FROM ai_calls ORDER BY id")]


def ready():
    with db.pool.connection() as conn:
        conn.execute("UPDATE applications SET next_attempt_at = now()")


def test_answer_is_cached(gemini):
    server = gemini()
    assert ask() == ask()
    assert len(server.requests) == 1


def test_429_uses_the_backup_and_remembers_the_wait(gemini):
    server = gemini((429, '{"error": {"details": [{"retryDelay": "45s"}]}}'))
    ask()
    ai.complete("extract", "s", "Extract every other", evaluate.Extraction, {})
    assert [r["model"] for r in server.requests] == ["primary", "backup", "backup"]


def test_all_models_limited_means_wait_not_fail(gemini):
    gemini((429, "{}"), (429, '{"retryDelay": "12s"}'))
    with pytest.raises(ai.Defer) as wait:
        ask()
    assert 12 <= wait.value.seconds < 17


def test_own_limit_stops_calls_before_the_provider_does(gemini, monkeypatch):
    server = gemini()
    monkeypatch.setattr(settings, "requests_per_minute", 2)
    monkeypatch.setattr(settings, "gemini_models", "primary")
    for n in range(2):
        ai.complete("extract", "s", f"Extract every {n}", evaluate.Extraction, {})
    with pytest.raises(ai.Defer) as wait:
        ai.complete("extract", "s", "Extract every 3", evaluate.Extraction, {})
    assert len(server.requests) == 2 and 50 < wait.value.seconds < 65


def test_timeout_and_503_use_the_backup_then_report_unavailable(gemini):
    gemini("timeout")
    ask()
    assert outcomes() == [("primary", "unavailable"), ("backup", "ok")]
    gemini("timeout", (503, ""))
    with pytest.raises(ai.Unavailable):
        ai.complete("extract", "s", "Extract every new", evaluate.Extraction, {})


def test_bad_json_is_repaired_once(gemini):
    server = gemini('{"jobs": [')
    ask()
    assert "not valid" in server.requests[1]["body"]["contents"][0]["parts"][0]["text"]
    gemini(*["nonsense"] * 4)
    with pytest.raises(ai.PermanentError, match="unusable"):
        ai.complete("extract", "s", "Extract every new", evaluate.Extraction, {})


def test_wrong_key_gives_a_clear_error_without_the_key(gemini):
    gemini((403, "bad key secret-key"), (403, ""))
    with pytest.raises(ai.PermanentError) as error:
        ask()
    assert "API key" in str(error.value) and "secret-key" not in str(error.value)


def new_job(client):
    return client.post("/api/jobs", json={"title": "Developer", "body": "Python", "requirements": RUBRIC}).json()["id"]


def test_no_known_identity_leaves_the_machine(client, gemini):
    """Runs all fake resumes through the pipeline and reads every outgoing request."""
    server = gemini()
    settings_limit, settings.requests_per_minute = settings.requests_per_minute, 1000
    try:
        files, truth = synthetic.build(synthetic.PEOPLE + synthetic.HOLDOUT)
        upload(client, new_job(client), files)
        drain()
    finally:
        settings.requests_per_minute = settings_limit
    assert len(server.requests) == 2 * len(files)
    by_company = {}
    for request in server.requests:
        by_company.setdefault(json.dumps(request["body"], ensure_ascii=False), request)
    for name, facts in truth.items():
        own = [sent for sent in by_company if facts["jobs"][0][3][0][:25] in sent]
        assert len(own) >= 2 or facts["id"] in ("s08",), name
        for sent in own:
            assert not [v for v in facts["pii"] if survives(v, sent)] and name not in sent


def test_batch_survives_every_kind_of_failure_without_repeating_work(client, gemini):
    server = gemini((429, "{}"), "timeout", "not json", (503, ""), (500, ""), "ok")
    files, _ = synthetic.build(synthetic.PEOPLE[:4])
    batch = upload(client, new_job(client), files)["batch_id"]
    for _ in range(12):
        drain()
        ready()
        with db.pool.connection() as conn:
            conn.execute("UPDATE ai_calls SET retry_at = NULL")
    assert client.get(f"/api/batches/{batch}").json()["counts"]["completed"] == 4
    good = outcomes().count(("primary", "ok")) + outcomes().count(("backup", "ok"))
    assert good == 8, "each of the 4 resumes needs exactly 1 extraction and 1 match"

    before = len(server.requests)
    upload(client, new_job(client), files)  # same resumes, second job with the same rubric
    drain()
    upload(client, new_job(client), files)
    assert len(server.requests) == before, "nothing new to ask"


def test_size_limits_are_not_sent_to_gemini(gemini):
    """The real API answers 400 'too many states' if they are."""
    server = gemini()
    ask()
    sent = json.dumps(server.requests[0]["body"]["generationConfig"]["responseJsonSchema"])
    assert "maxItems" not in sent and "maxLength" not in sent and '"quote"' in sent
