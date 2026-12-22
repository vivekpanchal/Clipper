"""The 60-second limit, the on-screen hook and the user's recorded commentary. The render tests use real ffmpeg when it is installed."""
import json
import shutil
import subprocess
import threading

import pytest
from fastapi.testclient import TestClient

from clipper import api, commentary, config, db, highlights, llm, media, pipeline, render

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
LINES = {"intro": "Listen to this", "context": "Here is why it matters", "verdict": "I agree"}


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(pipeline._render_pool, "submit", lambda *a: None)
    db.init()
    return tmp_path


@pytest.fixture
def client(data):
    with TestClient(api.app, base_url="http://127.0.0.1") as c:
        yield c


def make_clip(start=2.0, end=12.0, hook="A true hook") -> str:
    pid = db.create_project(url=None, path=str(config.DATA / "src.mp4"), attested=True)
    db.update("projects", pid, duration_s=200.0, status="ready")
    words = [{"w": f"word{i}{'.' if i % 5 == 4 else ''}", "s": i * 0.5, "e": i * 0.5 + 0.4, "p": 1} for i in range(300)]
    (config.project_dir(pid) / "transcript.json").write_text(json.dumps({"words": words, "language": "en"}))
    db.replace_candidates(pid, [{"start_s": start, "end_s": end, "title": "t", "hook": hook, "final_score": 0.5}])
    return db.one("SELECT id FROM candidates WHERE project_id=?", (pid,))["id"]


def fake_voice(cid: str, slot: str = "intro", dur: float = 2.0) -> None:
    commentary.edit(cid, lambda c: c["lines"][slot].update(text=LINES[slot], file=f"{slot}.wav", dur=dur))


# ---------- 60-second limit
@pytest.mark.parametrize("clips,want", [
    ({}, (25, 45, 58)),
    ({"min_s": 30, "target_s": 60, "max_s": 75}, (30, 45, 58)),  # settings saved by an older version
    ({"min_s": 90, "target_s": 100, "max_s": 120}, (45, 45, 58)),
    ({"min_s": 30, "target_s": 60, "max_s": 75, "under_60": False}, (30, 60, 75)),
])
def test_clip_limits(clips, want):
    config.update_settings({"clips": clips})
    c = config.clip_limits(config.get_settings())
    assert (c["min_s"], c["target_s"], c["max_s"]) == want


def test_render_is_refused_over_a_minute_and_counts_commentary(client):
    long, short = make_clip(0, 70), make_clip(0, 57)
    assert client.post(f"/api/candidates/{long}/render").status_code == 400
    assert client.post(f"/api/candidates/{short}/render").status_code == 202
    fake_voice(short, dur=5.0)
    r = client.post(f"/api/candidates/{short}/render")
    assert r.status_code == 400 and "62.2 seconds" in r.json()["detail"]
    assert client.post(f"/api/candidates/{short}/render", json={"voice": False}).status_code == 202
    client.put("/api/settings", json={"clips": {"under_60": False}})
    assert client.post(f"/api/candidates/{long}/render").status_code == 202


# ---------- captions and hook
def test_hook_is_boxed_for_three_seconds_and_long_hooks_are_cut():
    ass = render.build_ass([], 0, 10, hook="Why {this} matters")
    line = next(x for x in ass.splitlines() if x.startswith("Dialogue"))
    assert "0:00:00.00,0:00:03.00,Hook" in line and line.endswith("Why (this) matters")
    cut = render.hook_line("word " * 40)
    assert len(cut) <= render.HOOK_MAX_CHARS + 1 and cut.endswith("word…")
    assert "Hook,," not in render.build_ass([{"w": "a", "s": 0, "e": 1}], 0, 10)


def test_captions_of_two_groups_never_overlap():
    words = [{"w": f"w{i}.", "s": i * 0.3, "e": i * 0.3 + 0.3} for i in range(6)]
    spans = [x.split(",")[1:3] for x in render.build_ass(words, 0, 5).splitlines() if x.startswith("Dialogue")]
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


def test_timeline_pauses_the_clip_for_the_context_line(tmp_path):
    lines = {s: {"text": t, "file": f"{s}.wav", "dur": 2.0} for s, t in LINES.items()}
    segs = render.plan(10, 20, lines, tmp_path, 14)
    assert [(s.at, s.dur, bool(s.voice)) for s in segs] == [(10, 2.25, True), (10, 4, False), (14, 2.25, True), (14, 6, False), (19.7, 2.25, True)]
    words = render.timeline_words(segs, [{"w": "early", "s": 11, "e": 11.5}, {"w": "late", "s": 15, "e": 15.5}])
    at = {w["w"]: w["s"] for w in words}
    assert at["Listen"] == 0 and at["early"] == pytest.approx(3.25) and at["Here"] == pytest.approx(6.25) and at["late"] == pytest.approx(9.5)
    assert [w["s"] for w in words] == sorted(w["s"] for w in words)


def test_pause_point():
    sents = [{"e": 3.0}, {"e": 9.0}, {"e": 19.8}]
    assert commentary.pause_point(sents, 0, 20, None) == pytest.approx(9.05)
    assert commentary.pause_point(sents, 0, 20, 5.0) == 5.0
    assert commentary.pause_point(sents, 0, 20, 50.0) == pytest.approx(9.05)  # the clip was trimmed past the chosen point
    assert commentary.pause_point([], 0, 20, None) == 10


# ---------- commentary API
class Model:
    name = "fake"

    def __init__(self, *replies):
        self.replies, self.system = list(replies), ""

    def complete_json(self, system, user, schema, temperature=0.2):
        self.system = system
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_draft_is_returned_but_not_saved(client, monkeypatch):
    cid = make_clip()
    m = Model({"intro": "", "context": "x", "verdict": "y"}, LINES)  # the empty line is rejected and asked for again
    monkeypatch.setattr(llm, "get_model", lambda s=None: m)
    r = client.post(f"/api/candidates/{cid}/commentary/draft", json={"language": "hi"})
    assert r.json() == {"lines": LINES} and "Hindi" in m.system
    assert db.one("SELECT commentary FROM candidates WHERE id=?", (cid,))["commentary"] is None
    monkeypatch.setattr(llm, "get_model", lambda s=None: Model(llm.LLMError("Model server offline", code="auth")))
    r = client.post(f"/api/candidates/{cid}/commentary/draft")
    assert r.status_code == 502 and r.json()["detail"] == "Model server offline"


def test_text_edits_keep_recordings(client):
    cid = make_clip()
    fake_voice(cid)
    c = client.patch(f"/api/candidates/{cid}", json={"commentary": {"at_s": 5, "lines": {"intro": " New  words "}}}).json()["commentary"]
    assert c["lines"]["intro"] == {"text": "New words", "file": "intro.wav", "dur": 2.0} and c["at_s"] == 5
    c = client.patch(f"/api/candidates/{cid}", json={"commentary": {"lines": {"verdict": "Yes"}}}).json()["commentary"]
    assert c["at_s"] == 5 and c["lines"]["verdict"]["text"] == "Yes"
    assert client.patch(f"/api/candidates/{cid}", json={"commentary": {"at_s": None}}).json()["commentary"]["at_s"] is None
    assert client.patch(f"/api/candidates/{cid}", json={"commentary": {"lines": {"nope": "x"}}}).status_code == 422


def test_render_goes_stale_when_hook_or_commentary_changes(client):
    cid = make_clip()

    def stale() -> bool:
        return client.patch(f"/api/candidates/{cid}", json={}).json()["latest_render"]["stale"]

    client.post(f"/api/candidates/{cid}/render")
    assert not stale()
    client.patch(f"/api/candidates/{cid}", json={"hook": "Another"})
    assert stale()
    client.post(f"/api/candidates/{cid}/render")
    fake_voice(cid)
    assert stale()
    client.post(f"/api/candidates/{cid}/render")
    assert not stale()
    db.execute("UPDATE renders SET options='{\"style\":\"pop\"}'")  # made before this feature
    assert not stale()


def test_voice_upload_guards(client):
    cid = make_clip()
    url = f"/api/candidates/{cid}/voice/intro"
    assert client.put(url, content=b"").status_code == 400
    assert client.put(url, content=b"x", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.put("/api/candidates/none/voice/intro", content=b"x").status_code == 404
    assert client.put(f"/api/candidates/{cid}/voice/other", content=b"x").status_code == 422
    assert client.get(url).status_code == 404


def test_migration_keeps_existing_clips(data):
    cid = make_clip()
    conn = db.connect()
    conn.execute("ALTER TABLE candidates DROP COLUMN commentary")
    conn.execute("PRAGMA user_version=2")
    conn.commit()
    conn.close()
    db.init()
    assert commentary.load(db.one("SELECT * FROM candidates WHERE id=?", (cid,))["commentary"])["lines"]["intro"]["file"] is None


def test_concurrent_edits_are_not_lost():
    cid = make_clip()
    ts = [threading.Thread(target=fake_voice, args=(cid, s)) for s in commentary.SLOTS]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(commentary.recorded(commentary.load(db.one("SELECT commentary FROM candidates WHERE id=?", (cid,))["commentary"]))) == 3


def test_highlight_prompt_uses_the_limit():
    s = [{"id": i, "s": i * 4.0, "e": i * 4 + 3.7, "text": f"S {i}."} for i in range(40)]
    f, last = highlights.fit_span(s, 0, 30, config.clip_limits(config.get_settings()))
    assert highlights._dur(s, f, last) <= config.CLIP_MAX_S


# ---------- real ffmpeg
def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True)


def tone(path, freq, dur, pad=0.0):
    ff("-f", "lavfi", "-i", f"sine=f={freq}:d={dur}", "-af", f"adelay={int(pad * 1000)},apad=pad_dur={pad}", path)
    return path.read_bytes()


def loud_at(path, freq, t) -> float:
    r = subprocess.run(["ffmpeg", "-ss", str(t), "-t", "0.5", "-i", str(path), "-af", f"bandpass=f={freq}:w=100,volumedetect", "-vn", "-f", "null", "-"],
                       capture_output=True, text=True)
    return float(r.stderr.split("mean_volume:")[1].split()[0])


@needs_ffmpeg
def test_recording_is_trimmed_stored_and_replaced(client, tmp_path):
    cid = make_clip()
    url = f"/api/candidates/{cid}/voice/intro"
    r = client.put(url, content=tone(tmp_path / "a.wav", 900, 1.5, pad=1.0))
    line = r.json()["commentary"]["lines"]["intro"]
    assert r.status_code == 200 and 1.4 < line["dur"] < 1.9  # a second of silence on each side is gone
    assert client.get(url).status_code == 200
    second = client.put(url, content=tone(tmp_path / "b.wav", 900, 1.0)).json()["commentary"]["lines"]["intro"]["file"]
    folder = commentary.voice_dir(r.json()["project_id"])
    assert [f.name for f in folder.iterdir()] == [second]
    assert client.put(url, content=b"not audio").status_code == 400
    assert client.put(url, content=tone(tmp_path / "c.wav", 900, 40)).status_code == 400
    ff("-f", "lavfi", "-i", "anullsrc=d=2", tmp_path / "d.wav")
    r = client.put(url, content=(tmp_path / "d.wav").read_bytes())
    assert r.status_code == 400 and "No speech" in r.json()["detail"]
    assert client.get(url).status_code == 200  # a failed take never costs the good one
    client.delete(url)
    assert list(folder.iterdir()) == []


@needs_ffmpeg
@pytest.mark.parametrize("source_sound", [True, False])
def test_render_places_the_voice_and_pauses_the_clip(tmp_path, source_sound):
    src = tmp_path / "src.mp4"
    sound = ["-f", "lavfi", "-i", "sine=f=300:d=8"] if source_sound else []
    ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=8", *sound, "-c:v", "libx264", "-preset", "ultrafast", src)
    tone(tmp_path / "v.wav", 2000, 1.0)
    lines = {s: {"text": t, "file": "v.wav", "dur": 1.0} for s, t in LINES.items()}
    out = tmp_path / "out.mp4"
    facts = render.render_clip(src, 1, 5, [], out, tmp_path / "w", render_cfg={"encoder": "libx264", "cq": 21, "preset": "p5"},
                               hook="Hook", lines=lines, voice_dir=tmp_path, pause=3.0)
    p = media.probe(out)
    assert facts["duration"] == pytest.approx(7.75) and p.duration == pytest.approx(7.75, abs=0.1) and (p.width, p.height) == (1080, 1920)
    # intro 0-1.25, clip 1.25-3.25, context 3.25-4.5, clip 4.5-6.5, verdict 6.5-7.75
    for t in (0.3, 3.5, 6.8):
        assert loud_at(out, 2000, t) > -30 and loud_at(out, 300, t) < -45
    for t in (2.0, 5.2):
        assert loud_at(out, 2000, t) < -45 and (loud_at(out, 300, t) > -30) == source_sound
