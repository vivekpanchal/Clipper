"""Publishing through Postiz. HTTP and the keyring are faked; the database and files are real (in tmp_path)."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import keyring
import pytest
from fastapi.testclient import TestClient
from keyring.errors import PasswordDeleteError

from clipper import api, config, db, pipeline, publish

BASE = "http://localhost:4007/api/public/v1"
KEY = "secret-postiz-key"
UNKNOWN = "Clipper couldn't confirm this post. Check Postiz before posting again."
CHANNELS = [
    {"id": "yt1", "name": "My Channel", "identifier": "youtube", "disabled": False, "picture": "", "profile": "me"},
    {"id": "tt1", "name": "tok", "identifier": "tiktok", "disabled": False},
    {"id": "ig1", "name": "gram", "identifier": "instagram-standalone", "disabled": False},
    {"id": "fb1", "name": "Page", "identifier": "facebook", "disabled": False},
    {"id": "x1", "name": "xx", "identifier": "x", "disabled": False},
    {"id": "off", "name": "old", "identifier": "youtube", "disabled": True},
]


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(publish, "POLL_S", 0)
    db.init()
    return tmp_path


@pytest.fixture
def keys(monkeypatch):
    store: dict[str, str] = {}

    def delete(service, name):
        if name not in store:
            raise PasswordDeleteError(name)
        del store[name]

    monkeypatch.setattr(keyring, "get_password", lambda service, name: store.get(name))
    monkeypatch.setattr(keyring, "set_password", lambda service, name, value: store.__setitem__(name, value))
    monkeypatch.setattr(keyring, "delete_password", delete)
    return store


class Postiz:
    """A fake Postiz: routes by path, records calls. `answers[path]` is a list of (status, json) or exceptions."""

    def __init__(self, monkeypatch, **answers):
        self.calls: list[dict] = []
        self.answers = {"/integrations": [(200, CHANNELS)], "/upload": [(200, {"id": "m1", "path": "https://u/m1.mp4", "status": "ready"})],
                        "/posts": [(200, [{"postId": "p-yt", "integration": "yt1"}, {"postId": "p-tt", "integration": "tt1"},
                                          {"postId": "p-ig", "integration": "ig1"}, {"postId": "p-fb", "integration": "fb1"}])]}
        self.answers.update({k.replace("_", "/"): v for k, v in answers.items()})
        monkeypatch.setattr(httpx, "post", lambda url, **kw: self._answer("POST", url, **kw))
        monkeypatch.setattr(httpx, "get", lambda url, **kw: self._answer("GET", url, **kw))

    def _answer(self, method, url, **kw):
        path = "/" + url.split("/public/v1/", 1)[1] if "/public/v1/" in url else url
        key = "/media" if path.startswith("/media/") else path
        call = {"method": method, "url": url, "path": path, "headers": kw.get("headers"), "json": kw.get("json"),
                "timeout": kw.get("timeout"), "trust_env": kw.get("trust_env")}
        if "files" in kw:
            call["file_field"] = list(kw["files"])
        self.calls.append(call)
        queue = self.answers[key]
        a = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(a, Exception):
            raise a
        status, body = a
        return httpx.Response(status, json=body, request=httpx.Request(method, url))

    def paths(self, method=None):
        return [c["path"] for c in self.calls if method in (None, c["method"])]


def setup_postiz(keys, *, consent=True):
    publish.save_key(KEY, BASE)
    config.update_settings({"publish": {"consented": consent}})


def make_clip(tmp_path, *, rendered=True) -> tuple[str, str]:
    pid = db.create_project(url="https://x.test/v", path=None, attested=True)
    db.replace_candidates(pid, [{"start_s": 1, "end_s": 40, "title": "A title", "reels_caption": "cap", "hashtags": ["#a"], "final_score": .8}])
    cid = db.query("SELECT id FROM candidates WHERE project_id=?", (pid,))[0]["id"]
    out = tmp_path / "clip.mp4"
    out.write_bytes(b"mp4")
    db.execute("INSERT INTO renders(id,candidate_id,status,path,start_s,end_s,created_at) VALUES ('r1',?,?,?,1,40,?)",
               (cid, "done" if rendered else "failed", str(out), db.now()))
    return cid, "r1"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(pipeline, "enqueue", lambda *a: None)
    monkeypatch.setattr(pipeline, "enqueue_publish", publish.run_batch)  # run the job inline
    return TestClient(api.app, base_url="http://127.0.0.1")


def body(channels, **kw):
    b = {"render_id": "r1", "channels": channels, "when": {"type": "now"},
         "texts": {"youtube": {"title": "A title", "description": "desc #a"}, "tiktok": {"caption": "tt cap"},
                   "instagram": {"caption": "ig cap"}, "facebook": {"caption": "fb cap"}}}
    return b | kw


def rows(cid):
    return {r["channel_id"]: r for r in db.query("SELECT * FROM publishes WHERE candidate_id=?", (cid,))}


# ---------- addresses, key, defaults
@pytest.mark.parametrize("raw, want", [
    ("http://localhost:4007", BASE),
    ("localhost:4007/", BASE),
    ("https://Postiz.Example.com/some/page?x=1", "https://postiz.example.com/api/public/v1"),
    ("https://postiz.example.com/api/public/v1", "https://postiz.example.com/api/public/v1"),
])
def test_self_hosted_address_keeps_host_and_appends_api_path(raw, want):
    assert publish.normalize_self_url(raw) == want


def test_defaults_are_self_hosted_docker_and_never_public():
    pub = config.get_settings()["publish"]
    assert pub["mode"] == "self" and publish.effective_url(pub) == BASE
    assert pub["defaults"] == {"youtube": {"visibility": "private", "made_for_kids": False},
                               "tiktok": {"privacy": "SELF_ONLY", "method": "UPLOAD"}, "instagram": {"post_type": "post"}}
    assert pub["last_channels"] == [] and pub["consented"] is False
    assert publish.effective_url(pub | {"mode": "cloud"}) == publish.CLOUD_URL


def test_key_is_never_in_settings_or_responses(client, keys, data, monkeypatch):
    monkeypatch.setattr(api.llm, "health", lambda s=None: {"ok": True, "models": [], "error": None, "model_present": True})
    monkeypatch.setattr(api.render, "pick_encoder", lambda: "libx264")
    assert client.put("/api/publish/key", json={"key": KEY, "base_url": BASE}).json() == {"stored": True}
    config.update_settings({"publish": {"consented": True}})
    assert client.get("/api/publish/key").json() == {"saved": True, "base_url": BASE}
    for r in (client.get("/api/health"), client.get("/api/settings"), client.get("/api/publish/key")):
        assert KEY not in r.text
    assert KEY not in (data / "settings.json").read_text()
    assert client.get("/api/health").json()["publish"] == {"ready": True}
    assert client.delete("/api/publish/key").status_code == 204
    assert client.get("/api/health").json()["publish"] == {"ready": False}


def test_key_goes_only_to_the_address_it_was_saved_for(client, keys, monkeypatch):
    setup_postiz(keys)
    fake = Postiz(monkeypatch)
    r = client.post("/api/publish/test", json={"base_url": "https://evil.example/api/public/v1"}).json()
    assert r["ok"] is False and r["error"]["code"] == "key_elsewhere" and fake.calls == []
    assert r["error"]["message"] == "Your saved key is for localhost:4007. Save a key for this address."
    r = client.post("/api/publish/test", json={"base_url": BASE}).json()
    assert r["ok"] and fake.calls[0]["headers"] == {"Authorization": KEY}  # no "Bearer"


def test_test_lists_channels_with_platform_name_and_support(client, keys, monkeypatch):
    setup_postiz(keys)
    Postiz(monkeypatch)
    r = client.post("/api/publish/test", json={"base_url": BASE}).json()
    by = {c["id"]: c for c in r["channels"]}
    assert r["error"] is None and len(by) == 6
    assert by["yt1"] == {"id": "yt1", "provider": "youtube", "name": "My Channel", "profile": "me", "disabled": False, "supported": True}
    assert by["ig1"]["supported"] and not by["x1"]["supported"] and by["off"]["disabled"]


@pytest.mark.parametrize("answer, code", [
    ((401, {"msg": "no"}), "auth"),
    ((429, {}), "rate_limited"),
    ((404, {}), "bad_url"),
    ((502, {}), "server_error"),
    (httpx.ConnectError("refused"), "unreachable"),
    (httpx.ReadTimeout("slow"), "timeout"),
])
def test_test_maps_errors_to_plain_copy(client, keys, monkeypatch, answer, code):
    setup_postiz(keys)
    Postiz(monkeypatch, _integrations=[answer])
    r = client.post("/api/publish/test", json={"base_url": BASE}).json()
    assert r["ok"] is False and r["error"]["code"] == code
    assert r["error"]["message"] == publish.message(code, BASE)
    assert KEY not in json.dumps(r)


def test_bad_address_is_not_a_web_address(client, keys):
    r = client.post("/api/publish/test", json={"base_url": "not a url"}).json()
    assert r["error"] == {"code": "invalid_url", "message": "That isn't a web address. Example: https://postiz.example.com"}
    assert client.put("/api/settings", json={"publish": {"base_url": "::::"}}).status_code == 400


def test_settings_validate_publish_values(client):
    assert client.put("/api/settings", json={"publish": {"mode": "other"}}).status_code == 400
    assert client.put("/api/settings", json={"publish": {"defaults": {"tiktok": {"privacy": "EVERYONE"}}}}).status_code == 400
    assert client.put("/api/settings", json={"publish": {"defaults": {"youtube": {"made_for_kids": "no"}}}}).status_code == 400
    out = client.put("/api/settings", json={"publish": {"base_url": "https://p.example.com/x", "defaults": {"youtube": {"visibility": "unlisted"}}}})
    assert out.json()["publish"]["base_url"] == "https://p.example.com/api/public/v1"
    assert out.json()["publish"]["defaults"]["youtube"] == {"visibility": "unlisted", "made_for_kids": False}


def test_cross_site_pages_cannot_test_list_or_publish(client, keys):
    h = {"sec-fetch-site": "cross-site"}
    assert client.post("/api/publish/test", json={"base_url": BASE}, headers=h).status_code == 403
    assert client.get("/api/publish/channels", headers=h).status_code == 403
    assert client.post("/api/candidates/x/publish", json=body(["yt1"]), headers=h).status_code == 403


# ---------- payload
def test_payload_settings_per_provider():
    texts = body([])["texts"]
    opts = config.DEFAULTS["publish"]["defaults"]
    yt, content, vis = publish.channel_settings("youtube", texts, opts)
    assert yt == {"__type": "youtube", "title": "A title", "type": "private", "selfDeclaredMadeForKids": "no"}
    assert (content, vis) == ("desc #a", "private")
    tt, content, vis = publish.channel_settings("tiktok", texts, opts)
    assert tt["__type"] == "tiktok" and tt["privacy_level"] == "SELF_ONLY" and tt["content_posting_method"] == "UPLOAD"
    assert {tt[k] for k in ("duet", "stitch", "autoAddMusic")} == {"no"} and (content, vis) == ("tt cap", "only me")
    assert publish.channel_settings("instagram", texts, opts)[0] == {"__type": "instagram", "post_type": "post"}
    assert publish.channel_settings("instagram-standalone", texts, opts)[:2] == ({"__type": "instagram-standalone", "post_type": "post"}, "ig cap")
    assert publish.channel_settings("facebook", texts, opts)[:2] == ({"__type": "facebook", "post_type": "post"}, "fb cap")
    yt, _, vis = publish.channel_settings("youtube", texts, {"youtube": {"visibility": "public", "made_for_kids": True}})
    assert yt["type"] == "public" and yt["selfDeclaredMadeForKids"] == "yes" and vis == "public"


def test_schedule_converts_local_time_to_utc():
    now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    assert publish.to_utc("2026-12-22T17:30:00+05:30", now) == "2026-12-22T12:00:00.000Z"
    assert publish.to_utc("2026-12-22T10:10:00Z", now) == "2026-12-22T10:10:00.000Z"
    for bad in ("2026-12-22T10:02:00Z", "2026-12-22T09:00:00Z", "2026-12-22T12:00:00"):
        with pytest.raises(ValueError):
            publish.to_utc(bad, now)


# ---------- the job
def test_three_channels_one_upload_one_post(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    fake = Postiz(monkeypatch)
    r = client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1", "fb1"]))
    assert r.status_code == 202 and len(r.json()["publish_ids"]) == 3
    assert fake.paths("POST").count("/upload") == 1 and fake.paths("POST").count("/posts") == 1
    up = next(c for c in fake.calls if c["path"] == "/upload")
    assert up["file_field"] == ["file"] and up["headers"] == {"Authorization": KEY}
    post = next(c for c in fake.calls if c["path"] == "/posts")["json"]
    assert post["type"] == "now" and post["shortLink"] is False and post["tags"] == [] and post["date"].endswith("Z")
    assert [p["integration"]["id"] for p in post["posts"]] == ["yt1", "tt1", "fb1"]
    assert all(p["value"][0]["image"] == [{"id": "m1", "path": "https://u/m1.mp4"}] for p in post["posts"])
    assert [p["settings"]["__type"] for p in post["posts"]] == ["youtube", "tiktok", "facebook"]
    got = rows(cid)
    assert (got["yt1"]["status"], got["yt1"]["visibility"], got["yt1"]["post_id"]) == ("posted", "private", "p-yt")
    assert got["tt1"]["status"] == "inbox" and got["fb1"]["status"] == "posted"
    assert config.get_settings()["publish"]["last_channels"] == ["yt1", "tt1", "fb1"]
    view = client.get(f"/api/projects/{db.one('SELECT project_id FROM candidates WHERE id=?', (cid,))['project_id']}").json()
    pubs = {p["channel_id"]: p for p in view["candidates"][0]["publishes"]}
    assert set(pubs) == {"yt1", "tt1", "fb1"} and pubs["yt1"]["channel_name"] == "My Channel" and pubs["yt1"]["error"] is None
    assert KEY not in json.dumps(view)


def test_upload_waits_until_processing_is_ready(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    fake = Postiz(monkeypatch, _upload=[(200, {"id": "m1", "path": "https://u/m1.mp4", "status": "processing"})],
                  _media=[(200, {"id": "m1", "path": "https://u/m1.mp4", "status": "processing"}),
                          (200, {"id": "m1", "path": "https://u/m1.mp4", "status": "ready"})])
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"])).status_code == 202
    assert fake.paths().count("/media/m1/status") == 2 and fake.paths()[-1] == "/posts"
    assert rows(cid)["yt1"]["status"] == "posted"


def test_one_channel_failing_keeps_the_others(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    Postiz(monkeypatch, _posts=[(200, [{"postId": "p-yt", "integration": "yt1"}])])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "ig1"]))
    got = rows(cid)
    assert got["yt1"]["status"] == "posted"
    err = json.loads(got["ig1"]["error"])
    # Postiz answered 2xx without this channel: the post may exist, so it is unknown (no plain Retry), not failed
    assert got["ig1"]["status"] == "unknown" and err == {"code": "unknown", "message": UNKNOWN}


def test_refused_post_is_attributed_to_postiz_not_a_platform(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    Postiz(monkeypatch, _posts=[(400, {"message": "Instagram: caption too long"})])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "ig1"]))
    for r in rows(cid).values():
        assert r["status"] == "failed"
        assert json.loads(r["error"]) == {"code": "rejected", "message": "Postiz rejected the post: Instagram: caption too long"}


def test_rate_limit_fails_once_without_retrying(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    fake = Postiz(monkeypatch, _posts=[(429, {})])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1"]))
    assert fake.paths("POST").count("/posts") == 1
    for r in rows(cid).values():
        assert r["status"] == "failed" and json.loads(r["error"]) == {"code": "rate_limited", "message": "Postiz post limit reached. Try again later."}


def test_key_rejected_during_upload_fails_every_channel(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    Postiz(monkeypatch, _upload=[(401, {})])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1"]))
    assert {json.loads(r["error"])["code"] for r in rows(cid).values()} == {"auth"}


def test_upload_failure_then_retry_posts(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    fake = Postiz(monkeypatch, _upload=[httpx.WriteError("broken pipe"), (200, {"id": "m1", "path": "https://u/m1.mp4", "status": "ready"})])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    row = rows(cid)["yt1"]
    assert row["status"] == "failed" and json.loads(row["error"])["code"] == "upload_failed"
    assert client.post(f"/api/publishes/{row['id']}/retry").status_code == 202
    assert rows(cid)["yt1"]["status"] == "posted" and fake.paths("POST").count("/upload") == 2
    assert client.post(f"/api/publishes/{row['id']}/retry").status_code == 409  # only failed rows


def test_scheduled_publish_sends_utc_and_shows_scheduled(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    fake = Postiz(monkeypatch)
    at = (datetime.now(timezone(timedelta(hours=5, minutes=30))) + timedelta(hours=2)).replace(microsecond=0)
    r = client.post(f"/api/candidates/{cid}/publish", json=body(["tt1"], when={"type": "schedule", "at": at.isoformat()}))
    assert r.status_code == 202
    post = next(c for c in fake.calls if c["path"] == "/posts")["json"]
    want = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert post["type"] == "schedule" and post["date"] == want
    assert rows(cid)["tt1"]["status"] == "scheduled" and rows(cid)["tt1"]["scheduled_at"] == want
    soon = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    r = client.post(f"/api/candidates/{cid}/publish", json=body(["tt1"], when={"type": "schedule", "at": soon}))
    assert r.status_code == 400 and r.json()["detail"] == "Pick a time at least 5 minutes from now."


def test_publish_route_guards(client, keys, monkeypatch, data):
    cid, _ = make_clip(data, rendered=False)
    Postiz(monkeypatch)
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"])).status_code == 409  # no finished render
    db.update("renders", "r1", status="done")
    r = client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    assert r.status_code == 400 and r.json()["detail"] == "Add your Postiz API key in Settings to publish."
    setup_postiz(keys)
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["off"])).status_code == 400  # disabled in Postiz
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["x1"])).status_code == 400  # not supported
    yt_long = body(["yt1"])
    yt_long["texts"]["youtube"]["title"] = "क" * 101  # Devanagari: counted in code points
    assert client.post(f"/api/candidates/{cid}/publish", json=yt_long).status_code == 400
    yt_long["texts"]["youtube"]["title"] = "क" * 100
    assert client.post(f"/api/candidates/{cid}/publish", json=yt_long).status_code == 202


def test_reposting_the_same_channel_is_allowed_and_view_shows_latest(client, keys, monkeypatch, data):
    setup_postiz(keys)
    cid, _ = make_clip(data)
    Postiz(monkeypatch, _posts=[(429, {}), (200, [{"postId": "p2", "integration": "yt1"}])])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    latest = publish.latest_per_channel(cid)
    assert len(latest) == 1 and latest[0]["status"] == "posted"


# ---------- database
def test_migration_keeps_an_existing_v1_library(data):
    (data / "library.db").unlink()
    for f in data.glob("library.db-*"):
        f.unlink()
    conn = sqlite3.connect(data / "library.db")
    conn.executescript(db.MIGRATIONS[0])
    conn.execute("PRAGMA user_version=1")
    conn.execute("INSERT INTO projects(id,title,attested,status,created_at,updated_at) VALUES ('p1','Old',1,'ready','t','t')")
    conn.execute("INSERT INTO candidates(id,project_id,start_s,end_s,title,state) VALUES ('c1','p1',1,40,'Clip','accepted')")
    conn.execute("INSERT INTO renders(id,candidate_id,status,path) VALUES ('r1','c1','done','x.mp4')")
    conn.commit()
    conn.close()
    db.init()
    assert db.one("PRAGMA user_version")["user_version"] == len(db.MIGRATIONS)
    assert db.one("SELECT title,status FROM projects WHERE id='p1'") == {"title": "Old", "status": "ready"}
    assert db.one("SELECT title,state FROM candidates WHERE id='c1'") == {"title": "Clip", "state": "accepted"}
    assert db.one("SELECT status FROM renders WHERE id='r1'")["status"] == "done"
    assert db.query("SELECT * FROM publishes") == []


def test_rows_left_sending_are_marked_interrupted_on_startup(data):
    cid, _ = make_clip(data)
    _, (before,) = publish.create_batch(cid, "r1", [{"id": "yt1", "name": "n", "provider": "youtube"}], {}, {}, "now", None, BASE)
    _, (after,) = publish.create_batch(cid, "r1", [{"id": "tt1", "name": "t", "provider": "tiktok"}], {}, {}, "now", None, BASE)
    db.update("publishes", after, phase="posting")  # the job had sent POST /posts when Clipper closed
    pipeline.recover()
    r = db.one("SELECT status,error FROM publishes WHERE id=?", (before,))
    assert r["status"] == "failed"
    assert json.loads(r["error"]) == {"code": "interrupted", "message": "Clipper closed before this finished. Check Postiz before retrying."}
    r = db.one("SELECT status,error FROM publishes WHERE id=?", (after,))
    assert r["status"] == "unknown" and json.loads(r["error"]) == {"code": "unknown", "message": UNKNOWN}


# ---------- review fixes: never offer a one-click repost when a post may exist
def ready_clip(keys, data):
    setup_postiz(keys)
    return make_clip(data)[0]


@pytest.mark.parametrize("answer", [httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("dropped"), (502, {}), (408, {}), (200, {"weird": 1})])
def test_lost_answer_to_post_is_unknown_and_not_retryable(client, keys, monkeypatch, data, answer):
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch, _posts=[answer])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1"]))
    got = rows(cid)
    for r in got.values():
        assert r["status"] == "unknown" and json.loads(r["error"]) == {"code": "unknown", "message": UNKNOWN}
    assert next(c for c in fake.calls if c["path"] == "/posts")["timeout"] == publish.POST_TIMEOUT_S == 60
    r = client.post(f"/api/publishes/{got['yt1']['id']}/retry")
    assert r.status_code == 409 and r.json()["detail"] == UNKNOWN
    assert fake.paths("POST").count("/posts") == 1


def test_post_again_needs_confirmation_and_only_one_click_wins(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch, _posts=[(503, {}), (200, [{"postId": "p2", "integration": "yt1"}])])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    row = rows(cid)["yt1"]
    assert row["status"] == "unknown"
    assert client.post(f"/api/publishes/{row['id']}/retry", json={"post_again": "yes"}).status_code == 422
    assert client.post(f"/api/publishes/{row['id']}/retry", json={"post_again": True}).status_code == 202
    assert rows(cid)["yt1"]["status"] == "posted" and fake.paths("POST").count("/posts") == 2
    assert client.post(f"/api/publishes/{row['id']}/retry", json={"post_again": True}).status_code == 409  # finished now


def test_requeue_is_atomic(data):
    cid, _ = make_clip(data)
    _, (pid,) = publish.create_batch(cid, "r1", [{"id": "yt1", "name": "n", "provider": "youtube"}], {}, {}, "now", None, BASE)
    db.update("publishes", pid, status="failed")
    assert publish.requeue(pid, post_again=True, base_url=BASE) is None  # a failed row is not an unknown row
    assert publish.requeue(pid, post_again=False, base_url=BASE)
    assert publish.requeue(pid, post_again=False, base_url=BASE) is None  # the second click
    assert db.one("SELECT status FROM publishes WHERE id=?", (pid,))["status"] == "sending"


def test_second_retry_while_sending_is_409(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch, _upload=[(500, {})])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    row = rows(cid)["yt1"]
    assert row["status"] == "failed"
    monkeypatch.setattr(pipeline, "enqueue_publish", lambda b: None)  # the job hasn't run yet
    assert client.post(f"/api/publishes/{row['id']}/retry").status_code == 202
    assert client.post(f"/api/publishes/{row['id']}/retry").status_code == 409


def test_publish_is_refused_while_the_channel_is_sending(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch)
    monkeypatch.setattr(pipeline, "enqueue_publish", lambda b: None)
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"])).status_code == 202
    r = client.post(f"/api/candidates/{cid}/publish", json=body(["tt1", "yt1"]))
    assert r.status_code == 409 and len(rows(cid)) == 1  # nothing inserted for tt1 either
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["tt1"])).status_code == 202


def test_connection_refused_on_post_is_a_safe_failure(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch, _posts=[httpx.ConnectError("refused")])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    assert rows(cid)["yt1"]["status"] == "failed" and json.loads(rows(cid)["yt1"]["error"])["code"] == "unreachable"


def test_result_rows_are_recorded_independently(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch, _posts=[(200, [{"postId": "p-yt", "integration": {"id": "yt1"}}, {"postId": "p-tt", "integration": "tt1"}])])
    real = publish._set

    def flaky(row_id, status, *a, **kw):
        if status == "posted":
            raise sqlite3.OperationalError("database is locked")
        return real(row_id, status, *a, **kw)

    monkeypatch.setattr(publish, "_set", flaky)
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1"]))
    got = rows(cid)
    assert got["tt1"]["status"] == "inbox" and got["tt1"]["post_id"] == "p-tt"
    assert got["yt1"]["status"] == "sending" and got["yt1"]["phase"] == "posting"  # never "failed"; a restart says unknown
    pipeline.recover()
    assert rows(cid)["yt1"]["status"] == "unknown" and rows(cid)["tt1"]["status"] == "inbox"


def test_integration_may_be_an_object(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch, _posts=[(201, [{"postId": "a", "integration": {"id": "yt1"}}, {"postId": "b", "integration": {"id": "fb1"}}])])
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "fb1"]))
    got = rows(cid)
    assert (got["yt1"]["status"], got["yt1"]["post_id"], got["fb1"]["post_id"]) == ("posted", "a", "b")


def test_highlights_rerun_keeps_publish_history(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch)
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    pid = db.one("SELECT project_id FROM candidates WHERE id=?", (cid,))["project_id"]
    db.replace_candidates(pid, [{"start_s": 2, "end_s": 50, "title": "New"}])
    kept = db.one("SELECT * FROM publishes")
    assert kept["status"] == "posted" and kept["candidate_id"] is None and kept["project_id"] == pid and kept["post_id"] == "p-yt"


def test_running_publish_for_a_replaced_clip_does_not_crash(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch)
    monkeypatch.setattr(pipeline, "enqueue_publish", lambda b: None)
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    row = db.one("SELECT * FROM publishes")
    db.replace_candidates(row["project_id"], [{"start_s": 2, "end_s": 50, "title": "New"}])
    publish.run_batch(row["batch_id"])
    after = db.one("SELECT * FROM publishes")
    assert after["status"] == "failed" and json.loads(after["error"])["code"] == "upload_failed"
    assert "/posts" not in fake.paths()
    assert client.post(f"/api/publishes/{row['id']}/retry").status_code == 409


def test_schedule_that_passed_while_queued_fails_before_posting(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch)
    monkeypatch.setattr(pipeline, "enqueue_publish", lambda b: None)
    at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    client.post(f"/api/candidates/{cid}/publish", json=body(["tt1"], when={"type": "schedule", "at": at}))
    row = db.one("SELECT * FROM publishes")
    db.update("publishes", row["id"], scheduled_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
    publish.run_batch(row["batch_id"])
    after = db.one("SELECT * FROM publishes")
    assert after["status"] == "failed" and json.loads(after["error"]) == {
        "code": "schedule_passed", "message": "The scheduled time passed before Clipper could send it. Pick a new time."}
    assert "/posts" not in fake.paths()


def test_enqueue_failure_never_strands_rows(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch)

    def broken(batch):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(pipeline, "enqueue_publish", broken)
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1"])).status_code == 503
    assert {r["status"] for r in rows(cid).values()} == {"failed"}


def test_settings_save_failure_after_queueing_still_sends(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch)
    real = config.update_settings

    def broken(patch):
        if "last_channels" in patch.get("publish", {}):
            raise OSError("disk full")
        return real(patch)

    monkeypatch.setattr(config, "update_settings", broken)
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"])).status_code == 202
    assert rows(cid)["yt1"]["status"] == "posted"


def test_job_uses_the_address_captured_when_queued(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch)
    monkeypatch.setattr(pipeline, "enqueue_publish", lambda b: None)
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    config.update_settings({"publish": {"base_url": "https://other.example.com"}})
    publish.run_batch(db.one("SELECT batch_id FROM publishes")["batch_id"])
    sent = [c for c in fake.calls if c["path"] in ("/upload", "/posts")]
    assert len(sent) == 2 and all(c["url"].startswith(BASE) for c in sent)
    assert rows(cid)["yt1"]["status"] == "posted"


def test_no_system_proxy_for_a_postiz_on_this_computer(keys, monkeypatch):
    fake = Postiz(monkeypatch)
    publish.save_key(KEY, BASE)
    publish.test(BASE)
    assert fake.calls[-1]["trust_env"] is False
    for local in ("http://127.0.0.1:4007/api/public/v1", "http://[::1]:4007/api/public/v1"):
        publish.save_key(KEY, local)
        publish.test(local)
        assert fake.calls[-1]["trust_env"] is False
    remote = "https://postiz.example.com/api/public/v1"
    publish.save_key(KEY, remote)
    publish.test(remote)
    assert fake.calls[-1]["trust_env"] is True


def test_publish_says_exactly_what_is_missing(client, keys, monkeypatch, data):
    cid, _ = make_clip(data)
    Postiz(monkeypatch)
    publish.save_key(KEY, BASE)
    r = client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    assert r.status_code == 400 and r.json()["detail"] == "Tick the box in Settings > Publishing to allow uploads to Postiz."
    config.update_settings({"publish": {"consented": True}})
    publish.save_key(KEY, "https://postiz.example.com/api/public/v1")
    r = client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    assert r.status_code == 400 and r.json()["detail"] == "Your saved key is for postiz.example.com. Save a key for this address."


@pytest.mark.parametrize("bad", ["http://my host:4007", "http://my%20host", "http://-bad-.example", "http://", "http://a..b",
                                 "http://localhost:99999", "ftp://postiz.example.com"])
def test_invalid_self_hosted_addresses_are_rejected(client, keys, bad):
    invalid = "That isn't a web address. Example: https://postiz.example.com"
    r = client.put("/api/settings", json={"publish": {"base_url": bad}})
    assert r.status_code == 400 and r.json()["detail"] == invalid
    assert client.post("/api/publish/test", json={"base_url": bad}).json()["error"] == {"code": "invalid_url", "message": invalid}
    assert client.put("/api/publish/key", json={"key": KEY, "base_url": bad}).status_code == 400


def test_docker_service_names_are_valid_addresses():
    assert publish.normalize_self_url("http://postiz_app:5000") == "http://postiz_app:5000/api/public/v1"


@pytest.mark.parametrize("settings", [
    {"youtube": {"made_for_kids": "no"}},
    {"youtube": {"made_for_kids": 1}},
    {"youtube": {"visibility": "secret"}},
    {"tiktok": {"privacy": 3}},
    {"instagram": {"post_type": "reel"}},
    {"youtube": {"colour": "red"}},
    {"linkedin": {}},
])
def test_per_request_settings_are_type_checked(client, keys, monkeypatch, data, settings):
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch)
    assert client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"], settings=settings)).status_code == 422
    assert fake.calls == [] and rows(cid) == {}


def test_per_request_settings_override_defaults(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch)
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"], settings={"youtube": {"visibility": "unlisted"}}))
    post = next(c for c in fake.calls if c["path"] == "/posts")["json"]
    assert post["posts"][0]["settings"]["type"] == "unlisted" and post["posts"][0]["settings"]["selfDeclaredMadeForKids"] == "no"


def test_view_has_no_url_field(client, keys, monkeypatch, data):
    cid = ready_clip(keys, data)
    Postiz(monkeypatch)
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1"]))
    assert "url" not in publish.latest_per_channel(cid)[0]


def test_rows_changed_by_another_start_are_never_posted(client, keys, monkeypatch, data):
    """A second Clipper start runs recover() on the live database: the first one must then not post blind."""
    cid = ready_clip(keys, data)
    fake = Postiz(monkeypatch)
    monkeypatch.setattr(pipeline, "enqueue_publish", lambda b: None)
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1"]))
    row = db.one("SELECT * FROM publishes")
    real_upload = publish.Client.upload

    def upload_then_recover(self, path):
        out = real_upload(self, path)
        publish.recover()  # what the second start does while we upload
        return out

    monkeypatch.setattr(publish.Client, "upload", upload_then_recover)
    publish.run_batch(row["batch_id"])
    assert "/posts" not in fake.paths()
    for r in rows(cid).values():
        assert r["status"] == "failed" and json.loads(r["error"])["code"] == "interrupted"


def test_other_loopback_addresses_skip_the_system_proxy(keys, monkeypatch):
    fake = Postiz(monkeypatch)
    for local in ("http://127.0.0.2:4007/api/public/v1", "http://0.0.0.0:4007/api/public/v1"):
        publish.save_key(KEY, local)
        publish.test(local)
        assert fake.calls[-1]["trust_env"] is False


def test_youtube_reads_the_file_from_a_postiz_on_this_computer(client, keys, monkeypatch, data):
    """Postiz blocks fetching http://localhost/uploads/... ("Blocked IP"), so YouTube gets the on-disk path instead."""
    setup_postiz(keys)
    cid, _ = make_clip(data)
    fake = Postiz(monkeypatch)
    fake.answers["/upload"] = [(200, {"id": "m1", "path": "http://localhost:4007/uploads/2026/12/22/x.mp4", "status": "ready"})]
    client.post(f"/api/candidates/{cid}/publish", json=body(["yt1", "tt1"]))
    post = next(c for c in fake.calls if c["path"] == "/posts")["json"]
    images = {p["integration"]["id"]: p["value"][0]["image"] for p in post["posts"]}
    assert images["yt1"] == [{"id": publish.LOCAL_MEDIA_ID, "path": "/2026/12/22/x.mp4"}]
    assert images["tt1"] == [{"id": "m1", "path": "http://localhost:4007/uploads/2026/12/22/x.mp4"}]
    assert all("thumbnail" not in p["settings"] for p in post["posts"])


@pytest.mark.parametrize("base,path,want", [
    (BASE, "http://localhost:4007/uploads/a/b.mp4", "/a/b.mp4"),
    (BASE, "https://cdn.example.com/uploads/a/b.mp4", None),  # cloud storage: Postiz can fetch it
    ("https://postiz.example.com/api/public/v1", "http://localhost:4007/uploads/a/b.mp4", None),
    (BASE, "http://localhost:4007/files/b.mp4", None),
])
def test_local_media_path_only_for_a_local_postiz_and_local_storage(base, path, want):
    assert publish.local_media_path(base, path) == want
