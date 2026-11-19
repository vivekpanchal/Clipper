# Implementation Roadmap and MVP Plan

Order follows the project goal: Phase 1 MVP first, working end to end, then AI quality, editor, production polish. No milestone is "done" without its tests run and results recorded.

## Environment prerequisites (dev machine, observed)
Present: ffmpeg 7.1.1 (NVENC, libass), yt-dlp, Node 26, Ollama, RTX 3060 12 GB, 32 GB RAM. Missing: Python 3.12 (only the Store alias exists), Rust/cargo (needed only at M11). Action before M0: install Python 3.12 (via `uv` or python.org), confirm `ollama list` models, install NVIDIA CUDA runtime libraries as required by faster-whisper (cuBLAS/cuDNN, verify at M2).

## Milestones

```mermaid
gantt
  dateFormat X
  axisFormat %s
  section MVP (Phase 1)
  M0 Foundation + golden set :0, 3
  M1 Ingest + probe :3, 5
  M2 Transcription :5, 8
  M3 Highlight funnel v1 :8, 13
  M4 Render 9:16 + captions :13, 17
  M5 Packaging + export + basic UI :17, 21
  section Quality (Phase 2)
  M6 Ranking + hooks + diarization + Hinglish :21, 26
  section Editing (Phase 3)
  M7 Face tracking + crop :26, 30
  M8 Timeline/transcript editor :30, 37
  section Production (Phase 4)
  M9 Batch + history + presets :37, 40
  M10 Hardening + eval gates :40, 43
  M11 Tauri desktop packaging :43, 46
```
(Axis units are relative effort blocks, not days.)

### M0 Foundation
Scope: repo layout, Python project (uv), FastAPI skeleton, SQLite + Alembic, job engine skeleton, provider registry skeleton, config, logging with redaction, CI (lint, type-check, pytest), OpenAPI export + mock server, golden-set folder with 3-5 owner-supplied clips and labels.
Dependencies: Python installed, sample videos from owner.
Acceptance: `pytest` green; API starts on loopback; migration up/down works; a no-op job runs, reports progress over SSE, survives a forced kill (lease expiry requeues).
Tests: unit (db, job leases, config), integration (API + job), ruff + mypy gates.

### M1 Ingest and probe
Modules: `ingest.youtube` (yt-dlp wrapper, pinned binary, progress parsing), `ingest.file`, `media.probe`, `media.audio_extract`, ownership attestation.
Acceptance: URL and local MP4/MOV/MKV import; metadata stored; 16 kHz mono WAV extracted; handles missing audio, odd fps, long files; disk-space preflight.
Tests: unit (URL validation, ffprobe parsing), integration with fixture videos (including no-audio, VFR, 4K, HEVC), mock yt-dlp; one real download test marked manual.
Benchmark: audio extraction time per hour of video.

### M2 Transcription
Modules: `speech.faster_whisper` adapter (GPU float16, CPU int8 fallback, VAD, word timestamps), `transcript.normalise` (sentences, pauses, turns).
Acceptance: English and Hindi and Hinglish fixtures transcribed with word times; model download/availability check; GPU and CPU paths both work; cancel works.
Tests: unit (sentence splitter, timestamp monotonicity), integration (short fixtures with reference text, WER computed), property tests (words non-overlapping and ordered).
Benchmarks: real-time factor per model on RTX 3060; WER per language; VRAM use. Output decides default model (candidates: large-v3, large-v3-turbo, distil variants; Hinglish script handling decided with owner, see PRD open question 1).

### M3 Highlight funnel v1
Modules: `highlight.window`, `highlight.propose` (sentence-ID spans, JSON schema, repair), `highlight.snap`, `highlight.features`, `highlight.score` (rubric), `highlight.rerank` (listwise), `highlight.diversity`; prompt packs en/hi/hinglish; provider adapters `openai_compat` (Ollama/LM Studio) first.
Acceptance: on golden set, candidates have start/end/title/reason/score/hook/category; zero mid-sentence cuts; JSON validity at least 98% after repair; at least a first pass at the 60% usable target; works fully with a local model.
Tests: unit (snap logic, schema repair, dedupe, ID-to-time mapping), integration (mock LLM with recorded responses), eval harness (metrics in `eval_runs`), regression snapshots.
Benchmarks: LLM tokens and time per hour of video; compare 2-3 local models and one cloud model on the golden set.

### M4 Render 9:16 with captions
Modules: `render.plan` (single filtergraph), `render.captions_ass` (word highlight, templates), `render.encode` (NVENC with libx264 fallback, probe), `render.loudnorm`, blur-fill layout, platform presets (data files).
Acceptance: 1080x1920 H.264/AAC, correct A/V sync, captions aligned within the QR-2 target, loudness within QR-5, Devanagari and Latin glyphs render, safe-zone respected.
Tests: unit (ASS generation, filter strings), integration (render fixture, ffprobe asserts on codec/size/fps/duration, loudness measured), visual snapshot of frames at fixed times, A/V sync check.
Benchmarks: render time per minute of output, NVENC vs x264, parallel renders.

### M5 Packaging, export, basic UI
Modules: `package.copy` (title, descriptions, hashtags, thumbnail text per platform), `export.zip`, React UI: import, progress dashboard, candidate list with preview, provider settings, export.
Acceptance: Phase 1 success criteria 1-7 from the goal met on at least 3 golden videos; user can preview, pick, export single and ZIP.
Tests: API integration, Playwright UI smoke (Antigravity may author UI tests), e2e on a short fixture.
Deliverable: MVP demo run recorded in docs with timings.

### M6 AI quality (Phase 2)
Hook-first option, audio diarization (evaluate local options and licences), improved boundary logic, Hinglish tuning, model comparison report, calibrated score weights.
Acceptance: measurable gains on golden set vs M3 (boundary metric, usable-in-top-5, rerank agreement).

### M7 Face tracking and crop (Phase 3)
YuNet or alternative ONNX detector, tracker with smoothing, y-axis and zoom, split layout, fallback to blur-fill, audio-driven speaker choice when diarization present.
Acceptance: no jitter beyond threshold, face kept in safe area at least 95% of frames on test clips.

### M8 Editor
Timeline with waveform, trim, transcript-based trimming, caption text edit and style, crop keyframes, versioned edits, re-render.
Acceptance: edit-render roundtrip under 60 s for a 45 s clip; undo/redo via versions.

### M9 Batch, history, presets
Queue UI, project history, presets, export manager, resumable renders.

### M10 Hardening
Fault injection, 3-hour source soak test, memory/VRAM limits, disk cleanup, eval gates in CI, licence audit, accessibility pass.

### M11 Desktop packaging
Install Rust; Tauri 2 shell spawning the Python sidecar (port handshake, process-tree kill, shutdown token), strict CSP, signed installer plan, auto-update.

## Cross-cutting rules
- Every stage ships with tests; no stub in production paths; report "done" only with test output.
- Cache every stage by content hash.
- Prompts versioned; golden tests per language.
- Weekly model/eval comparison table stored in `eval_runs`.

## MVP definition of done
M0-M5 complete, E2E demo on three golden videos (English, Hindi, Hinglish) producing 5-10 clips each, runnable with local models only.
