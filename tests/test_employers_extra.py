"""Employer lists for insurers beyond the five (Dec 16, 2026): which links are read, and what gets saved."""
import csv
import gzip
import io
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
import catalog  # noqa: E402
import employers_extra as ex  # noqa: E402

TOC = json.dumps({
    "reporting_entity_name": "Small Blue", "reporting_entity_type": "health insurance issuer", "last_updated_on": "2026-12-01",
    "version": "1.0.0",
    "reporting_structure": [
        {"reporting_plans": [
            {"plan_name": "ACME PPO", "plan_id_type": "EIN", "plan_id": "12-3456789", "plan_market_type": "group",
             "plan_sponsor_name": "ACME INC", "issuer_name": "Small Blue"},
            {"plan_name": "Silver 1", "plan_id_type": "HIOS", "plan_id": "12345TX0010001", "plan_market_type": "individual"}],
         "in_network_files": [{"description": "PPO", "location": "https://x.test/2026-12-01_small-blue_ppo_in-network-rates.json.gz"}]},
        {"reporting_plans": [
            {"plan_name": "BOLT HMO", "plan_id_type": "EIN", "plan_id": "987654321", "plan_market_type": "group",
             "plan_sponsor_name": "BOLT LLC"}],
         "in_network_files": [{"description": "HMO", "location": "https://x.test/2026-12-01_small-blue_hmo_in-network-rates.json.gz"},
                              {"description": "PPO", "location": "https://x.test/2026-12-01_small-blue_ppo_in-network-rates.json.gz"}]}]}).encode()
RATES = b'{"reporting_entity_name": "Small Blue", "version": "1.0.0", "provider_references": [], "in_network": []}'


class Resp:
    def __init__(self, body):
        self.content, self.raw, self.status_code, self.headers = body[:65536], io.BytesIO(body), 200, {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise catalog.requests.HTTPError(f"{self.status_code} Client Error")


def args(tmp_path, **kw):
    return type("A", (), dict(out=str(tmp_path / "out"), work=str(tmp_path / "work"), max_mb=0, only="", shard="0/1", **kw))()


def test_targets_are_tables_of_contents_outside_the_five_with_safe_slugs():
    ts = ex.targets()
    assert ts and len({t["slug"] for t in ts}) == len(ts) == len({t["url"].split("?")[0] for t in ts})
    assert all(re.fullmatch(r"x_[a-z0-9_]+", t["slug"]) for t in ts)       # usable as a table name in employers.py
    assert not any(ex.FIVE.search(t["name"]) for t in ts)
    toc = {r["url"].strip().split("?")[0] for r in csv.DictReader(open(ROOT / "data" / "insurer_sources.csv")) if r["result"] == "found toc"}
    files = {r["url"].strip().split("?")[0] for r in csv.DictReader(open(ROOT / "data" / "insurer_sources.csv")) if r["result"] == "found file"}
    assert not ({t["url"].split("?")[0] for t in ts} & (files - toc))       # a price file is never read as an index


def test_one_index_saves_the_employer_list_the_join_reads(monkeypatch, tmp_path):
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(catalog.requests, "get", lambda u, **kw: Resp(TOC))
    monkeypatch.setattr(catalog, "STRIP_DATE", True)
    a = args(tmp_path)
    t = dict(slug=ex.slug_of("Small Blue", "https://x.test/toc.json"), name="Small Blue", state="TX", url="https://x.test/toc.json?sig=1", source="t")
    r = ex.one(catalog.Store(a.out), t, a)
    assert r["ok"] and r["month"] == "2026-12" and r["plan_rows"] == 3 and r["ein_rows"] == 2 and r["networks"] == 2, r
    base = Path(a.out) / "bot" / "catalog" / t["slug"]
    assert json.load(open(base / "latest.json"))["month"] == "2026-12"
    rows = list(csv.DictReader(gzip.open(base / "2026-12" / "employers.csv.gz", "rt")))
    assert list(rows[0]) == ["plan_sponsor_name", "plan_id", "plan_id_type", "plan_name", "plan_market_type", "issuer_name", "network_set"]
    sets = {x["network_set"]: x["networks"].split("|") for x in csv.DictReader(gzip.open(base / "2026-12" / "network_sets.csv.gz", "rt"))}
    bolt = next(x for x in rows if x["plan_sponsor_name"] == "BOLT LLC")
    assert sorted(sets[bolt["network_set"]]) == ["small-blue_hmo", "small-blue_ppo"]
    cat = json.load(open(base / "2026-12" / "catalog.json"))
    assert {n["network"] for n in cat["networks"]} == {"small-blue_hmo", "small-blue_ppo"} and "sig=" not in cat["index"]


def test_a_price_file_link_is_not_read(monkeypatch, tmp_path):
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(catalog.requests, "get", lambda u, **kw: Resp(RATES))
    a = args(tmp_path)
    t = dict(slug="x_small_blue_abc123", name="Small Blue", state="TX", url="https://x.test/rates.json", source="t")
    r = ex.one(catalog.Store(a.out), t, a)
    assert not r["ok"] and "price file" in r["error"]
    assert not (Path(a.out) / "bot" / "catalog" / t["slug"]).exists()


def test_gzip_without_a_gz_name_and_a_stale_dated_link(monkeypatch, tmp_path):
    """Regence and Arkansas Blue send gzip under a plain .json name; Moda's October link is gone once December is posted."""
    from datetime import date
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(catalog, "STRIP_DATE", True)
    live = f"https://x.test/mrf/{date.today():%Y-%m}-01_small-blue_index.json"

    def get(u, **kw):
        if u.split("#")[0] == live:
            return Resp(gzip.compress(TOC))
        gone = Resp(b"Not Found")
        gone.status_code = 404
        return gone
    monkeypatch.setattr(catalog.requests, "get", get)
    a = args(tmp_path)
    old = "https://x.test/mrf/2025-01-01_small-blue_index.json"
    t = dict(slug=ex.slug_of("Small Blue", old), name="Small Blue", state="OR", url=old, source="t")
    r = ex.one(catalog.Store(a.out), t, a)
    assert r["ok"] and r["ein_rows"] == 2 and r["index"] == live, r


def test_gzip_that_the_peek_could_not_see(monkeypatch, tmp_path):
    """Regence's host answers the 64 KB peek with an error page, then sends the whole file as gzip under a .json name."""
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(catalog, "STRIP_DATE", True)
    monkeypatch.setattr(catalog.requests, "get",
                        lambda u, **kw: Resp(b"<html>range not supported</html>") if "Range" in (kw.get("headers") or {}) else Resp(gzip.compress(TOC)))
    a = args(tmp_path)
    t = dict(slug="x_regence_abc123", name="Regence", state="OR", url="https://x.test/toc.json", source="t")
    r = ex.one(catalog.Store(a.out), t, a)
    assert r["ok"] and r["ein_rows"] == 2, r


def test_a_sapphire_hub_is_read_as_one_list_of_employer_indexes(monkeypatch, tmp_path):
    """Zenith American, HealthComp, ACS and others sit on Zelis's Sapphire MRF Hub: a page ("portal only") whose own data
    files list one small index per employer. Newest month only; a suppressed index and an older month are left out."""
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(catalog, "STRIP_DATE", True)
    root = "https://tpa.sapphiremrfhub.com/"

    def toc(sponsor, ein, net):
        return json.dumps({"reporting_entity_name": "TPA Inc", "last_updated_on": "2026-12-01", "version": "1.0.0",
                           "reporting_structure": [{"reporting_plans": [{"plan_name": sponsor + " PPO", "plan_id_type": "EIN",
                                                                         "plan_id": ein, "plan_market_type": "group"}],
                                                    "in_network_files": [{"description": net, "location": f"https://f.test/2026-12-01_{net}_in-network-rates.json"}]}]}).encode()
    pages = {
        root + "page-data/index/page-data.json": json.dumps({"staticQueryHashes": ["1", "2"]}).encode(),
        root + "page-data/sq/d/1.json": json.dumps({"data": {"allTocsJson": {"edges": [
            {"node": {"url": root + "tocs/202612/2026-12-01_acme_index.json", "is_suppressed": False}},
            {"node": {"url": root + "tocs/202612/2026-12-01_bolt_index.json", "is_suppressed": False}},
            {"node": {"url": root + "tocs/202612/2026-12-01_hidden_index.json", "is_suppressed": True}},
            {"node": {"url": root + "tocs/202611/2026-11-01_acme_index.json", "is_suppressed": False}}]}}}).encode(),
        root + "page-data/sq/d/2.json": json.dumps({"data": {"allTocsJson": {"edges": []}}}).encode(),
        root + "tocs/202612/2026-12-01_acme_index.json": toc("ACME", "123456789", "net-a"),
        root + "tocs/202612/2026-12-01_bolt_index.json": toc("BOLT", "987654321", "net-b"),
    }
    asked = []

    class Page(Resp):
        def json(self):
            return json.loads(self.content)

    def get(u, **kw):
        asked.append(u)
        if u in pages:
            return Page(pages[u])
        gone = Page(b"{}")
        gone.status_code = 404
        return gone
    monkeypatch.setattr(catalog.requests, "get", get)
    a = args(tmp_path)
    t = dict(slug=ex.slug_of("TPA Inc", root), name="TPA Inc", state="FL", url=root, source="Sapphire MRF Hub", kind="sapphire")
    r = ex.one(catalog.Store(a.out), t, a)
    assert r["error"] == "" and r["ok"]
    assert (r["plan_rows"], r["ein_rows"], r["networks"], r["month"]) == (2, 2, 2, "2026-12")
    assert not any("hidden" in u or "202611" in u for u in asked)
    assert catalog.FILELIST is False and catalog.blob_structures is not ex.hub_structures   # the catalog is left as it was


def test_hubs_on_file_are_targets_and_their_single_indexes_are_not():
    ts = ex.targets()
    hubs = [t for t in ts if t.get("kind") == "sapphire"]
    assert hubs and all(t["url"].endswith(".sapphiremrfhub.com/") for t in hubs)
    assert not any(".sapphiremrfhub.com/tocs/" in t["url"] for t in ts)
    assert len({t["slug"] for t in ts}) == len(ts)


def _hub(monkeypatch, tmp_path, bad_status):
    """A hub with three employer indexes, one of which answers bad_status every time."""
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(catalog, "STRIP_DATE", True)
    monkeypatch.setattr(ex.time, "sleep", lambda s: None)
    root = "https://tpa.sapphiremrfhub.com/"
    names = ["acme", "bolt", "cray"]
    edges = [{"node": {"url": f"{root}tocs/202612/2026-12-01_{n}_index.json", "is_suppressed": False}} for n in names]
    tries = {}

    class Page(Resp):
        def json(self):
            return json.loads(self.content)

    def get(u, **kw):
        tries[u] = tries.get(u, 0) + 1
        if u.endswith("page-data/index/page-data.json"):
            return Page(json.dumps({"staticQueryHashes": ["1"]}).encode())
        if u.endswith("sq/d/1.json"):
            return Page(json.dumps({"data": {"allTocsJson": {"edges": edges}}}).encode())
        if "_cray_" in u:
            bad = Page(b"busy")
            bad.status_code = bad_status
            return bad
        n = u.rsplit("_", 2)[1]
        return Page(json.dumps({"reporting_entity_name": "TPA", "last_updated_on": "2026-12-01", "reporting_structure": [
            {"reporting_plans": [{"plan_name": n, "plan_id_type": "EIN", "plan_id": "123456789", "plan_market_type": "group"}],
             "in_network_files": [{"description": n, "location": f"https://f.test/2026-12-01_{n}_in-network-rates.json"}]}]}).encode())
    monkeypatch.setattr(catalog.requests, "get", get)
    a = args(tmp_path)
    t = dict(slug=ex.slug_of("TPA Inc", root), name="TPA Inc", state="FL", url=root, source="Sapphire MRF Hub", kind="sapphire")
    r = ex.one(catalog.Store(a.out), t, a)
    return r, tries, Path(a.out) / "bot" / "catalog" / t["slug"]


def test_a_hub_that_only_partly_downloads_is_not_saved_and_says_so(monkeypatch, tmp_path):
    """Dec 16, 2026: Allied Benefit's hub gave 239,807 plans in one run and 8,881 in the next, silently."""
    r, tries, saved = _hub(monkeypatch, tmp_path, 503)
    assert not r["ok"] and "1 of 3 employer indexes did not download" in r["error"] and "NOT saved" in r["error"]
    assert max(n for u, n in tries.items() if "_cray_" in u) == 4       # tried four times before giving up
    assert not saved.exists()                                            # nothing saved, so an older full list stays


def test_a_hub_index_that_is_gone_at_the_source_is_counted_and_the_rest_is_saved(monkeypatch, tmp_path):
    r, tries, saved = _hub(monkeypatch, tmp_path, 404)
    assert r["ok"] and r["ein_rows"] == 2 and r["index_files_missing"] == 1 and r["index_files_failed"] == 0
    assert "2 of 3 employer indexes read, 1 gone at the source (404)" == r["note"]
    assert max(n for u, n in tries.items() if "_cray_" in u) == 1       # a 404 is an answer, not retried
    assert (saved / "latest.json").exists()


def test_pick_list_tables_of_contents_are_targets_with_a_slug_that_outlives_the_month():
    got = {x["name"]: x for x in ex.targets() if x["source"] == "pick list"}
    assert "{date}" in got["Highmark (PA)"]["url"] and "{date}" in got["Independence Blue Cross"]["url"]
    assert got["Highmark (PA)"]["slug"] == ex.slug_of("Highmark (PA)", got["Highmark (PA)"]["url"])
    urls = [x["url"] for x in ex.targets()]
    assert not [u for u in urls if "Oklahoma_index" in u or "bcbs-kansas_own-files" in u]
    assert not [u for u in urls if "{" in u and "sapphiremrfhub" in u]  # hub links become one hub target
    assert any(urlparse(u).hostname == "bcbskc.sapphiremrfhub.com" for u in urls)  # the whole host, not a substring


def test_a_pick_list_link_is_filled_in_before_it_is_read(monkeypatch, tmp_path):
    monkeypatch.delenv("R2_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(catalog, "STRIP_DATE", True)
    asked = []

    def get(u, **kw):
        asked.append(u)
        return Resp(TOC)

    monkeypatch.setattr(catalog.requests, "get", get)
    monkeypatch.setattr(ex, "pick_url", lambda loc: loc.replace("{date}", "2026-12-01"))
    t = dict(slug="x_pick_abc123", name="Pick", state="", source="pick list",
             url="https://example.org/toc/{date}_pick_index.json")
    r = ex.one(None, t, type("A", (), dict(work=str(tmp_path), max_mb=0, publish=False))())
    assert r["index"] == "https://example.org/toc/2026-12-01_pick_index.json", r
    assert asked and not [u for u in asked if "{" in u]


def test_a_pick_list_link_with_no_file_this_season_says_so(monkeypatch, tmp_path):
    class Gone:
        status_code, content = 404, b""

    monkeypatch.setattr(catalog.requests, "get", lambda u, **kw: Gone())
    t = dict(slug="x_pick_abc123", name="Pick", state="", source="pick list",
             url="https://example.org/toc/{date}_pick_index.json")
    r = ex.one(None, t, type("A", (), dict(work=str(tmp_path), max_mb=0, publish=False))())
    assert not r["ok"] and "60 days" in r["error"], r


def test_a_dated_pick_list_link_takes_the_newest_day_that_answers_and_follows_a_directory(monkeypatch):
    from datetime import date

    class R:
        def __init__(self, code, content=b"{}"):
            self.status_code, self.content = code, content

    def get(u, **kw):
        if u.endswith("directory.json"):
            return R(200, b'{"TOC_Files": ["https://example.org/toc/real_index.json"]}')
        return R(200 if "2026-12-01" in u else 404)

    monkeypatch.setattr(catalog.requests, "get", get)
    assert ex.pick_url("https://example.org/{date}_x_index.json", date(2026, 12, 16)) == "https://example.org/2026-12-01_x_index.json"
    assert ex.pick_url("https://example.org/{y}/{ym}-01_x_index.json", date(2026, 12, 16)) == "https://example.org/2026/2026-12-01_x_index.json"
    assert ex.pick_url("https://example.org/directory.json", date(2026, 12, 16)) == "https://example.org/toc/real_index.json"


def test_a_watch_list_link_may_be_dated_in_its_folder_and_its_name():
    cap = [x for x in ex.targets() if x["name"] == "Capital Blue Cross"]
    assert len(cap) == 1 and cap[0]["url"].count("{date}") == 2 and cap[0]["source"] == "index_watch_extra"
