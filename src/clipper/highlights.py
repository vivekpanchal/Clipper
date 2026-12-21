"""Highlight funnel.

1. windows of sentences -> LLM proposes spans as sentence IDs (the model never invents timestamps)
2. code maps IDs to word-accurate times, fits the duration range, rejects bad boundaries
3. cheap non-LLM features
4. one listwise LLM call scores every finalist on a rubric and ranks them against each other
5. blend, drop overlaps, keep the top N
"""
from __future__ import annotations

import re
from collections.abc import Callable

from . import llm, transcript

CATEGORIES = ["insight", "story", "funny", "emotional", "surprising", "advice", "opinion", "news", "gameplay", "other"]
RUBRIC = {"hook": 0.25, "standalone": 0.25, "payoff": 0.20, "interest": 0.20, "density": 0.10}
BLEND = {"rubric": 0.70, "rank": 0.15, "features": 0.15}
PRE_ROLL, POST_ROLL = 0.12, 0.30
CONTINUATION = re.compile(r"^(and|but|so|because|which|that|then|also|or|yet|anyway)\b", re.I)

PROPOSE_SCHEMA = {
    "type": "object",
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "first": {"type": "integer"},
                    "last": {"type": "integer"},
                    "hook": {"type": "integer"},
                    "title": {"type": "string"},
                    "category": {"type": "string", "enum": CATEGORIES},
                    "why": {"type": "string"},
                },
                "required": ["first", "last", "title", "category", "why"],
            },
        }
    },
    "required": ["clips"],
}

SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    **{k: {"type": "integer"} for k in RUBRIC},
                    "note": {"type": "string"},
                },
                "required": ["id", *RUBRIC, "note"],
            },
        },
        "ranking": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["scores", "ranking"],
}

PROPOSE_SYSTEM = """You are a senior short-form video editor choosing clips for YouTube Shorts and Instagram Reels.
You receive a transcript as lines `id|mm:ss|text`. Choose segments that work as standalone vertical clips.

A good clip:
- opens on a strong hook: a bold claim, a question, a surprise, a story start, or a clear promise
- makes sense without the rest of the video: no unexplained references to things said earlier
- stays on one idea and builds to a payoff, takeaway, punchline or conclusion
- starts at the beginning of a thought and ends right after the payoff, never mid-sentence
- does NOT end on a question that is answered later, and does NOT end on filler or thanks

Rules:
- Return `first` and `last` as line ids from the transcript (inclusive). Use the ids, never timestamps.
- Each clip should last about {target} seconds and must be between {min} and {max} seconds (use the mm:ss values to check).
- `hook` is the id of the single most attention-grabbing line inside the clip.
- Clips must not overlap each other.
- Write `title` (max 70 characters) and `why` (one sentence) in the same language as the transcript.
- Return at most {k} clips. Return fewer, or none, if nothing is genuinely good. Quality over quantity."""

SCORE_SYSTEM = """You are a strict judge of short-form video clips for YouTube Shorts and Instagram Reels.
You receive candidate clips (id, duration, title, transcript text). Score each from 0 to 5 (integers) on:
- hook: how strongly the first seconds grab attention
- standalone: makes sense with no other context
- payoff: delivers a clear takeaway, punchline, or satisfying conclusion
- interest: entertaining, surprising, emotional or genuinely useful to a general viewer
- density: little filler, rambling or dead air
Be critical: 5 is rare, most clips deserve 2-3. Give a short `note` (max 12 words) for each.
Also return `ranking`: all candidate ids ordered best first. Compare the clips against each other."""

PACKAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "title": {"type": "string"},
                    "shorts_description": {"type": "string"},
                    "reels_caption": {"type": "string"},
                    "hashtags": {"type": "array", "items": {"type": "string"}},
                    "thumb_text": {"type": "string"},
                    "hook": {"type": "string"},
                },
                "required": ["id", "title", "shorts_description", "reels_caption", "hashtags", "thumb_text", "hook"],
            },
        }
    },
    "required": ["items"],
}

PACKAGE_SYSTEM = """You write publishing copy for short vertical videos. For each clip (id, transcript) return:
- title: catchy, max 70 characters, no clickbait lies
- shorts_description: 1-2 sentences for YouTube Shorts
- reels_caption: a punchy Instagram caption of 1-3 short lines
- hashtags: 5-8 relevant hashtags, each starting with #
- thumb_text: 2-5 words for the thumbnail
- hook: the best opening line to show on screen (max 12 words)
Write in the same language as the clip transcript."""


def mmss(t: float) -> str:
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


def make_windows(sents: list[dict], max_chars: int = 12000, overlap: int = 10) -> list[tuple[int, int]]:
    """Index ranges [i, j) of sentences; consecutive windows overlap so spans on a seam are not lost."""
    out: list[tuple[int, int]] = []
    i, n = 0, len(sents)
    while i < n:
        j, size = i, 0
        while j < n and (size + len(sents[j]["text"]) + 12 <= max_chars or j == i):
            size += len(sents[j]["text"]) + 12
            j += 1
        out.append((i, j))
        if j >= n:
            break
        i = max(j - overlap, i + 1)
    return out


def _dur(sents: list[dict], a: int, b: int) -> float:
    return sents[b]["e"] - sents[a]["s"]


def fit_span(sents: list[dict], first: int, last: int, cfg: dict) -> tuple[int, int] | None:
    """Make the span fit [min, max] seconds on sentence edges, or return None."""
    n = len(sents)
    if not (0 <= first <= last < n):
        return None
    lo, hi = cfg["min_s"], cfg["max_s"]
    while _dur(sents, first, last) > hi and last > first:
        last -= 1
    while last + 1 < n and _dur(sents, first, last) < lo and _dur(sents, first, last + 1) <= hi:
        last += 1
    if _dur(sents, first, last) < lo * 0.8:
        return None
    if last > first and sents[last]["text"].rstrip().endswith("?") and _dur(sents, first, last - 1) >= lo * 0.8:
        last -= 1  # a trailing question belongs to the next topic
    return first, last


def span_times(sents: list[dict], first: int, last: int, total: float) -> tuple[float, float]:
    prev_e = sents[first - 1]["e"] if first > 0 else 0.0
    next_s = sents[last + 1]["s"] if last + 1 < len(sents) else total
    start = max(sents[first]["s"] - PRE_ROLL, prev_e, 0.0)
    end = min(sents[last]["e"] + POST_ROLL, next_s - 0.02, total) if next_s - 0.02 > sents[last]["e"] else sents[last]["e"]
    return round(start, 3), round(end, 3)


def features(words: list[dict], text: str, start: float, end: float) -> dict:
    dur = max(end - start, 0.1)
    inside = transcript.words_in_range(words, start, end)
    spoken = sum(w["e"] - w["s"] for w in inside)
    rate = len(inside) / dur
    pause_ratio = max(0.0, 1.0 - spoken / dur)
    rate_score = max(0.0, 1.0 - abs(rate - 2.8) / 2.8)  # conversational English is about 2.5-3 words/s (untuned prior)
    pause_score = max(0.0, 1.0 - pause_ratio / 0.35)
    return {
        "rate": round(rate, 2),
        "pause_ratio": round(pause_ratio, 2),
        "questions": text.count("?"),
        "exclaims": text.count("!"),
        "score": round(0.5 * rate_score + 0.5 * pause_score, 3),
    }


def _validate_proposal(out: dict, lo_id: int, hi_id: int) -> None:
    clips = out.get("clips")
    if not isinstance(clips, list):
        raise ValueError("`clips` must be a list")
    for c in clips:
        f, l = c.get("first"), c.get("last")
        if not (isinstance(f, int) and isinstance(l, int) and lo_id <= f <= l <= hi_id):
            raise ValueError(f"first/last must be line ids between {lo_id} and {hi_id} with first <= last, got {f}, {l}")


def propose(
    model: llm.TextModel,
    sents: list[dict],
    words: list[dict],
    total: float,
    cfg: dict,
    log: Callable[[str], None] = lambda m: None,
    progress: Callable[[float], None] = lambda p: None,
) -> list[dict]:
    wins = make_windows(sents)
    share_total = max(1, len(sents))
    found: list[dict] = []
    for wi, (a, b) in enumerate(wins):
        k = max(2, round(cfg["count"] * 1.8 * (b - a) / share_total) + 1)
        lines = "\n".join(f"{s['id']}|{mmss(s['s'])}|{s['text']}" for s in sents[a:b])
        system = PROPOSE_SYSTEM.format(target=cfg["target_s"], min=cfg["min_s"], max=cfg["max_s"], k=k)
        try:
            out = llm.complete_validated(model, system, lines, PROPOSE_SCHEMA, lambda o: _validate_proposal(o, a, b - 1))
        except llm.LLMError as e:
            if e.code in llm.FATAL_CODES:  # every window would fail the same way
                raise
            log(f"window {wi + 1}/{len(wins)} skipped: {e}")
            continue
        for c in out["clips"]:
            fitted = fit_span(sents, c["first"], c["last"], cfg)
            if not fitted:
                continue
            f, l = fitted
            start, end = span_times(sents, f, l, total)
            hook_id = c.get("hook") if isinstance(c.get("hook"), int) and f <= c.get("hook", -1) <= l else f
            found.append(
                {
                    "first": f, "last": l, "start_s": start, "end_s": end,
                    "title": (c.get("title") or "").strip()[:100], "category": c.get("category", "other"),
                    "why": (c.get("why") or "").strip(), "hook": sents[hook_id]["text"],
                    "text": " ".join(s["text"] for s in sents[f : l + 1]),
                    "continuation": bool(CONTINUATION.match(sents[f]["text"])),
                }
            )
        progress((wi + 1) / len(wins))
    return found


def overlap_ratio(a: dict, b: dict) -> float:
    inter = min(a["end_s"], b["end_s"]) - max(a["start_s"], b["start_s"])
    return max(0.0, inter) / max(1e-6, min(a["end_s"] - a["start_s"], b["end_s"] - b["start_s"]))


def dedupe(cands: list[dict], threshold: float = 0.5) -> list[dict]:
    kept: list[dict] = []
    for c in sorted(cands, key=lambda c: (-c.get("final_score", 0.0), c["start_s"])):
        if all(overlap_ratio(c, k) <= threshold for k in kept):
            kept.append(c)
    return kept


def score(model: llm.TextModel, cands: list[dict], words: list[dict], cfg: dict, log: Callable[[str], None] = lambda m: None) -> list[dict]:
    """Rubric + listwise ranking in a single call so scores are comparable across the whole video."""
    for i, c in enumerate(cands):
        c["cid"] = i
        c["feat"] = features(words, c["text"], c["start_s"], c["end_s"])
    n = len(cands)
    if n == 0:
        return []
    body = "\n\n".join(
        f"[{c['cid']}] {c['end_s'] - c['start_s']:.0f}s | {c['title']}\n{c['text'][:900]}" for c in cands
    )

    def validate(o: dict) -> None:
        ids = {s.get("id") for s in o.get("scores", [])}
        if not ids <= set(range(n)) or not ids:
            raise ValueError(f"score ids must be among 0..{n - 1}")
        for s in o["scores"]:
            for k in RUBRIC:
                if not isinstance(s.get(k), int) or not 0 <= s[k] <= 5:
                    raise ValueError(f"{k} must be an integer 0-5")

    try:
        out = llm.complete_validated(model, SCORE_SYSTEM, body, SCORE_SCHEMA, validate)
        by_id = {s["id"]: s for s in out["scores"]}
        order = [i for i in out.get("ranking", []) if isinstance(i, int) and 0 <= i < n]
        rank_pos = {cid: p for p, cid in enumerate(dict.fromkeys(order))}
        fallback = False
    except llm.LLMError as e:
        log(f"scoring failed, using neutral scores: {e}")
        by_id, rank_pos, fallback = {}, {}, True
    for c in cands:
        s = by_id.get(c["cid"])
        rubric = sum(RUBRIC[k] * s[k] / 5 for k in RUBRIC) if s else 0.5
        rp = rank_pos.get(c["cid"])
        rank_score = 1.0 - rp / max(1, len(rank_pos) - 1) if rp is not None and len(rank_pos) > 1 else 0.5
        penalty = 0.1 if c["continuation"] else 0.0
        c["final_score"] = round(
            BLEND["rubric"] * rubric + BLEND["rank"] * rank_score + BLEND["features"] * c["feat"]["score"] - penalty, 4
        )
        c["scores"] = {
            "rubric": {k: s[k] for k in RUBRIC} if s else None,
            "note": s.get("note") if s else None,
            "rank_score": round(rank_score, 3),
            "features": c["feat"],
            "fallback": fallback,
        }
    return cands


def select(cands: list[dict], count: int) -> list[dict]:
    chosen = dedupe(cands)[:count]
    return sorted(chosen, key=lambda c: -c["final_score"])


def package(model: llm.TextModel, chosen: list[dict], log: Callable[[str], None] = lambda m: None) -> None:
    """Fill title / descriptions / hashtags / thumbnail text / hook in place. Failure keeps the proposal titles."""
    body = "\n\n".join(f"[{i}] {c['text'][:700]}" for i, c in enumerate(chosen))
    n = len(chosen)

    def validate(o: dict) -> None:
        if not isinstance(o.get("items"), list) or not o["items"]:
            raise ValueError("`items` must be a non-empty list")
        if any(not isinstance(x.get("id"), int) or not 0 <= x["id"] < n for x in o["items"]):
            raise ValueError(f"item ids must be among 0..{n - 1}")

    try:
        out = llm.complete_validated(model, PACKAGE_SYSTEM, body, PACKAGE_SCHEMA, validate)
    except llm.LLMError as e:
        log(f"packaging copy failed, keeping proposal titles: {e}")
        return
    for it in out["items"]:
        c = chosen[it["id"]]
        c["title"] = (it.get("title") or c["title"]).strip()[:100]
        c["shorts_description"] = it.get("shorts_description", "")
        c["reels_caption"] = it.get("reels_caption", "")
        c["hashtags"] = [h if h.startswith("#") else f"#{h}" for h in it.get("hashtags", []) if h.strip()][:10]
        c["thumb_text"] = it.get("thumb_text", "")
        c["hook"] = it.get("hook") or c["hook"]
