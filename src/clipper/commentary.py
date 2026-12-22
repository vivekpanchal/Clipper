"""The user's own commentary on a clip: up to three short spoken lines, drafted by the model, rewritten and recorded by
the user. The clip pauses on a still frame while a line plays, so nobody talks over the speaker."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from . import config, db, llm, media

SLOTS = ("intro", "context", "verdict")  # before the clip, at a pause inside it, after it
LANGUAGES = {"en": "English", "hi": "Hindi (Devanagari script)", "source": "the same language as the transcript"}
MAX_TEXT, MAX_LINE_S, MIN_LINE_S = 300, 30.0, 0.4
MAX_UPLOAD = 25_000_000
EDGE = 1.0  # the pause stays at least this far from both ends of the clip
_lock = threading.Lock()  # the lines live in one JSON column, so every change is read-modify-write

DRAFT_SCHEMA = {"type": "object", "properties": {s: {"type": "string"} for s in SLOTS}, "required": list(SLOTS)}

DRAFT_SYSTEM = """You help a creator add their own spoken commentary to a short clip of someone else's video.
You receive the clip's title and transcript. Write three spoken lines in {language}:
- intro: at most 12 words, said before the clip. A true hook that makes people want to hear it.
- context: at most 30 words, said while the clip is paused in the middle. Explain why it matters or add a reason viewers may miss.
- verdict: at most 15 words, said after the clip. A clear opinion: agree, disagree, or what to do with it.
Rules:
- Never just describe or repeat what the clip says or shows.
- Do not state a number, date, name or event that is not in the transcript. If you are unsure, give a reason or opinion instead.
- Natural spoken language, no hashtags, no emoji, no stage directions."""


def load(raw: str | None) -> dict:
    """{"at_s": seconds in the source or None, "lines": {slot: {"text", "file", "dur"}}} with every slot present."""
    d = json.loads(raw) if raw else {}
    lines = d.get("lines", {})
    return {
        "at_s": d.get("at_s"),
        "lines": {s: {"text": "", "file": None, "dur": 0.0} | lines.get(s, {}) for s in SLOTS},
    }


def edit(cid: str, change) -> dict:
    """Apply `change(commentary)` to a clip and store the result."""
    with _lock:
        row = db.one("SELECT commentary FROM candidates WHERE id=?", (cid,))
        if not row:
            raise KeyError(cid)
        c = load(row["commentary"])
        change(c)
        db.update("candidates", cid, commentary=json.dumps(c, ensure_ascii=False))
        return c


def recorded(c: dict) -> dict[str, dict]:
    return {s: ln for s, ln in c["lines"].items() if ln["file"]}


def voice_dir(pid: str) -> Path:
    d = config.project_dir(pid) / "voice"
    d.mkdir(parents=True, exist_ok=True)
    return d


def pause_point(sents: list[dict], start: float, end: float, at: float | None) -> float:
    """Where the clip pauses for the context line: the user's choice, else the sentence end nearest the middle."""
    lo, hi = start + EDGE, end - EDGE
    if at is not None and lo <= at <= hi:
        return at
    mid = (start + end) / 2
    ends = [s["e"] + 0.05 for s in sents if lo <= s["e"] + 0.05 <= hi]
    return min(ends, key=lambda t: abs(t - mid)) if ends else mid


def draft(model: llm.TextModel, title: str, text: str, language: str) -> dict[str, str]:
    def validate(o: dict) -> None:
        for s in SLOTS:
            if not isinstance(o.get(s), str) or not o[s].strip():
                raise ValueError(f"`{s}` must be a non-empty line")
            if len(o[s]) > MAX_TEXT:
                raise ValueError(f"`{s}` must be shorter than {MAX_TEXT} characters")

    out = llm.complete_validated(
        model, DRAFT_SYSTEM.format(language=LANGUAGES[language]), f"Title: {title}\n\nTranscript:\n{text[:4000]}", DRAFT_SCHEMA, validate
    )
    return {s: " ".join(out[s].split()) for s in SLOTS}


def save_voice(pid: str, cid: str, slot: str, data: bytes) -> dict:
    """Store a recording as WAV with the silence around the speech removed. Raises MediaError with a readable reason."""
    d = voice_dir(pid)
    name = f"{cid}_{slot}_{db.new_id()}"
    raw, wav = d / f"{name}.upload", d / f"{name}.wav"
    trim = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.08"
    try:
        raw.write_bytes(data)
        r = media.run(
            [config.ffmpeg(), "-y", "-v", "error", "-i", str(raw), "-vn", "-ac", "1", "-ar", "48000",
             "-af", f"{trim},areverse,{trim},areverse", "-t", f"{MAX_LINE_S + 1:.0f}", "-c:a", "pcm_s16le", str(wav)],
            timeout=60,
        )
        if r.returncode != 0:
            raise media.MediaError("That recording could not be read. Record it again, or pick a WAV, MP3 or M4A file.")
        dur = media.probe(wav).duration
        if dur < MIN_LINE_S:
            raise media.MediaError("No speech was heard in that recording. Check the microphone and try again.")
        if dur > MAX_LINE_S:
            raise media.MediaError(f"Keep each line under {MAX_LINE_S:.0f} seconds.")
    except BaseException:
        wav.unlink(missing_ok=True)
        raise
    finally:
        raw.unlink(missing_ok=True)

    def put(c: dict) -> None:
        old.append(c["lines"][slot]["file"])
        c["lines"][slot] |= {"file": wav.name, "dur": round(dur, 3)}

    old: list[str | None] = []
    try:
        c = edit(cid, put)
    except KeyError:
        wav.unlink(missing_ok=True)
        raise
    discard(pid, cid, old)
    return c


def remove_voice(pid: str, cid: str, slot: str) -> dict:
    old: list[str | None] = []

    def drop(c: dict) -> None:
        old.append(c["lines"][slot]["file"])
        c["lines"][slot] |= {"file": None, "dur": 0.0}

    c = edit(cid, drop)
    discard(pid, cid, old)
    return c


def discard(pid: str, cid: str, names: list[str | None]) -> None:
    """Delete replaced recordings, unless a render that was queued with them may still need them."""
    if db.one("SELECT 1 FROM renders WHERE candidate_id=? AND status IN ('queued','running')", (cid,)):
        return  # they go with the project
    for n in filter(None, names):
        try:
            (voice_dir(pid) / n).unlink(missing_ok=True)
        except OSError:  # Windows keeps a file that is being played locked
            pass
