"""Source acquisition: yt-dlp for URLs, direct reference for local files."""
from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from . import config
from .media import MediaError

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


def is_url(s: str) -> bool:
    return s.lower().startswith(("http://", "https://"))


def check_disk(dest: Path, need_gb: float = 3.0) -> None:
    free = shutil.disk_usage(dest).free / 1e9
    if free < need_gb:
        raise MediaError(f"Only {free:.1f} GB free on the data drive; need about {need_gb:.0f} GB.")


def validate_local(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_file():
        raise MediaError(f"File not found: {path}")
    if p.suffix.lower() not in VIDEO_EXT:
        raise MediaError(f"Unsupported file type {p.suffix}. Use MP4, MOV or MKV.")
    return p


def download(url: str, dest_dir: Path, on_progress: Callable[[float], None], cancelled: Callable[[], bool]) -> tuple[Path, dict]:
    import yt_dlp

    check_disk(dest_dir)
    cookies = config.DATA / "cookies.txt"  # optional, exported by the user: YouTube wants a sign-in for some videos

    def hook(d: dict) -> None:
        if cancelled():
            raise yt_dlp.utils.DownloadCancelled("cancelled")
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                on_progress(min(1.0, d.get("downloaded_bytes", 0) / total))

    opts = {
        "format": "bv*[height<=1080][vcodec^=avc1]+ba[acodec^=mp4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(dest_dir / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
        "ffmpeg_location": str(Path(config.ffmpeg()).parent) if Path(config.ffmpeg()).parent != Path(".") else None,
        "js_runtimes": {"node": {}},
        "retries": 5,
        "cookiefile": str(cookies) if cookies.is_file() else None,
    }
    opts = {k: v for k, v in opts.items() if v is not None}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadCancelled:
        raise
    except Exception as e:  # yt-dlp raises many types; surface a readable message
        if "confirm your age" in str(e):
            hint = "The sign-in in {} did not work; export it again" if cookies.is_file() else "Save your YouTube cookies as {}"
            raise MediaError(f"This video is age-restricted, so YouTube needs a signed-in account. {hint.format(cookies)}, "
                             "or download the video yourself and paste its file path.") from e
        raise MediaError(f"Download failed: {str(e)[:300]}") from e
    files = sorted(dest_dir.glob("source.*"), key=lambda p: p.stat().st_size, reverse=True)
    files = [f for f in files if f.suffix.lower() in VIDEO_EXT]
    if not files:
        raise MediaError("Download finished but no video file was produced.")
    return files[0], {"title": info.get("title"), "uploader": info.get("uploader"), "duration": info.get("duration")}
