"""Speech recognition with faster-whisper: word timestamps, VAD, GPU with CPU fallback."""
from __future__ import annotations

import gc
import os
from collections.abc import Callable
from pathlib import Path

from .media import MediaError

_dll_ready = False


def _setup_cuda_dlls() -> None:
    """faster-whisper (CTranslate2) needs cuBLAS 12 / cuDNN 9; they ship as pip wheels on Windows."""
    global _dll_ready
    if _dll_ready or os.name != "nt":
        return
    _dll_ready = True
    try:
        import nvidia.cublas
        import nvidia.cudnn
    except ImportError:
        return
    for pkg in (nvidia.cublas, nvidia.cudnn):
        for base in pkg.__path__:
            b = Path(base) / "bin"
            if b.is_dir():
                os.add_dll_directory(str(b))
                os.environ["PATH"] = str(b) + os.pathsep + os.environ["PATH"]


def _cuda_available() -> bool:
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def load_model(name: str, device: str, compute_type: str):
    from faster_whisper import WhisperModel

    _setup_cuda_dlls()
    use_cuda = device == "cuda" or (device == "auto" and _cuda_available())
    if use_cuda:
        try:
            return WhisperModel(name, device="cuda", compute_type=compute_type), "cuda"
        except Exception:
            pass  # fall through to CPU
    ct = "int8" if compute_type in ("float16", "int8_float16") else compute_type
    return WhisperModel(name, device="cpu", compute_type=ct, cpu_threads=max(2, (os.cpu_count() or 4) - 2)), "cpu"


def load_wav(path: Path):
    """16 kHz mono PCM WAV -> float32 samples. Avoids faster-whisper's PyAV decode path."""
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise MediaError("Internal audio file has an unexpected format.")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(
    audio: Path,
    duration: float,
    cfg: dict,
    on_progress: Callable[[float], None],
    cancelled: Callable[[], bool],
) -> dict:
    """Return {"language", "duration", "device", "words": [{w, s, e, p}]}."""
    model, device = load_model(cfg["model"], cfg["device"], cfg["compute_type"])
    try:
        segments, info = model.transcribe(
            load_wav(audio),
            language=cfg.get("language") or None,
            vad_filter=True,
            word_timestamps=True,
            condition_on_previous_text=False,
            beam_size=5,
        )
        words: list[dict] = []
        for seg in segments:
            if cancelled():
                raise MediaError("Cancelled")
            for w in seg.words or []:
                text = w.word.strip()
                if text:
                    words.append({"w": text, "s": round(w.start, 3), "e": round(w.end, 3), "p": round(w.probability, 3)})
            if duration:
                on_progress(min(1.0, seg.end / duration))
        return {"language": info.language, "language_prob": round(info.language_probability, 3), "duration": duration, "device": device, "words": words}
    finally:
        del model
        gc.collect()  # release VRAM before the LLM stage loads
