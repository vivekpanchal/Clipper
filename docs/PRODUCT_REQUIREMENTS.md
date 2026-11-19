# Product Requirements

## 1. Vision
Local-first, cloud-optional app that turns a long video into publish-ready YouTube Shorts and Instagram Reels (1080x1920, H.264/AAC) with minimal manual effort. AI-driven, human-editable. Quality of clips over quantity.

## 2. Users and use
Creators and editors repurposing their own or licensed long-form content (podcasts, interviews, talks, tutorials) in English, Hindi and Hinglish. The user must attest they own or have permission to use the source; the app does not circumvent platform restrictions.

## 3. Target environment (observed on the dev machine)
Windows 11, Ryzen 5 5600X (6 cores), 32 GB RAM, RTX 3060 12 GB, ffmpeg 7.1.1 with NVENC/libass, yt-dlp present, Ollama installed. Python and Rust not installed. Requirements below must work on this class of machine, with CPU fallback.

## 4. Functional requirements

IDs: FR-x. Priority: M = MVP, P2/P3/P4 = later phases.

| ID | Requirement | Pri |
|---|---|---|
| FR-1 | Import YouTube URL or local MP4/MOV/MKV; show metadata; ownership attestation checkbox stored per source | M |
| FR-2 | Extract audio (16 kHz mono for ASR) and probe media (duration, streams, fps, resolution) | M |
| FR-3 | Local transcription with word timestamps; language auto-detect or manual en/hi/hinglish; configurable engine | M |
| FR-4 | Detect existing subtitles and offer to use them (marked lower precision) | P2 |
| FR-5 | Highlight detection producing candidates with start, end, title, reason, score, hook, category, rubric scores | M |
| FR-6 | Cuts begin and end on sentence boundaries and natural pauses; never mid-sentence | M |
| FR-7 | Configurable clip duration range (default 20-60 s, max per platform from config) and number of candidates (default 5-10) | M |
| FR-8 | 9:16 render with blur-fill background; 1080x1920, H.264, AAC, configurable bitrate/quality | M |
| FR-9 | Burned-in captions from word timestamps with word highlight; at least 3 templates; font, colour, outline, position | M |
| FR-10 | Per-clip title, description, hashtags, thumbnail text, hook options for Shorts and Reels | M |
| FR-11 | Export single clip or all as ZIP, with a metadata text/JSON file per clip | M |
| FR-12 | Provider settings: local LLM endpoint (Ollama, LM Studio, OpenAI-compatible), cloud optional; model availability check; no hardcoded model | M |
| FR-13 | Progress per stage, queue, logs, readable errors with retry | M |
| FR-14 | Face detection, tracking and speaker-aware crop; split layout for two speakers | P3 |
| FR-15 | Audio diarization and speaker labels | P2 |
| FR-16 | Clip editor: preview, timeline with waveform, trim, transcript-based trimming, caption text edit and style, crop adjustment, title/hook edit, re-render | P3 |
| FR-17 | Hook-first reordering option | P2 |
| FR-18 | Intro/outro and watermark | P3 |
| FR-19 | Batch import, project history, presets, export manager | P4 |
| FR-20 | 16:9 and 1:1 outputs | Later |

## 5. Quality requirements (acceptance targets, to be tuned on the golden set)

| ID | Requirement | Target |
|---|---|---|
| QR-1 | Clips starting or ending mid-sentence | 0 on golden set (checked by boundary metric) |
| QR-2 | Caption word timing error vs. audio | median under 100 ms on golden set |
| QR-3 | Useful clips among top-N | At least 60% of the top 5 judged "usable" by the owner on golden videos (initial bar, revisit) |
| QR-4 | LLM JSON validity after repair | At least 98% of calls |
| QR-5 | Audio loudness | -14 LUFS integrated, true peak at most -1 dBTP |
| QR-6 | Render throughput on dev machine | 60 s clip renders in under 60 s with NVENC (to be measured) |
| QR-7 | Transcription speed with GPU | At least 5x real time with large-v3-turbo class model (to be measured) |

## 6. Non-functional requirements
- Local-first: the full MVP workflow runs with no paid API and no internet except YouTube download and optional model downloads.
- Privacy: no telemetry by default; frames, audio and transcripts are sent to a cloud provider only after explicit per-provider consent; API keys in the OS credential vault.
- Reliability: every stage idempotent and cached by content hash; crash recovery resumes at the last completed stage; temp files cleaned.
- Extensibility: AI providers behind capability interfaces; platform presets (duration limits, safe zones, bitrates) are data files, not code.
- Portability: Windows first; no Windows-only code outside a thin platform module so macOS/Linux can follow.
- Licensing: dependency licences recorded in TECHNICAL_DECISIONS.md; GPL components not bundled without review.
- Testability: each stage has unit tests with fixtures; end-to-end test on a short fixture video.

## 7. Out of scope (MVP)
Direct publishing to platforms, cloud sync/accounts, multi-user, mobile apps, collections, non-vertical formats, a plugin marketplace.

## 8. Success criteria
Per the goal: give a long video, receive 5-10 genuinely useful vertical clips with accurate captions and sensible framing; preview, adjust and export; core workflow runs without paid AI APIs.

## 9. Open questions for the owner
1. Hinglish transcript script: Roman (Latin) letters, Devanagari, or as-spoken mix? Affects Whisper settings, fonts, and caption style.
2. Default clip length: 20-60 s, or longer (up to 90 s / 3 min)? Platform maximums change; the app reads them from config.
3. Which Ollama models are already installed, and what is acceptable disk use for models?
4. Sample videos (3-5, ideally one each of English talk, Hindi podcast, Hinglish interview) for the golden set.
