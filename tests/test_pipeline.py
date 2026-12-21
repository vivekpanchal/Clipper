"""Pipeline orchestration and HTTP API. Models and ffmpeg are faked; the database and files are real (in tmp_path)."""
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from clipper import api, asr, config, db, highlights, llm, media, pipeline, render

CLIP = {"start_s": 1, "end_s": 40, "title": "t", "final_score": 0.8}


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    db.init()
    monkeypatch.setattr(pipeline, "preflight", lambda: None)
    monkeypatch.setattr(media, "probe", lambda p: SimpleNamespace(has_audio=True, duration=100.0))
    monkeypatch.setattr(llm, "get_model", lambda s: SimpleNamespace(name="fake"))
    monkeypatch.setattr(highlights, "propose", lambda *a: [dict(CLIP)])
    monkeypatch.setattr(highlights, "score", lambda model, found, *a: found)
    monkeypatch.setattr(highlights, "select", lambda scored, n: scored)
    monkeypatch.setattr(highlights, "package", lambda *a: None)
    return tmp_path


def make_project(tmp_path) -> str:
    """A project whose ingest, audio and transcription artifacts already exist."""
    src = tmp_path / "in.mp4"
    src.write_bytes(b"x")
    pid = db.create_project(url=None, path=str(src), attested=True)
    pdir = config.project_dir(pid)
    (pdir / "audio.wav").write_bytes(b"x")
    words = [{"w": "word.", "s": i, "e": i + 0.5, "p": 1} for i in range(30)]
    (pdir / "transcript.json").write_text(json.dumps({"words": words, "language": "en", "device": "cpu"}))
    return pid


def status(pid: str) -> str:
    return db.one("SELECT status FROM projects WHERE id=?", (pid,))["status"]


def candidates(pid: str) -> list[dict]:
    return db.query("SELECT * FROM candidates WHERE project_id=?", (pid,))


def test_run_produces_candidates(data):
    pid = make_project(data)
    pipeline.run(pid)
    assert status(pid) == "ready" and len(candidates(pid)) == 1


@pytest.mark.parametrize("step", ["propose", "score", "package"])
def test_cancel_during_highlights_stops_the_run(data, monkeypatch, step):
    pid = make_project(data)
    real = getattr(highlights, step)

    def cancel_then_continue(*a):
        pipeline.request_cancel(pid)
        return real(*a)

    monkeypatch.setattr(highlights, step, cancel_then_continue)
    pipeline.run(pid)
    assert status(pid) == "cancelled" and candidates(pid) == []


def test_cancel_during_transcription_is_not_a_failure(data, monkeypatch):
    pid = make_project(data)
    (config.project_dir(pid) / "transcript.json").unlink()

    def cancelled_transcribe(*a):
        pipeline.request_cancel(pid)
        raise media.MediaError("Cancelled")

    monkeypatch.setattr(asr, "transcribe", cancelled_transcribe)
    pipeline.run(pid)
    assert status(pid) == "cancelled"


def test_cancel_queued_job_takes_effect_at_once(data):
    release = threading.Event()
    pipeline._pool.submit(release.wait, 10)  # keep the single worker busy
    try:
        pid = make_project(data)
        pipeline.enqueue(pid)
        pipeline.request_cancel(pid)
        assert status(pid) == "cancelled"
    finally:
        release.set()
    pipeline._pool.submit(lambda: None).result(10)  # drain
    assert status(pid) == "cancelled" and candidates(pid) == []


def test_enqueue_after_cancel_runs_again(data):
    pid = make_project(data)
    pipeline.request_cancel(pid)
    pipeline.enqueue(pid)
    pipeline._pool.submit(lambda: None).result(10)
    assert status(pid) == "ready"


def test_rerun_removes_old_render_files(data):
    pid = make_project(data)
    pipeline.run(pid)
    old = config.project_dir(pid) / "old.mp4"
    old.write_bytes(b"x")
    db.execute("INSERT INTO renders(id,candidate_id,status,path) VALUES ('r1',?,'done',?)", (candidates(pid)[0]["id"], str(old)))
    pipeline.run(pid)
    assert not old.exists() and status(pid) == "ready"


def test_render_finishing_after_clip_was_replaced_leaves_no_file(data, monkeypatch):
    pid = make_project(data)
    pipeline.run(pid)
    db.execute("INSERT INTO renders(id,candidate_id,status,start_s,end_s) VALUES ('r1',?,'queued',1,40)", (candidates(pid)[0]["id"],))
    written = []

    def fake_render(src, start, end, words, out, workdir, **kw):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x")
        written.append(out)
        db.replace_candidates(pid, [CLIP])
        return {"encoder": "x", "duration": 39}

    monkeypatch.setattr(render, "render_clip", fake_render)
    render.render_job("r1")
    assert written and not written[0].exists()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(pipeline, "enqueue", lambda *a: None)
    return TestClient(api.app, base_url="http://127.0.0.1")


def test_api_blocks_foreign_host_and_origin(client):
    assert client.get("/api/projects", headers={"host": "evil.example"}).status_code == 403
    assert client.post("/api/projects", json={}, headers={"origin": "http://evil.example"}).status_code == 403


def test_api_create_project_needs_attestation_and_real_file(client, data):
    assert client.post("/api/projects", json={"source": "https://x.test/v", "attested": False}).status_code == 400
    assert client.post("/api/projects", json={"source": str(data / "no.mp4"), "attested": True}).status_code == 400
    assert client.post("/api/projects", json={"source": "https://x.test/v", "attested": True}).status_code == 201


def test_api_patch_validates_clip_length_and_export_needs_renders(client, data):
    pid = make_project(data)
    db.replace_candidates(pid, [CLIP])
    cid = candidates(pid)[0]["id"]
    assert client.patch(f"/api/candidates/{cid}", json={"end_s": 2}).status_code == 400
    assert client.patch(f"/api/candidates/{cid}", json={"title": "new"}).json()["title"] == "new"
    assert client.post(f"/api/projects/{pid}/export").status_code == 409


def test_api_project_list_counts_clips_and_rendered_clips_once(client, data):
    pid = make_project(data)
    db.replace_candidates(pid, [CLIP, CLIP])
    cid = candidates(pid)[0]["id"]
    for rid in ("r1", "r2"):  # two renders of one clip still count as one rendered clip
        db.execute("INSERT INTO renders(id,candidate_id,status) VALUES (?,?,'done')", (rid, cid))
    row = client.get("/api/projects").json()[0]
    assert (row["clip_count"], row["rendered_count"]) == (2, 1)


def test_api_settings_rejects_bad_types_and_ranges(client):
    assert client.put("/api/settings", json={"clips": {"count": "abc"}}).status_code == 400
    assert client.put("/api/settings", json={"clips": {"min_s": 90}}).status_code == 400  # above max_s
    assert client.put("/api/settings", json={"llm": {"nope": 1}}).status_code == 400
    assert client.put("/api/settings", json={"clips": {"count": 5}, "asr": {"language": "hi"}}).json()["clips"]["count"] == 5


def test_api_retry_waits_for_running_renders(client, data):
    pid = make_project(data)
    db.update("projects", pid, status="ready")
    db.replace_candidates(pid, [CLIP])
    db.execute("INSERT INTO renders(id,candidate_id,status) VALUES ('r1',?,'running')", (candidates(pid)[0]["id"],))
    assert client.post(f"/api/projects/{pid}/retry").status_code == 409
    db.update("renders", "r1", status="done")
    assert client.post(f"/api/projects/{pid}/retry").status_code == 200


def test_api_export_keeps_only_newest_zip(client, data):
    pid = make_project(data)
    db.replace_candidates(pid, [CLIP])
    clip = data / "c.mp4"
    clip.write_bytes(b"x")
    db.execute("INSERT INTO renders(id,candidate_id,status,path) VALUES ('r1',?,'done',?)", (candidates(pid)[0]["id"], str(clip)))
    stale = config.project_dir(pid) / "exports" / "old.zip"
    stale.parent.mkdir()
    stale.write_bytes(b"x")
    assert client.post(f"/api/projects/{pid}/export").status_code == 200
    assert [p.name for p in stale.parent.glob("*.zip")] != ["old.zip"] and not stale.exists()


def test_api_host_check_handles_ipv6_and_empty_key(client):
    assert client.get("/api/projects", headers={"host": "[::1]:8765"}).status_code == 200
    assert client.get("/api/projects", headers={"host": "[::ffff:1.2.3.4]:8765"}).status_code == 403
    assert client.put("/api/llm/keys/openrouter", json={"key": ""}).status_code == 422
