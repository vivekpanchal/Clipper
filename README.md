<div align="center">

# Clipper

### Free, local AI video clipper: turn long videos and podcasts into YouTube Shorts, TikToks and Instagram Reels

Paste a YouTube link or drop in a video file. Clipper transcribes it, finds the best moments with a local LLM,
and renders vertical 9:16 clips with animated word-by-word captions, titles, descriptions and hashtags.
**Runs fully on your own PC. No uploads, no subscription, no watermark.**

[![CI](https://github.com/vivekpanchal/Clipper/actions/workflows/ci.yml/badge.svg)](https://github.com/vivekpanchal/Clipper/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6?logo=windows&logoColor=white)
![Whisper](https://img.shields.io/badge/ASR-faster--whisper-74aa9c)
![Ollama](https://img.shields.io/badge/LLM-Ollama%20%7C%20OpenAI--compatible-black?logo=ollama)
![FFmpeg NVENC](https://img.shields.io/badge/render-FFmpeg%20%2B%20NVENC-007808?logo=ffmpeg&logoColor=white)

<img src="docs/images/captions.jpg" alt="Three vertical 9:16 clips rendered by Clipper with Pop, Boxed and Clean word-highlight caption styles" width="720">

<sub>Three clips Clipper cut from a 35-minute speech, in the <b>Pop</b>, <b>Boxed</b> and <b>Clean</b> caption styles.</sub>

</div>

---

## Why Clipper

Tools like OpusClip, Vizard and Klap upload your video to the cloud and charge per minute. Clipper is an open-source,
self-hosted alternative that does the same job on your own hardware:

- **Private**: the video, transcript and clips never leave your machine.
- **Free to run**: local models through [Ollama](https://ollama.com); no API key and no per-minute billing.
- **Fast**: a 35-minute talk went from file to 6 ranked clips in under 2 minutes on a 12 GB NVIDIA GPU,
  and each 30-60 s clip renders in about 6 seconds with NVENC.
- **Ready to post**: every clip comes with a title, a YouTube Shorts description, an Instagram Reels caption,
  hashtags, thumbnail text and the opening hook.

## Features

| | |
|---|---|
| **AI highlight detection** | A local LLM reads the transcript, proposes self-contained moments, then scores each on hook, stand-alone sense, payoff, interest and tightness. Clips are ranked and de-duplicated. |
| **Accurate transcription** | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) `large-v3-turbo` on CUDA with word timestamps. Auto language detection, including Hindi (Devanagari captions). |
| **Animated captions** | Word-by-word highlight captions (libass) in three styles: Pop, Boxed and Clean. |
| **Vertical 9:16 render** | 1080x1920 with a blurred-background fill for landscape video, loudness normalised to -14 LUFS, NVENC with automatic libx264 fallback. |
| **Your commentary** | Record an intro, a mid-clip comment and a verdict in your own voice. The clip pauses while you speak. The model can draft the lines for you to rewrite, in English, Hindi or the video's language. |
| **On-screen hook** | An editable headline at the top of the clip for the first 3 seconds. |
| **Clip editor** | Trim start and end, edit titles and copy, accept or skip clips, list or grid view, one-click copy of all publish text. |
| **YouTube or local files** | Download with [yt-dlp](https://github.com/yt-dlp/yt-dlp), or point at an MP4, MOV, MKV, WebM, M4V or AVI on disk. |
| **Export** | One ZIP with every rendered clip plus a text file of its title, descriptions and hashtags. |
| **Any model** | Ollama (Gemma, Qwen, Llama, ...) or any OpenAI-compatible server: LM Studio, llama.cpp, vLLM or a cloud API. |
| **Resumable pipeline** | Each stage saves its output, so a retry skips finished work. Cancel at any time. |
| **CLI too** | `clipper run <url-or-file> --render 3` for headless batch jobs. |

## Screenshots

**Dashboard**: paste a link, see every video and what this PC is using.

![Clipper dashboard with a new video form, library stats and hardware panel](docs/images/dashboard.png)

**Review clips**: each AI-picked clip with its score breakdown, editable trim and ready-to-copy publish text.

![Clipper clip review page showing a ranked clip, its scores and the generated title, description and hashtags](docs/images/project.png)

**Grid view**: preview rendered vertical clips side by side.

![Clipper grid view of rendered vertical clips](docs/images/grid.png)

<sub>Demo footage: John F. Kennedy's address at Rice University, 12 September 1962 (NASA film, public domain,
<a href="https://archive.org/details/John-F-Kennedy_Speech_Rice-Stadium">Internet Archive</a>).</sub>

## How it works

```
YouTube URL / video file
  -> ingest      yt-dlp download, or use the local file
  -> audio       ffmpeg extracts 16 kHz mono audio
  -> transcribe  faster-whisper with word timestamps, split into sentences
  -> highlights  LLM proposes spans -> LLM scores them -> rank, de-duplicate, write titles and captions
  -> render      ffmpeg: 9:16 blur-fill + word-highlight captions + loudness normalisation (NVENC)
  -> export      ZIP of clips + publish text
```

Backend: Python, FastAPI and SQLite. UI: React, TypeScript and Vite. Everything is served on `127.0.0.1` only.
Design notes are in [`docs/`](docs/).

## Requirements

- Windows 10 or 11
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for you)
- [FFmpeg](https://ffmpeg.org/) on `PATH`
- [Ollama](https://ollama.com) with one model, for example `ollama pull gemma3:12b`
- [Node.js](https://nodejs.org/) 22+ to build the UI
- An NVIDIA GPU is recommended. Without one, transcription and rendering fall back to the CPU and run slower.

## Install

```bash
git clone https://github.com/vivekpanchal/Clipper.git
cd Clipper
uv sync
ollama pull gemma3:12b        # any model works; change it later in Settings
cd ui && npm install && npm run build && cd ..
uv run clipper doctor         # checks ffmpeg, NVENC, Whisper CUDA and the model
```

## Start it (every time)
1. Make sure Ollama is running (it normally starts with Windows; check the tray icon, or run `ollama list`).
2. Double-click **`start.bat`** in this folder. It starts the app and opens http://127.0.0.1:8765.
3. Close the black window to stop it.

Or from a terminal in this folder: `uv run clipper serve`, then open http://127.0.0.1:8765

## Use it
Paste a YouTube link or a video file path, tick the ownership box, click **Create clips**. When it finishes,
review the clips (List or Grid), edit start/end/title and the on-screen hook, record **My commentary** if you want it, **Render**, copy the title/description/tags, **Export ZIP**.
Models, clip length and count are in **Settings**. Clips stay under 60 seconds, commentary included, unless you turn that off there:
YouTube [blocks a longer Short worldwide](https://support.google.com/youtube/answer/15424877) if it gets a copyright claim.

Headless: `uv run clipper run <url-or-path> --i-own-this --render 3`

Only use videos you own or have permission to use.

## After changing the UI code
`cd ui` then `npm run build` (the server serves `ui/dist`; no restart needed). For live editing run
`npm run dev` in `ui/` and open http://localhost:5173 (it proxies to the API on :8765).

## Troubleshooting
- Failures show in the project page with a reason; full tracebacks are in `data/logs/pipeline.log`.
- "Model server offline": start Ollama. "Model not installed": `ollama pull <name>`.
- Thinking models (Gemma 4, Qwen 3) are supported: Clipper turns their thinking mode off so JSON answers come back fast.
- "YouTube only gives this video to a signed-in account" (age-restricted videos): add a `cookies.txt` exported from a signed-in
  youtube.com tab under **Settings > YouTube sign-in**. It is kept in `data/cookies.txt`; treat it like a password.
- Port 8765 busy: an old copy is still running. Stop it in Task Manager (process `clipper.exe`) and start again.
- Tests: `uv run pytest` and `uv run ruff check src tests`. CI runs both plus the UI lint and build.

Data (projects, database, settings, logs, downloads): `data/`.

## Contributing

Issues and pull requests are welcome. Run `uv run pytest`, `uv run ruff check src tests` and, in `ui/`, `npm run lint`
before opening a PR.

## License

[MIT](LICENSE)

---

<div align="center">
<sub>Keywords: AI video clipper, YouTube Shorts maker, TikTok clip generator, Instagram Reels, podcast clips, auto captions,
OpusClip alternative, open source, self-hosted, local LLM, Whisper, Ollama.</sub><br>
<sub>If Clipper saves you time, a star helps other people find it.</sub>
</div>
