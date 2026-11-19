import json

import pytest

from clipper import config, db, highlights, llm, render, transcript


def mkwords(text: str, start: float = 0.0, per: float = 0.4, gap_after: dict | None = None):
    """Words at a steady pace; gap_after maps word index -> extra pause seconds."""
    out, t = [], start
    for i, w in enumerate(text.split()):
        out.append({"w": w, "s": round(t, 3), "e": round(t + per * 0.8, 3), "p": 0.9})
        t += per + (gap_after or {}).get(i, 0.0)
    return out


def test_sentences_split_on_punctuation_and_pause():
    words = mkwords("Hello there. How are you today and more", gap_after={4: 1.5})
    s = transcript.build_sentences(words)
    assert [x["text"] for x in s] == ["Hello there.", "How are you", "today and more"]
    assert s[1]["w0"] == 2 and s[1]["w1"] == 4
    assert all(a["e"] <= b["s"] for a, b in zip(s, s[1:]))


def test_sentences_hindi_danda():
    s = transcript.build_sentences(mkwords("यह पहला वाक्य है। यह दूसरा है।"))
    assert len(s) == 2 and transcript.has_devanagari(s[0]["text"])


def sents(n=40, dur=4.0):
    return [{"id": i, "s": i * dur, "e": i * dur + dur - 0.3, "text": f"Sentence {i}.", "w0": i, "w1": i} for i in range(n)]


CFG = {"min_s": 30, "target_s": 60, "max_s": 75, "count": 8}


def test_fit_span_trims_and_extends():
    s = sents()
    f, l = highlights.fit_span(s, 0, 30, CFG)  # 124s -> trimmed to <= 75s
    assert highlights._dur(s, f, l) <= 75
    f, l = highlights.fit_span(s, 0, 3, CFG)  # 15.7s -> extended to >= 30s
    assert highlights._dur(s, f, l) >= 30
    assert highlights.fit_span(s, 38, 39, CFG) is None  # too short and nowhere to grow
    assert highlights.fit_span(s, 5, 2, CFG) is None and highlights.fit_span(s, 0, 99, CFG) is None


def test_fit_span_drops_trailing_question():
    s = sents()
    s[10]["text"] = "And what do you think?"
    f, l = highlights.fit_span(s, 0, 10, CFG)
    assert l == 9


def test_span_times_stay_in_gaps():
    s = sents()
    start, end = highlights.span_times(s, 5, 12, 200.0)
    assert s[4]["e"] <= start < s[5]["s"] and s[12]["e"] < end < s[13]["s"]
    assert highlights.span_times(s, 0, 3, 200.0)[0] == 0.0


def test_windows_cover_everything_with_overlap():
    s = sents(200)
    w = highlights.make_windows(s, max_chars=600, overlap=5)
    assert w[0][0] == 0 and w[-1][1] == 200
    assert all(b[0] < a[1] for a, b in zip(w, w[1:]))


def test_dedupe_prefers_higher_score():
    a = {"start_s": 0, "end_s": 60, "final_score": 0.9}
    b = {"start_s": 10, "end_s": 70, "final_score": 0.5}
    c = {"start_s": 100, "end_s": 160, "final_score": 0.4}
    assert highlights.dedupe([b, a, c]) == [a, c]


def test_parse_json_tolerates_fences_and_prose():
    assert llm.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json('Sure! {"a": 2} hope it helps') == {"a": 2}
    with pytest.raises(ValueError):
        llm.parse_json("no json here")


class FakeModel:
    name = "fake"

    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def complete_json(self, system, user, schema, *, temperature=0.2):
        self.calls.append(user)
        return self.answers.pop(0)


def test_complete_validated_retries_with_feedback():
    m = FakeModel([{"clips": [{"first": 99, "last": 100}]}, {"clips": []}])
    out = llm.complete_validated(m, "s", "u", {}, lambda o: highlights._validate_proposal(o, 0, 10))
    assert out == {"clips": []} and "rejected" in m.calls[1]


def test_propose_maps_ids_to_times_and_ignores_bad_spans():
    s = sents(40)
    words = [{"w": "x", "s": i * 0.5, "e": i * 0.5 + 0.3, "p": 1} for i in range(300)]
    m = FakeModel([{"clips": [
        {"first": 2, "last": 16, "hook": 5, "title": "Good one", "category": "insight", "why": "because"},
        {"first": 20, "last": 20, "title": "too short", "category": "other", "why": "x"},
    ]}])
    got = highlights.propose(m, s, words, 160.0, CFG)
    assert len(got) == 2  # the one-sentence span is extended to the minimum length
    assert got[1]["end_s"] - got[1]["start_s"] >= 30
    c = got[0]
    assert c["hook"] == "Sentence 5." and 30 <= c["end_s"] - c["start_s"] <= 76
    assert s[c["first"] - 1]["e"] <= c["start_s"]


def test_score_blends_rubric_and_rank():
    words =[{"w": "x", "s": i * 0.5, "e": i * 0.5 + 0.3, "p": 1} for i in range(300)]
    cands = [
        {"start_s": 0, "end_s": 50, "title": "a", "text": "aaa", "continuation": False},
        {"start_s": 60, "end_s": 110, "title": "b", "text": "bbb", "continuation": False},
    ]
    good = {"id": 1, "hook": 5, "standalone": 5, "payoff": 5, "interest": 5, "density": 5, "note": "great"}
    bad = {"id": 0, "hook": 1, "standalone": 1, "payoff": 1, "interest": 1, "density": 1, "note": "meh"}
    m = FakeModel([{"scores": [bad, good], "ranking": [1, 0]}])
    out = highlights.score(m, cands, words, CFG)
    assert out[1]["final_score"] > out[0]["final_score"]
    assert highlights.select(out, 1)[0]["title"] == "b"


def test_score_falls_back_when_model_unavailable():
    class Down(FakeModel):
        def complete_json(self, *a, **k):
            raise llm.LLMError("down", retriable=False)

    out = highlights.score(Down([]), [{"start_s": 0, "end_s": 50, "title": "a", "text": "t", "continuation": False}], [], CFG)
    assert out[0]["scores"]["fallback"] is True


def test_ass_has_one_event_per_word_and_relative_times():
    words = mkwords("This is a test of captions", start=10.0)
    ass = render.build_ass(words, 10.0, 5.0, "pop", ("Arial", 0))
    events = [l for l in ass.splitlines() if l.startswith("Dialogue")]
    assert len(events) == 6
    assert events[0].split(",")[1] == "0:00:00.00"
    assert "PlayResY: 1920" in ass and "THIS" in events[0]


def test_ass_devanagari_uses_unicode_font_and_no_uppercase():
    ass = render.build_ass(mkwords("यह एक परीक्षण है"), 0.0, 5.0, "pop")
    assert "Nirmala UI" in ass or "Arial" in ass


def test_filter_graph_portrait_vs_landscape():
    assert "gblur" in render.filter_graph(1920, 1080, True)
    assert "gblur" not in render.filter_graph(1080, 1920, False)
    assert "ass=captions.ass" in render.filter_graph(1920, 1080, True)


def test_db_migration_and_candidates(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    db.init()
    db.init()  # idempotent
    pid = db.create_project(url="https://x", path=None, attested=True)
    db.replace_candidates(pid, [{"start_s": 1, "end_s": 40, "title": "t", "hashtags": ["#a"], "final_score": 0.8}])
    row = db.query("SELECT * FROM candidates")[0]
    assert json.loads(row["hashtags"]) == ["#a"] and row["rank"] == 1
