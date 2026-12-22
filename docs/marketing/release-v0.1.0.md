Turn a long video into captioned vertical clips on your own PC. Clipper is a free, open-source AI video clipper for YouTube Shorts, TikTok and Instagram Reels. This is its first release.

## What you can do

- Paste a YouTube link or a video file path and get ranked clips.
- Add word-by-word captions in three styles, plus an on-screen hook.
- Record your own commentary. The clip pauses while you speak.
- Copy a ready-made title, description and hashtags for each clip.
- Publish or schedule through your own [Postiz](https://docs.postiz.com) setup.
- Use a local model, or connect OpenRouter, OpenAI, Groq or Google Gemini.

Clipper is local by default. Data leaves your PC if you choose a cloud model, which receives the transcript, or publish a clip.

## Install on Windows

1. Install [uv](https://docs.astral.sh/uv/), [FFmpeg](https://ffmpeg.org/) (on your `PATH`) and [Ollama](https://ollama.com).
2. Run `ollama pull gemma3:12b`.
3. Download `Clipper-v0.1.0.zip` below and unzip it.
4. Double-click `start.bat`. The first start is a large download. If the page opens too early, wait and refresh.

For YouTube links, also install [Node.js](https://nodejs.org/) 22+. An NVIDIA GPU is recommended.

## Known limits

- Publishing has been tested with one private YouTube upload through self-hosted Postiz. TikTok, Instagram and Facebook are untested with real accounts.
- Instagram and Facebook may need public storage in Postiz, such as Cloudflare R2.
- "Sent" means Postiz accepted the post. Later platform rejections do not appear in Clipper.
- Commentary recording is untested with a real microphone, and cloud models with live accounts.
- There is no face tracking. Landscape video sits over a blurred background.
- Linux and macOS are untested.

Only use videos you own or have permission to use.

## Tell us how it went

Thank you for trying the first release. Please [open an issue](https://github.com/vivekpanchal/Clipper/issues) with what worked and what broke. If Clipper is useful to you, a star helps other creators find it.
