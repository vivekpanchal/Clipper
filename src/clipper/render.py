"""Render a vertical 1080x1920 clip: blur-fill layout, word-highlight captions (libass), loudness-normalised audio."""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

from . import config, db, media, transcript

W, H = 1080, 1920
FONT_DIR = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
CAPTION_STYLES = {
    # name: (active colour BGR, outline px, border style 1=outline 3=box, upper-case latin)
    "pop": ("&H0000F0FF&", 7, 1, True),
    "clean": ("&H00FFD000&", 5, 1, False),
    "boxed": ("&H0050E050&", 14, 3, True),
}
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


def build_ass(words: list[dict], clip_start: float, clip_dur: float, style: str = "pop", font: tuple[str, int] | None = None) -> str:
    """One Dialogue event per spoken word; the active word is coloured. Times are relative to the clip start."""
    active, outline, border, upper = CAPTION_STYLES.get(style, CAPTION_STYLES["pop"])
    sample = " ".join(w["w"] for w in words[:30])
    fname, bold = font or pick_font(sample)
    latin = not transcript.has_devanagari(sample)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{fname},{80 if latin else 76},&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,{bold},0,0,0,100,100,0,0,{border},{outline},2,2,70,70,430,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rel = [{**w, "s": w["s"] - clip_start, "e": w["e"] - clip_start} for w in words]
    lines: list[str] = []
    for grp in group_words(rel):
        shown = [(_esc(w["w"]).upper() if (upper and latin) else _esc(w["w"])) for w in grp]
        for i, w in enumerate(grp):
            start = w["s"]
            end = grp[i + 1]["s"] if i + 1 < len(grp) else w["e"] + 0.15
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


def filter_graph(src_w: int, src_h: int, captions: bool) -> str:
    base = "[0:v]fps=30,format=yuv420p"
    if src_h and src_w / src_h <= 0.6:  # already portrait: fill the frame
        g = f"{base},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}[v0]"
    else:
        g = (
            f"{base},split=2[a][b];"
            f"[a]scale=108:192:force_original_aspect_ratio=increase,crop=108:192,gblur=sigma=3,scale={W}:{H},eq=brightness=-0.08[bg];"
            f"[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v0]"
        )
    if captions:
        # filtergraph + option level escaping: a drive colon needs two backslashes
        fd = str(FONT_DIR).replace("\\", "/").replace(":", "\\\\:")
        g += f";[v0]ass=captions.ass:fontsdir={fd}[v]"
    else:
        g += ";[v0]null[v]"
    return g


def render_clip(
    src: Path, start: float, end: float, words: list[dict], out: Path, workdir: Path,
    *, style: str = "pop", captions: bool = True, render_cfg: dict | None = None,
) -> dict:
    """Render [start, end] of src to `out`. Returns facts about the render. Raises MediaError on failure."""
    cfg = render_cfg or config.get_settings()["render"]
    pr = media.probe(src)
    if not pr.has_video:
        raise media.MediaError("Source has no video stream.")
    dur = end - start
    workdir.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    clip_words = transcript.words_in_range(words, start, end)
    use_captions = captions and bool(clip_words)
    if use_captions:
        (workdir / "captions.ass").write_text(build_ass(clip_words, start, dur, style), encoding="utf-8")
    loud = measure_loudness(src, start, dur) if pr.has_audio else None
    af = None
    if pr.has_audio:
        if loud:
            # gain to the loudness target, then a true-peak limiter (loudnorm's linear mode refuses when peak-limited)
            gain = max(-12.0, min(12.0, TARGET_LUFS - float(loud["input_i"])))
            af = f"aresample=48000,volume={gain:.2f}dB,alimiter=limit=0.84:level=disabled:attack=5:release=60"
        else:
            af = "aresample=48000"
    encoder = pick_encoder() if cfg["encoder"] == "auto" else cfg["encoder"]
    tmp = out.with_suffix(".part.mp4")

    def build(enc: str) -> list[str]:
        cmd = [config.ffmpeg(), "-y", "-hide_banner", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src.resolve()),
               "-filter_complex", filter_graph(pr.width, pr.height, use_captions), "-map", "[v]"]
        if pr.has_audio:
            cmd += ["-map", "0:a:0", "-af", af, "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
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
    return {"encoder": encoder, "duration": dur, "captions": use_captions, "loudness_measured": bool(loud)}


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
        out = pdir / "renders" / f"{row['candidate_id']}_{render_id}.mp4"
        facts = render_clip(src, row["start_s"], row["end_s"], words, out, pdir / "work" / render_id,
                            style=opts.get("style", "pop"), captions=opts.get("captions", True))
        if not db.one("SELECT 1 FROM renders WHERE id=?", (render_id,)):  # clip replaced or deleted meanwhile
            out.unlink(missing_ok=True)
            return
        db.update("renders", render_id, status="done", path=str(out), finished_at=db.now(), error=None)
        db.log(pid, f"rendered {out.name} ({facts['encoder']}, {facts['duration']:.0f}s)")
    except Exception as e:  # keep the project usable; surface the reason on this render only
        db.update("renders", render_id, status="failed", error=str(e)[:500], finished_at=db.now())
        db.log(pid, f"render failed: {e}", "error")
