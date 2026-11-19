"""Paths and user settings. Settings live in <data>/settings.json; secrets live in the OS keyring."""
from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path
from threading import Lock

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("CLIPPER_DATA", ROOT / "data"))

DEFAULTS: dict = {
    "llm": {
        "provider": "ollama",  # ollama | openai_compat
        "base_url": "http://localhost:11434",
        "model": "gemma3:12b",
        "num_ctx": 16384,
        "timeout_s": 900,
    },
    "asr": {"model": "large-v3-turbo", "device": "auto", "compute_type": "float16", "language": None},
    "clips": {"min_s": 30, "target_s": 60, "max_s": 75, "count": 8},
    "render": {"encoder": "auto", "cq": 21, "preset": "p5"},
}

_lock = Lock()


def _merge(base: dict, patch: dict) -> dict:
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def settings_path() -> Path:
    return DATA / "settings.json"


def get_settings() -> dict:
    out = copy.deepcopy(DEFAULTS)
    p = settings_path()
    if p.exists():
        try:
            _merge(out, json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass  # corrupt settings fall back to defaults rather than blocking the app
    return out


def update_settings(patch: dict) -> dict:
    with _lock:
        cur = get_settings()
        _merge(cur, patch)
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = settings_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        tmp.replace(settings_path())
    return cur


def get_api_key(name: str = "llm") -> str | None:
    try:
        import keyring

        return keyring.get_password("clipper", name)
    except Exception:  # no usable keyring backend: local models need no key
        return None


def set_api_key(value: str, name: str = "llm") -> None:
    import keyring

    keyring.set_password("clipper", name, value)


def ffmpeg() -> str:
    return os.environ.get("CLIPPER_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"


def ffprobe() -> str:
    return os.environ.get("CLIPPER_FFPROBE") or shutil.which("ffprobe") or "ffprobe"


def project_dir(pid: str) -> Path:
    d = DATA / "projects" / pid
    d.mkdir(parents=True, exist_ok=True)
    return d
