"""Stage orchestration. Each stage writes an artifact; a rerun skips stages whose artifact exists.

GPU-heavy work (ASR, LLM) runs one project at a time; renders run in a small separate pool.
"""
from __future__ import annotations

import json
import shutil
import threading
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from . import asr, commentary, config, db, highlights, ingest, llm, media, publish, render, transcript

STAGES = ["ingest", "audio", "asr", "highlights"]
_cancel: set[str] = set()
_cancel_lock = threading.Lock()
_jobs: dict[str, Future] = {}
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pipeline")
_render_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="render")
_publish_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="publish")  # one upload at a time


class Cancelled(Exception):
    pass


class StageError(Exception):
    def __init__(self, stage: str, message: str, code: str = "error"):
        super().__init__(message)
        self.stage, self.code = stage, code


def request_cancel(pid: str) -> None:
    with _cancel_lock:
        _cancel.add(pid)
        job = _jobs.get(pid)
    if job and job.cancel():  # still waiting in the queue, so run() will never report it
        _set(pid, "cancelled", 0.0, "cancelled")


def _cancelled(pid: str) -> bool:
    with _cancel_lock:
        return pid in _cancel


def _set(pid: str, stage: str, progress: float, status: str = "running") -> None:
    db.update("projects", pid, stage=stage, progress=round(progress, 3), status=status)


def _drop_from(pdir: Path, pid: str, stage: str) -> None:
    """Delete artifacts of `stage` and everything after it."""
    names = {"ingest": ["source.mp4"], "audio": ["audio.wav"], "asr": ["transcript.json", "sentences.json"], "highlights": []}
    for s in STAGES[STAGES.index(stage):]:
        for n in names[s]:
            (pdir / n).unlink(missing_ok=True)
    if stage == "ingest":
        for f in pdir.glob("source.*"):
            f.unlink(missing_ok=True)


def preflight() -> None:
    h = llm.health()
    if not h["ok"]:
        raise StageError("preflight", h["error"], "llm_unreachable")
    if not h["model_present"]:
        cfg = config.get_settings()["llm"]
        want = cfg["model"]
        fix = f"Run: ollama pull {want}" if cfg["provider"] == "ollama" else f"Load it in {llm.label_of(cfg['provider'])} or pick another model in Settings."
        raise StageError("preflight", f"Model '{want}' is not installed. {fix}  (installed: {', '.join(h['models']) or 'none'})", "llm_model_missing")


def run(pid: str, force_from: str | None = None) -> None:
    settings = config.get_settings()
    pdir = config.project_dir(pid)
    log = lambda m, lvl="info": db.log(pid, m, lvl)  # noqa: E731

    def check() -> None:
        if _cancelled(pid):
            raise Cancelled()

    stage = "preflight"
    try:
        p = db.one("SELECT * FROM projects WHERE id=?", (pid,))
        if not p:
            return
        if not p["attested"]:
            raise StageError("preflight", "Confirm you own this video or have permission to use it.", "not_attested")
        if _cancelled(pid):
            raise Cancelled()
        if force_from:
            _drop_from(pdir, pid, force_from)
        _set(pid, "preflight", 0.0)
        preflight()

        # --- ingest
        stage = "ingest"
        src: Path | None = Path(p["path"]) if p["path"] and Path(p["path"]).is_file() else None
        if src is None:
            if not p["url"]:
                raise StageError(stage, "No source URL or file for this project.", "no_source")
            _set(pid, "ingest", 0.01)
            log("downloading source")
            src, info = ingest.download(p["url"], pdir, lambda f: _set(pid, "ingest", 0.01 + 0.14 * f), lambda: _cancelled(pid))
            db.update("projects", pid, path=str(src), title=info.get("title") or p["title"])
        if _cancelled(pid):
            raise Cancelled()
        pr = media.probe(src)
        if not pr.has_audio:
            raise StageError(stage, "This video has no audio track, so there is nothing to transcribe.", "no_audio")
        db.update("projects", pid, duration_s=pr.duration)
        _set(pid, "ingest", 0.15)

        # --- audio
        stage = "audio"
        audio = pdir / "audio.wav"
        if not audio.exists():
            _set(pid, "audio", 0.16)
            media.extract_audio(src, audio)
        _set(pid, "audio", 0.2)

        # --- asr
        stage = "asr"
        tpath = pdir / "transcript.json"
        if not tpath.exists():
            log(f"transcribing with {settings['asr']['model']}")
            _set(pid, "asr", 0.2)
            t = asr.transcribe(audio, pr.duration, settings["asr"], lambda f: _set(pid, "asr", 0.2 + 0.45 * f), lambda: _cancelled(pid))
            tpath.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
            log(f"transcribed {len(t['words'])} words, language {t['language']}, device {t['device']}")
        t = json.loads(tpath.read_text(encoding="utf-8"))
        if len(t["words"]) < 20:
            raise StageError(stage, "Almost no speech was detected in this video. Clipping works from spoken content.", "no_speech")
        db.update("projects", pid, language=t["language"])
        sents = transcript.build_sentences(t["words"])
        (pdir / "sentences.json").write_text(json.dumps(sents, ensure_ascii=False), encoding="utf-8")
        _set(pid, "asr", 0.65)
        if _cancelled(pid):
            raise Cancelled()

        # --- highlights
        stage = "highlights"
        model = llm.get_model(settings)
        cfg = config.clip_limits(settings)
        log(f"finding highlights with {model.name} over {len(sents)} sentences")
        found = highlights.propose(model, sents, t["words"], pr.duration, cfg, log, lambda f: (check(), _set(pid, "highlights", 0.65 + 0.2 * f)))
        check()
        log(f"{len(found)} candidate spans proposed")
        if not found:
            raise StageError(stage, "The model found no clip-worthy moments. Try a different model or a longer video.", "no_candidates")
        _set(pid, "highlights", 0.85)
        scored = highlights.score(model, found, t["words"], cfg, log)
        check()
        chosen = highlights.select(scored, cfg["count"])
        _set(pid, "highlights", 0.93)
        highlights.package(model, chosen, log)
        check()
        old = db.query("SELECT r.path FROM renders r JOIN candidates c ON c.id=r.candidate_id WHERE c.project_id=? AND r.path IS NOT NULL", (pid,))
        db.replace_candidates(pid, chosen)
        shutil.rmtree(pdir / "voice", ignore_errors=True)  # recordings belong to the replaced clips
        for r in old:  # their rows are gone with the old candidates
            try:
                Path(r["path"]).unlink(missing_ok=True)
            except OSError as e:  # Windows keeps a file that is being played locked
                log(f"could not delete old render: {e}", "warn")
        _set(pid, "done", 1.0, "ready")
        log(f"done: {len(chosen)} clips ready")
    except Cancelled:
        _set(pid, "cancelled", 0.0, "cancelled")
        log("cancelled", "warn")
    except Exception as e:  # anything unexpected still lands as a readable failure on the project
        if _cancelled(pid):  # the downloader and transcriber raise their own errors on cancel
            _set(pid, "cancelled", 0.0, "cancelled")
            return
        logdir = config.DATA / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        with (logdir / "pipeline.log").open("a", encoding="utf-8") as f:
            f.write(f"--- {db.now()} project {pid} stage {stage}\n{traceback.format_exc()}\n")
        traceback.print_exc()
        code = getattr(e, "code", type(e).__name__)
        st = getattr(e, "stage", stage)
        db.update("projects", pid, status="failed", stage=st, error=json.dumps({"stage": st, "code": code, "message": str(e)[:600]}))
        log(f"failed in {st}: {e}", "error")


def enqueue(pid: str, force_from: str | None = None) -> None:
    db.update("projects", pid, status="queued", stage="queued", error=None)
    with _cancel_lock:
        _cancel.discard(pid)  # a cancel belongs to the previous job
        _jobs[pid] = _pool.submit(run, pid, force_from)


def new_render(candidate_id: str, *, start_s: float | None = None, end_s: float | None = None, options: dict | None = None) -> str:
    c = db.one("SELECT * FROM candidates WHERE id=?", (candidate_id,))
    if not c:
        raise KeyError(candidate_id)
    # The hook and the recordings are copied into the render, so later edits don't change a queued one.
    options = {"hook": True, "voice": True} | (options or {}) | {"hook_text": c["hook"] or "", "commentary": commentary.load(c["commentary"])}
    rid = db.new_id()
    db.execute(
        "INSERT INTO renders(id,candidate_id,status,start_s,end_s,options,created_at) VALUES (?,?,?,?,?,?,?)",
        (rid, candidate_id, "queued", start_s if start_s is not None else c["start_s"], end_s if end_s is not None else c["end_s"],
         json.dumps(options, ensure_ascii=False), db.now()),
    )
    _render_pool.submit(render.render_job, rid)
    return rid


def enqueue_publish(batch_id: str) -> None:
    _publish_pool.submit(publish.run_batch, batch_id)


def recover() -> None:
    """After a crash or restart nothing is running: mark interrupted work as failed so the UI shows the truth."""
    msg = json.dumps({"stage": "interrupted", "code": "interrupted", "message": "The app was closed while this was running. Press retry."})
    db.execute("UPDATE projects SET status='failed', error=? WHERE status IN ('running','queued')", (msg,))
    db.execute("UPDATE renders SET status='failed', error='Interrupted by restart' WHERE status IN ('running','queued')")
    publish.recover()


def delete_project(pid: str) -> None:
    db.execute("DELETE FROM projects WHERE id=?", (pid,))
    shutil.rmtree(config.DATA / "projects" / pid, ignore_errors=True)
