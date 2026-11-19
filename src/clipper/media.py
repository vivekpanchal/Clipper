"""ffmpeg / ffprobe helpers."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import config

_NOWIN = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


class MediaError(Exception):
    pass


def run(cmd: list[str], *, cwd: Path | None = None, timeout: float | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=cwd, timeout=timeout, creationflags=_NOWIN,
        )
    except FileNotFoundError as e:
        raise MediaError(f"Required program not found: {cmd[0]}") from e
    except subprocess.TimeoutExpired as e:
        raise MediaError(f"{Path(cmd[0]).name} timed out after {timeout:.0f}s") from e


@dataclass
class Probe:
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    has_video: bool


def probe(path: str | Path) -> Probe:
    r = run([config.ffprobe(), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    if r.returncode != 0:
        raise MediaError(f"Cannot read media file: {r.stderr.strip()[-300:]}")
    info = json.loads(r.stdout or "{}")
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur = float(info.get("format", {}).get("duration") or (v or {}).get("duration") or 0)
    fps = 0.0
    if v and v.get("avg_frame_rate", "0/0") not in ("0/0", ""):
        n, _, d = v["avg_frame_rate"].partition("/")
        fps = float(n) / float(d or 1) if float(d or 1) else 0.0
    return Probe(dur, int((v or {}).get("width", 0)), int((v or {}).get("height", 0)), fps, a is not None, v is not None)


def extract_audio(src: str | Path, dst: Path) -> None:
    """16 kHz mono WAV for speech recognition."""
    r = run([config.ffmpeg(), "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)])
    if r.returncode != 0:
        raise MediaError(f"Audio extraction failed: {r.stderr.strip()[-300:]}")
