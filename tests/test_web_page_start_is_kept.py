"""Dec 16, 2026: when a host sends a web page instead of a price file, the start of that page is kept in the error and
the machine log (Regence sent 11 such pages and South Carolina 3; nothing said what they were)."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers" / "pipeline"))
import common

URL = "https://x.test/mrf/current/2027-01-01_WPPO_in-network-rates.json.gz"


class R:
    def __init__(self, code, ct, body=b""):
        self.status_code, self.headers, self.body = code, {"Content-Type": ct}, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n=None):
        yield self.body

    def raise_for_status(self):
        pass

    def close(self):
        pass


def serve(monkeypatch, resp):
    import requests
    monkeypatch.setattr(requests, "get", lambda url, **kw: resp)
    try:
        from curl_cffi import requests as creq
        monkeypatch.setattr(creq, "get", lambda url, **kw: resp)
    except ImportError:
        pass


def test_title_of_the_web_page_is_in_the_error_and_the_log(monkeypatch, tmp_path):
    page = b"<html><head><title>Too many   requests</title></head><body>slow down</body></html>"
    serve(monkeypatch, R(200, "text/html; charset=utf-8", page))
    lines = []
    with pytest.raises(RuntimeError) as e:
        common.download(URL, tmp_path / "f.gz", log=lines.append)
    assert 'research: HTTP 200 (web page) says "Too many requests"' in str(e.value)
    assert "browser: HTTP 200 (web page)" in str(e.value)
    assert any('starts: "Too many requests"' in x for x in lines)
    assert not (tmp_path / "f.gz").exists()


def test_page_without_a_title_gives_its_first_words(monkeypatch, tmp_path):
    page = b"<html><body><script>var a=1</script><h1>Access   Denied</h1><p>Reference 18.x</p></body></html>"
    serve(monkeypatch, R(403, "text/html", page))
    with pytest.raises(RuntimeError) as e:
        common.download(URL, tmp_path / "f.gz", log=lambda *_: None)
    assert 'research: HTTP 403 (web page) says "Access Denied Reference 18.x"' in str(e.value)


def test_a_refusal_that_is_not_a_web_page_reads_as_before(monkeypatch, tmp_path):
    serve(monkeypatch, R(403, "application/xml", b"<Error/>"))
    with pytest.raises(RuntimeError) as e:
        common.download(URL, tmp_path / "f.gz", log=lambda *_: None)
    assert "research: HTTP 403;" in str(e.value) and "says" not in str(e.value)


def test_page_says_never_raises():
    class Bad:
        def iter_content(self, n=None):
            raise OSError("gone")
    assert common._page_says(Bad()) == ""
