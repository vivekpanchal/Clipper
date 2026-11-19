# Feature Gap Analysis: AutoClip vs. our product

Evidence for AutoClip columns: see REVERSE_ENGINEERING_REPORT.md (VERIFIED unless noted). "Ours" is the target, not yet built.
Scope per project goal: YouTube Shorts and Instagram Reels, 9:16 first; English, Hindi, Hinglish; local-first.

## 1. Comparison by area

| Area | AutoClip (reference) | Our target | Gap type |
|---|---|---|---|
| Ingest | yt-dlp, local file, subtitle ladder | Same, plus ownership attestation, batch queue | Parity+ |
| Transcription | faster-whisper (default `base`, CPU int8), VAD, word timestamps captured; SenseVoice; cloud options | faster-whisper `large-v3`/`turbo` on GPU, word timestamps used everywhere, Hindi/Hinglish tested | Quality |
| Diarization | Transcript labels only | Audio diarization (local) feeding cropping and captions | Missing |
| Highlight signal | LLM on text only; per-window scores | Multi-stage funnel: LLM proposals + non-LLM features + global listwise rerank | Core differentiator |
| Boundaries | Sentence snap + silencedetect + optional LLM | Same ideas, driven by word timestamps and VAD instead of estimates inside a subtitle row | Quality |
| Hooks | Only in visual route | Explicit hook extraction and hook-first reordering option | Missing |
| Explanations | Short recommendation reason | Per-dimension rubric scores with reasons | Quality |
| Languages | Chinese-first prompts, CJK fonts | en/hi/hinglish prompt packs, Devanagari + Latin fonts | Localisation |
| Reframing | YuNet, 1 fps, x-axis only, <=2 faces | Face tracking at 5-10 fps with smoothing, y-axis and zoom, audio-driven active speaker | Quality |
| Layouts | fit/crop/blur/window | blur-fill, crop-follow, split (2 speakers), original; Shorts/Reels safe zones | Parity+ |
| Captions | ASS + Playwright HTML templates | ASS (libass) with word highlight from word timestamps; no browser dependency in MVP | Simplify |
| Render speed | 1 render worker, serial | GPU decode/encode, N parallel renders bounded by VRAM/NVENC sessions | Performance |
| Editor | Scene list, numeric times | Timeline with waveform, transcript-based trimming, caption text editing, crop keyframes | Core differentiator |
| Providers | 4 provider classes, same-provider fallback | Capability-based registry, cross-provider fallback, cost accounting | Architecture |
| Local LLM | Ollama/LM Studio via OpenAI base_url | Same plus capability probing and JSON-schema repair | Parity+ |
| Cost | Token estimate only | Tokens + optional currency, per-job budgets | Missing |
| Persistence | SQLite via `create_all` + JSON files | SQLite with migrations (Alembic); edits stored as versioned JSON in DB | Reliability |
| Resume | Content stages only | Every stage idempotent with content-hash cache keys; renders resumable at clip level | Reliability |
| Privacy | Plaintext keys, opt-out analytics | OS credential vault, no telemetry by default | Trust |
| Quality eval | 2 synthetic cases | Golden set + metrics (boundary completeness, human preference, JSON validity) run in CI | Missing |
| Export | Kit ZIP, direct publish (Bilibili etc.) | Shorts/Reels MP4 + metadata files + ZIP; publish APIs out of scope for MVP | Scope cut |
| Packaging | Tauri + bundled Python, NSIS, unsigned | Web+local API first; Tauri shell later; signing plan | Staged |

## 2. Prioritised improvements (>=15)

Scores: Impact (1-5), Complexity (1-5, lower easier), Runtime cost (extra processing time), AI cost (extra inference), Output gain. Priority = high impact / low complexity first.

| # | Improvement | Impact | Cmplx | Runtime | AI cost | Phase |
|---|---|---|---|---|---|---|
| 1 | Word-timestamp-driven cuts (cut on word edges + VAD pauses) | 5 | 2 | low | none | MVP |
| 2 | Sentence-ID based LLM output (model returns sentence indices, code maps to times) | 5 | 1 | none | none | MVP |
| 3 | Global listwise rerank of all finalists in one prompt | 5 | 2 | low | low | MVP |
| 4 | Rubric scoring (hook, standalone, payoff, emotion, info density) with integer scale and reasons | 5 | 2 | low | low | MVP |
| 5 | Non-LLM features: speech rate, pause density, energy variance, question/answer structure | 4 | 2 | low | none | MVP |
| 6 | English/Hindi/Hinglish prompt packs with golden tests | 5 | 2 | none | none | MVP |
| 7 | libass word-highlight captions from word timestamps | 4 | 2 | low | none | MVP |
| 8 | GPU Whisper (large-v3 / turbo, float16) | 5 | 1 | big speedup | none | MVP |
| 9 | NVENC render with software fallback; parallel clip renders | 4 | 2 | big speedup | none | MVP |
| 10 | Single-face tracking with EMA/Kalman smoothing, blur-fill fallback | 4 | 3 | medium | none | Phase 3 |
| 11 | Hook-first option (open with strongest sentence, then context) | 4 | 3 | low | low | Phase 2 |
| 12 | Audio diarization for speaker labels and active speaker | 4 | 4 | medium | none | Phase 2/3 |
| 13 | Timeline + transcript-based editor with waveform | 5 | 4 | none | none | Phase 3 |
| 14 | Cross-provider fallback and schema-validated JSON repair | 4 | 2 | none | low | MVP |
| 15 | Content-hash caching per stage (skip identical work) | 4 | 2 | big on re-runs | saves | MVP |
| 16 | Quality evaluation harness on a golden set | 5 | 3 | none | low | MVP (small) |
| 17 | Credential vault for keys, no default telemetry | 3 | 1 | none | none | MVP |
| 18 | Diversity selection (avoid near-duplicate topics via embedding MMR) | 3 | 3 | low | low | Phase 2 |
| 19 | Silence/filler removal (trim long pauses, optional "um" cut) | 3 | 3 | low | none | Phase 2 |
| 20 | Clip-level resume and per-stage retry | 4 | 3 | none | none | Phase 4 |

## 3. Explicit non-goals (for now)
Direct publishing to platforms, Chinese-platform presets, Playwright HTML template renderer, cloud accounts, collections/compilations, 16:9 and 1:1 (kept as future formats; data model must allow them).

## 4. Hypotheses to test, not assumptions
- Local 7-14B models can produce valid sentence-index JSON and useful rubric scores for English and Hinglish. To be measured on the golden set before committing to a default model.
- Listwise rerank beats per-window scoring. To be measured.
- Word-timestamp cuts reduce "mid-sentence" complaints versus the reference's row-based snap. To be measured with a boundary-completeness metric.
