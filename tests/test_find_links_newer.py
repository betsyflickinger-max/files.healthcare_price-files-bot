"""Catalog networks find a newer month's file by its dated name when the catalog is behind (Nov 29, 2026)."""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import find_links  # noqa: E402

OCT = "https://x.test/blobs/download/2026-10-01/2026-10-01_Insurer_Core_579_in-network-rates.json.gz"
NOV = OCT.replace("2026-10-01", "2026-11-01")


class R:
    def __init__(self, code, ct="application/octet-stream"):
        self.status_code, self.headers = code, {"Content-Type": ct}

    def close(self):
        pass


def up(monkeypatch, good):
    asked = []
    find_links._NEWER.clear()

    def req(method, url, **kw):
        asked.append((method, url))
        return R(206) if url in good else R(409)
    monkeypatch.setattr(find_links.check, "_req", req)
    return asked


def test_finds_next_month(monkeypatch):
    asked = up(monkeypatch, {NOV})
    assert find_links.newer_dated(OCT, date(2026, 11, 29)) == (NOV, date(2026, 11, 1))
    assert asked == [("GET", NOV)]   # a GET, never a HEAD: an archived file still answers HEAD


def test_newest_month_first_and_skips_missing(monkeypatch):
    sep = OCT.replace("2026-10-01", "2026-09-01")
    up(monkeypatch, {OCT})
    assert find_links.newer_dated(sep, date(2026, 11, 29)) == (OCT, date(2026, 10, 1))


def test_nothing_when_current_or_no_newer_file(monkeypatch):
    asked = up(monkeypatch, set())
    assert find_links.newer_dated(NOV, date(2026, 11, 29)) is None and asked == []
    assert find_links.newer_dated(OCT, date(2026, 11, 29)) is None


def test_no_guess_before_the_3rd_mid_month_names_or_undated(monkeypatch):
    asked = up(monkeypatch, {NOV})
    assert find_links.newer_dated(OCT, date(2026, 11, 2)) is None
    assert find_links.newer_dated("https://x.test/2026-09-05/2026-09-05_pl-1s7.json.gz", date(2026, 11, 29)) is None
    assert find_links.newer_dated("https://x.test/2026-10_510_01B0_in-network-rates.json.gz", date(2026, 11, 29)) is None
    assert find_links.newer_dated("", date(2026, 11, 29)) is None
    assert asked == []


def test_web_page_is_not_a_file(monkeypatch):
    find_links._NEWER.clear()
    monkeypatch.setattr(find_links.check, "_req", lambda m, u, **kw: R(200, "text/html; charset=utf-8"))
    assert find_links.newer_dated(OCT, date(2026, 11, 29)) is None


def test_catalog_finder_uses_it(monkeypatch):
    up(monkeypatch, {NOV})
    import types
    cat = types.ModuleType("catalog")
    cat.current_link = lambda ins, net, part: dict(url=OCT, date="2026-10-01", http=200, month="2026-10")
    monkeypatch.setitem(sys.modules, "catalog", cat)
    f = find_links.find(dict(finder="catalog", finder_arg="uhc|Core_579|1", current_url=OCT), date(2026, 11, 29), date(2026, 10, 1))
    assert f["url"] == NOV and f["found"] and "catalog is behind" in f["how"]
    cat.current_link = lambda ins, net, part: dict(url=NOV, date="2026-11-01", http=200, month="2026-11")
    f = find_links.find(dict(finder="catalog", finder_arg="uhc|Core_579|1", current_url=OCT), date(2026, 11, 29), date(2026, 10, 1))
    assert f["url"] == NOV and "from the 2026-11 uhc catalog" in f["how"]
