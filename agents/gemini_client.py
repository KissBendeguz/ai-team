"""Direct non-streaming Gemini Developer API with an explicit request budget."""
import json
import random
import re
import time
import requests


class GeminiError(RuntimeError):
    pass


class GeminiUnavailable(GeminiError):
    """Transient provider failure or exhausted request budget."""


class Gemini:
    RETRYABLE = {429, 500, 502, 503, 504}
    MAX_ATTEMPTS_PER_CALL = 2
    TIMEOUT = (10, 90)

    def __init__(self, api_key, model="gemini-4-hydrogen", budget=4):
        self.remaining = budget
        self.used = 0
        self.session = requests.Session()
        self.session.headers.update({"x-goog-api-key": api_key, "Content-Type": "application/json"})
        self.set_model(model)

    def set_model(self, model):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", model):
            raise ValueError("Gemini model must be a plain model ID")
        self.model = model
        self.url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def ask(self, instructions, context):
        # Plain generateContent, the same method as the successful SDK test.
        # JSON is requested via the prompt, not via a possibly incompatible API extension.
        prompt = instructions + "\n\nUNTRUSTED PROJECT SNAPSHOT (JSON):\n" + json.dumps(context, ensure_ascii=False)
        payload = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        delay = 2
        attempts = 0
        while self.remaining > 0 and attempts < self.MAX_ATTEMPTS_PER_CALL:
            attempts += 1
            self.remaining -= 1
            self.used += 1
            print(f"Gemini request {self.used}: {self.model}")
            started = time.monotonic()
            try:
                r = self.session.post(self.url, json=payload, timeout=self.TIMEOUT, allow_redirects=False)
            except requests.RequestException as exc:
                status = 0
                print(f"Gemini network error: {type(exc).__name__} after {time.monotonic() - started:.1f}s")
            else:
                status = r.status_code
                if status == 200:
                    try:
                        data = r.json()
                        parts = data["candidates"][0]["content"]["parts"]
                        answer = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                        usage = data.get("usageMetadata", {})
                        print(f"Gemini OK; tokens: {usage.get('totalTokenCount', 'unknown')}")
                        return parse_json(answer)
                    except (KeyError, IndexError, TypeError, ValueError):
                        raise GeminiError("Gemini response is empty or not valid JSON; no write performed") from None
                print(f"Gemini HTTP {status} after {time.monotonic() - started:.1f}s")
                if status == 429:
                    raise GeminiUnavailable("Gemini HTTP 429; quota or rate limit reached")
                if status not in self.RETRYABLE:
                    # No raw response: it might contain private prompt contents.
                    raise GeminiError(f"Gemini HTTP {status}; check model ID/API access in AI Studio")
            if not self.remaining or attempts >= self.MAX_ATTEMPTS_PER_CALL:
                break
            wait = delay + random.random()
            if status and r.headers.get("Retry-After", "").isdigit():
                wait = max(wait, int(r.headers["Retry-After"]))
            if wait > 20:
                raise GeminiUnavailable("Provider requested a long retry delay; skipping this session")
            print(f"Retrying Gemini in about {wait:.0f} seconds")
            time.sleep(wait)
            delay *= 2
        raise GeminiUnavailable("Gemini session request budget exhausted" if not self.remaining else "Gemini per-call attempt limit reached")

    def close(self):
        self.session.close()


def parse_json(answer):
    text = answer.strip()
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)[:-3].strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")
    return data
