<div align="center">

# Clipper

### Free, open-source AI video clipper that runs on your own PC

Turn a long video or podcast into vertical clips for YouTube Shorts, TikTok and Instagram Reels.
Clipper finds the best moments, adds word-by-word captions, and writes the title, description and hashtags.

**Local by default. No subscription. No watermark.**

[![CI](https://github.com/vivekpanchal/Clipper/actions/workflows/ci.yml/badge.svg)](https://github.com/vivekpanchal/Clipper/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/vivekpanchal/Clipper)](https://github.com/vivekpanchal/Clipper/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6)

<img src="docs/images/captions.jpg" alt="Three vertical 9:16 clips made by Clipper, with Pop, Boxed and Clean word-by-word captions" width="720">

<sub>Three clips Clipper cut from a 35-minute speech, in the <b>Pop</b>, <b>Boxed</b> and <b>Clean</b> caption styles.</sub>

**[Download the latest release](https://github.com/vivekpanchal/Clipper/releases/latest)**

</div>

## Quick start

1. **Install the tools:** [uv](https://docs.astral.sh/uv/), [FFmpeg](https://ffmpeg.org/) (on your `PATH`) and [Ollama](https://ollama.com). Then run `ollama pull gemma3:12b`.
2. **Get Clipper:** download `Clipper-v0.1.0.zip` from the [latest release](https://github.com/vivekpanchal/Clipper/releases/latest) and unzip it.
3. **Start it:** double-click `start.bat`, then open http://127.0.0.1:8765.

The first start takes a while. uv installs Python and the dependencies, including large NVIDIA CUDA libraries.
If the browser opens before the app is ready, wait and refresh. The speech model downloads with your first video.

**What you need**

- Windows 10 or 11. We have not tested Linux or macOS.
- An NVIDIA GPU is recommended. Without one, transcription and rendering use the CPU and take longer.
- [Node.js](https://nodejs.org/) 22+ if you want to paste YouTube links, because the downloader (yt-dlp) uses it. The zip needs no UI build.

## Make your first clips

1. Paste a YouTube link or the path to a video file. Confirm that you own it or have permission to use it.
2. Click **Create clips**. Clipper transcribes the video and ranks the best moments.
3. Trim a clip, edit its title and hook, and click **Render**.
4. Download the clip, export everything as a ZIP, or publish it.

In our test on a 12 GB NVIDIA GPU, a 35-minute talk went from file to 6 ranked clips in under 2 minutes.
Each 30-60 s clip then rendered in about 6 seconds.

## What you can do

- **Find the best moments.** A language model picks clips and scores each on hook, stand-alone sense, payoff, interest and tightness.
- **Add animated captions.** Choose Pop, Boxed or Clean. The language is detected automatically, and Hindi captions appear in Devanagari.
- **Add your own voice.** Record an intro, a mid-clip comment and a verdict. The clip pauses while you speak.
- **Open with a hook.** Show an editable headline for the first 3 seconds.
- **Stay under 60 seconds.** The limit is on by default and includes your commentary. YouTube [blocks a longer Short worldwide](https://support.google.com/youtube/answer/15424877) if it gets a copyright claim.
- **Copy ready-made text.** Each clip gets a title, Shorts description, Reels caption, hashtags and thumbnail text.
- **Publish or schedule.** Send a clip to YouTube, TikTok, Instagram or Facebook through [Postiz](#publish-to-youtube-tiktok-instagram-and-facebook).
- **Choose your model.** Use Ollama, LM Studio, OpenRouter, OpenAI, Groq, Google Gemini or any OpenAI-compatible server.

## Screenshots

**Review:** see why each clip was picked, trim it and copy its text.

![Clipper review page with a ranked clip, its five scores, trim fields, title and hashtags](docs/images/project.png)

**My commentary:** write or draft your lines, then record them.

<img src="docs/images/commentary.png" alt="My commentary panel in Clipper with intro, context and verdict lines to record" width="720">

**Publish:** pick accounts, choose a time and check the text.

<img src="docs/images/publish.png" alt="Publish dialog in Clipper for sending or scheduling a clip to connected social accounts" width="480">

<details>
<summary>More screenshots: dashboard and grid view</summary>

![Clipper dashboard with the new video form, library totals and computer status](docs/images/dashboard.png)

![Grid view of vertical video clips in Clipper](docs/images/grid.png)

</details>

<sub>Demo footage: John F. Kennedy's address at Rice University, 12 September 1962 (NASA film, public domain,
<a href="https://archive.org/details/John-F-Kennedy_Speech_Rice-Stadium">Internet Archive</a>).
Account names in the Publish screenshot are examples.</sub>

## How it works

```
YouTube link or video file
  -> transcribe   faster-whisper, with a time for every word
  -> pick clips   a language model proposes, scores and ranks moments
  -> render       FFmpeg makes a 1080x1920 clip with captions and even loudness
  -> share        download, export a ZIP, or publish through Postiz
```

Landscape video is centred over a blurred background. Rendering uses NVENC when available and libx264 otherwise.
Each stage saves its output, so a retry skips finished work.

The backend is Python, FastAPI and SQLite. The UI is React and TypeScript. The app listens on `127.0.0.1` only.
Design notes are in [`docs/`](docs/).

## Publish to YouTube, TikTok, Instagram and Facebook

Clipper publishes through [Postiz](https://postiz.com), which holds your social accounts. You set up Postiz yourself, either self-hosted or on Postiz Cloud.

1. Follow the [Postiz docs](https://docs.postiz.com) and connect your accounts there.
2. In Clipper, open **Settings > Publishing**. The default address is `http://localhost:4007`.
3. Paste your Postiz API key, click **Test connection**, tick the upload consent box and save.
4. Render a clip and click **Publish...**. Send it now or schedule it.

| Platform | Default | Tested with a real account? |
|---|---|---|
| YouTube | Private | Yes: one private upload through self-hosted Postiz |
| TikTok | Sent to your TikTok inbox, where you finish the post | Not yet |
| Instagram | Reel, always public | Not yet |
| Facebook | Page post, always public | Not yet |

- **Instagram and Facebook may need public storage.** If Postiz stores files on your PC, they may be unable to fetch the video. Set up public storage in Postiz, such as [Cloudflare R2](https://docs.postiz.com/configuration/r2).
- **"Sent" means Postiz accepted the post.** If the platform rejects it later, Clipper does not show that. Check Postiz.

## Privacy

With a local model, transcription, clip picking and rendering all happen on your PC. Data leaves it in these cases:

- **You choose a cloud model.** The transcript goes to that provider. Clipper asks for your consent first.
- **You publish.** The video and its text go to Postiz, then to the platforms you picked.
- **You use a YouTube link.** Clipper downloads the video from YouTube.

Setup also downloads software and models. API keys are kept in your system's credential store.

## Current limits

- No face tracking or automatic reframing. Landscape video is not cropped to follow a speaker.
- Clipper works from speech, so videos with little talking are not a good fit.
- Commentary recording has been tested with a simulated microphone, not a real one.
- Cloud models have been tested against a stand-in server, not live accounts.

Tried one of these? [Tell us how it went](https://github.com/vivekpanchal/Clipper/issues).

## FAQ

**Is Clipper an open-source OpusClip alternative?**
Yes, if you want an AI clipper you run yourself. It finds highlights, adds captions and makes vertical clips. It does not track faces, and you install it on your own PC.

**Is it really free?**
Clipper is free under the MIT licence. Local models have no usage fees. Cloud models and hosted Postiz may charge you.

**Can I make Shorts from a podcast?**
Yes, if you have a video file or YouTube link. Audio-only files are not supported.

**Does it work offline?**
It is designed to work with a local video and a local model once everything has been downloaded. We have not tested it fully offline.

**Can I clip someone else's video?**
Only use videos you own or have permission to use.

## Troubleshooting

- **A video fails:** the project page shows the reason. Full details are in `data/logs/pipeline.log`.
- **"Cannot reach Ollama":** start Ollama. Check the tray icon or run `ollama list`.
- **"Model is not installed":** run `ollama pull <name>`, or pick another model in **Settings**.
- **Thinking models (Gemma 4, Qwen 3):** these work in Ollama. Clipper turns thinking off so answers come back faster.
- **"YouTube only gives this video to a signed-in account":** add a `cookies.txt` from a signed-in youtube.com tab under **Settings > YouTube sign-in**. It is stored in `data/cookies.txt`. Treat it like a password and use a spare account, because YouTube may restrict accounts used for downloading.
- **Port 8765 is busy:** an old copy is still running. End `clipper.exe` in Task Manager and start again.
- **To stop Clipper:** close its black window.

Projects, settings, logs and downloads are in the `data/` folder.

## Run from source

You need the tools from the quick start plus Node.js 22+.

```bash
git clone https://github.com/vivekpanchal/Clipper.git
cd Clipper
uv sync
ollama pull gemma3:12b
cd ui
npm install
npm run build
cd ..
uv run clipper doctor    # checks FFmpeg, the video encoder, the model and CUDA
uv run clipper serve     # then open http://127.0.0.1:8765
```

Prefer the command line? This makes clips and renders the top three:

```bash
uv run clipper run <url-or-path> --i-own-this --render 3
```

## Contributing

Issues and pull requests are welcome. Before opening a pull request, run:

- `uv run pytest`
- `uv run ruff check src tests`
- `npm run lint` and `npm run build` in `ui/`

After a UI change, `npm run build` updates the app without a restart. For live editing, keep the server running, run `npm run dev` in `ui/` and open http://localhost:5173.

## License

[MIT](LICENSE)

---

<div align="center">
If Clipper is useful to you, a star helps other creators find it.
</div>
