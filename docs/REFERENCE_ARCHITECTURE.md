# Reference Architecture: AutoClip

All items VERIFIED unless tagged HYPOTHESIS. Source: `zhouxiaoka/autoclip@main`.

## 1. Runtime topology

```mermaid
flowchart LR
  subgraph Desktop["Tauri 2 shell (src-tauri/src)"]
    BM["backend_manager.rs\nspawn + health_check_loop"]
    WJ["windows_job.rs\nJob Object kill-on-close"]
    QG["quit_guard.rs"]
  end
  UI["React/Vite webview\nHashRouter"] -->|"HTTP 127.0.0.1:random /api/v1"| API
  BM -->|"spawn python, env: AUTOCLIP_SHUTDOWN_TOKEN, AUTOCLIP_PARENT_PID"| DM["backend/desktop_main.py\nbind 127.0.0.1:0, print PORT=n"]
  DM --> API["FastAPI (backend/main.py app)\nLocalOriginGuard"]
  API --> ST["Studio jobs (ThreadPoolExecutor)\nstudio: 2 workers\nstudio-render: 1 worker"]
  API --> DB[("SQLite autoclip.db (WAL)")]
  ST --> FS[("projects/<id>/ files + metadata/studio.json")]
  ST --> FF["ffmpeg / ffprobe\n(bundled, AUTOCLIP_FFMPEG_PATH)"]
  ST --> PW["Playwright Chromium\n(system Chrome/Edge)"]
  API --> LLM["LLMManager -> provider SDKs\n(cloud or local base_url)"]
  ST --> WH["faster-whisper / SenseVoice\n(on-demand runtime + models)"]
  MCP["backend/mcp_server.py\n(stdio, autoclip-mcp)"] --> API
  CLI["backend/cli.py"] --> API
```

Notes
- Port handshake: Rust parses `PORT=<n>` from sidecar stdout (`read_port_and_health_check`); also written to `<data>/backend.port`.
- Supervision: Windows Job Object, `parent_watch.py`, `orphan_reaper.py`, `child_guard.kill_all()`, crash restart via `should_auto_restart`.
- Shutdown: per-launch `AUTOCLIP_SHUTDOWN_TOKEN` in env (not argv), popped by `launch_token.py`, checked by the `/internal` route.
- Origin protection: `core/local_origin_guard.py` checks Origin on writes and Host=127.0.0.1/localhost in desktop mode (anti DNS-rebinding). CORS limited to app origins.
- Desktop mode does **not** start Celery or Redis.

## 2. Web/Docker mode

```mermaid
flowchart LR
  B[Browser :3000] --> A[FastAPI :8000]
  A --> R[(Redis 7)]
  R --> C[Celery worker\nqueues: celery, processing, video, notification, upload]
  A --> S[(SQLite on shared volume)]
  C --> S
```
`docker-compose.yml` defines redis, app, celery-worker. Progress uses polling (`useProjectPolling.ts`, `useTaskStatus.ts`); the WebSocket gateway is disabled.

## 3. Storage layout

```mermaid
flowchart TD
  D["AUTOCLIP_APP_DIR / AUTOCLIP_DATA_DIR"] --> A1[autoclip.db]
  D --> A2[settings.json]
  D --> A3[ai-model-settings.json]
  D --> A4[privacy.json / analytics.json]
  D --> A5[backend.port]
  D --> A6[logs/]
  D --> A7[whisper-runtime/ whisper-models/]
  D --> P["projects/<id>/"]
  P --> P1[raw/input.srt, source video]
  P --> P2["metadata/ step1_outline.json ... step4_titles.json, pipeline_stamp.json, studio.json, llm_usage.jsonl"]
  P --> P3[clips/ collections/ outputs/]
```
Default fallback in `desktop_main.py` is `~/Library/Application Support/AutoClip`; the Windows resolution is set elsewhere and was not read (Unknown).

## 4. SQL schema (SQLAlchemy 2, `backend/models/*`)

```mermaid
erDiagram
  projects ||--o{ clips : has
  projects ||--o{ collections : has
  projects ||--o{ tasks : has
  collections ||--o{ collection_clips : orders
  clips ||--o{ collection_clips : in
  bilibili_accounts ||--o{ bilibili_upload_records : uploads
  projects { string id PK
    string name
    enum status
    string project_type
    string video_path
    string subtitle_path
    float video_duration
    json processing_config
    json project_metadata }
  clips { string id PK
    string title
    float start_time
    float end_time
    float score
    string recommendation_reason
    json tags
    json clip_metadata
    string project_id FK }
  collections { string id PK
    string name
    string theme
    int clips_count
    string project_id FK }
  collection_clips { string clip_id FK
    string collection_id FK
    int order_index }
  tasks { string id PK
    string task_type
    string status
    float progress
    string celery_task_id
    string project_id FK }
```
- Base: 36-char string id, `created_at`, `updated_at`.
- Schema creation: `Base.metadata.create_all` plus `normalize_legacy_project_enums`. No alembic revisions appear in the file tree (despite alembic in requirements).
- Studio drafts, scenes and output variants live in `metadata/studio.json` (`services/studio/store.py`), not SQL. HYPOTHESIS for exact structure (file not read in full).
- `bilibili_accounts.cookies` is labelled encrypted; no encryption call was found (HYPOTHESIS).

## 5. Backend module map

| Layer | Modules |
|---|---|
| API | `backend/api/v1/{projects,studio,youtube,settings,publish,subtitle_editor}.py` |
| Orchestration | `services/simple_pipeline_adapter.py` (`process_project_sync`), `services/studio/jobs.py` |
| Pipeline | `pipeline/{clip_finder,quality,step1..6,concurrency,failures}.py` |
| Studio | `framing, render, overlay_fill, packaging*, cover_design, post_copy, publish_kit, intelligence, boundaries, planning, pipeline_resume, restart_recovery, qa/*` |
| AI | `core/{llm_manager,llm_providers,llm_retry,llm_degrade,llm_usage,image_providers,failure_attribution}.py`, `services/{ai_model_settings,provider_validation}.py` |
| Platform | `core/{local_origin_guard,parent_watch,sentry_setup}.py`, `services/{video_encoder,render_limits,output_branding,platform_strategy}.py` |

## 6. Frontend

Stack: React 18, Vite 5, TypeScript, antd 5 + Tailwind 4, zustand, react-router 6 (HashRouter), axios, i18next (zh/en), react-player, Sentry, PostHog.
Routes: `/`, `/import/:id`, `/project/:id/studio/:draftId` (StudioEditor), `/project/:id`, `/project/:id/publish[...]`, `/settings`.
StudioEditor: scene list with numeric times, candidate replacement, reorder/remove, preview with caption overlay, per-scene crop/fit, title art, caption presets, AI copy rewrite. No timeline/waveform (HYPOTHESIS).

## 7. Packaging, CI, telemetry

- Windows: NSIS per-user installer, bundled `resources/{python,backend,ffmpeg}`, `CREATE_NO_WINDOW`, `PYTHONUTF8=1`, keep-awake (`power.rs`).
- Updater: GitHub Releases `latest.json` with minisign key. No Authenticode (config null).
- CI: `desktop-build.yml` (candidate gate, provider E2E, macOS arm64/x64, Windows x64, smoke, provenance, release), Windows asyncio workflow, nightly smoke.
- Sentry: DSN injected at build time, `send_default_pii=False`. PostHog: on by default, opt-out through `privacy.json`, anonymous UUID, event allowlist `core/event_catalog.json`, leak probes in tests.
- Entry points besides UI: CLI `autoclip`, MCP server `autoclip-mcp`, agent skill `skills/autoclip/SKILL.md`.

## 8. Architectural assessment

Good: loopback-only sidecar with strong lifecycle control, token-based shutdown, Origin/Host guard, in-process job executors for desktop, typed failures, resume stamps.
Weak: two overlapping pipelines, JSON-file state plus SQL state, no migrations, serial rendering, plaintext keys, HTML templates dependent on an external browser.
