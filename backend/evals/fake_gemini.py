"""A stand-in for the Gemini HTTP API that fails on demand."""

import json

import httpx


class FakeGemini:
    """Answers like the real API. `script` holds failures to give first, per call."""

    def __init__(self, script=()):
        self.script, self.requests = list(script), []

    def __call__(self, url, headers, json, timeout):
        self.requests.append({"model": url.split("/")[-1].split(":")[0], "headers": headers, "body": json})
        try:
            step = self.script.pop(0)
        except IndexError:
            step = "ok"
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
