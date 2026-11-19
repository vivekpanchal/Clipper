# Database Design (proposal)

SQLite 3 in WAL mode, `PRAGMA foreign_keys=ON`, SQLAlchemy 2 models, Alembic migrations from the first commit. IDs are ULIDs (text, sortable). Timestamps are UTC ISO-8601 text. Times inside media are REAL seconds from the source start. Large artifacts (word lists, edit JSON) live in files or JSON columns with a content hash.

```mermaid
erDiagram
  projects ||--|| sources : has
  sources ||--o{ media_assets : produces
  projects ||--o{ transcripts : has
  transcripts ||--o{ sentences : contains
  sentences ||--o{ words : contains
  projects ||--o{ candidates : has
  candidates ||--o{ candidate_scores : scored_by
  candidates ||--o| clips : promoted_to
  clips ||--o{ clip_edits : versions
  clips ||--o{ renders : produces
  renders ||--o{ exports : packaged_in
  projects ||--o{ jobs : runs
  jobs ||--o{ job_events : logs
  providers ||--o{ provider_usage : meters
  jobs ||--o{ provider_usage : incurs
  caption_styles ||--o{ clip_edits : used_by
  presets ||--o{ clips : applies
```

## Tables

**projects**: `id`, `name`, `created_at`, `updated_at`, `status` (new, processing, ready, failed), `settings_json` (duration range, candidate count, language, provider policy), `archived`.

**sources**: `id`, `project_id`, `kind` (youtube, file), `url`, `path`, `sha256`, `title`, `channel`, `duration_s`, `width`, `height`, `fps`, `audio_streams_json`, `has_platform_subs`, `ownership_attested` (bool), `attested_at`, `created_at`.

**media_assets**: `id`, `source_id`, `kind` (video, audio16k, proxy, waveform, thumbnail), `path`, `sha256`, `bytes`, `created_at`.

**transcripts**: `id`, `project_id`, `engine`, `model`, `language`, `params_hash`, `created_at`, `source_kind` (asr, platform_subs, imported), `is_active`.

**sentences**: `id`, `transcript_id`, `idx`, `start_s`, `end_s`, `text`, `speaker_id` (nullable), `lang`.

**words**: `id`, `sentence_id`, `idx`, `start_s`, `end_s`, `text`, `prob`, `edited` (bool). Index on `(sentence_id, idx)`. Edits to words create new rows flagged `edited` so original ASR is kept.

**speakers**: `id`, `project_id`, `label`, `display_name`, `embedding_ref` (nullable).

**candidates**: `id`, `project_id`, `transcript_id`, `first_sentence_id`, `last_sentence_id`, `start_s`, `end_s`, `title`, `category`, `why`, `hook_text`, `hook_sentence_id`, `final_score`, `rank`, `state` (proposed, accepted, rejected, promoted), `pipeline_run_id`, `created_at`.

**candidate_scores**: `id`, `candidate_id`, `dimension` (hook, standalone, payoff, emotion, density, rerank, feature_*), `value` REAL, `reason`, `scorer` (provider/model or "feature"), `created_at`.

**clips**: `id`, `project_id`, `candidate_id`, `preset_id`, `name`, `state`, `created_at`. A clip is the user-owned, editable object.

**clip_edits** (versioned, append-only): `id`, `clip_id`, `version`, `start_s`, `end_s`, `layout` (blur_fill, crop_follow, split, original), `crop_keyframes_json`, `caption_style_id`, `caption_overrides_json`, `title`, `description_by_platform_json`, `hashtags_json`, `hook_text`, `intro_asset`, `outro_asset`, `watermark_json`, `created_at`. The newest version is current; older versions give undo.

**renders**: `id`, `clip_id`, `clip_edit_id`, `platform` (shorts, reels, generic), `width`, `height`, `fps`, `encoder`, `bitrate_kbps`, `loudness_json`, `path`, `sha256`, `duration_s`, `status`, `error_json`, `started_at`, `finished_at`. Cache key = hash(edit + preset + encoder settings + source hash).

**exports**: `id`, `kind` (single, zip), `path`, `render_ids_json`, `created_at`.

**caption_styles**: `id`, `name`, `builtin` (bool), `style_json` (font, size, colours, outline, box, position, animation, highlight mode, safe-zone), `created_at`.

**presets**: `id`, `name`, `builtin`, `json` (platform, duration range, layout, caption style, bitrate, branding).

**jobs**: `id`, `project_id`, `type` (ingest, probe, transcribe, normalise, diarize, propose, snap, score, rerank, package, reframe, render, export), `state`, `priority`, `resource` (gpu, cpu, render), `params_json`, `params_hash`, `attempts`, `max_attempts`, `lease_owner`, `lease_expires_at`, `progress` REAL, `stage_detail`, `error_json`, `created_at`, `started_at`, `finished_at`, `parent_job_id`. Index on `(state, resource, priority)`.

**job_events**: `id`, `job_id`, `ts`, `level`, `message`, `data_json`.

**providers**: `id`, `kind` (text, vision, speech, embedding), `adapter` (openai_compat, ollama, anthropic, gemini, faster_whisper, ...), `name`, `base_url`, `model`, `capabilities_json`, `local` (bool), `enabled`, `consent_json`, `credential_ref` (name in OS vault, never the key), `priority`.

**provider_usage**: `id`, `job_id`, `provider_id`, `ts`, `input_tokens`, `output_tokens`, `audio_seconds`, `latency_ms`, `cost` (nullable), `ok`, `error_class`.

**settings**: `key`, `value_json`.

**eval_runs** (dev/CI): `id`, `suite`, `commit`, `provider_id`, `metrics_json`, `created_at`.

## Rules
- Migrations: one Alembic revision per change; a startup check refuses to run a newer DB on older code and backs up the DB file before migrating.
- Deletion: soft-delete projects; a janitor removes files after a grace period.
- Integrity: foreign keys on; `jobs.params_hash` plus artifact manifests enable idempotent stages.
- Secrets: only `credential_ref`; keys in the OS vault.
- Size: word rows for a 2-hour video are about 20k-30k; fine for SQLite. Bulk insert in one transaction.
