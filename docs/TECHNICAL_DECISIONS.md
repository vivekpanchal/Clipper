# Technical Decisions, Licensing, Risks and Dependencies

Format: decision, reason, status. Status: DECIDED (proposal accepted pending review), TO-VALIDATE (needs a measurement), OPEN (needs owner input).

## 1. Decision log

| # | Decision | Reason | Status |
|---|---|---|---|
| D1 | Clean-room implementation; reference is study material only | Different goals (Shorts/Reels, en/hi), licensing simplicity | DECIDED |
| D2 | Python 3.12 backend, FastAPI, SQLite + Alembic | See SYSTEM_ARCHITECTURE section 3 | DECIDED |
| D3 | Web UI + local API first; Tauri shell at M11 | No Rust on dev machine; core risk is AI quality, not packaging | DECIDED |
| D4 | No Redis/Celery; SQLite-backed job leases + worker processes | Desktop has no broker; reference desktop mode also avoids them | DECIDED |
| D5 | libass captions, no headless browser in MVP | Fewer dependencies, deterministic, fast | DECIDED |
| D6 | LLM proposes sentence-ID spans; code maps to times | Prevents hallucinated timestamps; enables word-accurate cuts | DECIDED |
| D7 | Listwise global rerank after per-candidate rubric | Reference scores are per-window and not comparable | TO-VALIDATE |
| D8 | Default ASR: faster-whisper large-v3 family on GPU | Best open accuracy incl. Hindi; fits 12 GB VRAM | TO-VALIDATE (turbo vs full, Hinglish) |
| D9 | OpenAI-compatible HTTP as universal LLM protocol, capability-declared adapters | Covers Ollama, LM Studio, llama.cpp, clouds | DECIDED |
| D10 | Keys in OS vault, no telemetry by default | Privacy goal; reference stores plaintext | DECIDED |
| D11 | Encoder probe: NVENC then software; platform presets as data | Matches local hardware; reference pattern proven | DECIDED |
| D12 | Face detector: YuNet ONNX first | Small, MIT, CPU-fast, proven in reference; alternatives benchmarked in M7 | TO-VALIDATE |
| D13 | Diarization engine | Options with different licences/accuracy; decide in M6 | OPEN |
| D14 | Hinglish transcript script (Roman vs Devanagari) | Owner preference drives ASR settings and captions | OPEN |
| D15 | Antigravity builds UI against OpenAPI + mock server | Parallel work without coupling | DECIDED |

## 2. Reuse and licensing

Reference licence: MIT (verified via GitHub API `license.spdx_id = MIT`). MIT permits reuse of code and assets provided the copyright and licence notice is kept in copies or substantial portions.

| Item | Policy |
|---|---|
| AutoClip source code | Not copied. Ideas (algorithms, thresholds, patterns) are not copyrightable expression, but we re-implement independently. If any code is ever copied, add its copyright notice and MIT text to `THIRD_PARTY_NOTICES.md`. |
| AutoClip prompts | Chinese-language and different goals; not reused. |
| YuNet face model (`face_detection_yunet_2023mar.onnx`) | Shipped in the reference as MIT (per the explorer's reading of the repo). Prefer downloading from the upstream OpenCV Zoo source and verifying its licence file at M7 rather than copying from AutoClip. |
| Fonts | Use SIL OFL fonts (e.g. Noto Sans / Noto Sans Devanagari, Anton, Montserrat); record each licence. Verify before bundling. |
| ffmpeg | The local build is GPL (`--enable-gpl`). Bundling or redistributing a GPL build triggers GPL obligations. Options: require/download ffmpeg at first run (user-side), or ship an LGPL build (loses libx264; NVENC and libass remain feasible). Decide before M11. |
| yt-dlp | Unlicense; use as a pinned, updatable external tool. |
| faster-whisper, Whisper weights | MIT (verify model card per model at download time). |
| Ollama, Tauri, FastAPI, React | Permissive (MIT/Apache-2.0); record in notices. |
| Diarization models (e.g. pyannote) | Some are gated or non-commercial; check licence and token requirements before adoption (D13). |
Content legality: the app requires an ownership/permission attestation per source and does not bypass platform protections. YouTube download terms and copyright remain the user's responsibility; document this in the UI and docs.

## 3. Risk register

| ID | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R1 | Local LLMs give weak or invalid highlight judgments (esp. Hinglish) | High | High | Sentence-ID schema, JSON repair, rubric + features, golden-set model bake-off, cloud as optional upgrade, heuristic-only fallback |
| R2 | Whisper accuracy on Hinglish / code-mixed speech; script inconsistency | High | High | Benchmark models and language settings early (M2), owner decision D14, user-editable transcript |
| R3 | GPU memory contention between Whisper, Ollama and NVENC on 12 GB | Medium | High | Serialise GPU stages, unload models between stages, VRAM preflight, CPU fallback |
| R4 | Python/CUDA dependency installation on Windows is fragile | High | Medium | `uv` locked env, doctor command (like the reference's diagnostics), pinned versions, clear errors |
| R5 | yt-dlp breaks as YouTube changes | High | Medium | Updatable pinned binary, local-file path always works, clear error messages |
| R6 | Mid-sentence or context-less clips | Medium | High | Word-level snap, continuation/trailing-question rules, LLM verifier, boundary metric in CI |
| R7 | Face tracking jitter / wrong speaker | Medium | Medium | Smoothing, hysteresis, blur-fill fallback, manual crop keyframes in editor |
| R8 | Caption sync drift or missing glyphs (Devanagari shaping) | Medium | High | libass with HarfBuzz (present in local build), font fallback chain, visual snapshot tests |
| R9 | GPL ffmpeg redistribution | Medium | Medium | D-table decision before M11; user-installed or LGPL build |
| R10 | Scope creep from AutoClip parity | High | Medium | Non-goals list; MVP definition of done |
| R11 | Platform duration/format rules change | Medium | Low | Platform presets as data; verify limits before release |
| R12 | Long videos (3h+) exhaust memory/disk | Medium | Medium | Streaming/chunked ASR, windowed LLM calls, disk preflight, soak test |
| R13 | Quality can't be measured objectively | Medium | High | Golden set with owner labels + pairwise preference tool; track metrics per commit |
| R14 | Tauri/Python sidecar lifecycle bugs on Windows | Medium | Medium | Reuse patterns verified in the reference (Job Object, shutdown token, port handshake), test in M11 |
| R15 | Plan-reality gap: estimates unproven | Medium | Medium | Benchmarks at M2-M4 feed back into the roadmap |

## 4. Dependency list (planned)

Runtime: Python 3.12, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2, Alembic, httpx, faster-whisper (CTranslate2, CUDA libs), onnxruntime (CPU/GPU), numpy, OpenCV-headless (face stage), keyring, platformdirs, ffmpeg/ffprobe, yt-dlp.
Frontend: React 18/19, TypeScript, Vite, TanStack Query, a generated OpenAPI client, a waveform/timeline component (evaluate wavesurfer.js or custom canvas).
Dev: uv, ruff, mypy, pytest, Playwright, Node 26 (present), Rust + Tauri CLI (M11 only).
External services (all optional): Ollama / LM Studio local endpoints; cloud LLM/STT providers behind consent.

## 5. Open items needing owner input
Hinglish script (D14), default clip length, installed Ollama models, 3-5 golden videos, disk budget for models, whether to approve starting M0 now.
