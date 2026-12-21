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


def cookies_path() -> Path:
    return config.DATA / "cookies.txt"


def save_cookies(text: str) -> None:
    """Keep only the YouTube lines of an exported cookies.txt, so logins to other sites are never stored."""
    keep, names = [], set()
    for line in text.lstrip("\ufeff").splitlines():
        f = line.removeprefix("#HttpOnly_").split("\t")
        if len(f) == 7 and ("." + f[0].lstrip(".").lower()).endswith(".youtube.com"):
            keep.append(line)
            names.add(f[5])
    if not keep:
        raise MediaError("No YouTube cookies in that file. Export it from a youtube.com tab in cookies.txt (Netscape) format.")
    if "LOGIN_INFO" not in names or not names & {"SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"}:
        raise MediaError("That file has no YouTube sign-in. Sign in to youtube.com first, then export again.")
    config.DATA.mkdir(parents=True, exist_ok=True)
    cookies_path().write_text("# Netscape HTTP Cookie File\n" + "\n".join(keep) + "\n", encoding="utf-8")


def download(url: str, dest_dir: Path, on_progress: Callable[[float], None], cancelled: Callable[[], bool]) -> tuple[Path, dict]:
    import yt_dlp

    check_disk(dest_dir)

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
    }
    opts = {k: v for k, v in opts.items() if v is not None}

    def fetch(extra: dict) -> dict:
        with yt_dlp.YoutubeDL(opts | extra) as ydl:
            return ydl.extract_info(url, download=True)

    signed_in = cookies_path().is_file()
    try:
        try:
            info = fetch({})
        except yt_dlp.utils.DownloadError as e:
            if not signed_in or "Sign in to confirm" not in str(e):
                raise
            info = fetch({"cookiefile": str(cookies_path())})  # only when YouTube insists, to use the account sparingly
    except yt_dlp.utils.DownloadCancelled:
        raise
    except Exception as e:  # yt-dlp raises many types; surface a readable message
        if "Sign in to confirm" in str(e):
            raise MediaError(
                "YouTube did not accept your saved sign-in for this video. It may have expired, or the account may not be "
                "age-verified. Add a fresh one under YouTube sign-in in Settings, then retry." if signed_in else
                "YouTube only gives this video to a signed-in account. Add yours under YouTube sign-in in Settings, then retry.") from e
        raise MediaError(f"Download failed: {str(e)[:300]}") from e
    files = sorted(dest_dir.glob("source.*"), key=lambda p: p.stat().st_size, reverse=True)
    files = [f for f in files if f.suffix.lower() in VIDEO_EXT]
    if not files:
        raise MediaError("Download finished but no video file was produced.")
    return files[0], {"title": info.get("title"), "uploader": info.get("uploader"), "duration": info.get("duration")}
