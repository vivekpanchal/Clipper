"""Paths and user settings. Settings live in <data>/settings.json; secrets live in the OS keyring."""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
from pathlib import Path
from threading import RLock

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("CLIPPER_DATA", ROOT / "data"))

DEFAULTS: dict = {
    "llm": {
        "provider": "ollama",  # a preset id from llm.PRESETS; the old "openai_compat" is migrated on load
        "base_url": "http://localhost:11434",
        "model": "gemma3:12b",
        "num_ctx": 16384,
        "timeout_s": 900,
        "consented": [],  # providers the user agreed to send transcripts to
    },
    "asr": {"model": "large-v3-turbo", "device": "auto", "compute_type": "float16", "language": None},
    "clips": {"min_s": 25, "target_s": 45, "max_s": 58, "count": 8, "under_60": True},
    "render": {"encoder": "auto", "cq": 21, "preset": "p5"},
    "publish": {
        "mode": "self",  # "self" (Postiz on this computer or your server) or "cloud" (Postiz Cloud)
        "base_url": "http://localhost:4007/api/public/v1",  # the self-hosted address; cloud always uses publish.CLOUD_URL
        "consented": False,  # the user agreed that videos and captions are uploaded to Postiz
        "defaults": {
            "youtube": {"visibility": "private", "made_for_kids": False},
            "tiktok": {"privacy": "SELF_ONLY", "method": "UPLOAD"},
            "instagram": {"post_type": "post"},  # "post" is a Reel for a single video
        },
        "last_channels": [],
    },
}

_lock = RLock()  # get_settings may write (migration) while update_settings holds the lock


SHORT_MAX_S = 59.5  # finished length: YouTube blocks a Short over 60 s worldwide when it gets a copyright claim
CLIP_MAX_S = 58.0  # leaves room for the pre-roll and post-roll added around the first and last word


def clip_limits(settings: dict) -> dict:
    """The clip settings to use when picking moments, held under a minute while `under_60` is on."""
    c = dict(settings["clips"])
    if c["under_60"] and c["max_s"] > CLIP_MAX_S:
        c["max_s"] = CLIP_MAX_S
        if c["target_s"] > CLIP_MAX_S:
            c["target_s"] = 45
        c["min_s"] = min(c["min_s"], c["target_s"])
    return c


def _merge(base: dict, patch: dict) -> dict:
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def settings_path() -> Path:
    return DATA / "settings.json"


def _read() -> dict:
    out = copy.deepcopy(DEFAULTS)
    p = settings_path()
    if p.exists():
        try:
            _merge(out, json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass  # corrupt settings fall back to defaults rather than blocking the app
    return out


def get_settings() -> dict:
    out = _read()
    if out["llm"]["provider"] == "openai_compat" or _pending_path().exists():
        out = _migrate_openai_compat()
    return out


def _write(cur: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = settings_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    tmp.replace(settings_path())


def update_settings(patch: dict) -> dict:
    with _lock:
        cur = get_settings()  # re-read (and migrated) inside the lock, so a concurrent write is not lost
        _merge(cur, patch)
        _write(cur)
    return cur


def infer_preset(base_url: str, *, has_key: bool = False) -> str:
    """Preset id for an old openai_compat base URL: the preset on the same host and port, else custom.
    A local server other than Ollama that was used with a key becomes custom, since local presets take no key."""
    from urllib.parse import urlparse

    from .llm import PRESETS, is_local_url

    try:
        u = urlparse(base_url.strip())
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return "custom"
    for p in PRESETS:
        if not p["base_url"] or p["id"] == "custom":
            continue
        pu = urlparse(p["base_url"])
        if p["local"]:
            if is_local_url(base_url) and port == pu.port and (p["id"] == "ollama" or not has_key):
                return p["id"]
        elif host == pu.hostname:
            return p["id"]
    return "custom"


def _pending_path() -> Path:
    """Names the keyring slot the legacy "llm" key still has to move to, while the key store refuses the move."""
    return DATA / "legacy_key_pending"


def _migrate_openai_compat() -> dict:
    """One-time upgrade: provider openai_compat becomes a preset, and the single legacy "llm" key moves to that
    preset's own slot. The user already chose to send transcripts there, so the preset counts as consented.
    The settings are written at once; if the key store fails, the pending move is recorded in a file and retried
    on every load until it succeeds, so the key is never orphaned. Idempotent."""
    from .llm import accepts_key

    with _lock:
        cur = _read()  # re-read inside the lock: another thread may have migrated or written meanwhile
        llm = cur["llm"]
        if llm["provider"] == "openai_compat":
            pid = infer_preset(llm.get("base_url") or "", has_key=_legacy_key_present())
            llm["provider"] = pid
            if pid == "ollama":  # the native adapter adds /api/... itself
                llm["base_url"] = re.sub(r"/v1$", "", (llm.get("base_url") or "").strip().rstrip("/"))
            consented = [c for c in llm.get("consented") or [] if isinstance(c, str)]
            llm["consented"] = consented if pid in consented else [*consented, pid]
            if accepts_key(pid):  # local presets take no key: leave the legacy one alone
                DATA.mkdir(parents=True, exist_ok=True)
                _pending_path().write_text(f"llm:{pid}", encoding="utf-8")  # before the settings, so a crash still retries
            _write(cur)
        pending = _pending_path()
        if pending.exists():
            try:
                _move_legacy_key(pending.read_text(encoding="utf-8").strip())
                pending.unlink(missing_ok=True)
            except Exception:
                pass  # keyring locked or failing: try again on the next load
    return cur


def _legacy_key_present() -> bool:
    try:
        import keyring
        from keyring.errors import NoKeyringError
    except ImportError:
        return False
    try:
        return bool(keyring.get_password("clipper", "llm"))
    except NoKeyringError:
        return False
    except Exception:
        return True  # cannot tell: assume there is one, so it is not stranded on a preset that takes no key


def _move_legacy_key(dest: str) -> None:
    try:
        import keyring
        from keyring.errors import NoKeyringError
    except ImportError:
        return
    try:
        old = keyring.get_password("clipper", "llm")
    except NoKeyringError:
        return  # no key store, so no key to move
    if not old:
        return
    if not keyring.get_password("clipper", dest):
        keyring.set_password("clipper", dest, old)
    try:
        keyring.delete_password("clipper", "llm")
    except Exception:
        pass  # the copy is in place; a stale legacy entry is harmless


def get_api_key(name: str) -> str | None:
    try:
        import keyring

        return keyring.get_password("clipper", name)
    except Exception:  # no usable keyring backend: local models need no key
        return None


def set_api_key(value: str, name: str) -> None:
    import keyring

    keyring.set_password("clipper", name, value)


def delete_api_key(name: str) -> None:
    import keyring
    from keyring.errors import PasswordDeleteError

    try:
        keyring.delete_password("clipper", name)
    except PasswordDeleteError:
        pass  # nothing stored


def ffmpeg() -> str:
    return os.environ.get("CLIPPER_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"


def ffprobe() -> str:
    return os.environ.get("CLIPPER_FFPROBE") or shutil.which("ffprobe") or "ffprobe"


def project_dir(pid: str) -> Path:
    d = DATA / "projects" / pid
    d.mkdir(parents=True, exist_ok=True)
    return d
