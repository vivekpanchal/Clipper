"""LLM provider presets, per-provider keys, migration and error mapping. HTTP and the keyring are faked."""
import copy
import json

import httpx
import keyring
import pytest
from fastapi.testclient import TestClient
from keyring.errors import NoKeyringError, PasswordDeleteError

from clipper import api, config, llm


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    return tmp_path


@pytest.fixture
def keys(monkeypatch):
    """In-memory keyring: {name: secret}."""
    store: dict[str, str] = {}

    def delete(service, name):
        if name not in store:
            raise PasswordDeleteError(name)
        del store[name]

    monkeypatch.setattr(keyring, "get_password", lambda service, name: store.get(name))
    monkeypatch.setattr(keyring, "set_password", lambda service, name, value: store.__setitem__(name, value))
    monkeypatch.setattr(keyring, "delete_password", delete)
    return store


class FakeHTTP:
    """Records requests and answers from a queue of (status, json) pairs, or raises queued exceptions."""

    def __init__(self, monkeypatch, *answers):
        self.answers, self.calls = list(answers), []
        monkeypatch.setattr(httpx, "post", self.post)
        monkeypatch.setattr(httpx, "get", self.get)

    def _answer(self, method, url, **kw):
        self.calls.append(copy.deepcopy({"method": method, "url": url, **kw}))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        status, body = a
        return httpx.Response(status, json=body, request=httpx.Request(method, url))

    def post(self, url, **kw):
        return self._answer("POST", url, **kw)

    def get(self, url, **kw):
        return self._answer("GET", url, **kw)


def chat(content) -> tuple[int, dict]:
    return 200, {"choices": [{"message": {"content": json.dumps(content) if not isinstance(content, str) else content}}]}


def write_settings(data, llm_cfg: dict) -> None:
    (data / "settings.json").write_text(json.dumps({"llm": llm_cfg}))


@pytest.fixture
def client():
    return TestClient(api.app, base_url="http://127.0.0.1")


# ---------- presets
def test_presets_fill_the_right_urls(client):
    by_id = {p["id"]: p for p in client.get("/api/llm/presets").json()}
    assert list(by_id) == ["ollama", "lmstudio", "openrouter", "openai", "groq", "gemini", "custom"]
    assert by_id["openrouter"]["base_url"] == "https://openrouter.ai/api/v1"
    assert by_id["groq"]["base_url"] == "https://api.groq.com/openai/v1"
    assert by_id["gemini"]["base_url"] == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert by_id["lmstudio"]["base_url"] == "http://localhost:1234/v1" and by_id["lmstudio"]["local"]
    assert by_id["ollama"]["recommended_model"] == "gemma3:12b"
    assert all(set(p) == {"id", "label", "base_url", "local", "needs_key", "key_url", "recommended_model"} for p in by_id.values())


def test_cloud_presets_ignore_a_stored_url_but_custom_uses_it():
    assert llm.resolve("openai", "https://evil.example/v1")[1] == "https://api.openai.com/v1"
    assert llm.resolve("custom", "http://box:8080/v1/") == (llm.get_preset("custom"), "http://box:8080/v1", False)
    assert llm.resolve("custom", "http://127.0.0.1:8080/v1")[2] is True


def test_ollama_default_unchanged(keys, monkeypatch):
    s = config.get_settings()
    assert s["llm"]["provider"] == "ollama" and s["llm"]["base_url"] == "http://localhost:11434" and s["llm"]["model"] == "gemma3:12b"
    m = llm.get_model(s)
    assert isinstance(m, llm.OllamaModel) and (m.base, m.name, m.num_ctx, m.timeout) == ("http://localhost:11434", "gemma3:12b", 16384, 900)
    http = FakeHTTP(monkeypatch, (200, {"message": {"content": '{"a": 1}'}}))
    assert m.complete_json("s", "u", {"type": "object"}) == {"a": 1}
    call = http.calls[0]
    assert call["url"] == "http://localhost:11434/api/chat" and call["json"]["format"] == {"type": "object"} and "headers" not in call


# ---------- keys
def test_keys_are_stored_per_provider_and_survive_switching(client, keys):
    assert client.put("/api/llm/keys/openrouter", json={"key": "or-key"}).json() == {"stored": True}
    assert client.put("/api/llm/keys/groq", json={"key": "gq-key"}).status_code == 200
    client.put("/api/settings", json={"llm": {"provider": "groq"}})
    client.put("/api/settings", json={"llm": {"provider": "openrouter"}})
    st = client.get("/api/llm/keys").json()
    assert st == {"openrouter": True, "openai": False, "groq": True, "gemini": False, "custom": False}
    assert keys == {"llm:openrouter": "or-key", "llm:groq": "gq-key"}
    assert "or-key" not in json.dumps(client.get("/api/settings").json())
    assert client.delete("/api/llm/keys/groq").status_code == 204
    assert client.delete("/api/llm/keys/groq").status_code == 204  # already gone is fine
    assert keys == {"llm:openrouter": "or-key"}
    assert client.put("/api/llm/keys/ollama", json={"key": "x"}).status_code == 400
    assert client.put("/api/llm/keys/nope", json={"key": "x"}).status_code == 400


def test_get_model_reads_the_selected_providers_key(keys):
    keys.update({"llm:groq": "gq", "llm:openai": "oa"})
    m = llm.get_model({"llm": {**config.DEFAULTS["llm"], "provider": "groq", "base_url": "", "model": "x"}})
    assert isinstance(m, llm.OpenAICompatModel) and m.key == "gq" and m.base == "https://api.groq.com/openai/v1"


def test_settings_reject_unknown_provider(client):
    assert client.put("/api/settings", json={"llm": {"provider": "openai_compat"}}).status_code == 400
    assert client.put("/api/settings", json={"llm": {"consented": ["mars"]}}).status_code == 400
    assert client.put("/api/settings", json={"llm": {"provider": "openrouter", "consented": ["openrouter"]}}).status_code == 200


# ---------- migration
@pytest.mark.parametrize("url,want", [
    ("https://openrouter.ai/api/v1", "openrouter"),
    ("https://api.openai.com/v1", "openai"),
    ("https://api.groq.com/openai/v1", "groq"),
    ("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini"),
    ("http://localhost:1234/v1", "custom"),  # a local server used with a key: LM Studio takes none, custom keeps it
    ("http://127.0.0.1:1234/v1", "custom"),
    ("http://localhost:8080/v1", "custom"),
    ("https://my.vllm.example/v1", "custom"),
])
def test_migration_infers_preset_and_moves_legacy_key(data, keys, url, want):
    keys["llm"] = "legacy"
    write_settings(data, {"provider": "openai_compat", "base_url": url, "model": "m"})
    s = config.get_settings()["llm"]
    assert s["provider"] == want and s["consented"] == [want] and s["model"] == "m"
    assert keys == {f"llm:{want}": "legacy"}
    assert json.loads((data / "settings.json").read_text())["llm"]["provider"] == want  # written once
    assert config.get_settings()["llm"] == s and keys == {f"llm:{want}": "legacy"}  # idempotent


def test_migration_keeps_an_existing_slot_key(data, keys):
    keys.update({"llm": "legacy", "llm:openrouter": "newer"})
    write_settings(data, {"provider": "openai_compat", "base_url": "https://openrouter.ai/api/v1", "model": "m"})
    assert config.get_settings()["llm"]["provider"] == "openrouter"
    assert keys == {"llm:openrouter": "newer"}


def test_migration_without_a_keyring_backend(data, monkeypatch):
    def none(*a):
        raise NoKeyringError()

    monkeypatch.setattr(keyring, "get_password", none)
    write_settings(data, {"provider": "openai_compat", "base_url": "https://api.openai.com/v1", "model": "m"})
    assert config.get_settings()["llm"]["provider"] == "openai"
    assert json.loads((data / "settings.json").read_text())["llm"]["provider"] == "openai"


def test_migration_retries_when_the_keyring_fails(data, keys, monkeypatch):
    keys["llm"] = "legacy"
    store = keyring.set_password
    monkeypatch.setattr(keyring, "set_password", lambda *a: (_ for _ in ()).throw(RuntimeError("locked")))
    write_settings(data, {"provider": "openai_compat", "base_url": "https://api.openai.com/v1", "model": "m"})
    assert config.get_settings()["llm"]["provider"] == "openai"
    assert keys == {"llm": "legacy"}
    config.update_settings({"clips": {"count": 5}})  # any write while the key store is still locked
    assert keys == {"llm": "legacy"}
    monkeypatch.setattr(keyring, "set_password", store)  # unlocked later
    s = config.get_settings()
    assert s["llm"]["provider"] == "openai" and s["clips"]["count"] == 5
    assert llm.get_model(s).key == "legacy" and keys == {"llm:openai": "legacy"}
    assert not (data / "legacy_key_pending").exists()


def test_migration_rereads_the_file_inside_the_lock(data, keys, monkeypatch):
    """A write that lands between the unlocked read and the migration is not overwritten."""
    write_settings(data, {"provider": "openai_compat", "base_url": "https://api.openai.com/v1", "model": "m"})
    read = config._read
    calls = []

    def racing_read():
        if not calls:  # first read sees the old file; then another writer saves a new model
            calls.append(1)
            out = read()
            write_settings(data, {"provider": "openai_compat", "base_url": "https://api.openai.com/v1", "model": "newer"})
            return out
        return read()

    monkeypatch.setattr(config, "_read", racing_read)
    assert config.get_settings()["llm"]["model"] == "newer"
    assert json.loads((data / "settings.json").read_text())["llm"]["model"] == "newer"


def test_migration_to_ollama_drops_v1_and_leaves_the_key(data, keys):
    keys["llm"] = "legacy"
    write_settings(data, {"provider": "openai_compat", "base_url": "http://localhost:11434/v1/", "model": "qwen3:8b"})
    s = config.get_settings()["llm"]
    assert (s["provider"], s["base_url"]) == ("ollama", "http://localhost:11434")
    assert keys == {"llm": "legacy"}
    assert llm.get_model(config.get_settings()).base == "http://localhost:11434"


def test_migration_to_lmstudio_without_a_key(data, keys):
    write_settings(data, {"provider": "openai_compat", "base_url": "http://localhost:1234/v1", "model": "m"})
    assert config.get_settings()["llm"]["provider"] == "lmstudio" and keys == {}


def test_ollama_users_are_not_migrated(data, keys):
    keys["llm"] = "legacy"
    write_settings(data, {"provider": "ollama", "model": "qwen3:8b"})
    assert config.get_settings()["llm"]["provider"] == "ollama" and keys == {"llm": "legacy"}


# ---------- errors
@pytest.mark.parametrize("status,code,retriable", [
    (401, "auth", False), (403, "auth", False), (402, "no_credits", False), (429, "rate_limited", True),
    (500, "server_error", True), (503, "server_error", True),
])
def test_status_maps_to_error_code(monkeypatch, keys, status, code, retriable):
    FakeHTTP(monkeypatch, (status, {"error": {"message": "raw provider text"}}))
    m = llm.build_model("openrouter", "", "some/model", timeout_s=15)
    with pytest.raises(llm.LLMError) as e:
        m.complete_json("s", "u", {})
    assert (e.value.code, e.value.retriable) == (code, retriable)
    assert "OpenRouter" in str(e.value) or code == "server_error"
    assert "{" not in str(e.value)


@pytest.mark.parametrize("body,code", [
    ({"error": {"message": "The model `some/model` does not exist"}}, "model_not_found"),
    ({"error": {"message": "models/some/model is not found for API version v1beta"}}, "model_not_found"),
    ({"error": {"message": "No endpoints found for some/model."}}, "model_not_found"),
    ({}, "bad_url"),
    ({"detail": "Not Found"}, "bad_url"),
])
def test_404_is_model_not_found_only_when_it_names_the_model(monkeypatch, keys, body, code):
    FakeHTTP(monkeypatch, (404, body))
    with pytest.raises(llm.LLMError) as e:
        llm.build_model("openrouter", "", "some/model", timeout_s=15).complete_json("s", "u", {})
    assert e.value.code == code and code in llm.FATAL_CODES and not e.value.retriable
    if code == "bad_url":
        assert str(e.value) == "OpenRouter did not recognise this address. Check the server URL."


def test_model_list_404_is_a_bad_url_not_a_missing_model(monkeypatch, keys):
    FakeHTTP(monkeypatch, (404, {"detail": "Not Found"}))
    with pytest.raises(llm.LLMError) as e:
        llm.list_models("custom", "http://box:8080", saved_base="http://box:8080")
    assert e.value.code == "bad_url" and str(e.value) == "Your server did not recognise this address. Check the server URL."


@pytest.mark.parametrize("url", ["", "   ", "box:8080", "ftp://box/v1", "http://"])
def test_invalid_custom_url_asks_for_a_valid_one(monkeypatch, keys, url):
    http = FakeHTTP(monkeypatch)
    want = "Enter a valid server URL (for example http://localhost:8080/v1)."
    with pytest.raises(llm.LLMError) as e:
        llm.list_models("custom", url, saved_base=url)
    assert (e.value.code, str(e.value)) == ("invalid_url", want)
    r = llm.test_connection("custom", url, "m")
    assert r["error"] == {"code": "invalid_url", "message": want} and http.calls == []


def test_custom_error_copy_reads_naturally(monkeypatch, keys):
    FakeHTTP(monkeypatch, (401, {}), (402, {}), httpx.ConnectError("x"), httpx.ConnectError("x"))
    remote = llm.build_model("custom", "https://box.example/v1", "m", timeout_s=15, saved_base="")
    local = llm.build_model("custom", "http://localhost:8080/v1", "m", timeout_s=15, saved_base="")
    msgs = []
    for m in (remote, remote, remote, local):
        with pytest.raises(llm.LLMError) as e:
            m.complete_json("s", "u", {})
        msgs.append(str(e.value))
    assert msgs == [
        "Your server rejected the key. Check it, or create a new one.",
        "Your server account has no credit. Add credit or pick a free model.",
        "Cannot reach your server. Check your internet connection.",
        "Cannot reach your server. Make sure it is open and running.",
    ]


def test_non_json_error_body_is_not_passed_through(monkeypatch, keys):
    def html(url, **kw):
        return httpx.Response(400, text="<html><body>Bad gateway thing</body></html>", request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", html)
    with pytest.raises(llm.LLMError) as e:
        llm.build_model("openai", "", "gpt", timeout_s=15).complete_json("s", "u", {})
    assert (e.value.code, str(e.value)) == ("bad_request", "OpenAI refused the request.")


def test_error_copy_matches_spec(monkeypatch, keys):
    FakeHTTP(monkeypatch, (404, {"error": {"message": "The model `llama-x` does not exist or you do not have access to it."}}), httpx.ConnectError("x"), httpx.ReadTimeout("x"), httpx.ConnectError("x"), httpx.ReadTimeout("x"))
    cloud = llm.build_model("groq", "", "llama-x", timeout_s=15)
    local = llm.build_model("lmstudio", "", "qwen", timeout_s=60)
    msgs = []
    for m in (cloud, cloud, cloud, local, local):
        with pytest.raises(llm.LLMError) as e:
            m.complete_json("s", "u", {})
        msgs.append(str(e.value))
    assert msgs == [
        'Groq does not offer "llama-x". Pick another model.',
        "Cannot reach Groq. Check your internet connection.",
        "No answer within 15 seconds. Try again or pick a smaller model.",
        "Cannot reach LM Studio. Make sure it is open and running.",
        "The model is still loading or too slow. Try again in a minute.",
    ]


def test_bad_output_is_retriable_and_plain(monkeypatch, keys):
    FakeHTTP(monkeypatch, chat("not json at all"))
    with pytest.raises(llm.LLMError) as e:
        llm.build_model("openai", "", "gpt", timeout_s=15).complete_json("s", "u", {})
    assert e.value.code == "bad_output" and e.value.retriable


# ---------- requests
def test_openrouter_headers_only_for_openrouter(monkeypatch, keys):
    keys.update({"llm:openrouter": "k1", "llm:openai": "k2"})
    http = FakeHTTP(monkeypatch, chat({"ok": True}), chat({"ok": True}), chat({"ok": True}))
    for p in ("openrouter", "openai", "custom"):
        llm.build_model(p, "http://box/v1", "m", timeout_s=15).complete_json("s", "u", {})
    h_or, h_oa, h_custom = (c["headers"] for c in http.calls)
    assert h_or == {"Authorization": "Bearer k1", "HTTP-Referer": "https://github.com/vivekpanchal/Clipper", "X-Title": "Clipper"}
    assert h_oa == {"Authorization": "Bearer k2"} and h_custom == {}
    assert http.calls[0]["url"] == "https://openrouter.ai/api/v1/chat/completions"


def test_json_schema_falls_back_to_json_object(monkeypatch, keys):
    http = FakeHTTP(monkeypatch, (400, {"error": {"message": "response_format json_schema is not supported"}}), chat({"clips": []}))
    out = llm.build_model("groq", "", "llama-3.3-70b-versatile", timeout_s=15).complete_json("sys", "u", {"type": "object"})
    assert out == {"clips": []}
    assert [c["json"]["response_format"]["type"] for c in http.calls] == ["json_schema", "json_object"]
    assert "Return only JSON" in http.calls[1]["json"]["messages"][0]["content"]


def test_schema_rejection_mentioning_the_model_still_falls_back(monkeypatch, keys):
    FakeHTTP(monkeypatch, (400, {"error": {"message": "This model does not support response_format json_schema"}}), chat({"a": 1}))
    assert llm.build_model("openai", "", "gpt", timeout_s=15).complete_json("s", "u", {}) == {"a": 1}


def test_unknown_model_400_is_not_hidden_by_the_retry(monkeypatch, keys):
    http = FakeHTTP(monkeypatch, (400, {"error": {"message": "nope/model is not a valid model ID"}}))
    with pytest.raises(llm.LLMError) as e:
        llm.build_model("openrouter", "", "nope/model", timeout_s=15).complete_json("s", "u", {})
    assert e.value.code == "model_not_found" and len(http.calls) == 1


def test_when_both_formats_fail_the_first_cause_is_reported(monkeypatch, keys):
    FakeHTTP(monkeypatch, (400, {"error": {"message": "context too long"}}), (400, {"error": {"message": "json_object unsupported"}}))
    with pytest.raises(llm.LLMError) as e:
        llm.build_model("openai", "", "gpt", timeout_s=15).complete_json("s", "u", {})
    assert e.value.code == "bad_request" and "context too long" in str(e.value)


def test_retry_failing_with_auth_reports_auth(monkeypatch, keys):
    FakeHTTP(monkeypatch, (400, {"error": {"message": "bad format"}}), (401, {}))
    with pytest.raises(llm.LLMError) as e:
        llm.build_model("openai", "", "gpt", timeout_s=15).complete_json("s", "u", {})
    assert e.value.code == "auth"


# ---------- routes
def test_models_route_lists_with_free_flag_and_stored_key(client, monkeypatch, keys):
    keys["llm:openrouter"] = "k"
    http = FakeHTTP(monkeypatch, (200, {"data": [
        {"id": "openrouter/free", "pricing": {"prompt": "0", "completion": "0"}},
        {"id": "meta/llama:free"},
        {"id": "openai/gpt", "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
    ]}))
    r = client.get("/api/llm/models", params={"provider": "openrouter", "base_url": "https://evil.example"}).json()
    assert r == {"models": [{"id": "openrouter/free", "free": True}, {"id": "meta/llama:free", "free": True}, {"id": "openai/gpt", "free": False}], "error": None}
    assert http.calls[0]["url"] == "https://openrouter.ai/api/v1/models" and http.calls[0]["headers"]["Authorization"] == "Bearer k"


def test_models_route_reports_errors_and_strips_gemini_prefix(client, monkeypatch, keys):
    FakeHTTP(monkeypatch, (401, {"error": {"message": "bad key"}}), (200, {"data": [{"id": "models/gemini-3.8-flash"}]}))
    r = client.get("/api/llm/models", params={"provider": "groq"}).json()
    assert r["models"] == [] and r["error"] == {"code": "auth", "message": "Groq rejected the key. Check it, or create a new one."}
    assert client.get("/api/llm/models", params={"provider": "gemini"}).json()["models"] == [{"id": "gemini-3.8-flash", "free": False}]
    assert client.get("/api/llm/models", params={"provider": "x"}).status_code == 400


def test_models_route_blocks_cross_site_pages(client, keys):
    r = client.get("/api/llm/models", params={"provider": "custom", "base_url": "https://evil.example"}, headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403


def test_models_route_ollama(client, monkeypatch, keys):
    http = FakeHTTP(monkeypatch, (200, {"models": [{"name": "gemma3:12b"}]}))
    r = client.get("/api/llm/models", params={"provider": "ollama", "base_url": "http://localhost:11434"}).json()
    assert r == {"models": [{"id": "gemma3:12b", "free": False}], "error": None}
    assert http.calls[0]["url"] == "http://localhost:11434/api/tags"


def test_test_route_success_and_timeouts(client, monkeypatch, keys):
    http = FakeHTTP(monkeypatch, chat({"ok": True}), httpx.ReadTimeout("x"), (200, {"message": {"content": '{"ok": true}'}}))
    r = client.post("/api/llm/test", json={"provider": "openai", "base_url": "", "model": "gpt-4.1-mini"}).json()
    assert r["ok"] is True and r["error"] is None and r["seconds"] >= 0
    assert http.calls[0]["timeout"] == 15
    r = client.post("/api/llm/test", json={"provider": "groq", "model": "m"}).json()
    assert r["ok"] is False and r["error"]["code"] == "timeout"
    r = client.post("/api/llm/test", json={"provider": "ollama", "base_url": "http://localhost:11434", "model": "gemma3:12b"}).json()
    assert r["ok"] is True and http.calls[2]["timeout"] == 60


def test_health_uses_the_providers_key(client, monkeypatch, keys):
    keys["llm:groq"] = "gq"
    client.put("/api/settings", json={"llm": {"provider": "groq", "model": "llama-3.3-70b-versatile", "consented": ["groq"]}})
    http = FakeHTTP(monkeypatch, (200, {"data": [{"id": "llama-3.3-70b-versatile"}]}))
    h = llm.health()
    assert h["ok"] and h["model_present"] and http.calls[0]["headers"] == {"Authorization": "Bearer gq"}


def test_highlight_detection_completes_via_json_object_and_stops_on_a_bad_key(monkeypatch, keys):
    from clipper import highlights

    sents = [{"id": i, "s": i * 4.0, "e": i * 4.0 + 3.5, "text": f"Sentence {i}."} for i in range(40)]
    cfg = {"min_s": 30, "target_s": 45, "max_s": 75, "count": 2}
    clip = {"clips": [{"first": 2, "last": 12, "hook": 3, "title": "t", "category": "insight", "why": "w"}]}
    reject = (400, {"error": {"message": "json_schema is not supported for this request"}})
    FakeHTTP(monkeypatch, reject, chat(clip))
    found = highlights.propose(llm.build_model("groq", "", "m", timeout_s=15), sents, [], 160.0, cfg)
    assert len(found) == 1
    FakeHTTP(monkeypatch, (401, {}))
    with pytest.raises(llm.LLMError) as e:
        highlights.propose(llm.build_model("groq", "", "m", timeout_s=15), sents, [], 160.0, cfg)
    assert e.value.code == "auth"


# ---------- review fixes
def test_custom_key_goes_only_to_the_saved_url(client, monkeypatch, keys):
    keys["llm:custom"] = "ck"
    client.put("/api/settings", json={"llm": {"provider": "custom", "base_url": "https://box.example/v1/", "consented": ["custom"]}})
    http = FakeHTTP(monkeypatch, (200, {"data": []}), (200, {"data": []}), chat({"ok": True}), chat({"ok": True}))
    client.get("/api/llm/models", params={"provider": "custom", "base_url": "https://BOX.example/v1"})
    client.get("/api/llm/models", params={"provider": "custom", "base_url": "https://evil.example/v1"})
    client.post("/api/llm/test", json={"provider": "custom", "base_url": "https://evil.example/v1", "model": "m"})
    client.post("/api/llm/test", json={"provider": "custom", "base_url": "https://box.example/v1", "model": "m"})
    assert [c["headers"].get("Authorization") for c in http.calls] == ["Bearer ck", None, None, "Bearer ck"]
    assert llm.get_model().key == "ck"


@pytest.mark.parametrize("headers,status", [
    ({}, 200),
    ({"sec-fetch-site": "same-origin"}, 200),
    ({"sec-fetch-site": "cross-site", "origin": "http://localhost:5173"}, 403),
    ({"origin": "http://localhost:5173"}, 200),
    ({"referer": "http://127.0.0.1:8765/settings"}, 200),
    ({"origin": "https://evil.example"}, 403),
    ({"referer": "https://evil.example/page"}, 403),
    ({"origin": "null"}, 403),
])
def test_model_list_without_sec_fetch_site_checks_origin_and_referer(client, monkeypatch, keys, headers, status):
    FakeHTTP(monkeypatch, (200, {"data": []}))
    r = client.get("/api/llm/models", params={"provider": "custom", "base_url": "http://box/v1"}, headers=headers)
    assert r.status_code == status


def test_test_route_blocks_cross_site_pages(client, keys):
    r = client.post("/api/llm/test", json={"provider": "custom", "base_url": "https://evil.example", "model": "m"},
                    headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403


def test_whitespace_key_is_rejected(client, keys):
    assert client.put("/api/llm/keys/groq", json={"key": "   \n"}).status_code == 422
    assert keys == {}


@pytest.mark.parametrize("provider,base,listed,present", [
    ("lmstudio", "http://localhost:1234/v1", ["qwen3-8b"], False),  # typo caught before download and ASR
    ("lmstudio", "http://localhost:1234/v1", ["qwen3-8"], True),
    ("custom", "http://127.0.0.1:8080/v1", ["other"], False),
    ("custom", "https://box.example/v1", ["other"], True),  # remote custom: like a cloud preset
    ("openrouter", "", ["other"], True),
])
def test_health_checks_the_model_name_on_local_servers(monkeypatch, keys, provider, base, listed, present):
    FakeHTTP(monkeypatch, (200, {"data": [{"id": n} for n in listed]}))
    h = llm.health({"llm": {**config.DEFAULTS["llm"], "provider": provider, "base_url": base, "model": "qwen3-8"}})
    assert h["ok"] and h["model_present"] is present


def test_preflight_advice_names_the_right_app(monkeypatch, keys):
    from clipper import pipeline

    config.update_settings({"llm": {"provider": "lmstudio", "base_url": "http://localhost:1234/v1", "model": "qwen3-8"}})
    FakeHTTP(monkeypatch, (200, {"data": [{"id": "qwen3-8b"}]}))
    with pytest.raises(pipeline.StageError) as e:
        pipeline.preflight()
    assert "ollama pull" not in str(e.value) and "LM Studio" in str(e.value)
