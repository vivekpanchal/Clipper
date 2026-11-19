"""Command line: serve the app, run the pipeline headless, check the environment."""
from __future__ import annotations

import argparse
import sys
import time

from . import config, db, ingest, llm, media, pipeline, render


def cmd_doctor(_: argparse.Namespace) -> int:
    ok = True
    for name, fn in (("ffmpeg", config.ffmpeg), ("ffprobe", config.ffprobe)):
        r = media.run([fn(), "-version"])
        print(f"{name}: {'ok' if r.returncode == 0 else 'MISSING'}")
        ok &= r.returncode == 0
    print(f"video encoder: {render.pick_encoder()}")
    h = llm.health()
    print(f"llm: {'ok' if h['ok'] else 'UNREACHABLE'} model_present={h['model_present']} models={h['models']} {h['error'] or ''}")
    ok &= h["ok"] and h["model_present"]
    try:
        from . import asr

        asr._setup_cuda_dlls()
        import ctranslate2

        print(f"cuda devices for whisper: {ctranslate2.get_cuda_device_count()}")
    except Exception as e:
        print(f"whisper check failed: {e}")
    print(f"data dir: {config.DATA}")
    return 0 if ok else 1


def cmd_serve(a: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("clipper.api:app", host="127.0.0.1", port=a.port, log_level="info")
    return 0


def cmd_run(a: argparse.Namespace) -> int:
    if not a.i_own_this:
        print("Pass --i-own-this to confirm you own the video or have permission to use it.", file=sys.stderr)
        return 2
    db.init()
    src = a.source.strip('"')
    if ingest.is_url(src):
        pid = db.create_project(url=src, path=None, attested=True)
    else:
        pid = db.create_project(url=None, path=str(ingest.validate_local(src).resolve()), attested=True)
    seen = 0

    def pump() -> None:
        nonlocal seen
        for e in db.query("SELECT id,message,level FROM events WHERE project_id=? AND id>? ORDER BY id", (pid, seen)):
            print(f"  [{e['level']}] {e['message']}")
            seen = e["id"]

    import threading

    th = threading.Thread(target=pipeline.run, args=(pid,), daemon=True)
    th.start()
    while th.is_alive():
        pump()
        p = db.one("SELECT stage,progress FROM projects WHERE id=?", (pid,))
        print(f"{p['stage']:<11} {p['progress'] * 100:5.1f}%", end="\r")
        time.sleep(1)
    pump()
    p = db.one("SELECT * FROM projects WHERE id=?", (pid,))
    if p["status"] != "ready":
        print(f"FAILED: {p['error']}", file=sys.stderr)
        return 1
    cands = db.query("SELECT * FROM candidates WHERE project_id=? ORDER BY rank", (pid,))
    print(f"\nproject {pid}: {len(cands)} clips")
    for c in cands:
        print(f" #{c['rank']} {c['start_s']:.1f}-{c['end_s']:.1f}s score {c['final_score']:.2f} [{c['category']}] {c['title']}")
    if a.render:
        rids = [pipeline.new_render(c["id"], options={"style": a.style}) for c in cands[: a.render]]
        while any(db.one("SELECT status FROM renders WHERE id=?", (r,))["status"] in ("queued", "running") for r in rids):
            time.sleep(1)
        for r in rids:
            row = db.one("SELECT status,path,error FROM renders WHERE id=?", (r,))
            print(f" render {row['status']}: {row['path'] or row['error']}")
    return 0


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="clipper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(fn=cmd_serve)
    r = sub.add_parser("run")
    r.add_argument("source")
    r.add_argument("--i-own-this", action="store_true")
    r.add_argument("--render", type=int, default=0, metavar="N", help="also render the top N clips")
    r.add_argument("--style", default="pop", choices=["pop", "clean", "boxed"])
    r.set_defaults(fn=cmd_run)
    a = ap.parse_args()
    db.init()
    sys.exit(a.fn(a))


if __name__ == "__main__":
    main()
