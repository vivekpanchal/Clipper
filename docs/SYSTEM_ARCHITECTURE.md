# System Architecture (proposal)

Status: proposal for review. Not implemented. Derived from the reference findings and the project goal.

## 1. Principles
Local-first; stages are pure and idempotent over content-hashed inputs; AI behind capability interfaces; the UI talks to a versioned HTTP API so it can be built independently (Claude Code for backend, Antigravity for UI) against an OpenAPI contract and a mock server.

## 2. Context and components

```mermaid
flowchart LR
  subgraph Client
    UI["React + TS + Vite UI\n(generated API client)"]
    TAURI["Tauri 2 shell (late milestone)"]
  end
  subgraph Local["Local backend (Python 3.12, FastAPI)"]
    API["REST + SSE\n/api/v1"]
    JOBS["Job engine\nSQLite-backed queue"]
    WRK["Worker processes\n(ASR, vision, render)"]
    REG["Provider registry"]
    STORE["Media + artifact store"]
    DB[("SQLite WAL\nAlembic migrations")]
  end
  UI -->|HTTP 127.0.0.1| API
  TAURI -.spawns sidecar.-> API
  API --> JOBS --> WRK
  API --> DB
  JOBS --> DB
  WRK --> STORE
  WRK --> REG
  REG --> OLL["Ollama / LM Studio / llama.cpp\n(OpenAI-compatible)"]
  REG --> CLOUD["Cloud LLM/STT (optional, consent)"]
  WRK --> FF["ffmpeg / ffprobe (NVENC, libass)"]
  WRK --> FW["faster-whisper (CUDA/CPU)"]
  WRK --> CV["ONNX face detector (YuNet)"]
  WRK --> YT["yt-dlp"]
```

## 3. Technology choices and trade-offs

| Choice | Why | Trade-off / alternative |
|---|---|---|
| Python 3.12 backend | Best ecosystem for ffmpeg wrappers, faster-whisper, ONNX, diarization | Slower than Rust; packaging a runtime for desktop (the reference bundles python-build-standalone, which proves it is workable) |
| FastAPI + Pydantic v2 | Typed contracts, OpenAPI generation for the UI and Antigravity | Async + CPU-bound work needs separate processes |
| SQLite (WAL) + SQLAlchemy 2 + Alembic | Local, zero-admin, real migrations (reference had none) | Single writer; fine for one user |
| SQLite-backed job queue, no Redis/Celery | Desktop has no broker; reference desktop mode also ran in-process | Must implement leases/heartbeats ourselves; keep small |
| Process pool for heavy stages | Isolates CUDA/ffmpeg crashes, allows kill/cancel | IPC overhead; use files for big artifacts |
| React + TS + Vite | Per the goal; large ecosystem for timeline/waveform | -- |
| Web UI first, Tauri later | Dev machine has no Rust; de-risks core; reference shows Tauri + Python sidecar works (Job Object, shutdown token, loopback guard) | Extra late-stage packaging work |
| ffmpeg CLI via subprocess | Proven; libass and NVENC present locally; one filtergraph per clip | GPL build licensing if bundled (see TECHNICAL_DECISIONS) |
| libass captions, not headless browser | No Chromium dependency; deterministic; fast | Fewer fancy animations than HTML; extend later |
| OpenAI-compatible HTTP as the universal LLM protocol | Ollama, LM Studio, llama.cpp, vLLM and clouds all speak it | Native features (e.g. structured output) vary; adapters declare capabilities |

## 4. Pipeline

```mermaid
flowchart TD
  A[Ingest: yt-dlp or file] --> B[Probe + extract audio 16k mono]
  B --> C["ASR: faster-whisper\nwords, VAD, language"]
  C --> D["Normalise: sentences, turns, pauses\n(word-timestamp based)"]
  D --> E["Diarize (P2)"]
  D --> F["Segment into topic windows"]
  F --> G["Candidate proposal (LLM)\nreturns sentence-index spans"]
  D --> H["Non-LLM features\nrate, pauses, energy, Q/A"]
  G --> I["Boundary snap\nword edges + VAD pause"]
  H --> J
  I --> J["Rubric scoring (LLM)\nper-candidate"]
  J --> K["Global listwise rerank\n+ diversity filter"]
  K --> L["Packaging (LLM)\ntitle, desc, hashtags, hook"]
  K --> M["Reframe plan\nface track (P3) or blur-fill"]
  L --> N
  M --> N["Caption build (ASS)\nfrom words"]
  N --> O["Render: ffmpeg NVENC\nloudnorm, 1080x1920"]
  O --> P["Export + ZIP"]
```
Stage contract: `run(inputs, params) -> artifact`, cache key = hash(input artifact hashes + params + code version + model id). Cache hit skips the stage. Each artifact stored under `projects/<id>/artifacts/<stage>/<key>/` with a manifest.

### Highlight funnel (core differentiator)
1. Normalise transcript to sentences with word times; assign sentence IDs.
2. Windows of about 8-12k tokens with overlap; LLM proposes spans as `{first_sentence_id, last_sentence_id, hook_sentence_id?, category, why}`. Code maps IDs to times, so the model never invents timestamps.
3. Boundary snap on word edges and VAD pauses; enforce duration range; reject spans that start on a continuation ("and", "so", pronoun without antecedent) or end on a trailing question, via rules + optional LLM check.
4. Non-LLM features computed per span.
5. Rubric scoring: integer 0-5 on hook, standalone clarity, payoff, emotion/interest, information density, with one-line reasons; strict JSON schema.
6. Listwise rerank: all finalists in one prompt (titles + rubric + short text) to produce a comparable order; final score = configurable weighted blend of rubric, rerank rank, features.
7. Diversity filter by time overlap and topic similarity.
Evaluation harness measures each step on the golden set.

## 5. Provider architecture
Interfaces `TextModel`, `VisionModel`, `SpeechModel`, optional `EmbeddingModel`. Adapters declare capabilities (json_schema, context_tokens, vision, word_timestamps), health, warmup, cost. `ProviderRegistry` resolves per-stage ordered candidates with policy (local-first / cloud-first / local-only), typed error classes for fallback (rate limit, timeout, invalid JSON, OOM, unavailable), per-job budget, consent flags per data class. Details in AI_MODELS_AND_PROVIDERS.md Part B.

## 6. Job engine
- Table-backed queue: `jobs` (type, state, priority, lease_owner, lease_expires, attempts, progress, params_hash). Workers claim with a lease and heartbeat; expired leases requeue.
- States: queued, running, succeeded, failed, cancelled, blocked.
- Resource tags: `gpu` (1 slot for ASR/VLM), `cpu`, `render` (N slots bounded by NVENC sessions and VRAM). Ollama VRAM contention with Whisper: serialise GPU stages or unload models between them.
- Progress via SSE `/api/v1/events`; logs persisted in `job_events`.
- Cancellation kills the worker process tree.

## 7. File storage
`<data>/` = `library.db`, `projects/<id>/{source, audio, artifacts, renders, exports}`, `models/`, `cache/`, `logs/`. Source videos may stay in place (referenced by path + hash) or be copied (setting). Temp files in `<data>/tmp`, swept on start. Disk-space preflight before download/render.

## 8. Error handling
Typed errors `{stage, code, retriable, user_message, detail}`. Retries only for retriable codes with backoff. Every failure shows what failed, why, and a suggested action. Partial results are kept (a failed clip render does not fail the project). Crash recovery on startup requeues expired leases.

## 9. Security and privacy
- Bind 127.0.0.1 only, random port, per-launch token header for the shell, Origin/Host checks (pattern verified in the reference).
- Keys in Windows Credential Manager via `keyring`; never written to JSON or logs; log redaction.
- No telemetry by default; crash reports opt-in and content-free.
- Cloud use requires per-provider, per-data-class consent (text, audio, frames).
- yt-dlp invoked with a pinned, updatable binary; ownership attestation stored.
- Tauri CSP strict; minimal capabilities (reference had `csp: null`).

## 10. API outline (v1)
`POST /sources` (url or path, attestation) · `GET /sources/{id}` · `POST /projects/{id}/jobs` (stage or full pipeline) · `GET /jobs` · `GET /jobs/{id}` · `POST /jobs/{id}/cancel` · `GET /events` (SSE) · `GET /projects/{id}/transcript` · `PATCH /projects/{id}/transcript/words` · `GET /projects/{id}/candidates` · `PATCH /candidates/{id}` · `POST /clips` (from candidate) · `PATCH /clips/{id}/edit` (trim, captions, crop keyframes, style) · `POST /clips/{id}/render` · `GET /clips/{id}/preview` · `POST /exports` (clip ids, zip) · `GET/PUT /providers` · `POST /providers/{id}/check` · `GET /models` · `GET /presets`, `GET /platforms`. OpenAPI is the contract for the UI.

## 11. Frontend and Antigravity split
Contract-first: Claude Code publishes `openapi.json` and a mock server with fixture data; Antigravity builds screens (import, dashboard, candidate review, editor, settings) against the generated client and browser-tests them. Backend work never blocks on UI and vice versa. Tauri integration is a separate late task.

## 12. Cross-platform
Platform-specific code isolated in `platform/` (paths, credential vault, process priority, encoder probing). Encoder probing generalised (nvenc, qsv, amf, videotoolbox, vaapi) with libx264 fallback.
