"""Publishing through Postiz (https://docs.postiz.com/public-api/introduction).

Postiz holds the social accounts; Clipper uploads the rendered mp4 once, then creates one post that covers every
selected channel. The Postiz key lives in the OS keyring together with the address it was saved for, and is only
ever sent to that address.
"""
from __future__ import annotations

import ipaddress
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import config, db
from .llm import _detail

CLOUD_URL = "https://api.postiz.com/public/v1"
API_PATH = "/api/public/v1"  # a self-hosted Postiz serves its public API here
KEY_NAME = "postiz"
TIMEOUT_S = 15.0
POST_TIMEOUT_S = 60.0  # POST /posts: Postiz talks to every platform before answering; giving up early risks a duplicate
UPLOAD_TIMEOUT_S = 600.0
POLL_S = 3.0
READY_TIMEOUT_S = 600.0
MIN_SCHEDULE_AHEAD = timedelta(minutes=5)

# Postiz provider identifier -> platform Clipper writes text for.
PLATFORM = {"youtube": "youtube", "tiktok": "tiktok", "instagram": "instagram", "instagram-standalone": "instagram", "facebook": "facebook"}
PLATFORM_LABEL = {"youtube": "YouTube", "tiktok": "TikTok", "instagram": "Instagram", "facebook": "Facebook"}
YT_VISIBILITY = ("private", "unlisted", "public")
TT_PRIVACY = {"SELF_ONLY": "only me", "MUTUAL_FOLLOW_FRIENDS": "friends", "FOLLOWER_OF_CREATOR": "followers", "PUBLIC_TO_EVERYONE": "public"}
TT_METHOD = ("UPLOAD", "DIRECT_POST")
IG_POST_TYPE = ("post", "story")


LOOPBACK = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
_LABEL = re.compile(r"^(?!-)[a-z0-9_-]{1,63}(?<!-)$")  # "_" for Docker service names


class PublishError(Exception):
    """code: auth | no_key | no_consent | key_elsewhere | unreachable | bad_url | invalid_url | timeout | rate_limited
    | server_error | upload_failed | rejected | schedule_passed | interrupted | unknown.

    unknown means POST /posts may have reached Postiz: the post may exist, so it is never offered as a plain retry."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def host_of(url: str) -> str:
    try:
        return urlparse(url).netloc or url
    except ValueError:
        return url


def message(code: str, base_url: str = "", *, reason: str = "", key_host: str = "") -> str:
    host = host_of(base_url)
    return {
        "auth": "Postiz didn't accept this API key. Copy it again from Postiz.",
        "no_key": "Add your Postiz API key in Settings to publish.",
        "no_consent": "Tick the box in Settings > Publishing to allow uploads to Postiz.",
        "key_elsewhere": f"Your saved key is for {key_host}. Save a key for this address.",
        "unreachable": f"Can't reach Postiz at {host}. Check the address and that Postiz is running.",
        "invalid_url": "That isn't a web address. Example: https://postiz.example.com",
        "bad_url": f"No Postiz API answered at {host}. Check the address.",
        "timeout": f"Postiz at {host} took too long to answer. Try again in a minute.",
        "rate_limited": "Postiz post limit reached. Try again later.",
        "server_error": "Postiz had a problem answering. Try again in a minute.",
        "upload_failed": "The video couldn't be uploaded to Postiz. Check your connection, then Retry.",
        "rejected": f"Postiz rejected the post: {reason or 'no reason given'}",
        "schedule_passed": "The scheduled time passed before Clipper could send it. Pick a new time.",
        "interrupted": "Clipper closed before this finished. Check Postiz before retrying.",
        "unknown": "Clipper couldn't confirm this post. Check Postiz before posting again.",
    }[code]


def _err(code: str, base_url: str = "", **kw) -> PublishError:
    return PublishError(code, message(code, base_url, **kw))


# ---------- addresses and the key
def valid_address(url: str) -> bool:
    """An http(s) URL with a real host name or IP: no spaces, no %-escapes in the host, a readable port."""
    if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
        return False
    try:
        u = urlparse(url)
        _ = u.port  # raises ValueError for a bad port
    except ValueError:
        return False
    host = u.hostname or ""
    if u.scheme not in ("http", "https") or not host or "%" in u.netloc:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return all(_LABEL.match(label) for label in host.rstrip(".").split("."))


def is_loopback(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        if host in LOOPBACK:
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False
    except ValueError:
        return False


def normalize_self_url(raw: str) -> str:
    """Keep scheme, host and port, drop any path, then append the public API path. Raises PublishError(invalid_url)."""
    raw = (raw or "").strip() if isinstance(raw, str) else ""
    if raw and "://" not in raw:
        raw = "http://" + raw
    if not valid_address(raw):
        raise _err("invalid_url")
    u = urlparse(raw)
    return f"{u.scheme.lower()}://{u.netloc.lower()}{API_PATH}"


def effective_url(pub: dict | None = None) -> str:
    """The API base URL the saved settings point to. Raises PublishError(invalid_url) for a bad self-hosted address."""
    pub = pub or config.get_settings()["publish"]
    return CLOUD_URL if pub.get("mode") == "cloud" else normalize_self_url(pub.get("base_url") or "")


def _same(a: str, b: str) -> bool:
    def norm(x: str) -> str:
        try:
            u = urlparse(x.strip())
        except ValueError:
            return x.strip()
        return f"{u.scheme.lower()}://{u.netloc.lower()}{u.path.rstrip('/')}"

    return norm(a) == norm(b)


def _stored() -> dict | None:
    raw = config.get_api_key(KEY_NAME)
    if not raw:
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        return None
    return v if isinstance(v, dict) and v.get("key") and v.get("base_url") else None


def save_key(key: str, base_url: str) -> None:
    config.set_api_key(json.dumps({"base_url": base_url, "key": key}), KEY_NAME)


def delete_key() -> None:
    config.delete_api_key(KEY_NAME)


def key_status() -> dict:
    """{saved, base_url}: the address is not secret, the key is never returned."""
    s = _stored()
    return {"saved": bool(s), "base_url": s["base_url"] if s else None}


def key_for(base_url: str) -> str | None:
    """The stored key, only when it was saved for this exact address."""
    s = _stored()
    return s["key"] if s and _same(s["base_url"], base_url) else None


def key_problem(base_url: str) -> PublishError | None:
    """Why the stored key can't be used for this address, or None."""
    s = _stored()
    if not s:
        return _err("no_key", base_url)
    if not _same(s["base_url"], base_url):
        return _err("key_elsewhere", base_url, key_host=host_of(s["base_url"]))
    return None


def readiness(pub: dict | None = None) -> tuple[str, PublishError | None]:
    """(the API base URL, why publishing can't start yet or None)."""
    pub = pub or config.get_settings()["publish"]
    try:
        base = effective_url(pub)
    except PublishError as e:
        return "", e
    problem = key_problem(base)
    if problem is None and not pub.get("consented"):
        problem = _err("no_consent", base)
    return base, problem


def ready(pub: dict | None = None) -> bool:
    return readiness(pub)[1] is None


# ---------- HTTP
class Client:
    def __init__(self, base_url: str, key: str | None):
        if not valid_address(base_url):
            raise _err("invalid_url")
        if not key:
            raise key_problem(base_url) or _err("no_key", base_url)
        self.base, self.key = base_url.rstrip("/"), key
        self.trust_env = not is_loopback(base_url)  # a system proxy must never see the key of a Postiz on this computer

    def _send(self, method: str, path: str, timeout: float, **kw) -> httpx.Response:
        fn = httpx.post if method == "POST" else httpx.get
        return fn(f"{self.base}{path}", headers={"Authorization": self.key}, timeout=timeout,  # Postiz takes the bare key
                  trust_env=self.trust_env, **kw)

    def _call(self, method: str, path: str, *, timeout: float = TIMEOUT_S, transport_code: str | None = None, **kw) -> httpx.Response:
        try:
            r = self._send(method, path, timeout, **kw)
        except (httpx.UnsupportedProtocol, httpx.InvalidURL) as e:
            raise _err("invalid_url") from e
        except httpx.TimeoutException as e:
            raise _err(transport_code or "timeout", self.base) from e
        except httpx.HTTPError as e:
            raise _err("unreachable" if isinstance(e, httpx.ConnectError) or not transport_code else transport_code, self.base) from e
        if r.status_code in (401, 403):
            raise _err("auth", self.base)
        if r.status_code == 429:
            raise _err("rate_limited", self.base)
        if r.status_code == 404:
            raise _err("bad_url", self.base)
        if r.status_code >= 500:
            raise _err("server_error", self.base)
        return r

    def _json(self, r: httpx.Response) -> object:
        try:
            return r.json()
        except ValueError as e:  # an HTML page: something other than the Postiz API is at this address
            raise _err("bad_url", self.base) from e

    def channels(self) -> list[dict]:
        r = self._call("GET", "/integrations")
        if r.is_error:
            raise _err("server_error", self.base)
        rows = self._json(r)
        if not isinstance(rows, list):
            raise _err("bad_url", self.base)
        out = []
        for c in rows:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            provider = str(c.get("identifier") or c.get("providerIdentifier") or "")
            out.append({
                "id": str(c["id"]), "provider": provider, "name": str(c.get("name") or c.get("profile") or provider),
                "profile": c.get("profile"), "disabled": bool(c.get("disabled")), "supported": provider in PLATFORM,
            })
        return out

    def upload(self, path: Path) -> dict:
        """POST /upload once, then wait until the media is ready. Returns {id, path}."""
        with path.open("rb") as fh:
            r = self._call("POST", "/upload", timeout=UPLOAD_TIMEOUT_S, transport_code="upload_failed",
                           files={"file": (path.name, fh, "video/mp4")})
        if r.is_error:
            raise _err("upload_failed", self.base)
        m = self._json(r)
        if not isinstance(m, dict) or not m.get("id") or not m.get("path"):
            raise _err("upload_failed", self.base)
        deadline = time.monotonic() + READY_TIMEOUT_S
        while m.get("status", "ready") != "ready":
            if m.get("status") == "failed":
                raise _err("upload_failed", self.base)
            if time.monotonic() > deadline:
                raise _err("timeout", self.base)
            time.sleep(POLL_S)
            r = self._call("GET", f"/media/{m['id']}/status", transport_code="upload_failed")
            if r.is_error:
                raise _err("upload_failed", self.base)
            st = self._json(r)
            if not isinstance(st, dict):
                raise _err("upload_failed", self.base)
            m = {**m, **{k: v for k, v in st.items() if v is not None}}
        return {"id": str(m["id"]), "path": str(m["path"])}

    def create_post(self, payload: dict) -> list[dict] | None:
        """POST /posts. A 4xx (incl. 401, 404, 429) means Postiz refused the whole request: nothing was posted. Anything
        else that goes wrong once the request may have left (timeout, dropped connection, 5xx, an unreadable 2xx)
        raises PublishError('unknown'). Returns the created posts, or None for a 2xx whose body isn't a list."""
        try:
            r = self._send("POST", "/posts", POST_TIMEOUT_S, json=payload)
        except (httpx.UnsupportedProtocol, httpx.InvalidURL) as e:
            raise _err("invalid_url") from e
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:  # never connected: the request did not leave
            raise _err("unreachable", self.base) from e
        except Exception as e:  # sent, maybe received
            raise _err("unknown") from e
        if r.status_code >= 500 or r.status_code < 200 or 300 <= r.status_code < 400:
            raise _err("unknown")
        if r.status_code == 408:  # a proxy timing out after forwarding: the post may exist
            raise _err("unknown")
        if r.status_code in (401, 403):
            raise _err("auth", self.base)
        if r.status_code == 429:
            raise _err("rate_limited", self.base)
        if r.status_code == 404:
            raise _err("bad_url", self.base)
        if r.is_error:
            raise _err("rejected", self.base, reason=_detail(r))
        try:
            out = r.json()
        except ValueError:
            return None
        return [x for x in out if isinstance(x, dict)] if isinstance(out, list) else None


def test(base_url: str) -> dict:
    """{ok, channels, error}. The key is used only if it was saved for this address."""
    try:
        if not valid_address(base_url):
            raise _err("invalid_url")
        return {"ok": True, "channels": Client(base_url, key_for(base_url)).channels(), "error": None}
    except PublishError as e:
        return {"ok": False, "channels": [], "error": {"code": e.code, "message": str(e)}}


# ---------- payload
def to_utc(at: str, now: datetime | None = None) -> str:
    """An ISO time with an offset (the UI sends UTC) -> UTC ISO with Z. ValueError if unreadable or under 5 minutes ahead."""
    t = datetime.fromisoformat(at.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("The time needs a time zone.")
    t = t.astimezone(timezone.utc)
    if t < (now or datetime.now(timezone.utc)) + MIN_SCHEDULE_AHEAD - timedelta(seconds=60):  # a minute's grace for the dialog
        raise ValueError("Pick a time at least 5 minutes from now.")
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def channel_settings(provider: str, texts: dict, opts: dict) -> tuple[dict, str, str]:
    """(Postiz settings incl. __type, post text, visibility shown on the chip) for one channel."""
    platform = PLATFORM[provider]
    if platform == "youtube":
        yt = opts.get("youtube", {})
        vis = yt.get("visibility", "private")
        s = {"__type": "youtube", "title": texts.get("youtube", {}).get("title", ""), "type": vis,
             "selfDeclaredMadeForKids": "yes" if yt.get("made_for_kids") else "no"}
        return s, texts.get("youtube", {}).get("description", ""), vis
    caption = texts.get(platform, {}).get("caption", "")
    if platform == "tiktok":
        tt = opts.get("tiktok", {})
        privacy = tt.get("privacy", "SELF_ONLY")
        s = {"__type": "tiktok", "privacy_level": privacy, "duet": "no", "stitch": "no", "comment": "yes", "autoAddMusic": "no",
             "brand_content_toggle": False, "brand_organic_toggle": False, "content_posting_method": tt.get("method", "UPLOAD")}
        return s, caption, TT_PRIVACY.get(privacy, privacy)
    if platform == "instagram":
        post_type = opts.get("instagram", {}).get("post_type", "post")
        return {"__type": provider, "post_type": post_type}, caption, "story" if post_type == "story" else "public"
    return {"__type": "facebook", "post_type": "post"}, caption, "public"


LOCAL_MEDIA_ID = "clipper-local"


def local_media_path(base_url: str, media_path: str) -> str | None:
    """For a Postiz on this computer with local storage, the part of an upload URL after /uploads.

    Postiz refuses to fetch private addresses ("Blocked IP"), so a YouTube post given its own
    http://localhost:4007/uploads/... URL fails. Given only the path after /uploads (and an id that is not the real
    media id, which would make Postiz swap the full URL back in), Postiz reads the file from its own disk. This relies
    on Postiz internals (checked against the 2026-12-18 image), so it is used only where it is needed."""
    if not is_loopback(base_url) or not is_loopback(media_path):
        return None
    path = urlparse(media_path).path
    i = path.find("/uploads/")
    return path[i + len("/uploads"):] if i != -1 else None


def build_payload(rows: list[dict], media: dict, when_type: str, scheduled_at: str | None, base_url: str = "") -> dict:
    image = [{"id": media["id"], "path": media["path"]}]
    local = local_media_path(base_url, media["path"])
    local_image = [{"id": LOCAL_MEDIA_ID, "path": local}] if local else image

    def image_for(r: dict) -> list[dict]:
        return local_image if PLATFORM.get(r["provider"]) == "youtube" else image

    return {
        "type": "schedule" if when_type == "schedule" else "now",
        "date": scheduled_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),  # required, ignored for now
        "shortLink": False,
        "tags": [],
        "posts": [
            {"integration": {"id": r["channel_id"]}, "value": [{"content": r["content"] or "", "image": image_for(r)}],
             "settings": json.loads(r["settings"] or "{}")}
            for r in rows
        ],
    }


# ---------- rows and the job
class Busy(Exception):
    """A channel of this clip is already being sent."""


SENDING_ELSEWHERE = ("SELECT 1 FROM publishes p2 WHERE p2.candidate_id=? AND p2.channel_id=? AND p2.status='sending'")


def create_batch(candidate_id: str, render_id: str, channels: list[dict], texts: dict, opts: dict,
                 when_type: str, scheduled_at: str | None, base_url: str) -> tuple[str, list[str]]:
    """Insert one 'sending' row per channel in a single transaction. Raises Busy when any of these channels already has
    a row being sent for this clip, so two quick clicks never make two posts."""
    batch, ids = db.new_id(), []
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")  # the check and the inserts see the same table
        for ch in channels:
            if conn.execute(SENDING_ELSEWHERE, (candidate_id, ch["id"])).fetchone():
                conn.rollback()
                raise Busy(ch["id"])
        project = conn.execute("SELECT project_id FROM candidates WHERE id=?", (candidate_id,)).fetchone()
        for ch in channels:
            s, content, vis = channel_settings(ch["provider"], texts, opts)
            pid = db.new_id()
            conn.execute(
                "INSERT INTO publishes(id,candidate_id,project_id,render_id,batch_id,base_url,channel_id,channel_name,provider,"
                "status,phase,when_type,scheduled_at,visibility,content,settings,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, candidate_id, project[0] if project else None, render_id, batch, base_url, ch["id"], ch["name"],
                 ch["provider"], "sending", "queued", when_type, scheduled_at, vis, content, json.dumps(s, ensure_ascii=False), db.now()),
            )
            ids.append(pid)
        conn.commit()
    finally:
        conn.close()
    return batch, ids


def requeue(pub_id: str, *, post_again: bool, base_url: str) -> str | None:
    """Move one row back to 'sending' in a new batch, atomically. A failed row is retried; an unknown row only when the
    user confirmed posting again. Returns the new batch id, or None when the row was not in that state any more (a
    second click) or the channel is already being sent."""
    batch = db.new_id()
    allowed = ("unknown",) if post_again else ("failed",)
    conn = db.connect()
    try:
        cur = conn.execute(
            f"UPDATE publishes SET status='sending', phase='queued', error=NULL, post_id=NULL, batch_id=?, base_url=?, "
            f"finished_at=NULL, created_at=? WHERE id=? AND status IN ({','.join('?' * len(allowed))}) "
            f"AND NOT EXISTS (SELECT 1 FROM publishes p2 WHERE p2.candidate_id=publishes.candidate_id "
            f"AND p2.channel_id=publishes.channel_id AND p2.status='sending')",
            (batch, base_url, db.now(), pub_id, *allowed),
        )
        conn.commit()
        return batch if cur.rowcount == 1 else None
    finally:
        conn.close()


def _set(row_id: str, status: str, code: str | None = None, msg: str | None = None, **extra) -> None:
    """Update one row; only a row still 'sending' changes, so a finished row is never overwritten."""
    fields = {"status": status, "error": json.dumps({"code": code, "message": msg}) if code else None, "finished_at": db.now(), **extra}
    cols = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE publishes SET {cols} WHERE id=? AND status='sending'", (*fields.values(), row_id))


def _fail(rows: list[dict], code: str, msg: str) -> None:
    for r in rows:
        _set(r["id"], "failed", code, msg)


def _unknown(rows: list[dict]) -> None:
    for r in rows:
        _set(r["id"], "unknown", "unknown", message("unknown"))


def _integration_id(x: dict) -> str | None:
    v = x.get("integration")
    if isinstance(v, dict):
        v = v.get("id")
    return str(v) if isinstance(v, (str, int)) and str(v) else None


def _schedule_passed(at: str | None) -> bool:
    try:
        t = datetime.fromisoformat((at or "").replace("Z", "+00:00"))
    except ValueError:
        return True
    return t.tzinfo is None or t <= datetime.now(timezone.utc)


def _record_created(rows: list[dict], created: list[dict] | None, pid: str | None) -> None:
    """After Postiz accepted the request: each row on its own, so one bad write never touches the others."""
    by_channel = {cid: x for x in created or [] if (cid := _integration_id(x))}
    for row in rows:
        try:
            got = by_channel.get(row["channel_id"])
            if got is None and created and len(created) == len(rows) == 1:
                got = created[0]
            if got is None:  # Postiz answered 2xx but didn't say which post is this channel's: it may exist
                _set(row["id"], "unknown", "unknown", message("unknown"))
                continue
            settings = json.loads(row["settings"] or "{}")
            if row["when_type"] == "schedule":
                st = "scheduled"
            elif settings.get("content_posting_method") == "UPLOAD":
                st = "inbox"
            else:
                st = "posted"
            _set(row["id"], st, post_id=str(got.get("postId") or got.get("id") or "") or None, phase="done")
        except Exception as e:  # noqa: BLE001 - log and go on with the next channel
            try:
                db.log(pid, f"could not record the Postiz result for {row['channel_id']}: {type(e).__name__}: {e}", "error")
            except Exception:  # noqa: BLE001
                pass


def run_batch(batch_id: str) -> None:
    """Background job: upload the render once, then one post for every channel of the batch."""
    rows = db.query("SELECT * FROM publishes WHERE batch_id=? AND status='sending' ORDER BY rowid", (batch_id,))
    if not rows:
        return
    pid = rows[0].get("project_id")
    base = rows[0].get("base_url") or ""
    posting = False
    try:
        if not base:
            raise _err("invalid_url")
        client = Client(base, key_for(base))
        r = db.one("SELECT * FROM renders WHERE id=?", (rows[0]["render_id"],))
        if not r or r["status"] != "done" or not r["path"] or not Path(r["path"]).is_file():
            raise _err("upload_failed", base)
        media = client.upload(Path(r["path"]))
        if rows[0]["when_type"] == "schedule" and _schedule_passed(rows[0]["scheduled_at"]):
            raise _err("schedule_passed")
        payload = build_payload(rows, media, rows[0]["when_type"], rows[0]["scheduled_at"], base)
        # From here on the post may exist even if we never hear back: mark it, so a crash reads as unknown.
        claimed = db.execute(
            "UPDATE publishes SET phase='posting' WHERE batch_id=? AND status='sending' AND phase='queued'", (batch_id,))
        if claimed != len(rows):
            # Another Clipper start (or anything else) changed these rows under us: never post blind.
            db.log(pid, "publish stopped: its rows changed while sending; nothing was posted", "warn")
            return
        posting = True
        created = client.create_post(payload)
    except PublishError as e:
        if e.code == "unknown":
            _unknown(rows)
            db.log(pid, f"publish not confirmed by Postiz: {e.__cause__ or e}", "error")
        else:
            _fail(rows, e.code, str(e))
            db.log(pid, f"publish failed: {e}", "error")
        return
    except Exception as e:  # never leave rows on "sending"
        if posting:
            _unknown(rows)
        else:
            _fail(rows, "server_error", message("server_error", base))
        db.log(pid, f"publish failed: {type(e).__name__}: {e}", "error")
        return
    _record_created(rows, created, pid)
    try:
        db.log(pid, f"sent clip to {len(rows)} channel(s) through Postiz")
    except Exception:  # noqa: BLE001
        pass


def recover() -> None:
    """Rows still sending after a restart were cut off mid-way. Before POST /posts nothing was posted (failed, retry is
    safe); after it, the post may exist (unknown)."""
    now = db.now()
    db.execute("UPDATE publishes SET status='unknown', error=?, finished_at=? WHERE status='sending' AND phase='posting'",
               (json.dumps({"code": "unknown", "message": message("unknown")}), now))
    db.execute("UPDATE publishes SET status='failed', error=?, finished_at=? WHERE status='sending'",
               (json.dumps({"code": "interrupted", "message": message("interrupted")}), now))


def latest_per_channel(candidate_id: str) -> list[dict]:
    seen, out = set(), []
    for r in db.query("SELECT * FROM publishes WHERE candidate_id=? ORDER BY created_at DESC, rowid DESC", (candidate_id,)):
        if r["channel_id"] in seen:
            continue
        seen.add(r["channel_id"])
        out.append({
            "id": r["id"], "channel_id": r["channel_id"], "channel_name": r["channel_name"], "provider": r["provider"],
            "status": r["status"], "visibility": r["visibility"], "scheduled_at": r["scheduled_at"],
            "error": json.loads(r["error"]) if r["error"] else None, "created_at": r["created_at"],
            "finished_at": r["finished_at"],
        })
    return out
