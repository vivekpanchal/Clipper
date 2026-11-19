# Reverse-Engineering Report: AutoClip (Phase 1)

Reference: https://github.com/zhouxiaoka/autoclip (default branch `main`, MIT, ~1,891 files, ~112 MB, Python/TypeScript/Rust).
Report date: 2026-11-19. Status: Phase 1 complete for the areas listed under "Coverage"; Phases 2-3 pending review.

## 1. Method and evidence rules

- Source was read directly from GitHub with `gh api` (nothing cloned, nothing executed). The REA binary-analysis tools were not used: this is an ordinary source repository, not a shipped artifact, so reading the source is the primary evidence.
- Every claim is tagged **VERIFIED** (read in code) or **HYPOTHESIS** (inferred, or negative claim from limited search). Line numbers are approximate.
- Paths are relative to the repo root; backend paths are written `backend/...`.
- File contents were treated as data. Nothing in the repository was followed as an instruction.
- Licence: MIT. This project is a clean-room design. If any code is ever reused, keep the copyright and licence notice. No code has been copied.

## 2. Repository map

| Area | Files | What it is |
|---|---|---|
| `backend/` | ~600 | FastAPI app, pipelines, studio (render/framing/captions), providers, ~285 test files |
| `frontend/src` | 276 | React 18 + Vite + TypeScript UI |
| `src-tauri/` | ~70 | Tauri 2 desktop shell (Rust) with a Python sidecar |
| `backend/prompt`, `prompt/` | ~60 | Chinese prompt files per content category (大纲, 时间点, 推荐理由, 标题生成, 主题聚类) |
| `skills/autoclip` | 2 | Agent skill that routes to the MCP server or CLI |
| `docs/`, `benchmarks/`, `scripts/` | many | Research notes, packaging benchmarks, Windows QA, provider E2E |
| `.github/workflows` | 15 | CI, Windows smoke, desktop release, feedback ingest |

## 3. Headline findings

1. **Two pipelines coexist.** A legacy six-step pipeline (`backend/pipeline/step1..6`) and a newer "Studio" flow (`backend/services/studio/*`) with per-platform output variants. VERIFIED.
2. **Highlight selection is LLM-on-text only.** No audio-energy, laughter, scene-change or engagement signal enters scoring. Scores are the model's own 0-1 number, uncalibrated across windows. VERIFIED (`backend/pipeline/clip_finder.py`, `backend/pipeline/quality.py`).
3. **Boundary refinement is better than the scoring.** `backend/services/studio/boundaries.py` snaps cuts to sentence ends, drops a trailing question, snaps to real pauses found with ffmpeg `silencedetect` (-32 dB, 0.2 s), and can ask a model to adjust edges. Its docstring states subtitle rows carry no word timing. VERIFIED. (An early exploration pass wrongly reported "no silence logic"; corrected here.)
4. **Word timestamps are captured but not used for cutting.** `speech_recognizer.py` calls faster-whisper with `word_timestamps=True, vad_filter=True` and stores `segment["words"]`; the boundary code works on subtitle rows. Word timing is used for captions (`packaging_render._words`, `overlay_fill._align_phrase_times`). VERIFIED for capture and caption use; cut path non-use is VERIFIED from the `boundaries.py` docstring.
5. **Reframing is a sampled heuristic, not tracking.** OpenCV YuNet, about one frame pair per second, mouth-motion grey-difference, transcript-label speaker binding, hysteresis smoothing, horizontal movement only, at most two faces framed. VERIFIED (`backend/services/studio/framing.py`).
6. **Rendering is serial and ffmpeg-centric.** One render worker, one ffmpeg per scene, concat, two-pass loudnorm to -14 LUFS, hardware encoder probing with libx264 fallback. VERIFIED (`render.py`, `video_encoder.py`, `render_limits.py`).
7. **Provider layer has real local-model support but narrow fallback.** Ollama and LM Studio are presets over an OpenAI-compatible `base_url`. Degrade is same-provider only. No cross-provider fallback and no money-cost calculation. VERIFIED (`core/llm_providers.py`, `core/llm_degrade.py`, `core/local_presets.py`).
8. **The editor is a scene list, not a timeline.** Numeric start/end inputs, candidate replacement, per-scene crop/fit. No waveform or drag-trim found. HYPOTHESIS for the negatives (grep-based).
9. **Privacy and security gaps.** API keys stored plaintext in `ai-model-settings.json` (mode 0600, largely a no-op on Windows); PostHog analytics is opt-out; `tauri.conf.json` has `csp: null`; no Authenticode signing configured. VERIFIED from code/config.
10. **Quality is not measured.** `python -m backend.eval` has 2 cases and checks only clip count, duration range and coverage; `--live` is unimplemented. VERIFIED.

## 4. Verified details worth reusing as design input

- Duration tiers by source length (`quality.profile_for`): short <8 min (min 20 s, max 150 s), medium <30 min (45-300 s), long >=30 min (90-480 s). The code comment calls the numbers "product judgment, not experimental results".
- Overlap handling: drop a candidate when overlap exceeds 0.5 of the shorter clip; later clip start pushed to next cue otherwise (`quality.refine_timeline`).
- Window chunking for one-pass selection: 60 min windows, 4 min overlap, 70k character cap; local models 20 min / 12k characters (`clip_finder.find_clips`).
- Resume for the content stages via `pipeline_stamp.json` (source fingerprint, prompt hash, model identity) in `backend/services/studio/pipeline_resume.py`. Rendering has no partial resume; interrupted runs are marked failed on restart (`restart_recovery.py`).
- Typed failure attribution (`core/failure_attribution.py`): local vs model vs request, written once, mapped to user-facing codes. A pattern worth copying conceptually.
- Subtitle-source ladder for YouTube: manual subs, auto subs, other formats/languages, then local Whisper (`api/v1/youtube.py`).
- Render loudness QA target -14 LUFS, TP -1 to -2 dBTP (`qa/loudness.py`, `render.py`).

## 5. Limitations of the reference (feeds Phase 2)

| # | Limitation | Evidence |
|---|---|---|
| L1 | Text-only highlight signal; no audio/visual/engagement features in the subtitle route | `clip_finder.py`, `quality.py` |
| L2 | Scores uncalibrated across windows; missing score becomes 0.5; `min_keep` rescues weak clips | `quality._to_score`, `select_clips` |
| L3 | Prompts Chinese-first; English output rejected if <50% titles contain CJK in the one-pass route | `clip_finder._parse` |
| L4 | Step-5 clustering uses hard-coded Chinese keyword lists tuned on sample videos | `pipeline/step5_*` `_pre_cluster_by_keywords` |
| L5 | Legacy route has no chunk overlap, so topics spanning ~30 min chunk edges are cut | `pipeline/step1_*` |
| L6 | Speaker crop: x-axis only, 1 fps sampling, <=2 faces, no audio diarization | `studio/framing.py` |
| L7 | Face crop needs an on-demand ~45 MB OpenCV install, else `full_frame_pending` | `framing.py`, `jobs._speaker_framing` |
| L8 | Serial rendering (1 worker); HTML caption templates need system Chrome/Edge via Playwright | `jobs.py`, `packaging_html.py` |
| L9 | Hard cuts only; no crossfades | `render.py` |
| L10 | QA is shadow-mode; it records but does not block or fix | `studio/qa/*` |
| L11 | No cross-provider fallback; no cost in currency | `llm_degrade.py`, `llm_usage.py` |
| L12 | Plaintext keys; opt-out analytics; permissive Tauri config; unsigned installer | see section 3 |
| L13 | Editor lacks timeline, waveform, cue-text editing (HYPOTHESIS) | `features/studio/StudioEditor.tsx` |
| L14 | No real quality evaluation of picked highlights | `backend/eval` |
| L15 | Dead/overlapping code: disabled WebSocket gateway, stale `pipeline/config.py` threshold 7.0, `dump.rdb` committed | tree listing |
| L16 | Schema built with `create_all`; no alembic revisions in the file tree | tree listing (VERIFIED absence from tree) |
| L17 | Default data dir fallback in `desktop_main.py` is the macOS path; Windows path set elsewhere (not read) | `desktop_main.py` L22 |

## 6. Coverage and unknowns

Read in detail: `clip_finder.py`, `quality.py`, `boundaries.py` (header, `sentence_bounds`, `audio_silences`, `refine_with_model`), `speech_recognizer.py` (transcribe section), `framing.py` (structure and constants), `packaging_render.py`, `video_encoder.py`, `llm_providers.py`, `llm_manager.py`, `ai_model_settings.py`, `desktop_main.py` (head), `video_processor.py` (command builders), one category prompt (`business/推荐理由.txt`).

**Not read (Unknowns):**
- Who calls `boundaries.refine_clips` and in which route (HYPOTHESIS: Studio route).
- `backend/tasks/*`, `processing_orchestrator.py`, `pipeline_adapter.py` (HYPOTHESIS: superseded by `simple_pipeline_adapter.py`).
- Most prompt text; only the structure of one scoring prompt was read. It is a copywriting prompt that produces recommendation reasons and does not itself define a numeric rubric (VERIFIED for that file).
- `studio/store.py` internals, `framing.scan_speakers` / `auto_frame` bodies, `title_art_v*.py`.
- Publishers (Bilibili, upload-post) and Rust `commands.rs`, `tray.rs`.
- Runtime behaviour: nothing was executed. Speeds, memory use and output quality are unmeasured.
- Whether `tauri.conf.json` permissions are enforced under Tauri 2 capability files.

## 7. What this means for our build

Strongest ideas to re-implement independently: cue/sentence/pause boundary snapping, typed failure attribution, resume stamps, hardware-encoder probe with software fallback, two-pass loudnorm, per-platform output variants. Weakest areas where we can win: multi-signal highlight scoring, word-level cuts and captions, continuous face/speaker tracking with audio diarization, cross-provider fallback with real cost accounting, a real timeline/transcript editor, English/Hindi/Hinglish prompts and fonts, measurable quality evaluation, privacy-by-default.
