"""Last month's page is kept when a new month replaces it (site/prev_month.py, Nov 30, 2026)."""
import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "site"))
import prev_month  # noqa: E402

OCT, NOV = "site/every-tx/abilene/tx-2026-10-metros/", "site/every-tx/abilene/tx-2026-11/"
FUNC = '// Abilene\nconst PREFIX = %s;\nexport async function onRequestGet() {}\n'


class S3:
    def __init__(self, fail=False):
        self.put, self.fail = {}, fail

    def upload_file(self, path, B, key, ExtraArgs=None):
        if self.fail: raise RuntimeError("storage down")
        self.put[key] = open(path, "rb").read()

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.put[Key] = Body


def site(tmp_path, t=OCT, h=OCT + "hosp/h-20261107/", page=b"<html>October page</html>"):
    d = tmp_path / "deploy"
    for kind, pre in (("t", t), ("h", h)):
        if pre:
            f = d / "functions/abilene/price-finder/pf" / kind
            f.mkdir(parents=True)
            (f / "[code].js").write_text(FUNC % json.dumps(pre))
    if page is not None:
        (d / "site/abilene/price-finder").mkdir(parents=True)
        (d / "site/abilene/price-finder/index.html").write_bytes(page)
    return str(d)


def test_month_of():
    assert prev_month.month_of(OCT) == "2026-10" and prev_month.month_of(NOV) == "2026-11"
    assert prev_month.month_of("site/every/2026-10-08/") == "2026-10"
    assert prev_month.month_of("site/every-st/ohio/stb4-2026-12/hosp/h/") == "2026-12"
    assert prev_month.month_of("site/every/CURRENT") == "" and prev_month.month_of("") == ""


def test_new_month_saves_the_outgoing_page_and_where_its_prices_load_from(tmp_path):
    s3 = S3()
    assert prev_month.keep_outgoing(s3, "b", "abilene", site(tmp_path), NOV, "Abilene") == "2026-10"
    assert s3.put["site/prev/abilene/price-finder.html"] == b"<html>October page</html>"
    m = json.loads(s3.put["site/prev/abilene/meta.json"])
    assert (m["month"], m["t"], m["h"], m["replaced_by"], m["name"]) == ("2026-10", OCT, OCT + "hosp/h-20261107/", "2026-11", "Abilene")
    assert list(s3.put) == ["site/prev/abilene/price-finder.html", "site/prev/abilene/meta.json"]   # page first, note last; no dated copy


def test_same_month_republish_and_rollback_leave_the_saved_copy_alone(tmp_path):
    s3 = S3()
    assert prev_month.keep_outgoing(s3, "b", "abilene", site(tmp_path / "a", t=NOV), NOV) == ""          # hospital catch-up, layout fix
    assert prev_month.keep_outgoing(s3, "b", "abilene", site(tmp_path / "b", t=NOV), OCT) == ""          # rolled back to October
    assert s3.put == {}


def test_first_publish_has_nothing_to_save(tmp_path):
    s3 = S3()
    assert prev_month.keep_outgoing(s3, "b", "abilene", site(tmp_path / "a", t="", h="", page=None), NOV) == ""
    assert prev_month.keep_outgoing(s3, "b", "abilene", site(tmp_path / "b", page=None), NOV) == ""      # function but no page
    assert s3.put == {}


def test_storage_failure_never_stops_the_publish(tmp_path, capsys):
    assert prev_month.keep_outgoing(S3(fail=True), "b", "abilene", site(tmp_path), NOV) == ""
    assert "NOT saved for abilene" in capsys.readouterr().out


def test_dfw_and_no_hospital_folder(tmp_path):
    p = tmp_path / "old.html"
    p.write_text("dfw november")
    s3 = S3()
    assert prev_month.save(s3, "b", "dfw", str(p), "site/every/2026-11/", "", "site/every/2026-12/", "Dallas–Fort Worth") == "2026-11"
    assert json.loads(s3.put["site/prev/dfw/meta.json"])["h"] == ""
    assert prev_month.save(S3(), "b", "dfw", str(tmp_path / "missing.html"), "site/every/2026-11/", "", "site/every/2026-12/") == ""


def test_more_months_is_a_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("PREV_KEEP_MONTHS", "6")
    pm = importlib.reload(prev_month)
    try:
        s3 = S3()
        pm.keep_outgoing(s3, "b", "abilene", site(tmp_path), NOV)
        assert "site/prev/abilene/2026-10/price-finder.html" in s3.put and "site/prev/abilene/price-finder.html" in s3.put
    finally:
        monkeypatch.delenv("PREV_KEEP_MONTHS")
        importlib.reload(prev_month)


def test_map_and_ratings_are_saved_with_the_page_and_not_changed_by_the_next_publish(tmp_path):
    d = site(tmp_path)
    live = Path(d) / "site/abilene/price-finder"
    (live / "pf/q").mkdir(parents=True)
    (live / "pf/g").mkdir(parents=True)
    (live / "pf/q/quality.txt").write_text("OCT-QUALITY")
    (live / "pf/g/geo.json").write_text("OCT-GEO")
    (live / "basemap.json").write_text("OCT-BASEMAP")
    s3 = S3()
    assert prev_month.keep_outgoing(s3, "b", "abilene", d, NOV, "Abilene") == "2026-10"
    (live / "pf/q/quality.txt").write_text("NOV-QUALITY")      # the publish that follows overwrites them
    (live / "pf/g/geo.json").write_text("NOV-GEO")
    assert s3.put["site/prev/abilene/pf/q/quality.txt"] == b"OCT-QUALITY"
    assert s3.put["site/prev/abilene/pf/g/geo.json"] == b"OCT-GEO"
    assert s3.put["site/prev/abilene/basemap.json"] == b"OCT-BASEMAP"
    m = json.loads(s3.put["site/prev/abilene/meta.json"])
    assert m["side"] == ["basemap.json", "pf/g/geo.json", "pf/q/quality.txt"]
    assert list(s3.put)[-1] == "site/prev/abilene/meta.json"          # the note still comes last


def test_dfw_side_files_are_taken_before_the_quality_file_is_rewritten(tmp_path):
    deploy = tmp_path / "deploy/site/price-finder"
    (deploy / "pf/q").mkdir(parents=True)
    (deploy / "pf/q/quality.txt").write_text("NOV-QUALITY")
    side = prev_month.copy_aside(str(deploy), str(tmp_path / "side"))   # orchestrate.py does this before the re-place
    (deploy / "pf/q/quality.txt").write_text("DEC-QUALITY")             # the rekey writes the new file
    old = tmp_path / "old.html"
    old.write_text("dfw november")
    s3 = S3()
    assert prev_month.save(s3, "b", "dfw", str(old), "site/every/2026-11/", "", "site/every/2026-12/", "Dallas–Fort Worth", side=side) == "2026-11"
    assert s3.put["site/prev/dfw/pf/q/quality.txt"] == b"NOV-QUALITY"
    assert "pf/g/geo.json" not in json.loads(s3.put["site/prev/dfw/meta.json"])["side"]   # absent on DFW: not invented
