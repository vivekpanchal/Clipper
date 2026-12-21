import pytest
import yt_dlp

from clipper import config, ingest
from clipper.media import MediaError


@pytest.mark.parametrize("has_cookies", [False, True])
def test_age_restricted_download(tmp_path, monkeypatch, has_cookies):
    seen = {}

    class FakeYDL:
        def __init__(self, opts):
            seen.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download):
            raise yt_dlp.utils.DownloadError("ERROR: [youtube] x: Sign in to confirm your age. " + "help " * 100)

    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "check_disk", lambda d: None)
    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    cookies = tmp_path / "cookies.txt"
    if has_cookies:
        cookies.write_text("# Netscape HTTP Cookie File\n")
    with pytest.raises(MediaError, match="age-restricted") as e:
        ingest.download("https://youtu.be/x", tmp_path, lambda f: None, lambda: False)
    assert str(cookies) in str(e.value)
    assert ("did not work" in str(e.value)) == has_cookies
    assert seen.get("cookiefile") == (str(cookies) if has_cookies else None)
