"""Turn word timestamps into sentences. All times in seconds from the start of the source."""
from __future__ import annotations

import re

TERMINAL = re.compile(r"[.?!।…]+[\"')\]”]*$")  # includes the Devanagari danda
GAP_BREAK = 0.8
MAX_WORDS = 45


def build_sentences(words: list[dict]) -> list[dict]:
    """Split on terminal punctuation, long pauses, or a length cap.

    Each sentence: {id, s, e, text, w0, w1} where w0..w1 (inclusive) index into `words`.
    """
    sents: list[dict] = []
    start = 0
    for i, w in enumerate(words):
        last = i == len(words) - 1
        gap = (words[i + 1]["s"] - w["e"]) if not last else 0.0
        count = i - start + 1
        if last or TERMINAL.search(w["w"]) or gap > GAP_BREAK or count >= MAX_WORDS:
            chunk = words[start : i + 1]
            sents.append(
                {
                    "id": len(sents),
                    "s": chunk[0]["s"],
                    "e": chunk[-1]["e"],
                    "text": " ".join(x["w"] for x in chunk),
                    "w0": start,
                    "w1": i,
                }
            )
            start = i + 1
    return sents


def words_in_range(words: list[dict], start: float, end: float) -> list[dict]:
    """Words whose midpoint lies inside [start, end]."""
    return [w for w in words if start <= (w["s"] + w["e"]) / 2 <= end]


def has_devanagari(text: str) -> bool:
    return any("ऀ" <= ch <= "ॿ" for ch in text)
