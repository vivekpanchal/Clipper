"""SQLite storage with versioned migrations (PRAGMA user_version)."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime, timezone

from . import config

MIGRATIONS = [
    # v1
    """
    CREATE TABLE projects(
        id TEXT PRIMARY KEY, title TEXT, url TEXT, path TEXT, attested INTEGER NOT NULL,
        status TEXT NOT NULL, stage TEXT, progress REAL DEFAULT 0, error TEXT,
        duration_s REAL, language TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE candidates(
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        start_s REAL NOT NULL, end_s REAL NOT NULL, title TEXT, category TEXT, why TEXT, hook TEXT,
        thumb_text TEXT, shorts_description TEXT, reels_caption TEXT, hashtags TEXT, scores TEXT,
        final_score REAL, rank INTEGER, state TEXT NOT NULL DEFAULT 'proposed', created_at TEXT);
    CREATE INDEX idx_cand_project ON candidates(project_id);
    CREATE TABLE renders(
        id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        path TEXT, status TEXT NOT NULL, error TEXT, start_s REAL, end_s REAL, options TEXT,
        created_at TEXT, finished_at TEXT);
    CREATE INDEX idx_render_cand ON renders(candidate_id);
    CREATE TABLE events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT, ts TEXT NOT NULL,
        level TEXT NOT NULL, message TEXT NOT NULL);
    CREATE INDEX idx_events_project ON events(project_id, id);
    """,
    # v2: publishing through Postiz. A new table only; existing rows are untouched.
    # candidate_id is SET NULL (not CASCADE) so a highlights rerun or a deleted project never erases what was sent to
    # a real social account. base_url is the Postiz address captured when the post was queued. phase is 'queued' until
    # the job sends POST /posts ('posting'), so a crash or a lost answer after that point is reported as unknown.
    """
    CREATE TABLE IF NOT EXISTS publishes(
        id TEXT PRIMARY KEY, candidate_id TEXT REFERENCES candidates(id) ON DELETE SET NULL, project_id TEXT,
        render_id TEXT, batch_id TEXT NOT NULL, base_url TEXT, channel_id TEXT NOT NULL, channel_name TEXT, provider TEXT,
        status TEXT NOT NULL, phase TEXT NOT NULL DEFAULT 'queued', when_type TEXT NOT NULL DEFAULT 'now', scheduled_at TEXT,
        visibility TEXT, content TEXT, settings TEXT, post_id TEXT, url TEXT, error TEXT, created_at TEXT NOT NULL,
        finished_at TEXT);
    CREATE INDEX IF NOT EXISTS idx_pub_cand ON publishes(candidate_id);
    CREATE INDEX IF NOT EXISTS idx_pub_batch ON publishes(batch_id);
    """,
    # v3: the user's own recorded commentary, as JSON (see commentary.load)
    "ALTER TABLE candidates ADD COLUMN commentary TEXT;",
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def connect() -> sqlite3.Connection:
    config.DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DATA / "library.db", timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init() -> None:
    conn = connect()
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(f"Database is version {version}, this app knows {len(MIGRATIONS)}. Update the app.")
        for i in range(version, len(MIGRATIONS)):
            conn.executescript(MIGRATIONS[i])
            conn.execute(f"PRAGMA user_version={i + 1}")
        conn.commit()
    finally:
        conn.close()


def query(sql: str, args: tuple = ()) -> list[dict]:
    conn = connect()
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def one(sql: str, args: tuple = ()) -> dict | None:
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql: str, args: tuple = ()) -> int:
    """Run one statement and commit; returns the number of rows changed."""
    conn = connect()
    try:
        n = conn.execute(sql, args).rowcount
        conn.commit()
        return n
    finally:
        conn.close()


def update(table: str, row_id: str, **fields) -> None:
    if not fields:
        return
    if table == "projects":
        fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    execute(f"UPDATE {table} SET {cols} WHERE id=?", (*fields.values(), row_id))


def log(project_id: str | None, message: str, level: str = "info") -> None:
    execute("INSERT INTO events(project_id, ts, level, message) VALUES (?,?,?,?)", (project_id, now(), level, message))
    print(f"{time.strftime('%H:%M:%S')} [{level}] {(project_id or '-')[:8]} {message}", flush=True)  # mirror to the start.bat terminal


def create_project(*, url: str | None, path: str | None, attested: bool, title: str | None = None) -> str:
    pid = new_id()
    execute(
        "INSERT INTO projects(id,title,url,path,attested,status,stage,progress,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (pid, title or url or path, url, path, int(attested), "queued", "queued", 0.0, now(), now()),
    )
    return pid


def replace_candidates(project_id: str, cands: list[dict]) -> None:
    conn = connect()
    try:
        conn.execute("DELETE FROM candidates WHERE project_id=?", (project_id,))
        for rank, c in enumerate(cands, 1):
            conn.execute(
                "INSERT INTO candidates(id,project_id,start_s,end_s,title,category,why,hook,thumb_text,shorts_description,"
                "reels_caption,hashtags,scores,final_score,rank,state,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id(), project_id, c["start_s"], c["end_s"], c.get("title"), c.get("category"), c.get("why"),
                    c.get("hook"), c.get("thumb_text"), c.get("shorts_description"), c.get("reels_caption"),
                    json.dumps(c.get("hashtags", []), ensure_ascii=False), json.dumps(c.get("scores", {})),
                    c.get("final_score"), rank, "proposed", now(),
                ),
            )
        conn.commit()
    finally:
        conn.close()
