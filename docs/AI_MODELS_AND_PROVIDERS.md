# AI Models and Providers

Part A is what the reference does (VERIFIED unless tagged). Part B is **our proposal** (not a finding) and is subject to Phase 2-3 review.

## Part A: Reference implementation

### A1. LLM provider layer (`backend/core/llm_providers.py`, `llm_manager.py`)

```mermaid
classDiagram
  class LLMProvider {
    <<abstract>>
    +call(prompt, input_data) LLMResponse
    +test_connection()
    +get_available_models()
  }
  LLMProvider <|-- DashScopeProvider
  LLMProvider <|-- OpenAIProvider
  LLMProvider <|-- GeminiProvider
  LLMProvider <|-- SiliconFlowProvider
  class LLMResponse { content, usage, model, finish_reason }
  class LLMManager { hot-reload settings, call(), call_with_retry() }
  LLMManager --> LLMProvider
```
- `ProviderType`: dashscope, openai, gemini, siliconflow. `__init_subclass__` wraps `call` with telemetry.
- Ollama and LM Studio are **presets that map to `provider=openai` + `base_url`** (`core/local_presets.py`, `backend/presets/provider_presets.json`). Cloud presets (DeepSeek, Kimi, GLM, Grok, etc.) are also OpenAI-compatible. `is_local_model` shrinks chunks; `weak_local_timeline.py` handles weak local output; `POST /settings/ollama/pull` exists.
- Vendor workarounds: DeepSeek kwargs, Qwen hybrid thinking off, `max_completion_tokens` for official OpenAI, proxy bypass for local URLs.
- `LLMManager`: hot-reloads `settings.json` on mtime/hash change, per-call model override, retired-model substitution (`model_recovery.py`), optional record/replay cache (`AUTOCLIP_LLM_CACHE_DIR`, sha1 of prompt+input).
- Retry (`llm_retry.py`, `upstream_errors.py`): retries only rate-limit, upstream-unavailable, timeout, connection; `MAX_RETRIES=2`, backoff 2-32 s with jitter, `Retry-After` honoured up to 120 s. Output-quality retry is separate (`result_retry.py`).
- Fallback (`llm_degrade.py`): same provider only, max 3 candidate models, preset models only, only on frequency 429s. Per-chunk cap 6 HTTP attempts. **No cross-provider fallback.**
- Usage (`llm_usage.py`): per-project per-stage `llm_usage.jsonl`; tokens estimated from characters when the provider omits them. No currency cost. `quota_precheck.py` guards exhausted quota.
- Budget: `job_budget.py` 20-minute wall cap per clip/render job (Whisper/ffmpeg time excluded).

### A2. Model roles and settings (`services/ai_model_settings.py`)
- File `ai-model-settings.json`: `connections[]` plus four roles: `analysis`, `vision`, `cover`, `transcription`. Vision can follow analysis.
- Knobs: `chunk_size` 1000-10000 (default 5000), `min_score_threshold` 0.7, `analysis_mode` auto/subtitle/visual, `allow_send_frame` consent.
- Validation (`services/provider_validation.py`): `GET /models` + tiny chat probe + `trial_run` on a sample SRT (context size, JSON validity, rate limit, latency). Never returns keys or raw provider errors.

### A3. Transcription
- Engines: `whisper_local` (faster-whisper, default), `sensevoice_local`, cloud (`openai` Whisper-1 and `/v1/audio/transcriptions` for compatible endpoints, `dashscope` sync models, `diarized` gpt-4o-transcribe-diarize). Azure/Google/Aliyun/custom also present in `speech_recognizer.py`.
- Local: default model size "base", CPU int8; `AUTOCLIP_WHISPER_DEVICE=cuda` -> float16; `vad_filter=True`, `word_timestamps=True`; fallbacks for VAD failure, GPU failure, decode failure.
- `sensevoice_alignment.aligned_cues` raises rather than inventing timing.
- Runtime and models are downloaded on demand into the data dir (`whisper_runtime.py`, `whisper_model_manager.py`, mirrors, snapshot repair).

### A4. Vision and image
- Vision: ffmpeg frames at 640 px as base64 `image_url` parts to an OpenAI-style chat endpoint, 180 s timeout, gated by `allow_send_frame`.
- Image: `core/image_providers.py` supports OpenAI, DashScope (async poll), Gemini, fal, Seedream; 40 MB cap; SSRF check `_check_image_url`; `read_image_text` for cover OCR proofing.

### A5. Gaps in the reference
No cross-provider failover; no currency cost; keys in plaintext JSON; Chinese-first prompts; no model-quality evaluation; ASR "not adapted" list for many cloud models; no diarization for cropping (only transcript labels).

## Part B: Proposed provider architecture (PROPOSAL)

### B1. Capability-based interfaces (not vendor-based)

```mermaid
flowchart LR
  APP[Pipeline stages] --> REG[ProviderRegistry\nrouting + policy]
  REG --> T[TextModel]
  REG --> V[VisionModel]
  REG --> S[SpeechModel]
  REG --> E[EmbeddingModel]
  T --> T1[OpenAI-compatible\nOllama / LM Studio / cloud]
  T --> T2[llama.cpp server]
  T --> T3[Anthropic / Gemini adapters]
  S --> S1[faster-whisper]
  S --> S2[whisper.cpp]
  S --> S3[cloud STT]
  V --> V1[local VLM via Ollama]
  V --> V2[cloud VLM]
```
Each adapter declares: `capabilities` (json_mode, context_tokens, vision, word_timestamps, streaming), `limits`, `cost_per_1k_in/out` (nullable), `health()`, `warmup()`. Routing policy per stage: ordered candidate list across providers, local-first or cloud-first, fallback on typed error classes (rate limit, timeout, invalid JSON, OOM), budget caps, and a consent flag per data class (transcript text, frames, audio).

### B2. Candidate models by task (to be benchmarked in M3-M5; sizes approximate and unverified)
| Task | Local candidates | Cloud candidates | Selection criteria |
|---|---|---|---|
| Speech to text | faster-whisper large-v3 / distil-large-v3 / turbo (GPU), small/medium (CPU) | OpenAI/Groq/Deepgram | WER on English + Hindi/Hinglish, word-timestamp error, RTF |
| Transcript analysis, ranking | 7-14B instruct via Ollama (Qwen/Llama/Gemma families, Q4-Q5) | Frontier chat models | JSON validity rate, agreement with human labels, tokens per hour of video |
| Video understanding | small VLM via Ollama, or no VLM (use frame statistics) | Cloud VLM | Value over audio+text features; frame privacy |
| Face detection | YuNet or MediaPipe/ONNX detectors | -- | CPU speed, profile-face recall |
| Speaker identification | pyannote/ECAPA diarization, or active-speaker from audio + lips | -- | DER, VRAM, licence |
VRAM/RAM/speed numbers must be measured on the target machine in M3; none are asserted here.

### B3. Rules
- No paid key required for the base path: local Whisper + local LLM or heuristic-only ranking.
- Keys stored in the OS credential vault (Windows Credential Manager), never in JSON.
- Every adapter output validated against a JSON schema; invalid output triggers repair, then next candidate.
- Per-call usage recorded with token counts and optional currency cost; per-job budget enforced.
- Prompts are versioned packs per language (en, hi, hinglish) with golden tests.
