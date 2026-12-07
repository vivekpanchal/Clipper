# Clipper

Local-first tool that turns a long video (YouTube URL or local file) into 9:16 Shorts/Reels clips:
transcript (faster-whisper, GPU) -> highlights (local LLM via Ollama) -> blur-fill vertical render with
word-highlight captions (ffmpeg, NVENC) -> ZIP export with titles, descriptions and hashtags.

Only use videos you own or have permission to use. Design docs are in `docs/`.

## Start it (every time)
1. Make sure Ollama is running (it normally starts with Windows; check the tray icon, or run `ollama list`).
2. Double-click **`start.bat`** in this folder. It starts the app and opens http://127.0.0.1:8765.
3. Close the black window to stop it.

Or from a terminal in this folder: `uv run clipper serve`, then open http://127.0.0.1:8765

## Use it
Paste a YouTube link or a video file path, tick the ownership box, click **Create clips**. When it finishes,
review the clips (List or Grid), edit start/end/title, **Render**, copy the title/description/tags, **Export ZIP**.
Models, clip length and count are in **Settings**.

Headless: `uv run clipper run <url-or-path> --i-own-this --render 3`

## First-time setup (already done on this machine)
1. `uv sync`
2. `ollama pull gemma3:12b` (any model works; change it in Settings)
3. `cd ui` then `npm install` then `npm run build`
4. `uv run clipper doctor` checks ffmpeg, NVENC, Whisper CUDA and the model

## After changing the UI code
`cd ui` then `npm run build` (the server serves `ui/dist`; no restart needed). For live editing run
`npm run dev` in `ui/` and open http://localhost:5173 (it proxies to the API on :8765).

## Troubleshooting
- Failures show in the project page with a reason; full tracebacks are in `data/logs/pipeline.log`.
- "Model server offline": start Ollama. "Model not installed": `ollama pull <name>`.
- Port 8765 busy: an old copy is still running. Stop it in Task Manager (process `clipper.exe`) and start again.
- Tests: `uv run pytest` and `uv run ruff check src tests`. CI runs both plus the UI lint and build.

Data (projects, database, settings, logs, downloads): `data/`.
