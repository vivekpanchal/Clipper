"""HTTP API (loopback only). The OpenAPI document at /openapi.json is the contract for the UI."""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from . import commentary, config, db, ingest, llm, media, pipeline, publish, render, transcript

UI_DIST = config.ROOT / "ui" / "dist"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    pipeline.recover()
    yield


app = FastAPI(title="Clipper", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def local_only(request: Request, call_next):
    raw = request.headers.get("host") or ""
    host = raw[: raw.find("]") + 1] if raw.startswith("[") else raw.rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:  # blocks DNS-rebinding style access
        return JSONResponse({"detail": "Local access only"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
        o = re.sub(r"^https?://", "", origin).rsplit(":", 1)[0]
        if o not in LOCAL_HOSTS:
            return JSONResponse({"detail": "Cross-origin write blocked"}, status_code=403)
    return await call_next(request)


# ---------- models
class NewProject(BaseModel):
    source: str = Field(min_length=3, description="YouTube URL or absolute path to a local video")
    attested: bool = Field(description="User confirms they own the video or have permission to use it")


Slot = Literal["intro", "context", "verdict"]


class CommentaryPatch(BaseModel):
    at_s: float | None = Field(default=None, description="Second of the source where the clip pauses for the context line; null picks one")
    lines: dict[Slot, Annotated[str, Field(max_length=commentary.MAX_TEXT)]] = Field(default_factory=dict)


class DraftRequest(BaseModel):
    language: Literal["en", "hi", "source"] = "en"


class CandidatePatch(BaseModel):
    start_s: float | None = None
    end_s: float | None = None
    title: str | None = None
    shorts_description: str | None = None
    reels_caption: str | None = None
    hashtags: list[str] | None = None
    thumb_text: str | None = None
    hook: str | None = Field(default=None, max_length=300)
    commentary: CommentaryPatch | None = None
    state: str | None = Field(default=None, pattern="^(proposed|accepted|rejected)$")


class RenderRequest(BaseModel):
    style: str = Field(default="pop", pattern="^(pop|clean|boxed)$")
    captions: bool = True
    hook: bool = True
    voice: bool = True


class RetryRequest(BaseModel):
    from_stage: str | None = Field(default=None, pattern="^(ingest|audio|asr|highlights)$")


class ExportRequest(BaseModel):
    candidate_ids: list[str] | None = None


# ---------- helpers
def _project_or_404(pid: str) -> dict:
    p = db.one("SELECT * FROM projects WHERE id=?", (pid,))
    if not p:
        raise HTTPException(404, "Project not found")
    return p


def _stale(r: dict, opts: dict, c: dict) -> bool:
    """True when the clip was trimmed, or its shown hook or commentary changed, after this render was queued."""
    if abs(r["start_s"] - c["start_s"]) > 0.01 or abs(r["end_s"] - c["end_s"]) > 0.01:
        return True
    if opts.get("hook") and "hook_text" in opts and opts["hook_text"] != (c["hook"] or ""):
        return True
    if not opts.get("voice") or "commentary" not in opts:
        return False
    was, now = commentary.recorded(opts["commentary"]), commentary.recorded(c["commentary"])
    return was != now or ("context" in now and opts["commentary"]["at_s"] != c["commentary"]["at_s"])


def _cand_view(c: dict) -> dict:
    c = dict(c)
    c["hashtags"] = json.loads(c["hashtags"] or "[]")
    c["scores"] = json.loads(c["scores"] or "{}")
    c["commentary"] = commentary.load(c["commentary"])
    r = db.query("SELECT id,status,error,path,start_s,end_s,options,created_at FROM renders WHERE candidate_id=? ORDER BY created_at DESC, rowid DESC", (c["id"],))
    for x in r:
        x["stale"] = _stale(x, json.loads(x.pop("options") or "{}"), c)
    c["renders"] = r
    c["latest_render"] = r[0] if r else None
    c["publishes"] = publish.latest_per_channel(c["id"])
    return c


def _project_view(p: dict, detail: bool = False) -> dict:
    p = dict(p)
    p["error"] = json.loads(p["error"]) if p.get("error") else None
    if detail:
        p["candidates"] = [_cand_view(c) for c in db.query("SELECT * FROM candidates WHERE project_id=? ORDER BY rank", (p["id"],))]
        p["events"] = db.query("SELECT ts,level,message FROM events WHERE project_id=? ORDER BY id DESC LIMIT 60", (p["id"],))[::-1]
    return p


# ---------- routes
@app.get("/api/health")
def health():
    s = config.get_settings()
    try:
        enc = render.pick_encoder()
        ff = True
    except media.MediaError:
        enc, ff = None, False
    return {"ffmpeg": ff, "encoder": enc, "llm": llm.health(s), "settings": s, "publish": {"ready": publish.ready(s["publish"])}, "free_gb": round(shutil.disk_usage(config.DATA if config.DATA.exists() else config.ROOT).free / 1e9, 1)}


@app.get("/api/settings")
def get_settings():
    return config.get_settings()


@app.put("/api/settings")
def put_settings(patch: dict):
    _check_settings(patch, config.DEFAULTS, "")
    _check_llm(patch)
    _check_publish(patch)
    merged = config._merge(config.get_settings(), patch)
    c = merged["clips"]
    if not (0 < c["min_s"] <= c["target_s"] <= c["max_s"] <= 180) or not (1 <= c["count"] <= 50):
        raise HTTPException(400, "Clip lengths need 0 < min <= target <= max <= 180 s, and count 1-50.")
    return config.update_settings(patch)


def _check_llm(patch: dict) -> None:
    lp = patch.get("llm")
    if not isinstance(lp, dict):
        return
    if "provider" in lp and lp["provider"] not in llm.PRESET_IDS:
        raise HTTPException(400, f"Unknown provider: {lp['provider']}")
    if "consented" in lp and not all(c in llm.PRESET_IDS for c in lp["consented"]):
        raise HTTPException(400, "Setting llm.consented must list provider ids")


def _check_options(opts: dict, prefix: str) -> None:
    """Per-platform publish options: {youtube:{visibility,made_for_kids}, tiktok:{privacy,method}, instagram:{post_type}}."""
    yt, tt, ig = opts.get("youtube", {}), opts.get("tiktok", {}), opts.get("instagram", {})
    if "visibility" in yt and yt["visibility"] not in publish.YT_VISIBILITY:
        raise HTTPException(400, f"{prefix}youtube.visibility must be one of {', '.join(publish.YT_VISIBILITY)}")
    if "privacy" in tt and tt["privacy"] not in publish.TT_PRIVACY:
        raise HTTPException(400, f"{prefix}tiktok.privacy must be one of {', '.join(publish.TT_PRIVACY)}")
    if "method" in tt and tt["method"] not in publish.TT_METHOD:
        raise HTTPException(400, f"{prefix}tiktok.method must be one of {', '.join(publish.TT_METHOD)}")
    if "post_type" in ig and ig["post_type"] not in publish.IG_POST_TYPE:
        raise HTTPException(400, f"{prefix}instagram.post_type must be one of {', '.join(publish.IG_POST_TYPE)}")


def _check_publish(patch: dict) -> None:
    pp = patch.get("publish")
    if not isinstance(pp, dict):
        return
    if "mode" in pp and pp["mode"] not in ("self", "cloud"):
        raise HTTPException(400, "Setting publish.mode must be 'self' or 'cloud'")
    if "base_url" in pp:
        try:
            pp["base_url"] = publish.normalize_self_url(pp["base_url"])
        except publish.PublishError as e:
            raise HTTPException(400, str(e)) from e
    if "last_channels" in pp and not all(isinstance(c, str) for c in pp["last_channels"]):
        raise HTTPException(400, "Setting publish.last_channels must list channel ids")
    _check_options(pp.get("defaults", {}), "Setting publish.defaults.")


def _check_settings(patch: dict, defaults: dict, prefix: str) -> None:
    """Reject unknown keys and values whose type differs from the default, so a bad value fails here, not mid-pipeline."""
    if not isinstance(patch, dict):
        raise HTTPException(400, f"Setting '{prefix.rstrip('.')}' must be an object")
    for k, v in patch.items():
        if k not in defaults:
            raise HTTPException(400, f"Unknown setting: {prefix}{k}")
        d = defaults[k]
        if isinstance(d, dict):
            _check_settings(v, d, f"{prefix}{k}.")
        elif d is None:
            if v is not None and not isinstance(v, str):
                raise HTTPException(400, f"Setting {prefix}{k} must be text or null")
        elif isinstance(v, bool) != isinstance(d, bool) or not isinstance(v, (int, float) if isinstance(d, (int, float)) else type(d)):
            raise HTTPException(400, f"Setting {prefix}{k} must be {type(d).__name__}")


class ApiKey(BaseModel):
    key: str = Field(min_length=1)


class LLMTest(BaseModel):
    provider: str
    base_url: str = ""
    model: str = Field(min_length=1)


def _preset_or_400(provider: str) -> dict:
    p = llm.get_preset(provider)
    if not p:
        raise HTTPException(400, f"Unknown provider: {provider}")
    return p


def _same_site_only(request: Request) -> None:
    """A cross-site page could otherwise make this server send a stored key to a URL of its choosing.
    Browsers send Sec-Fetch-Site; an older one may send only Origin or Referer, which must then be a loopback page."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        if site not in ("same-origin", "none"):
            raise HTTPException(403, "Cross-site request blocked")
        return
    for h in ("origin", "referer"):
        v = request.headers.get(h)
        if v is None:
            continue
        try:
            host = urlparse(v).hostname or ""
        except ValueError:
            host = ""
        if host.lower() not in LOCAL_HOSTS:
            raise HTTPException(403, "Cross-site request blocked")


@app.get("/api/llm/presets")
def llm_presets():
    return llm.PRESETS


@app.get("/api/llm/models")
def llm_models(request: Request, provider: str, base_url: str = ""):
    _same_site_only(request)
    _preset_or_400(provider)
    try:
        return {"models": llm.list_models(provider, base_url), "error": None}
    except llm.LLMError as e:
        return {"models": [], "error": {"code": e.code, "message": str(e)}}


@app.get("/api/llm/keys")
def llm_keys():
    return {p["id"]: bool(config.get_api_key(llm.key_name(p["id"]))) for p in llm.PRESETS if llm.accepts_key(p["id"])}


@app.put("/api/llm/keys/{provider}")
def put_llm_key(provider: str, body: ApiKey):
    _preset_or_400(provider)
    if not llm.accepts_key(provider):
        raise HTTPException(400, "This provider runs on this computer and needs no key.")
    key = body.key.strip()
    if not key:
        raise HTTPException(422, "The key is empty.")
    try:
        config.set_api_key(key, llm.key_name(provider))
    except Exception as e:  # no keyring backend on this system
        raise HTTPException(503, "No secure key store is available on this computer, so the key was not saved.") from e
    return {"stored": True}


@app.delete("/api/llm/keys/{provider}", status_code=204)
def delete_llm_key(provider: str):
    _preset_or_400(provider)
    try:
        config.delete_api_key(llm.key_name(provider))
    except Exception as e:
        raise HTTPException(503, "No secure key store is available on this computer.") from e


@app.post("/api/llm/test")
def llm_test(request: Request, body: LLMTest):
    _same_site_only(request)
    _preset_or_400(body.provider)
    return llm.test_connection(body.provider, body.base_url, body.model, num_ctx=config.get_settings()["llm"]["num_ctx"])


# ---------- publishing through Postiz
class PostizKey(BaseModel):
    key: str = Field(min_length=1)
    base_url: str | None = Field(default=None, description="The API address the key is for; defaults to the saved one")


class PostizTest(BaseModel):
    base_url: str


class PublishWhen(BaseModel):
    type: str = Field(pattern="^(now|schedule)$")
    at: str | None = Field(default=None, description="UTC ISO time, for type schedule")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class YoutubeOptions(_Strict):
    visibility: Literal["private", "unlisted", "public"] | None = None
    made_for_kids: StrictBool | None = None


class TiktokOptions(_Strict):
    privacy: Literal["SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "PUBLIC_TO_EVERYONE"] | None = None
    method: Literal["UPLOAD", "DIRECT_POST"] | None = None


class InstagramOptions(_Strict):
    post_type: Literal["post", "story"] | None = None


class PublishOptions(_Strict):
    youtube: YoutubeOptions = Field(default_factory=YoutubeOptions)
    tiktok: TiktokOptions = Field(default_factory=TiktokOptions)
    instagram: InstagramOptions = Field(default_factory=InstagramOptions)


class PublishRequest(BaseModel):
    render_id: StrictStr
    channels: list[StrictStr] = Field(min_length=1, max_length=30)
    when: PublishWhen
    texts: dict[str, dict[str, StrictStr]] = Field(default_factory=dict)
    settings: PublishOptions = Field(default_factory=PublishOptions)


class PublishRetry(BaseModel):
    post_again: StrictBool = Field(default=False, description="Confirmed: send again although the last attempt may have posted")


def _postiz_url() -> str:
    try:
        return publish.effective_url()
    except publish.PublishError as e:
        raise HTTPException(400, str(e)) from e


def _ready_url() -> str:
    """The Postiz address to queue a post for, or 400 saying exactly what is missing."""
    base, problem = publish.readiness()
    if problem:
        raise HTTPException(400, str(problem))
    return base


@app.get("/api/publish/key")
def publish_key():
    return publish.key_status()


@app.put("/api/publish/key")
def put_publish_key(body: PostizKey):
    key = body.key.strip()
    if not key:
        raise HTTPException(422, "The key is empty.")
    base = (body.base_url or "").strip() or _postiz_url()
    if not publish.valid_address(base):
        raise HTTPException(400, publish.message("invalid_url"))
    try:
        publish.save_key(key, base.rstrip("/"))
    except Exception as e:  # no keyring backend on this system
        raise HTTPException(503, "No secure key store is available on this computer, so the key was not saved.") from e
    return {"stored": True}


@app.delete("/api/publish/key", status_code=204)
def delete_publish_key():
    try:
        publish.delete_key()
    except Exception as e:
        raise HTTPException(503, "No secure key store is available on this computer.") from e


@app.post("/api/publish/test")
def publish_test(request: Request, body: PostizTest):
    _same_site_only(request)
    return publish.test(body.base_url.strip().rstrip("/"))


@app.get("/api/publish/channels")
def publish_channels(request: Request):
    _same_site_only(request)
    try:
        return publish.test(publish.effective_url())
    except publish.PublishError as e:
        return {"ok": False, "channels": [], "error": {"code": e.code, "message": str(e)}}


def _done_render(cid: str, rid: str) -> dict:
    r = db.one("SELECT * FROM renders WHERE id=? AND candidate_id=?", (rid, cid))
    if not r or r["status"] != "done" or not r["path"] or not Path(r["path"]).is_file():
        raise HTTPException(409, "Render this clip to publish it.")
    return r


BUSY = "This clip is already being sent to one of these accounts. Wait for it to finish."


@app.post("/api/candidates/{cid}/publish", status_code=202)
def publish_candidate(cid: str, request: Request, body: PublishRequest):
    _same_site_only(request)
    c = db.one("SELECT * FROM candidates WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Candidate not found")
    _done_render(cid, body.render_id)
    pub = config.get_settings()["publish"]
    base = _ready_url()
    scheduled = None
    if body.when.type == "schedule":
        try:
            scheduled = publish.to_utc(body.when.at or "")
        except ValueError as e:
            raise HTTPException(400, str(e) if "minutes" in str(e) else "Pick a time at least 5 minutes from now.") from e
    opts = config._merge(json.loads(json.dumps(pub["defaults"])), body.settings.model_dump(exclude_none=True))
    listed = publish.test(base)
    if not listed["ok"]:
        raise HTTPException(502, listed["error"]["message"])
    by_id = {ch["id"]: ch for ch in listed["channels"]}
    chosen = []
    for chid in dict.fromkeys(body.channels):
        ch = by_id.get(chid)
        if not ch or ch["disabled"] or not ch["supported"]:
            raise HTTPException(400, "One of the selected accounts is no longer available in Postiz. Reopen Publish to refresh the list.")
        chosen.append(ch)
    if any(publish.PLATFORM[ch["provider"]] == "youtube" for ch in chosen):
        n = len(body.texts.get("youtube", {}).get("title", "").strip())  # Python counts code points, like the UI counter
        if not 2 <= n <= 100:
            raise HTTPException(400, "The YouTube title needs 2 to 100 characters.")
    try:
        batch, ids = publish.create_batch(cid, body.render_id, chosen, body.texts, opts, body.when.type, scheduled, base)
    except publish.Busy as e:
        raise HTTPException(409, BUSY) from e
    _enqueue_or_fail(batch, ids)
    try:  # remembering the selection is a convenience; it must never strand the queued rows
        config.update_settings({"publish": {"last_channels": [ch["id"] for ch in chosen]}})
    except Exception as e:  # noqa: BLE001
        db.log(c["project_id"], f"could not remember the selected accounts: {e}", "warn")
    return {"publish_ids": ids}


def _enqueue_or_fail(batch: str, ids: list[str]) -> None:
    """Hand the batch to the publish worker. Nothing was sent yet, so if that fails the rows fail with a safe Retry."""
    try:
        pipeline.enqueue_publish(batch)
    except Exception as e:
        msg = json.dumps({"code": "server_error", "message": publish.message("server_error")})
        for pid in ids:
            db.execute("UPDATE publishes SET status='failed', error=?, finished_at=? WHERE id=? AND status='sending' AND phase='queued'",
                       (msg, db.now(), pid))
        raise HTTPException(503, "Clipper couldn't start sending. Try again.") from e


@app.post("/api/publishes/{pub_id}/retry", status_code=202)
def retry_publish(pub_id: str, request: Request, body: PublishRetry | None = None):
    """Retry a failed post, or (post_again) send again a post Clipper couldn't confirm. Only one of two quick clicks
    gets through: the row changes state atomically and the second call gets 409."""
    _same_site_only(request)
    post_again = bool(body and body.post_again)
    row = db.one("SELECT * FROM publishes WHERE id=?", (pub_id,))
    if not row:
        raise HTTPException(404, "Publish not found")
    if row["status"] == "unknown" and not post_again:
        raise HTTPException(409, publish.message("unknown"))
    if row["status"] != ("unknown" if post_again else "failed"):
        raise HTTPException(409, "This post is already being sent or has finished." if row["status"] != "failed"
                            else "Only a post Clipper couldn't confirm can be posted again.")
    if not row["candidate_id"]:
        raise HTTPException(409, "This clip was replaced by a new highlights run. Publish the new clip instead.")
    _done_render(row["candidate_id"], row["render_id"])
    if row["when_type"] == "schedule" and row["scheduled_at"]:
        try:
            publish.to_utc(row["scheduled_at"])
        except ValueError as e:
            raise HTTPException(409, "The scheduled time has passed. Publish the clip again with a new time.") from e
    base = _ready_url()
    batch = publish.requeue(pub_id, post_again=post_again, base_url=base)
    if batch is None:
        raise HTTPException(409, BUSY)
    _enqueue_or_fail(batch, [pub_id])
    return {"publish_ids": [pub_id]}


class Cookies(BaseModel):
    text: str = Field(min_length=1, max_length=2_000_000, description="Contents of an exported cookies.txt")


@app.get("/api/youtube/cookies")
def youtube_cookies():
    return {"saved": ingest.cookies_path().is_file()}


@app.put("/api/youtube/cookies")
def put_youtube_cookies(body: Cookies):
    try:
        ingest.save_cookies(body.text)
    except media.MediaError as e:
        raise HTTPException(400, str(e)) from e
    return {"saved": True}


@app.delete("/api/youtube/cookies", status_code=204)
def delete_youtube_cookies():
    ingest.cookies_path().unlink(missing_ok=True)


@app.post("/api/projects", status_code=201)
def create_project(body: NewProject):
    if not body.attested:
        raise HTTPException(400, "Confirm you own this video or have permission to use it.")
    src = body.source.strip().strip('"')
    try:
        if ingest.is_url(src):
            pid = db.create_project(url=src, path=None, attested=True)
        else:
            path = ingest.validate_local(src)
            pid = db.create_project(url=None, path=str(path.resolve()), attested=True, title=path.stem)
    except media.MediaError as e:
        raise HTTPException(400, str(e)) from e
    pipeline.enqueue(pid)
    return _project_view(_project_or_404(pid))


@app.get("/api/projects")
def list_projects():
    counts = {r["project_id"]: r for r in db.query(
        "SELECT c.project_id, COUNT(DISTINCT c.id) AS clips, COUNT(DISTINCT CASE WHEN r.status='done' THEN c.id END) AS rendered "
        "FROM candidates c LEFT JOIN renders r ON r.candidate_id=c.id GROUP BY c.project_id")}
    return [
        _project_view(p) | {"clip_count": counts.get(p["id"], {}).get("clips", 0), "rendered_count": counts.get(p["id"], {}).get("rendered", 0)}
        for p in db.query("SELECT * FROM projects ORDER BY created_at DESC")
    ]


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _project_view(_project_or_404(pid), detail=True)


@app.post("/api/projects/{pid}/retry")
def retry(pid: str, body: RetryRequest | None = None):
    p = _project_or_404(pid)
    if p["status"] in ("running", "queued"):
        raise HTTPException(409, "Already running")
    if db.one("SELECT 1 FROM renders r JOIN candidates c ON c.id=r.candidate_id WHERE c.project_id=? AND r.status IN ('queued','running')", (pid,)):
        raise HTTPException(409, "Wait for the clips that are rendering to finish first")
    pipeline.enqueue(pid, body.from_stage if body else None)
    return {"queued": True}


@app.post("/api/projects/{pid}/cancel")
def cancel(pid: str):
    _project_or_404(pid)
    pipeline.request_cancel(pid)
    return {"cancelling": True}


@app.delete("/api/projects/{pid}", status_code=204)
def delete(pid: str):
    p = _project_or_404(pid)
    if p["status"] in ("running",):
        raise HTTPException(409, "Cancel the running job first")
    pipeline.delete_project(pid)


@app.get("/api/projects/{pid}/transcript")
def get_transcript(pid: str):
    _project_or_404(pid)
    f = config.project_dir(pid) / "sentences.json"
    if not f.exists():
        raise HTTPException(404, "Transcript not ready")
    return json.loads(f.read_text(encoding="utf-8"))


@app.get("/api/projects/{pid}/source")
def get_source(pid: str):
    p = _project_or_404(pid)
    if not p["path"] or not Path(p["path"]).is_file():
        raise HTTPException(404, "Source video not available")
    return FileResponse(p["path"], media_type="video/mp4")


@app.patch("/api/candidates/{cid}")
def patch_candidate(cid: str, body: CandidatePatch):
    c = db.one("SELECT * FROM candidates WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Candidate not found")
    p = _project_or_404(c["project_id"])
    fields = body.model_dump(exclude_none=True, exclude={"commentary"})
    s, e = fields.get("start_s", c["start_s"]), fields.get("end_s", c["end_s"])
    if s < 0 or (p["duration_s"] and e > p["duration_s"] + 0.01) or e - s < 3 or e - s > 180:
        raise HTTPException(400, "Clip must be between 3 and 180 seconds and inside the video.")
    if "hashtags" in fields:
        fields["hashtags"] = json.dumps(fields["hashtags"], ensure_ascii=False)
    db.update("candidates", cid, **fields)
    if body.commentary:
        given = body.commentary

        def change(x: dict) -> None:
            if "at_s" in given.model_fields_set:
                x["at_s"] = given.at_s
            for slot, text in given.lines.items():
                x["lines"][slot]["text"] = " ".join(text.split())

        commentary.edit(cid, change)
    return _cand_view(db.one("SELECT * FROM candidates WHERE id=?", (cid,)))


def _cand_or_404(cid: str) -> dict:
    c = db.one("SELECT * FROM candidates WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Candidate not found")
    return c


@app.post("/api/candidates/{cid}/commentary/draft")
def draft_commentary(cid: str, request: Request, body: DraftRequest | None = None):
    """Lines for the user to rewrite. They are returned, not saved, so a draft never replaces what the user wrote."""
    _same_site_only(request)
    c = _cand_or_404(cid)
    f = config.project_dir(c["project_id"]) / "transcript.json"
    if not f.is_file():
        raise HTTPException(409, "The transcript of this video is missing. Re-transcribe it first.")
    words = transcript.words_in_range(json.loads(f.read_text(encoding="utf-8"))["words"], c["start_s"], c["end_s"])
    try:
        return {"lines": commentary.draft(llm.get_model(config.get_settings()), c["title"] or "", " ".join(w["w"] for w in words),
                                          (body or DraftRequest()).language)}
    except llm.LLMError as e:
        raise HTTPException(502, str(e)) from e


@app.put("/api/candidates/{cid}/voice/{slot}")
async def put_voice(cid: str, slot: Slot, request: Request):
    """The request body is the audio file itself, in any format ffmpeg reads."""
    _same_site_only(request)
    c = _cand_or_404(cid)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > commentary.MAX_UPLOAD:
            raise HTTPException(413, "That recording is too large.")
    if not data:
        raise HTTPException(400, "The recording is empty.")
    try:
        await run_in_threadpool(commentary.save_voice, c["project_id"], cid, slot, bytes(data))
    except media.MediaError as e:
        raise HTTPException(400, str(e)) from e
    except KeyError as e:  # a highlights rerun replaced the clip meanwhile
        raise HTTPException(404, "Candidate not found") from e
    return _cand_view(_cand_or_404(cid))


@app.delete("/api/candidates/{cid}/voice/{slot}")
def delete_voice(cid: str, slot: Slot, request: Request):
    _same_site_only(request)
    c = _cand_or_404(cid)
    commentary.remove_voice(c["project_id"], cid, slot)
    return _cand_view(_cand_or_404(cid))


@app.get("/api/candidates/{cid}/voice/{slot}")
def get_voice(cid: str, slot: Slot):
    c = _cand_or_404(cid)
    name = commentary.load(c["commentary"])["lines"][slot]["file"]
    f = commentary.voice_dir(c["project_id"]) / name if name else None
    if not f or not f.is_file():
        raise HTTPException(404, "Nothing recorded")
    return FileResponse(f, media_type="audio/wav")


@app.post("/api/candidates/{cid}/render", status_code=202)
def render_candidate(cid: str, body: RenderRequest | None = None):
    c = db.one("SELECT * FROM candidates WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Candidate not found")
    body = body or RenderRequest()
    if config.get_settings()["clips"]["under_60"]:
        voice = commentary.recorded(commentary.load(c["commentary"])) if body.voice else {}
        total = c["end_s"] - c["start_s"] + sum(ln["dur"] + render.VOICE_GAP for ln in voice.values())
        if total > config.SHORT_MAX_S:
            raise HTTPException(400, f"This Short would be {total:.1f} seconds. Trim the clip or shorten your commentary to get under 60, "
                                     "or turn off the 60-second limit in Settings.")
    rid = pipeline.new_render(cid, options=body.model_dump())
    return {"render_id": rid}


@app.get("/api/renders/{rid}")
def get_render(rid: str):
    r = db.one("SELECT * FROM renders WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "Render not found")
    return r


@app.get("/api/renders/{rid}/file")
def render_file(rid: str, download: bool = False):
    r = db.one("SELECT * FROM renders WHERE id=?", (rid,))
    if not r or r["status"] != "done" or not r["path"] or not Path(r["path"]).is_file():
        raise HTTPException(404, "Render not available")
    return FileResponse(r["path"], media_type="video/mp4", filename=Path(r["path"]).name if download else None)


def _safe(name: str) -> str:
    return re.sub(r"[^\w\- ]+", "", name, flags=re.U).strip().replace(" ", "_")[:60] or "clip"


@app.post("/api/projects/{pid}/export")
def export(pid: str, body: ExportRequest | None = None):
    """ZIP of the newest finished render of each (selected) candidate, plus a copy file per clip."""
    _project_or_404(pid)
    want = set(body.candidate_ids) if body and body.candidate_ids else None
    out = config.project_dir(pid) / "exports"
    out.mkdir(exist_ok=True)
    for old in out.glob("*.zip"):  # only the newest export is kept; each one is a full copy of the renders
        try:
            old.unlink()
        except OSError:  # Windows locks a file that is still being downloaded
            pass
    zpath = out / f"clips_{db.now().replace(':', '').replace('-', '')}.zip"
    n = 0
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
        for c in db.query("SELECT * FROM candidates WHERE project_id=? ORDER BY rank", (pid,)):
            if want is not None and c["id"] not in want:
                continue
            r = db.one("SELECT * FROM renders WHERE candidate_id=? AND status='done' ORDER BY created_at DESC, rowid DESC", (c["id"],))
            if not r or not Path(r["path"]).is_file():
                continue
            n += 1
            base = f"{n:02d}_{_safe(c['title'] or 'clip')}"
            z.write(r["path"], f"{base}.mp4")
            tags = " ".join(json.loads(c["hashtags"] or "[]"))
            z.writestr(
                f"{base}.txt",
                f"TITLE\n{c['title']}\n\nYOUTUBE SHORTS DESCRIPTION\n{c['shorts_description'] or ''}\n\n"
                f"INSTAGRAM REEL CAPTION\n{c['reels_caption'] or ''}\n\nHASHTAGS\n{tags}\n\nTHUMBNAIL TEXT\n{c['thumb_text'] or ''}\n\nHOOK\n{c['hook'] or ''}\n",
            )
    if n == 0:
        zpath.unlink(missing_ok=True)
        raise HTTPException(409, "No finished renders to export. Render a clip first.")
    return FileResponse(zpath, media_type="application/zip", filename=zpath.name)


if UI_DIST.is_dir():
    app.mount("/", StaticFiles(directory=UI_DIST, html=True), name="ui")
