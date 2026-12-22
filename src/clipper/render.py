"""Render a vertical 1080x1920 clip: blur-fill layout, word-highlight captions (libass), loudness-normalised audio."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import commentary, config, db, media, transcript

W, H = 1080, 1920
FONT_DIR = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
CAPTION_STYLES = {
    # name: (active colour BGR, outline px, border style 1=outline 3=box, upper-case latin)
    "pop": ("&H0000F0FF&", 7, 1, True),
    "clean": ("&H00FFD000&", 5, 1, False),
    "boxed": ("&H0050E050&", 14, 3, True),
}
VOICE_GAP = 0.25  # breath after a recorded line
HOOK_S, HOOK_MAX_CHARS = 3.0, 90
GROUP_MAX_WORDS, GROUP_MAX_CHARS, GROUP_GAP = 4, 24, 0.5
TARGET_LUFS = -14.0
LOUDNORM = f"I={TARGET_LUFS:.0f}:TP=-1.5:LRA=11"


def _ts(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def pick_font(sample: str) -> tuple[str, int]:
    """(font name, bold flag). Nirmala UI ships with Windows and covers Devanagari."""
    if transcript.has_devanagari(sample):
        return ("Nirmala UI", -1) if any((FONT_DIR / f).exists() for f in ("Nirmala.ttc", "NirmalaB.ttc")) else ("Arial", -1)
    return ("Segoe UI Black", 0) if (FONT_DIR / "seguibl.ttf").exists() else ("Arial", -1)


def group_words(words: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    cur: list[dict] = []
    for i, w in enumerate(words):
        cur.append(w)
        nxt_gap = (words[i + 1]["s"] - w["e"]) if i + 1 < len(words) else 99.0
        chars = sum(len(x["w"]) + 1 for x in cur)
        if len(cur) >= GROUP_MAX_WORDS or chars >= GROUP_MAX_CHARS or nxt_gap > GROUP_GAP or re.search(r"[.?!\u0964]$", w["w"]):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def hook_line(text: str) -> str:
    """The on-screen hook: one line of text, cut at a word when it is too long to read in three seconds."""
    text = " ".join(_esc(text).split())
    return text if len(text) <= HOOK_MAX_CHARS else text[:HOOK_MAX_CHARS].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def build_ass(words: list[dict], clip_start: float, clip_dur: float, style: str = "pop", font: tuple[str, int] | None = None, hook: str = "") -> str:
    """One Dialogue event per spoken word; the active word is coloured. Times are relative to the clip start.
    `hook` is shown in a box near the top for the first seconds."""
    active, outline, border, upper = CAPTION_STYLES.get(style, CAPTION_STYLES["pop"])
    sample = " ".join(w["w"] for w in words)  # all of it: commentary and clip can be in different languages
    fname, bold = font or pick_font(sample)
    latin = not transcript.has_devanagari(sample)
    hook = hook_line(hook)
    hname, hbold = font or pick_font(hook)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{fname},{80 if latin else 76},&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,{bold},0,0,0,100,100,0,0,{border},{outline},2,2,70,70,430,1
Style: Hook,{hname},{68 if len(hook) <= 50 else 56},&H00101010,&H00101010,&H00FFFFFF,&H00FFFFFF,{hbold},0,0,0,100,100,0,0,3,22,0,8,90,90,250,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rel = [{**w, "s": w["s"] - clip_start, "e": w["e"] - clip_start} for w in words]
    lines: list[str] = []
    if hook:  # \\q0 wraps long hooks into even lines; the word captions never wrap
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(min(HOOK_S, clip_dur))},Hook,,0,0,0,,{{\\q0\\fad(0,150)}}{hook}")
    groups = group_words(rel)
    for gi, grp in enumerate(groups):
        until = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else clip_dur  # two groups on screen would stack
        shown = [(_esc(w["w"]).upper() if (upper and latin) else _esc(w["w"])) for w in grp]
        for i, w in enumerate(grp):
            start = w["s"]
            end = grp[i + 1]["s"] if i + 1 < len(grp) else min(w["e"] + 0.15, until)
            end = min(max(end, start + 0.05), clip_dur)
            if start >= clip_dur:
                continue
            parts = [f"{{\\c{active}}}{t}{{\\c&H00FFFFFF&}}" if j == i else t for j, t in enumerate(shown)]
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Default,,0,0,0,,{' '.join(parts)}")
    return head + "\n".join(lines) + "\n"


@lru_cache(maxsize=1)
def pick_encoder() -> str:
    """NVENC when it actually works on this machine, otherwise libx264."""
    r = media.run(
        [config.ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.3", "-c:v", "h264_nvenc", "-f", "null", "-"],
        timeout=30,
    )
    return "h264_nvenc" if r.returncode == 0 else "libx264"


def _encoder_args(encoder: str, cfg: dict) -> list[str]:
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", cfg["preset"], "-rc", "vbr", "-cq", str(cfg["cq"]), "-b:v", "0", "-maxrate", "12M", "-bufsize", "24M"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]


def measure_loudness(src: Path, start: float, dur: float) -> dict | None:
    r = media.run(
        [config.ffmpeg(), "-hide_banner", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src), "-vn",
         "-af", f"loudnorm={LOUDNORM}:print_format=json", "-f", "null", "-"],
        timeout=300,
    )
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        if float(d["input_i"]) <= -60:  # silent input: loudnorm cannot help
            return None
        return d
    except (ValueError, KeyError):
        return None


@dataclass
class Segment:
    """One piece of the finished video: a stretch of the source, or a still frame of it with a recorded line."""
    at: float
    dur: float
    voice: Path | None = None
    text: str = ""


def plan(start: float, end: float, lines: dict[str, dict], voice_dir: Path, pause: float) -> list[Segment]:
    """Order of the pieces. `lines` holds the recorded commentary by slot (see commentary.SLOTS)."""
    def still(slot: str, at: float) -> list[Segment]:
        ln = lines.get(slot)
        return [Segment(at, ln["dur"] + VOICE_GAP, voice_dir / ln["file"], ln["text"])] if ln else []

    mid = still("context", pause)
    clip = [Segment(start, pause - start), *mid, Segment(pause, end - pause)] if mid else [Segment(start, end - start)]
    return [*still("intro", start), *clip, *still("verdict", max(start, end - 0.3))]


def timeline_words(segs: list[Segment], words: list[dict]) -> list[dict]:
    """Caption words on the finished video's clock. A recorded line has no word times, so its words share its length."""
    out: list[dict] = []
    t = 0.0
    for s in segs:
        if s.voice:
            toks = s.text.split()
            chars = sum(len(w) + 1 for w in toks)
            at = t
            for w in toks:
                d = (s.dur - VOICE_GAP) * (len(w) + 1) / chars
                out.append({"w": w, "s": at, "e": at + d})
                at += d
        else:
            out += [{**w, "s": max(w["s"] - s.at, 0.0) + t, "e": min(w["e"] - s.at, s.dur) + t}
                    for w in transcript.words_in_range(words, s.at, s.at + s.dur)]
        t += s.dur
    return out


def filter_graph(src_w: int, src_h: int, captions: bool, segs: list[Segment] | None = None) -> str:
    """Video graph. Input i is segment i, already cut by ffmpeg's seek; each is framed to 9:16, then they are joined."""
    segs = segs or [Segment(0, 0)]
    g = ""
    for i, s in enumerate(segs):
        base = f"[{i}:v]fps=30,format=yuv420p"
        if s.voice:  # hold the first frame, darkened, while the line plays
            base += f",trim=end_frame=1,tpad=stop_mode=clone:stop_duration={s.dur:.3f},eq=brightness=-0.16:saturation=0.6"
        if len(segs) > 1:  # exact lengths keep the joined sound and picture in step
            base += f",tpad=stop_mode=clone:stop_duration=1,trim=duration={s.dur:.3f},setpts=PTS-STARTPTS"
        if src_h and src_w / src_h <= 0.6:  # already portrait: fill the frame
            g += f"{base},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[s{i}];"
        else:
            g += (
                f"{base},split=2[a{i}][b{i}];"
                f"[a{i}]scale=108:192:force_original_aspect_ratio=increase,crop=108:192,gblur=sigma=3,scale={W}:{H},eq=brightness=-0.08[bg{i}];"
                f"[b{i}]scale={W}:-2[fg{i}];[bg{i}][fg{i}]overlay=(W-w)/2:(H-h)/2,setsar=1[s{i}];"
            )
    g += "".join(f"[s{i}]" for i in range(len(segs))) + f"concat=n={len(segs)}:v=1:a=0[v0]"
    if captions:
        # filtergraph + option level escaping: a drive colon needs two backslashes
        fd = str(FONT_DIR).replace("\\", "/").replace(":", "\\\\:")
        g += f";[v0]ass=captions.ass:fontsdir={fd}[v]"
    else:
        g += ";[v0]null[v]"
    return g


def _gain(loud: dict | None) -> str:
    """Gain to the loudness target; a true-peak limiter follows (loudnorm's linear mode refuses when peak-limited)."""
    return f",volume={max(-12.0, min(12.0, TARGET_LUFS - float(loud['input_i']))):.2f}dB" if loud else ""


def audio_graph(segs: list[Segment], source_audio: bool, clip_loud: dict | None) -> str:
    """Audio graph. Recordings follow the segment inputs, in order; each voice is levelled on its own."""
    g, v = "", len(segs)
    for i, s in enumerate(segs):
        fit = f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad,atrim=duration={s.dur:.3f},asetpts=PTS-STARTPTS"
        if s.voice:
            g += f"[{v}:a:0]{fit}{_gain(measure_loudness(s.voice, 0, s.dur))}[t{i}];"
            v += 1
        elif source_audio:
            g += f"[{i}:a:0]{fit}{_gain(clip_loud)}[t{i}];"
        else:
            g += f"anullsrc=r=48000:cl=stereo,atrim=duration={s.dur:.3f}[t{i}];"
    g += "".join(f"[t{i}]" for i in range(len(segs))) + f"concat=n={len(segs)}:v=0:a=1"
    return g + ",alimiter=limit=0.84:level=disabled:attack=5:release=60[a]"


def render_clip(
    src: Path, start: float, end: float, words: list[dict], out: Path, workdir: Path,
    *, style: str = "pop", captions: bool = True, render_cfg: dict | None = None, hook: str = "",
    lines: dict[str, dict] | None = None, voice_dir: Path | None = None, pause: float | None = None,
) -> dict:
    """Render [start, end] of src to `out`, with an optional on-screen hook and recorded commentary lines.
    Returns facts about the render. Raises MediaError on failure."""
    cfg = render_cfg or config.get_settings()["render"]
    pr = media.probe(src)
    if not pr.has_video:
        raise media.MediaError("Source has no video stream.")
    segs = plan(start, end, lines or {}, voice_dir or workdir, pause if pause is not None else (start + end) / 2)
    if any(s.voice and not s.voice.is_file() for s in segs):
        raise media.MediaError("A commentary recording is missing. Record it again, then render.")
    dur = sum(s.dur for s in segs)
    workdir.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    clip_words = timeline_words(segs, words) if captions else []
    use_ass = bool(clip_words or hook.strip())
    if use_ass:
        (workdir / "captions.ass").write_text(build_ass(clip_words, 0.0, dur, style, hook=hook), encoding="utf-8")
    loud = measure_loudness(src, start, end - start) if pr.has_audio else None
    has_sound = pr.has_audio or any(s.voice for s in segs)
    graph = filter_graph(pr.width, pr.height, use_ass, segs)
    if has_sound:
        graph += ";" + audio_graph(segs, pr.has_audio, loud)
    encoder = pick_encoder() if cfg["encoder"] == "auto" else cfg["encoder"]
    tmp = out.with_suffix(".part.mp4")

    def build(enc: str) -> list[str]:
        cmd = [config.ffmpeg(), "-y", "-hide_banner", "-v", "error"]
        for s in segs:
            cmd += ["-ss", f"{s.at:.3f}", "-t", f"{1.0 if s.voice else s.dur:.3f}", "-i", str(src.resolve())]
        for s in segs:
            if s.voice:
                cmd += ["-i", str(s.voice.resolve())]
        cmd += ["-filter_complex", graph, "-map", "[v]"]
        if has_sound:
            cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
        cmd += _encoder_args(enc, cfg) + ["-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", f"{dur:.3f}", str(tmp.resolve())]
        return cmd

    r = media.run(build(encoder), cwd=workdir, timeout=1800)
    if r.returncode != 0 and encoder != "libx264":
        pick_encoder.cache_clear()
        encoder = "libx264"
        r = media.run(build(encoder), cwd=workdir, timeout=1800)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise media.MediaError(f"Render failed: {r.stderr.strip()[-400:]}")
    tmp.replace(out)
    return {"encoder": encoder, "duration": dur, "captions": bool(clip_words), "loudness_measured": bool(loud)}


def render_job(render_id: str) -> None:
    """Background worker entry: render one `renders` row."""
    row = db.one("SELECT r.*, c.project_id FROM renders r JOIN candidates c ON c.id=r.candidate_id WHERE r.id=?", (render_id,))
    if not row:
        return
    pid = row["project_id"]
    db.update("renders", render_id, status="running")
    try:
        p = db.one("SELECT * FROM projects WHERE id=?", (pid,))
        pdir = config.project_dir(pid)
        src = Path(p["path"])
        words = json.loads((pdir / "transcript.json").read_text(encoding="utf-8"))["words"]
        opts = json.loads(row["options"] or "{}")
        c = opts.get("commentary") if opts.get("voice", True) else None
        lines = commentary.recorded(c) if c else {}
        pause = None
        if "context" in lines:
            pause = commentary.pause_point(transcript.build_sentences(words), row["start_s"], row["end_s"], c["at_s"])
        out = pdir / "renders" / f"{row['candidate_id']}_{render_id}.mp4"
        facts = render_clip(src, row["start_s"], row["end_s"], words, out, pdir / "work" / render_id,
                            style=opts.get("style", "pop"), captions=opts.get("captions", True), hook=opts.get("hook_text", "") if opts.get("hook", True) else "",
                            lines=lines, voice_dir=commentary.voice_dir(pid), pause=pause)
        if not db.one("SELECT 1 FROM renders WHERE id=?", (render_id,)):  # clip replaced or deleted meanwhile
            out.unlink(missing_ok=True)
            return
        db.update("renders", render_id, status="done", path=str(out), finished_at=db.now(), error=None)
        db.log(pid, f"rendered {out.name} ({facts['encoder']}, {facts['duration']:.0f}s)")
    except Exception as e:  # keep the project usable; surface the reason on this render only
        db.update("renders", render_id, status="failed", error=str(e)[:500], finished_at=db.now())
        db.log(pid, f"render failed: {e}", "error")
