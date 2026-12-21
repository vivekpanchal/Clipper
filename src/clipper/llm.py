"""Text-model provider abstraction. One method: schema-constrained JSON completion.

Adapters: `ollama` (native API, so num_ctx can be set) and an OpenAI-compatible one for every other preset
(LM Studio, OpenRouter, OpenAI, Groq, Gemini, any custom server).
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Protocol
from urllib.parse import urlparse

import httpx

from . import config

# The one list of providers. The UI reads it from GET /api/llm/presets and never repeats a URL.
# recommended_model None means "use the first model the server lists" (LM Studio, custom servers).
PRESETS: list[dict] = [
    {"id": "ollama", "label": "Ollama", "base_url": "http://localhost:11434", "local": True, "needs_key": False,
     "key_url": None, "recommended_model": "gemma3:12b"},
    {"id": "lmstudio", "label": "LM Studio", "base_url": "http://localhost:1234/v1", "local": True, "needs_key": False,
     "key_url": None, "recommended_model": None},
    {"id": "openrouter", "label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "local": False, "needs_key": True,
     "key_url": "https://openrouter.ai/keys", "recommended_model": "openrouter/free"},
    {"id": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "local": False, "needs_key": True,
     "key_url": "https://platform.openai.com/api-keys", "recommended_model": "gpt-4.1-mini"},
    {"id": "groq", "label": "Groq", "base_url": "https://api.groq.com/openai/v1", "local": False, "needs_key": True,
     "key_url": "https://console.groq.com/keys", "recommended_model": "llama-3.3-70b-versatile"},
    {"id": "gemini", "label": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "local": False,
     "needs_key": True, "key_url": "https://aistudio.google.com/apikey", "recommended_model": "gemini-3.8-flash"},
    {"id": "custom", "label": "Custom server", "base_url": "", "local": False, "needs_key": False,
     "key_url": None, "recommended_model": None},
]
PRESET_IDS = [p["id"] for p in PRESETS]
EDITABLE_URL = {"ollama", "lmstudio", "custom"}
OPENROUTER_HEADERS = {"HTTP-Referer": "https://github.com/vivekpanchal/Clipper", "X-Title": "Clipper"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
TEST_TIMEOUT_S = {"cloud": 15.0, "local": 60.0}
CUSTOM_LABEL = "your server"  # reads naturally inside a sentence; capitalised at the start of one


def get_preset(pid: str) -> dict | None:
    return next((p for p in PRESETS if p["id"] == pid), None)


def is_local_url(url: str) -> bool:
    try:
        return (urlparse(url).hostname or "").lower() in LOCAL_HOSTS
    except ValueError:
        return False


def accepts_key(pid: str) -> bool:
    p = get_preset(pid)
    return bool(p) and not p["local"]


def key_name(pid: str) -> str:
    return f"llm:{pid}"


def label_of(pid: str) -> str:
    p = get_preset(pid)
    return CUSTOM_LABEL if not p or p["id"] == "custom" else p["label"]


def _norm_url(url: str | None) -> str:
    try:
        u = urlparse((url or "").strip())
    except ValueError:
        return (url or "").strip()
    return f"{u.scheme.lower()}://{u.netloc.lower()}{u.path.rstrip('/')}"


def valid_url(url: str) -> bool:
    try:
        u = urlparse(url)
        return u.scheme in ("http", "https") and bool(u.hostname)
    except ValueError:
        return False


def _key_for(pid: str, base: str, saved_base: str | None = None) -> str | None:
    """The stored key for this provider. A custom key goes only to the server URL saved with it, so a request
    naming any other address never carries it."""
    if not accepts_key(pid):
        return None
    if pid == "custom":
        if saved_base is None:
            saved_base = config.get_settings()["llm"]["base_url"]
        if _norm_url(base) != _norm_url(saved_base):
            return None
    return config.get_api_key(key_name(pid))


def resolve(provider: str, base_url: str | None) -> tuple[dict, str, bool]:
    """(preset, effective base URL, is local). Cloud presets always use their own URL, whatever is stored."""
    p = get_preset(provider) or get_preset("custom")
    assert p is not None
    base = (base_url or p["base_url"]) if p["id"] in EDITABLE_URL else p["base_url"]
    local = p["local"] or (p["id"] == "custom" and is_local_url(base))
    return p, base.rstrip("/"), local


class LLMError(Exception):
    """code: auth | no_credits | rate_limited | model_not_found | bad_url | invalid_url | unreachable | timeout | bad_output
    | server_error | bad_request.
    retriable: worth trying the same call again (the pipeline retries these, and gives up at once on the others)."""

    def __init__(self, message: str, *, code: str = "llm_error", retriable: bool = False):
        super().__init__(message)
        self.code = code
        self.retriable = retriable


FATAL_CODES = {"unreachable", "auth", "no_credits", "model_not_found", "bad_url", "invalid_url"}  # no point trying the next transcript window


def _error(code: str, label: str, *, model: str = "", local: bool = False, seconds: float = 0, detail: str = "") -> LLMError:
    cap = label[:1].upper() + label[1:]  # "your server" starts a sentence as "Your server"
    msg = {
        "auth": f"{cap} rejected the key. Check it, or create a new one.",
        "no_credits": (f"{cap} account" if label == CUSTOM_LABEL else f"Your {label} account")
        + " has no credit. Add credit or pick a free model.",
        "rate_limited": f"{cap} is busy or you hit a limit. Wait a minute and try again.",
        "model_not_found": f'{cap} does not offer "{model}". Pick another model.',
        "bad_url": f"{cap} did not recognise this address. Check the server URL.",
        "invalid_url": "Enter a valid server URL (for example http://localhost:8080/v1).",
        "unreachable": f"Cannot reach {label}. " + ("Make sure it is open and running." if local else "Check your internet connection."),
        "timeout": "The model is still loading or too slow. Try again in a minute." if local
        else f"No answer within {seconds:g} seconds. Try again or pick a smaller model.",
        "bad_output": "The model answered, but not in a usable format. Try another model.",
        "server_error": f"{cap} had a problem answering. Try again in a minute.",
        "bad_request": f"{cap} refused the request" + (f": {detail}" if detail else "."),
    }[code]
    return LLMError(msg, code=code, retriable=code in ("unreachable", "timeout", "rate_limited", "bad_output", "server_error"))


def _detail(r: httpx.Response) -> str:
    """The provider's own error sentence, never raw JSON."""
    try:
        j = r.json()
    except ValueError:
        return ""  # not JSON (an HTML error page, say): the generic sentence says enough
    err = j.get("error", j) if isinstance(j, dict) else j
    if isinstance(err, dict):
        err = err.get("message") or err.get("detail") or err.get("error") or ""
    if isinstance(err, list):  # Gemini wraps errors in a list
        err = err[0].get("error", {}).get("message", "") if err and isinstance(err[0], dict) else ""
    return str(err).strip()[:200]


_MODEL_MISSING = re.compile(
    r"model_not_found|no endpoints found|invalid model|unknown model|not a valid model|models?\b.{0,60}?\b(not found|does not exist|is not valid)",
    re.I | re.S,
)


def _is_model_missing(r: httpx.Response, model: str) -> bool:
    """A 404 counts only when its body is about the model; any other 404 means the address is wrong."""
    text = r.text[:2000]
    if r.status_code == 404:
        return bool(model) and (bool(_MODEL_MISSING.search(text)) or model in text)
    return r.status_code == 400 and bool(_MODEL_MISSING.search(text))


def _status_error(r: httpx.Response, label: str, model: str, local: bool) -> LLMError:
    s = r.status_code
    if s in (401, 403):
        return _error("auth", label)
    if s == 402:
        return _error("no_credits", label)
    if s == 429:
        return _error("rate_limited", label)
    if _is_model_missing(r, model):
        return _error("model_not_found", label, model=model)
    if s == 404:
        return _error("bad_url", label)
    if s >= 500:
        return _error("server_error", label)
    return _error("bad_request", label, detail=_detail(r))


def _transport_error(e: Exception, label: str, local: bool, seconds: float) -> LLMError:
    if isinstance(e, (httpx.UnsupportedProtocol, httpx.InvalidURL)):
        return _error("invalid_url", label)
    if isinstance(e, httpx.TimeoutException):
        return _error("timeout", label, local=local, seconds=seconds)
    return _error("unreachable", label, local=local)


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


def _parse_reply(content: object) -> dict:
    try:
        out = parse_json(content) if isinstance(content, str) else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        raise _error("bad_output", "")
    return out


class OllamaModel:
    def __init__(self, base_url: str, model: str, num_ctx: int, timeout_s: float, *, label: str = "Ollama"):
        self.base, self.name, self.num_ctx, self.timeout, self.label = base_url.rstrip("/"), model, num_ctx, timeout_s, label

    def complete_json(self, system: str, user: str, schema: dict, *, temperature: float = 0.2) -> dict:
        payload = {
            "model": self.name,
            "stream": False,
            "format": schema,
            "think": False,  # thinking models (gemma4, qwen3) otherwise reason for minutes before any JSON
            "options": {"temperature": temperature, "num_ctx": self.num_ctx, "num_predict": 4096},  # cap so a runaway reply fails fast
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if not valid_url(self.base):
            raise _error("invalid_url", self.label)
        try:
            r = httpx.post(f"{self.base}/api/chat", json=payload, timeout=self.timeout)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise _transport_error(e, self.label, True, self.timeout) from e
        if r.is_error:
            raise _status_error(r, self.label, self.name, True)
        try:
            content = r.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as e:
            raise _error("bad_output", self.label) from e
        return _parse_reply(content)


class OpenAICompatModel:
    def __init__(
        self, base_url: str, model: str, api_key: str | None, timeout_s: float,
        *, provider: str = "custom", label: str = CUSTOM_LABEL, local: bool = False,
    ):
        self.base, self.name, self.key, self.timeout = base_url.rstrip("/"), model, api_key, timeout_s
        self.provider, self.label, self.local = provider, label, local

    def headers(self) -> dict:
        return _headers(self.provider, self.key)

    def _post(self, payload: dict) -> httpx.Response:
        if not valid_url(self.base):
            raise _error("invalid_url", self.label)
        try:
            return httpx.post(f"{self.base}/chat/completions", json=payload, headers=self.headers(), timeout=self.timeout)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise _transport_error(e, self.label, self.local, self.timeout) from e

    def complete_json(self, system: str, user: str, schema: dict, *, temperature: float = 0.2) -> dict:
        payload = {
            "model": self.name,
            "temperature": temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}},
        }
        r = self._post(payload)
        if r.status_code == 400 and not _is_model_missing(r, self.name):  # server may not support json_schema: retry with plain JSON mode
            first = r
            payload["response_format"] = {"type": "json_object"}
            payload["messages"][0]["content"] += "\nReturn only JSON matching this schema: " + json.dumps(schema)
            r = self._post(payload)
            if r.status_code == 400:  # rejected either way: the first answer names the real cause
                r = first
        if r.is_error:
            raise _status_error(r, self.label, self.name, self.local)
        try:
            content = r.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise _error("bad_output", self.label) from e
        return _parse_reply(content)


def _headers(provider: str, key: str | None) -> dict:
    h = {"Authorization": f"Bearer {key}"} if key else {}
    if provider == "openrouter":
        h |= OPENROUTER_HEADERS
    return h


def build_model(
    provider: str, base_url: str | None, model: str, *, timeout_s: float, num_ctx: int = 16384, saved_base: str | None = None,
) -> TextModel:
    """saved_base: the saved settings' base URL (read from settings when None); a custom key goes only there."""
    p, base, local = resolve(provider, base_url)
    if p["id"] == "ollama":
        return OllamaModel(base, model, num_ctx, timeout_s, label=p["label"])
    key = _key_for(p["id"], base, saved_base)
    return OpenAICompatModel(base, model, key, timeout_s, provider=p["id"], label=label_of(p["id"]), local=local)


def get_model(settings: dict | None = None) -> TextModel:
    cfg = (settings or config.get_settings())["llm"]
    return build_model(
        cfg["provider"], cfg["base_url"], cfg["model"], timeout_s=cfg["timeout_s"], num_ctx=cfg["num_ctx"], saved_base=cfg["base_url"],
    )


def _is_free(m: dict) -> bool:
    if str(m.get("id", "")).endswith(":free"):
        return True
    pr = m.get("pricing")
    if not isinstance(pr, dict) or "prompt" not in pr or "completion" not in pr:
        return False
    try:
        return float(pr["prompt"]) == 0 and float(pr["completion"]) == 0
    except (TypeError, ValueError):
        return False


def list_models(provider: str, base_url: str | None, *, timeout_s: float = 10, saved_base: str | None = None) -> list[dict]:
    """[{id, free}] from the provider's model list. Raises LLMError."""
    p, base, local = resolve(provider, base_url)
    label = label_of(p["id"])
    if not valid_url(base):
        raise _error("invalid_url", label)
    if p["id"] == "ollama":
        url, headers = f"{base}/api/tags", {}
    else:
        url, headers = f"{base}/models", _headers(p["id"], _key_for(p["id"], base, saved_base))
    try:
        r = httpx.get(url, headers=headers, timeout=timeout_s)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise _transport_error(e, label, local, timeout_s) from e
    if r.is_error:
        raise _status_error(r, label, "", local)
    try:
        j = r.json()
        rows = j.get("models", []) if p["id"] == "ollama" else j.get("data", [])
        out = []
        for m in rows:
            mid = str(m["name"] if p["id"] == "ollama" else m["id"])
            out.append({"id": mid.removeprefix("models/"), "free": _is_free(m)})  # Gemini lists "models/<id>"
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise _error("bad_output", label) from e
    return out


TEST_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


def test_connection(provider: str, base_url: str | None, model: str, *, num_ctx: int = 16384) -> dict:
    """One tiny real JSON completion. {ok, seconds, error: {code, message} | None}"""
    _, _, local = resolve(provider, base_url)
    m = build_model(provider, base_url, model, timeout_s=TEST_TIMEOUT_S["local" if local else "cloud"], num_ctx=num_ctx)
    t0 = time.monotonic()
    try:
        m.complete_json("You check that a connection works. Answer in JSON.", 'Reply with {"ok": true}.', TEST_SCHEMA, temperature=0)
        err = None
    except LLMError as e:
        err = {"code": e.code, "message": str(e)}
    return {"ok": err is None, "seconds": round(time.monotonic() - t0, 2), "error": err}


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
    raise LLMError(f"Model output stayed invalid after {attempts} attempts: {last}", code="bad_output")


def health(settings: dict | None = None) -> dict:
    cfg = (settings or config.get_settings())["llm"]
    try:
        names = [m["id"] for m in list_models(cfg["provider"], cfg["base_url"], timeout_s=5, saved_base=cfg["base_url"])]
    except LLMError as e:
        return {"ok": False, "models": [], "error": str(e), "model_present": False}
    want = cfg["model"]
    present = want in names or any(n.split(":")[0] == want.split(":")[0] and ":" not in want for n in names)
    if not resolve(cfg["provider"], cfg["base_url"])[2]:
        # Cloud lists can omit aliases (openrouter/free); a wrong name fails later as model_not_found. Local servers
        # list what they can run, so a typo is caught here, before the download and transcription.
        present = bool(want.strip())
    return {"ok": True, "models": names, "error": None, "model_present": present}
