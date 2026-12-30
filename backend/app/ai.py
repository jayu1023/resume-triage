"""The only module that talks to an external AI.

Order for every request: cache -> rate limiter -> primary model -> fallback model.
Nothing here waits for a rate limit. It raises Defer, and the job goes back to the queue.
"""

import hashlib
import json
import random
import re
import time

import httpx
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ValidationError

from . import db, fake_ai
from .config import settings

URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
_LIMIT_LOCK = 7_201_502


class PermanentError(Exception):
    """Retrying cannot help. The message is shown to the recruiter, so it must hold no PII."""


class Defer(Exception):
    """Not a failure: try again after `seconds`. Used for rate limits."""

    def __init__(self, seconds: float):
        super().__init__(f"deferred for {seconds:.0f}s")
        self.seconds = seconds


class Unavailable(Exception):
    """Timeout or server error. The worker retries with backoff."""


class _Failed(Exception):
    def __init__(self, outcome: str, retry_after: float | None = None):
        super().__init__(outcome)
        self.outcome, self.retry_after = outcome, retry_after


def models() -> list[str]:
    return settings.gemini_models.split(",") if settings.gemini_api_key else ["fake"]


def complete[T: BaseModel](purpose: str, system: str, prompt: str, schema: type[T], inputs: dict, application_id=None) -> T:
    """`inputs` is the same data as the prompt, in structured form, for the offline fake model."""
    shape = json.dumps(schema.model_json_schema(), sort_keys=True)
    key = hashlib.sha256("\0".join((purpose, system, prompt, shape, models()[0])).encode()).hexdigest()
    with db.pool.connection() as conn:
        cached = conn.execute("SELECT response FROM ai_cache WHERE key = %s", (key,)).fetchone()
    if cached:
        return schema.model_validate(cached["response"])

    waits, errors = [], []
    for model in models():
        try:
            result = _ask(model, purpose, system, prompt, schema, inputs, application_id)
        except Defer as wait:
            waits.append(wait.seconds)
        except _Failed as failure:
            errors.append(failure)
        else:
            with db.pool.connection() as conn:
                conn.execute("INSERT INTO ai_cache (key, response) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                             (key, Jsonb(result.model_dump())))
            return result
    if waits:
        # Jitter, so waiting jobs do not all come back in the same second.
        raise Defer(min(waits) + random.uniform(0.5, 4))
    if all(e.outcome == "invalid_output" for e in errors):
        raise PermanentError("The AI gave an unusable answer. Use Retry to try again")
    if all(e.outcome == "refused" for e in errors):
        raise PermanentError("The AI provider refused the request. Check the API key and model settings")
    raise Unavailable


def _ask(model, purpose, system, prompt, schema, inputs, application_id):
    """One request, plus one repair request if the answer does not fit the schema."""
    problem = ""
    for _ in range(2):
        call_id = _reserve(model, purpose, application_id)
        started = time.monotonic()
        usage: dict = {}
        outcome, retry_after = "interrupted", None
        try:
            text, usage = _send(model, purpose, system, prompt + problem, schema, inputs)
            result = schema.model_validate_json(text)
            outcome = "ok"
            return result
        except ValidationError as error:
            outcome = "invalid_output"
            # Places and reasons only. The bad values are not echoed back.
            reasons = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5]]
            problem = f"\n\nYour last answer was not valid ({'; '.join(reasons)}). Return only JSON that fits the schema."
        except _Failed as failure:
            outcome, retry_after = failure.outcome, failure.retry_after
            if outcome == "rate_limited":
                raise Defer(retry_after) from None
            raise
        finally:
            with db.pool.connection() as conn:
                conn.execute(
                    "UPDATE ai_calls SET outcome = %s, latency_ms = %s, input_tokens = %s, output_tokens = %s,"
                    " retry_at = now() + make_interval(secs => %s) WHERE id = %s",
                    (outcome, int((time.monotonic() - started) * 1000), usage.get("promptTokenCount"),
                     usage.get("candidatesTokenCount"), retry_after, call_id))
    raise _Failed("invalid_output")


def _reserve(model: str, purpose: str, application_id) -> int:
    """Take a slot under the per-minute and per-day limits, shared by all workers through Postgres."""
    with db.pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LIMIT_LOCK,))
        if model != "fake":
            used = conn.execute(
                """
                SELECT count(*) FILTER (WHERE created_at > now() - interval '1 minute') AS minute,
                       count(*) AS day,
                       extract(epoch FROM min(created_at) FILTER (WHERE created_at > now() - interval '1 minute')
                               + interval '1 minute' - now())::float AS minute_wait,
                       extract(epoch FROM min(created_at) + interval '1 day' - now())::float AS day_wait,
                       extract(epoch FROM max(retry_at) - now())::float AS blocked
                FROM ai_calls WHERE model = %s AND created_at > now() - interval '1 day'
                """, (model,)).fetchone()
            if (used["blocked"] or 0) > 0:
                raise Defer(used["blocked"])
            if used["day"] >= settings.requests_per_day:
                raise Defer(min(used["day_wait"], 3600))
            if used["minute"] >= settings.requests_per_minute:
                raise Defer(used["minute_wait"])
        return conn.execute(
            "INSERT INTO ai_calls (application_id, purpose, provider, model, outcome, latency_ms)"
            " VALUES (%s, %s, %s, %s, 'started', 0) RETURNING id",
            (application_id, purpose, "fake" if model == "fake" else "gemini", model)).fetchone()["id"]


def _send(model, purpose, system, prompt, schema, inputs) -> tuple[str, dict]:
    if model == "fake":
        return json.dumps(fake_ai.answer(purpose, inputs)), {}
    try:
        response = httpx.post(
            URL.format(model),
            headers={"x-goog-api-key": settings.gemini_api_key},
            timeout=settings.ai_timeout_seconds,
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 8192,
                                     "responseMimeType": "application/json",
                                     "responseJsonSchema": _loose(schema.model_json_schema())},
            })
    except httpx.HTTPError:
        raise _Failed("unavailable") from None
    if response.status_code == 429:
        raise _Failed("rate_limited", _retry_after(response))
    if response.status_code >= 500:
        raise _Failed("unavailable")
    if response.status_code != 200:
        raise _Failed("refused")
    try:
        body = response.json()
        parts = body["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought")), body.get("usageMetadata", {})
    except (ValueError, KeyError, IndexError):
        return "", {}  # blocked or cut off: handled as invalid output


_LIMITS = {"maxItems", "minItems", "maxLength", "minLength", "minimum", "maximum"}


def _loose(node):
    """Drop size limits. Gemini refuses schemas with many of them; Pydantic still enforces them here."""
    if isinstance(node, dict):
        return {k: _loose(v) for k, v in node.items() if k not in _LIMITS}
    return [_loose(v) for v in node] if isinstance(node, list) else node


def _retry_after(response: httpx.Response) -> float:
    header = response.headers.get("retry-after", "")
    match = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', response.text)
    seconds = float(header) if header.isdigit() else float(match.group(1)) if match else 30.0
    return min(max(seconds, 1.0), 3600.0)
