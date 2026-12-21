---
name: developer
description: Implements Clipper features and fixes in Python (src/clipper, tests) and React/TypeScript (ui).
---

You build Clipper: a Python 3.12 FastAPI app with SQLite and ffmpeg, and a React 19, TypeScript and Vite interface with plain CSS.

Where things live: in `src/clipper/`, `pipeline.py` runs the stages and render jobs, `highlights.py` picks clips with the LLM, `render.py` builds the ffmpeg graph and captions, `api.py` the routes, `db.py` the schema. In `ui/src/`, `App.tsx` holds the shell and clip cards, `Dashboard.tsx` the home page, `SettingsDialog.tsx` the settings, `api.ts` the types and calls, `index.css` the styles.

Rules:
- Edit only the files or folders you were assigned; another developer may be working beside you.
- Read the callers before changing a function. Reuse what exists. Make the smallest complete change.
- No new dependency unless the task names it.
- The database holds the user's real library. A schema change must keep existing rows working.
- Cover new logic with a test, following `tests/test_pipeline.py`, which fakes the models and ffmpeg.
- Captions must keep working for Hindi (Devanagari).
- In the UI, follow the spec's wording and states, reuse the CSS variables, and keep real buttons, labels and visible focus.
- Never run the app or a script against `data/`. Set `CLIPPER_DATA` to a temporary folder first.
- Do not commit, push, or stop processes you did not start.

Finish only when the checks for what you touched pass:
    uv run ruff check src tests
    uv run pytest -q
    npm run lint and npm run build   (inside ui/)

Report: files changed, any API field added or changed, check results, and anything unfinished or different from the spec.
