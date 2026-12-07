"""Text-model provider abstraction. One method: schema-constrained JSON completion.

Adapters: `ollama` (native API, so num_ctx can be set) and `openai_compat` (LM Studio, llama.cpp, vLLM, clouds).
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Protocol

import httpx

from . import config


class LLMError(Exception):
    def __init__(self, message: str, *, code: str = "llm_error", retriable: bool = False):
        super().__init__(message)
        self.code = code
        self.retriable = retriable


class TextModel(Protocol):
    name: str

    def complete_json(self, system: str, user: str, schema: dict, *, temperature: float = 0.2) -> dict: ...


def parse_json(text: str) -> dict:
    """Tolerant parse: strips code fences and surrounding prose."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    try:
        return json.loads(t)
    except ValueError:
        a, b = t.find("{"), t.rfind("}")
        if a != -1 and b > a:
            return json.loads(t[a : b + 1])
        raise


def _http_error(e: Exception, base: str) -> LLMError:
    if isinstance(e, httpx.ConnectError):
        return LLMError(f"Cannot reach the model server at {base}. Is Ollama / LM Studio running?", code="llm_unreachable", retriable=True)
    if isinstance(e, httpx.TimeoutException):
        return LLMError("The model took too long to answer.", code="llm_timeout", retriable=True)
    if isinstance(e, httpx.HTTPStatusError):
        body = e.response.text[:300]
        code = "llm_rate_limited" if e.response.status_code == 429 else "llm_http_error"
        return LLMError(f"Model server returned {e.response.status_code}: {body}", code=code, retriable=e.response.status_code in (429, 500, 502, 503))
    return LLMError(str(e))


class OllamaModel:
    def __init__(self, base_url: str, model: str, num_ctx: int, timeout_s: float):
        self.base, self.name, self.num_ctx, self.timeout = base_url.rstrip("/"), model, num_ctx, timeout_s

    def complete_json(self, system: str, user: str, schema: dict, *, temperature: float = 0.2) -> dict:
        payload = {
            "model": self.name,
            "stream": False,
            "format": schema,
            "think": False,  # thinking models (gemma4, qwen3) otherwise reason for minutes before any JSON
            "options": {"temperature": temperature, "num_ctx": self.num_ctx, "num_predict": 4096},  # cap so a runaway reply fails fast
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        try:
            r = httpx.post(f"{self.base}/api/chat", json=payload, timeout=self.timeout)
            r.raise_for_status()
            content = r.json()["message"]["content"]
        except (httpx.HTTPError, KeyError) as e:
            raise _http_error(e, self.base) from e
        try:
            return parse_json(content)
        except ValueError as e:
            raise LLMError("Model returned invalid JSON.", code="llm_bad_json", retriable=True) from e


class OpenAICompatModel:
    def __init__(self, base_url: str, model: str, api_key: str | None, timeout_s: float):
        self.base, self.name, self.key, self.timeout = base_url.rstrip("/"), model, api_key, timeout_s

    def complete_json(self, system: str, user: str, schema: dict, *, temperature: float = 0.2) -> dict:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        payload = {
            "model": self.name,
            "temperature": temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}},
        }
        try:
            r = httpx.post(f"{self.base}/chat/completions", json=payload, headers=headers, timeout=self.timeout)
            if r.status_code == 400:  # server may not support json_schema: retry with plain JSON mode
                payload["response_format"] = {"type": "json_object"}
                payload["messages"][0]["content"] += "\nReturn only JSON matching this schema: " + json.dumps(schema)
                r = httpx.post(f"{self.base}/chat/completions", json=payload, headers=headers, timeout=self.timeout)
            r.raise_for_status()
            content = r.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, IndexError) as e:
            raise _http_error(e, self.base) from e
        try:
            return parse_json(content)
        except ValueError as e:
            raise LLMError("Model returned invalid JSON.", code="llm_bad_json", retriable=True) from e


def get_model(settings: dict | None = None) -> TextModel:
    cfg = (settings or config.get_settings())["llm"]
    if cfg["provider"] == "ollama":
        return OllamaModel(cfg["base_url"], cfg["model"], cfg["num_ctx"], cfg["timeout_s"])
    return OpenAICompatModel(cfg["base_url"], cfg["model"], config.get_api_key("llm"), cfg["timeout_s"])


def complete_validated(
    model: TextModel, system: str, user: str, schema: dict, validate: Callable[[dict], None], *, attempts: int = 3
) -> dict:
    """Call the model; if output fails `validate` (raise ValueError), tell it what was wrong and retry."""
    feedback = ""
    last: Exception | None = None
    for i in range(attempts):
        try:
            out = model.complete_json(system, user + feedback, schema, temperature=0.2 if i == 0 else 0.4)
            validate(out)
            return out
        except ValueError as e:
            last = e
            feedback = f"\n\nYour previous answer was rejected: {e}. Fix it and answer again."
        except LLMError as e:
            last = e
            if not e.retriable:
                raise
    if isinstance(last, LLMError):
        raise last
    raise LLMError(f"Model output stayed invalid after {attempts} attempts: {last}", code="llm_bad_output")


def health(settings: dict | None = None) -> dict:
    cfg = (settings or config.get_settings())["llm"]
    base = cfg["base_url"].rstrip("/")
    try:
        if cfg["provider"] == "ollama":
            r = httpx.get(f"{base}/api/tags", timeout=5)
            r.raise_for_status()
            names = [m["name"] for m in r.json().get("models", [])]
        else:
            headers = {"Authorization": f"Bearer {config.get_api_key('llm')}"} if config.get_api_key("llm") else {}
            r = httpx.get(f"{base}/models", headers=headers, timeout=5)
            r.raise_for_status()
            names = [m["id"] for m in r.json().get("data", [])]
    except httpx.HTTPError as e:
        return {"ok": False, "models": [], "error": str(_http_error(e, base)), "model_present": False}
    want = cfg["model"]
    present = want in names or any(n.split(":")[0] == want.split(":")[0] and ":" not in want for n in names)
    return {"ok": True, "models": names, "error": None, "model_present": present}
