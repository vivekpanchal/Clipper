"""HTTP API (loopback only). The OpenAPI document at /openapi.json is the contract for the UI."""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db, ingest, llm, media, pipeline, render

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


class CandidatePatch(BaseModel):
    start_s: float | None = None
    end_s: float | None = None
    title: str | None = None
    shorts_description: str | None = None
    reels_caption: str | None = None
    hashtags: list[str] | None = None
    thumb_text: str | None = None
    hook: str | None = None
    state: str | None = Field(default=None, pattern="^(proposed|accepted|rejected)$")


class RenderRequest(BaseModel):
    style: str = Field(default="pop", pattern="^(pop|clean|boxed)$")
    captions: bool = True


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


def _cand_view(c: dict) -> dict:
    c = dict(c)
    c["hashtags"] = json.loads(c["hashtags"] or "[]")
    c["scores"] = json.loads(c["scores"] or "{}")
    r = db.query("SELECT id,status,error,path,start_s,end_s,created_at FROM renders WHERE candidate_id=? ORDER BY created_at DESC, rowid DESC", (c["id"],))
    c["renders"] = r
    c["latest_render"] = r[0] if r else None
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
    return {"ffmpeg": ff, "encoder": enc, "llm": llm.health(s), "settings": s, "free_gb": round(shutil.disk_usage(config.DATA if config.DATA.exists() else config.ROOT).free / 1e9, 1)}


@app.get("/api/settings")
def get_settings():
    return config.get_settings()


@app.put("/api/settings")
def put_settings(patch: dict):
    _check_settings(patch, config.DEFAULTS, "")
    _check_llm(patch)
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
    fields = body.model_dump(exclude_none=True)
    s, e = fields.get("start_s", c["start_s"]), fields.get("end_s", c["end_s"])
    if s < 0 or (p["duration_s"] and e > p["duration_s"] + 0.01) or e - s < 3 or e - s > 180:
        raise HTTPException(400, "Clip must be between 3 and 180 seconds and inside the video.")
    if "hashtags" in fields:
        fields["hashtags"] = json.dumps(fields["hashtags"], ensure_ascii=False)
    db.update("candidates", cid, **fields)
    return _cand_view(db.one("SELECT * FROM candidates WHERE id=?", (cid,)))


@app.post("/api/candidates/{cid}/render", status_code=202)
def render_candidate(cid: str, body: RenderRequest | None = None):
    c = db.one("SELECT * FROM candidates WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Candidate not found")
    body = body or RenderRequest()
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
