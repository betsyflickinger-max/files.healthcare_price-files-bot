"""Daily check: is an insurer listing a newer month than our catalog? (Nov 29, 2026)"""
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import catalog  # noqa: E402
import find_links  # noqa: E402


class R:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def listing(monkeypatch, by_url):
    monkeypatch.setattr(catalog.requests, "get", lambda u, **kw: R(by_url[u]))


def test_uhc_newest_month_needs_more_than_a_stray_name(monkeypatch):
    blobs = [dict(name=f"2026-11-01_E{i}_index.json") for i in range(40)] + [dict(name="2026-12-01_ONE_index.json"),
             dict(name="Oxford_evidence.pdf"), dict(name="2026-12-01_x_in-network-rates.json.gz")]
    listing(monkeypatch, {catalog.INSURERS["uhc"]["blobs"]: dict(blobs=blobs)})
    assert catalog.listed_month("uhc") == "2026-11"
    blobs += [dict(name=f"2026-12-01_F{i}_index.json") for i in range(6)]
    assert catalog.listed_month("uhc") == "2026-12"


def test_hcsc_aetna_cigna(monkeypatch):
    c = catalog.INSURERS
    listing(monkeypatch, {
        c["hcsc"]["filelist"]: [dict(url=f"https://x/2026-11_{i}_index.json") for i in range(9)],
        c["aetna"]["metas"][0]: dict(files=[dict(fileSchema="IN_NETWORK_RATES", lastUpdatedOn="2026-12-05")] * 7),
        c["aetna"]["metas"][1]: dict(files=[dict(fileSchema="ALLOWED_AMOUNTS", lastUpdatedOn="2027-01-05")] * 7),
        c["cigna"]["latest"]: dict(mrfs=[dict(kind="TOC", files=[dict(last_updated_on="2026-11-01", file_name="x.zip")])]),
    })
    assert catalog.listed_month("hcsc") == "2026-11"
    assert catalog.listed_month("aetna") == "2026-12"
    assert catalog.listed_month("cigna") == "2026-11"


def run_behind(monkeypatch, tmp_path, last, now):
    out = tmp_path / "o"
    (out / "bot/catalog/uhc").mkdir(parents=True)
    if last is not None:
        (out / "bot/catalog/uhc/latest.json").write_text(json.dumps(last))
    gh = tmp_path / "gh.txt"
    gh.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    if isinstance(now, Exception):
        def boom(i): raise now
        monkeypatch.setattr(catalog, "listed_month", boom)
    else:
        monkeypatch.setattr(catalog, "listed_month", lambda i: now)
    a = type("A", (), dict(insurer="uhc", out=str(out)))()
    return catalog.behind_cmd(a), gh.read_text()


def test_behind(monkeypatch, tmp_path):
    assert run_behind(monkeypatch, tmp_path / "1", dict(month="2026-10"), "2026-11") == (True, "build=1\n")
    assert run_behind(monkeypatch, tmp_path / "2", dict(month="2026-11"), "2026-11") == (False, "build=\n")
    assert run_behind(monkeypatch, tmp_path / "3", None, "2026-11")[0] is True          # never built
    # names say December but the file's own date said November: `listed` stops a rebuild every day
    assert run_behind(monkeypatch, tmp_path / "4", dict(month="2026-11", listed="2026-12"), "2026-12")[0] is False
    # an empty or unreadable listing (UnitedHealthcare, Nov 2) is not a reason to rebuild, and not a crash
    assert run_behind(monkeypatch, tmp_path / "5", dict(month="2026-10"), "")[0] is False
    assert run_behind(monkeypatch, tmp_path / "6", dict(month="2026-10"), ValueError("x"))[0] is False


def test_dated_link_pattern_tries_next_month_first(monkeypatch):
    asked = []

    def headers(u):
        asked.append(u)
        return dict(ok="2026-12-01" in u, http="200", error="")
    monkeypatch.setattr(find_links.check, "headers", headers)
    row = dict(finder="", url_template="https://x.test/{date}/{date}_C2.json.gz", current_url="https://x.test/2026-11-01/2026-11-01_C2.json.gz")
    f = find_links.find(row, date(2026, 11, 27), date(2026, 11, 1))
    assert f["url"].count("2026-12-01") == 2 and f["found"] and "2026-12-01" in f["how"]
    monkeypatch.setattr(find_links.check, "headers", lambda u: dict(ok=False, http="404", error="HTTP 404"))
    f = find_links.find(row, date(2026, 11, 27), date(2026, 11, 1))
    assert f["url"] == row["current_url"] and f["how"] == "no new file yet"
