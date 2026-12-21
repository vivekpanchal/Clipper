import pytest
import yt_dlp
from fastapi.testclient import TestClient

from clipper import api, config, ingest
from clipper.media import MediaError


def line(domain, name):
    return "\t".join([domain, "TRUE", "/", "TRUE", "1999999999", name, "v"])


SIGNED_IN = "\n".join([line("#HttpOnly_.youtube.com", "LOGIN_INFO"), line(".youtube.com", "SAPISID"),
                       line(".mybank.com", "session"), line(".notyoutube.com", "x")])


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "check_disk", lambda d: None)
    return tmp_path


def fake_ytdlp(monkeypatch, error, cookies_work=False):
    """Record the cookiefile of each attempt; fail unless cookies are given and work."""
    tries = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts
            tries.append(opts.get("cookiefile"))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download):
            if not (cookies_work and self.opts.get("cookiefile")):
                raise yt_dlp.utils.DownloadError(error)
            (config.DATA / "source.mp4").write_bytes(b"x")
            return {"title": "T"}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    return tries


def get(tmp_path):
    return ingest.download("https://youtu.be/x", tmp_path, lambda f: None, lambda: False)


AGE = "ERROR: [youtube] x: Sign in to confirm your age. " + "help " * 100


def test_sign_in_is_used_only_after_youtube_asks(data, monkeypatch):
    ingest.save_cookies(SIGNED_IN)
    tries = fake_ytdlp(monkeypatch, AGE, cookies_work=True)
    assert get(data)[1]["title"] == "T"
    assert tries == [None, str(data / "cookies.txt")]


@pytest.mark.parametrize("saved, error, expected, attempts", [
    (False, AGE, "only gives this video to a signed-in account", 1),
    (True, AGE, "did not accept your saved sign-in", 2),
    (True, "ERROR: Video unavailable", "Download failed: ERROR: Video unavailable", 1),
])
def test_download_errors(data, monkeypatch, saved, error, expected, attempts):
    if saved:
        ingest.save_cookies(SIGNED_IN)
    tries = fake_ytdlp(monkeypatch, error)
    with pytest.raises(MediaError, match=expected):
        get(data)
    assert len(tries) == attempts


def test_cookies_api_keeps_only_youtube_and_never_returns_them(data):
    c = TestClient(api.app, base_url="http://127.0.0.1")
    assert c.get("/api/youtube/cookies").json() == {"saved": False}
    assert c.put("/api/youtube/cookies", json={"text": SIGNED_IN}).json() == {"saved": True}
    stored = (data / "cookies.txt").read_text()
    assert "LOGIN_INFO" in stored and "mybank" not in stored and "notyoutube" not in stored
    jar = yt_dlp.cookies.YoutubeDLCookieJar(str(data / "cookies.txt"))
    jar.load()
    assert {x.name for x in jar} == {"LOGIN_INFO", "SAPISID"}
    assert c.get("/api/youtube/cookies").json() == {"saved": True}
    assert c.delete("/api/youtube/cookies").status_code == 204
    assert not (data / "cookies.txt").exists()


@pytest.mark.parametrize("text, expected", [
    ("[{}]", "No YouTube cookies"),
    (line(".youtube.com", "VISITOR_INFO1_LIVE"), "no YouTube sign-in"),
])
def test_bad_cookie_files_are_rejected_and_keep_the_old_one(data, text, expected):
    ingest.save_cookies(SIGNED_IN)
    r = TestClient(api.app, base_url="http://127.0.0.1").put("/api/youtube/cookies", json={"text": text})
    assert r.status_code == 400 and expected in r.json()["detail"]
    assert "LOGIN_INFO" in (data / "cookies.txt").read_text()
