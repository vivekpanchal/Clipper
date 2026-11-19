# Video Processing Pipeline: AutoClip (reference)

VERIFIED unless tagged HYPOTHESIS. Paths relative to `backend/` unless noted.

## 1. End-to-end flow

```mermaid
flowchart TD
  IN{Input} -->|YouTube URL| YT["api/v1/youtube.py\nprocess_youtube_download_task\nyt-dlp + subs"]
  IN -->|Local file| PRE
  YT --> PRE["simple_pipeline_adapter.process_project_sync\nmedia_precheck.probe, _preflight_llm"]
  PRE --> SUB{Subtitle?}
  SUB -->|user SRT / platform subs / resume cache| TXT
  SUB -->|none| ASR["utils/speech_recognizer.py\nfaster-whisper word_timestamps+VAD"]
  ASR --> TXT[SRT rows]
  TXT --> R{Route}
  R -->|clips-only| ONE["pipeline/clip_finder.find_clips\nwindowed one-pass LLM"]
  ONE -->|raises| LEG
  R -->|full| LEG["Legacy: step1 outline -> step2 timeline\n-> step3 score -> step4 titles -> step5 collections"]
  ONE --> REF
  LEG --> REF["pipeline/quality.refine_timeline\n+ select_clips"]
  REF --> BND["studio/boundaries\nsentence snap + silencedetect + optional model"]
  BND --> PLAN["studio/planning + platform_strategy\noutput variants per platform"]
  PLAN --> FRM["studio/framing\nYuNet face + speaker crop"]
  FRM --> CAP["captions: ASS (packaging_render)\nor HTML overlay (packaging_html)"]
  CAP --> ENC["studio/render._encode_draft\nper-scene ffmpeg -> concat -> loudnorm -> AAC"]
  ENC --> OUT["outro (output_branding)"]
  OUT --> COV["cover_design / ai_cover"]
  COV --> POST["post_copy.build_posts"]
  POST --> KIT["publish_kit zip: mp4 + cover + copy.txt"]
```

## 2. Stage table

| Stage | Module / function | Input -> output | Local or external | Failure handling |
|---|---|---|---|---|
| Download | `api/v1/youtube.py: process_youtube_download_task` | URL -> mp4 + srt | yt-dlp (network) | Fallback ladder `_try_youtube_subtitle_strategies`; project marked failed if no subtitle |
| Precheck | `media_precheck.probe` | video -> duration, audio-track flag | local ffprobe | Typed `PipelineFailure` |
| ASR | `utils/speech_recognizer.py` | audio -> segments `{start,end,text,words[]}` | local default; OpenAI/Azure/Google/Aliyun/custom optional | VAD-off retry, CPU int8 retry, PyAV decode fallback, wall budget `max(180s, 3x duration)`, cloud -> local fallback |
| Outline (legacy) | `pipeline/step1_*` | SRT chunks -> `{title, subtopics, chunk_index}` | LLM | Per-chunk retry; fails only if all chunks fail |
| Timeline (legacy) | `pipeline/step2_*` | outline + chunk -> `{start_time,end_time,content}` | LLM | Raw LLM output cached; whole-step retry if empty |
| One-pass | `pipeline/clip_finder.find_clips` | `id\|clock\|text` rows -> `{clips:[{start,end,title,reason,score}]}` | LLM | `_parse` validation, one retry per window with error fed back, `_dedupe` |
| Score (legacy) | `pipeline/step3_*`, `_to_score` | clips -> `final_score` 0-1 | LLM | Never fails; missing -> 0.5 `score_source=fallback` |
| Refine | `quality.refine_timeline`, `select_clips` | clips -> snapped, merged, bounded clips | local | `quality_report.json` records ops |
| Boundaries | `studio/boundaries.sentence_bounds`, `audio_silences`, `refine_with_model` | rows + (start,end) -> sentence/pause-aligned (start,end) | local ffmpeg silencedetect; optional LLM | Model result rejected if it rewrites the clip; pass 1 always kept as fallback |
| Titles | `pipeline/step4_*` | clips -> `generated_title` | LLM | Falls back to outline |
| Collections | `pipeline/step5_*` | clips -> themed collections | keyword prefilter + LLM | -- |
| Cut (legacy) | `utils/video_processor.py: build_extract_clip_command` | clips -> mp4 | local ffmpeg libx264 (re-encode, for HEVC sources) | -- |
| Visual route | `studio/intelligence.analyze` | <=60 frames @ ~1 per 2 s -> <=12 events with `watch_score` | vision LLM (needs `allow_send_frame` consent) | Falls back to subtitle-only |
| Framing | `studio/framing.py` | video + cues -> per-shot crop track | local OpenCV YuNet | `full_frame_pending` if OpenCV missing |
| Captions | `studio/packaging_render.scene_ass`, `packaging_html`, `overlay_fill.build_fill` | words -> ASS or alpha overlay | local; Playwright for HTML | `HtmlRetry` -> classic ASS, `downgraded=True` |
| Encode | `studio/render._encode_draft`, `services/video_encoder.py` | scene -> mkv | local ffmpeg; nvenc/qsv/amf/videotoolbox | `run_with_fallback` to libx264 |
| Loudness | `render.py` two-pass loudnorm | audio -> -14 LUFS | local | Plain `aresample` if measure fails/silent |
| Outro | `services/output_branding.py` | clip + 1.8 s outro -> mp4 | local | Text outro, then none |
| Cover | `studio/cover_design.py`, `publish_kit.ai_cover`, `services/cover.py` | frames -> jpg | local Pillow; optional image/vision model | Designed cover kept if AI cover fails |
| Post copy | `studio/post_copy.build_posts` | clip -> per-platform title/desc/tags | one LLM call | `fallback()`; platform limits enforced in code |
| Package | `publish_kit._write_kit` | -> ZIP_STORED | local | -- |

## 3. Highlight detection in detail

**Method: LLM semantic picking + deterministic cleanup. No audio-energy, laughter, scene-cut or engagement features in the subtitle route.**

One-pass (`pipeline/clip_finder.py`):
1. Windows of 60 min with 4 min overlap, 70k character cap (local models: 20 min, 12k).
2. Prompt asks for clips by row number with title, reason, score; criteria: information value, emotional resonance, shareability; each clip a complete Q&A or viewpoint, not ending on a half sentence or the host's next question; score >=0.7 to count. Count scaled from `profile.topics_hint`.
3. `_parse` rejects invalid ranges, empty titles, durations outside `[min*0.5, max*1.5]`, and responses with <50% CJK titles.
4. `_dedupe`: score-sorted, drop clips overlapping a kept clip by >0.5 of the shorter.
5. `refine_timeline`: snap to nearest cue within 3 s; merge when overlap/shorter >=0.5; extend to `min_clip_sec` across cues (stop at gaps >5 s); trim to `max_clip_sec`; merge/drop still-short clips.
6. `select_clips`: keep score >= threshold (default 0.7); if fewer than `min_keep`, top up by score (`selected_by="fallback"`); if above `max_clips`, cut by score.

Duration tiers (`quality.profile_for`): short <8 min: 20/30-90/150 s; medium <30 min: 45/60-180/300 s; long >=30 min: 90/120-360/480 s (min / target / max). One-pass overrides non-short tiers to 60 / 90-180 / 300 s.

Scoring: purely the LLM's number. The legacy scoring prompt category files are copywriting-style (e.g. `prompt/business/推荐理由.txt` asks for persuasive recommendation reasons with value, credibility, timeliness, audience, risk balance). No explicit weights.

Hook detection: none in the subtitle pipeline. Only the visual route writes three opening hooks (`intelligence.make_drafts`).

Boundary cleanup (`studio/boundaries.py`): pass 1 `sentence_bounds` cuts inside a row at its sentence end, extends up to 25 s to finish a sentence, starts at the first full sentence (up to 20 s back), drops a trailing question, adds ~0.25-0.4 s tail, then snaps to real pauses (`BREATH_SEC` 0.5, `PARAGRAPH_SEC` 1.2). Pass 2 `refine_with_model` shows 40 rows before and 75 after and lets a model pick start/end rows; result must stay within +60 s extension and 0.6x-length bounds or pass 1 is kept.

## 4. Speaker framing in detail

`studio/framing.py`:
1. `detect_cuts` (ffmpeg scene score 0.3 + dissolve drift) -> `split_shots`.
2. Per shot, ~1 frame pair per second (0.25 s gap) at 480 px; YuNet `FaceDetectorYN` with `assets/models/face_detection_yunet_2023mar.onnx`.
3. `is_frontal` uses landmarks; `MIN_SCORE` 0.72, `TRACK_SCORE` 0.6.
4. Active speaker: mouth-box grey difference over the pair (`MOTION_THRESHOLD` 4.0), plus transcript labels (`Name:` or `>>`) via `cues_from_entries`, `bind_speakers` (median horizontal place, `CLUSTER_RADIUS` 0.18); `_center_for` / `_unique_talker` rules.
5. Smoothing: hysteresis `segment_track` (`MIN_JUMP` 0.12, `MIN_HOLD` 2, `REVERSAL_GAP` 0.8 s, `MIN_SEGMENT` 1.2 s), ease `PAN_EASE` 0.45 s via `crop_expression`.
6. Output filter: `scale=...increase,crop=W:H:x='<expr>':y=(ih-oh)/2`; fit segments use a blurred backdrop (`gblur=sigma=6`, `colorlevels` 0.35) with `split=3`/`overlay enable='between(t,..)'`.
Layouts: `fit`, `crop`, `blur`, `window` (dark canvas, 4:3 speaker window, progress bar, captions below).

## 5. Captions and render

- ASS: styles classic/boxed/spotlight/pop/cinematic; palettes azure, amber, coral, mint, lemon, rose, lilac; font "Noto Sans SC Medium" burned with `ass=...:fontsdir=...`; Latin chunks of <=3 words with per-word accent; CJK paged 2 lines via `cjk_segment.py`.
- HTML templates (editorial, street, news, cinema): Playwright renders only changed frames, encodes ffv1 `yuva444p` with alpha, composited in `render._encode_draft`.
- Per-scene ffmpeg: `-ss/-i`, overlay inputs, `-filter_complex`, `-r 30`, PCM audio with `afade` 8/12 ms at cuts, scene length quantized to 30 fps frames; concat copy; two-pass `loudnorm I=-14 TP=-2 LRA=11`; AAC 160 kbps `+faststart`.
- Encoders: macOS videotoolbox; else nvenc -> qsv -> amf (0.3 s lavfi test encode each); software `libx264 -preset veryfast -crf 20`. Throttle: `max(2, cpu/4)` threads, below-normal priority, `render_executor` 1 worker.

## 6. Job, resume, failure

- `studio/jobs.py`: render states queued/running/completed/failed/cancelled; dedupe identical snapshot; `AUTO_RENDER_LIMIT=10` clips per import; others on demand.
- Resume: content stages via `pipeline_stamp.json`; render restarts from scratch; startup reconciliation marks interrupted runs failed (`restart_recovery`).
- Failure attribution: `classify_failure` -> write-once `FailureAttribution` (source `request`/`phase`/`local`), mapped to user messages; 20-minute wall budget per clip/render job (`core/job_budget.py`).

## 7. Unknowns

Not read: `backend/tasks/*`, `processing_orchestrator.py`, `pipeline_adapter.py`; exact caller of `boundaries.refine_clips`; full prompt text; `framing.scan_speakers`/`auto_frame` bodies; real-world speed and quality (nothing executed).
