"""Offline regression checks for shared inventories and scoped repairs."""
import csv
import io
import json
import sys
from datetime import datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "insurers"))
import area_inventory as area
import census_report as report
import report_cards as cards

BASE = dict(header={"reporting_entity_name": "Example"}, source_file="example.json",
            census_version=2, rows=9, dollar_rows=6, zero_dollar_rows=3, roster_rows=5,
            roster_listed_no_prices=2, prices_already_past_end_date=3,
            rows_with_value={"setting": 9}, distinct_approx={"npis": 5},
            contract_ends_by_month=[{"month": "2025-01", "prices": 3}])
OLD = dict(BASE, shared_read={"areas": ["tx", "c2"]})


def test_area_view():
    a = area.regional(BASE, "full", 0, 1, 1, 1, ["dfw", "tx"])
    assert area.view(a, "data_full") == "regional_totals"
    assert area.view(a, "data_tx") == "unverified"
    assert a["shared_read"]["combined"] == BASE
    assert a["rows"] == 0 and "zero_dollar_rows" not in a and "distinct_approx" not in a
    assert area.view(OLD, "data_tx") == "shared_only"
    assert area.view({}, "data_tx") == "unverified"


def test_census_csv(tmp_path, monkeypatch):
    items = [OLD, area.regional(BASE, "tx", 0, 1, 1, 1, ["tx", "c2"]), BASE, {}]
    monkeypatch.setattr(report, "load", lambda: [dict(x, scope="data_tx") for x in items])
    monkeypatch.setattr(report, "OUT", tmp_path)
    monkeypatch.setattr(report, "MONTH", "2026-12")
    report.main()
    with (tmp_path / "2026-12.csv").open() as f:
        rows = {r["inventory_scope"]: r for r in csv.DictReader(f)}
    assert all(None not in r for r in rows.values())
    assert rows["shared_only"]["rows"] == "" and rows["shared_only"]["combined_rows"] == "9"
    assert rows["regional_totals"]["rows"] == "0" and rows["regional_totals"]["npis"] == ""
    assert rows["unverified"]["rows"] == ""
    assert rows["regional"]["setting_filled"] == "100.0%"
    assert "9 recorded regional rows" in (tmp_path / "2026-12.md").read_text()


def test_cards_denominators(tmp_path, monkeypatch):
    class Fake:
        def get_paginator(self, name):
            return self

        def paginate(self, **kwargs):
            return [{"Contents": [{"Key": "data_tx/"+k+".json"} for k in recs]}]

        def get_object(self, Key, **kwargs):
            b = ("table,insurer,slot\na,E,1\nb,E,2\nc,E,3\nd,F,4\n" if Key.endswith(".csv")
                 else json.dumps(recs[Key.split("/")[-1][:-5]]))
            return {"Body": io.BytesIO(b.encode())}

        def put_object(self, Body, **kwargs):
            self.output = json.loads(Body)["cards"]

    recs = dict(a=OLD, b=BASE, c=area.regional(BASE, "tx", 300, 5, 3, 4), d=OLD)
    client = Fake()
    (tmp_path/"networks.csv").write_text("slot,enabled\n")
    for k, v in dict(s3c=lambda: client, OUT=tmp_path, HERE=tmp_path, MONTH="2026-12",
                     SCOPES={"tx": ("", "data_tx")}).items():
        monkeypatch.setattr(cards, k, v)
    cards.main()
    e, f = client.output
    assert e["price_rows"] == 309 and e["files_withheld"] == 1
    assert e["pct_prices_with_end_date"] == e["pct_zero_dollar_prices"] == 33.3
    assert e["pct_providers_listed_with_no_prices"] == 50.0
    assert f["price_rows"] is None and f["pct_zero_dollar_prices"] is None


def test_repair_guardrails(monkeypatch):
    pytest.importorskip("thrift")
    import repair_dec_c2 as repair
    tab = repair.TABLES[0]

    class Store:
        def __init__(self):
            self.data = {repair.MANIFEST: ("table,status,rows,network_label,file_last_updated_on,insurer,slot\n"
                                          + tab+",processed,2,N,2026-12-01,E,1\n").encode()}
            for sub, counts in (("rates", [1, 1]), ("membership", [2, 0])):
                buf = io.BytesIO()
                pq.write_table(pa.table({"npi": ["a","b"], "priced_rows": counts}), buf)
                self.data[f"data/c2/{sub}/{tab}.parquet"] = buf.getvalue()

        def head_object(self, Key, **kwargs):
            if Key not in self.data:
                error = KeyError()
                error.response = {"Error": {"Code": "404"}}
                raise error
            return dict(ContentLength=len(self.data[Key]), ETag="v", LastModified=datetime(2026, 12, 1))

        def get_object(self, Key, Range=None, **kwargs):
            b = self.data[Key]
            if Range:
                i, j = map(int, Range[6:].split("-"))
                b = b[i:j+1]
            return {"Body": io.BytesIO(b), "ContentLength": len(b)}

        def put_object(self, Key, Body, IfNoneMatch, **kwargs):
            assert IfNoneMatch == "*" and Key not in self.data and Key.endswith(".json")
            self.data[Key] = Body

    s = Store()
    with pytest.raises(ValueError):
        repair.rebuild(s, "bucket", "another_table", True)
    assert repair.rebuild(s, "bucket", tab)["record"]["roster_listed_no_prices"] == 1
    assert len(s.data) == 3
    original = s.data[repair.MANIFEST]
    s.data[repair.MANIFEST] = original.replace(b",2,", b",3,")
    with pytest.raises(ValueError):
        repair.rebuild(s, "bucket", tab, True)
    assert len(s.data) == 3
    s.data[repair.MANIFEST] = original
    assert repair.rebuild(s, "bucket", tab, True)["status"] == "created and verified"
    assert repair.rebuild(s, "bucket", tab, True)["status"] == "already present"

    class Backblaze(Store):
        meta = type("Meta", (), {"endpoint_url": "https://s3.example.backblazeb2.com"})

        def put_object(self, Key, Body, **kwargs):
            assert Key not in self.data and "IfNoneMatch" not in kwargs
            self.data[Key] = Body

    b = Backblaze()
    monkeypatch.setattr(repair.time, "sleep", lambda _: None)
    assert repair.rebuild(b, "bucket", tab, True)["status"] == "created and verified"
    b = Backblaze()
    dest = f"bot/insurers/census/2026-12/data_c2/{tab}.json"
    monkeypatch.setattr(repair.time, "sleep", lambda _: b.data.update({dest: b"existing"}))
    assert repair.rebuild(b, "bucket", tab, True)["status"] == "already present"
    assert b.data[dest] == b"existing"


def test_split_measures_each_area(tmp_path, monkeypatch):
    for name in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        monkeypatch.setenv(name, "offline")
    import worker

    monkeypatch.setattr(worker, "DATA", tmp_path)
    monkeypatch.setattr(worker, "log", lambda *args: None)
    (tmp_path / "census").mkdir()
    (tmp_path / "census" / "example.json").write_text(json.dumps(BASE))
    rates, members = tmp_path / "a.parquet", tmp_path / "b.parquet"
    pq.write_table(pa.table({"npi": ["1"]*3 + ["2"]*6}), rates)
    pq.write_table(pa.table({"npi": ["1","2","3"], "priced_rows": [3,6,0]}), members)
    jobs = []
    for scope, npis in (("tx", ["1","3"]), ("c2", ["3"])):
        path = tmp_path / (scope+".parquet")
        pq.write_table(pa.table({"npi": npis}), path)
        jobs.append((dict(scope=scope, id=scope, slot="test", url="example"), path, f"data/{scope}/"))

    seen = {}

    def capture(j, out, new, res, rates, memb, extra, cf, t0):
        seen[j["scope"]] = json.loads(cf.read_text())
        return dict(ok=True)

    monkeypatch.setattr(worker, "publish", capture)
    result = worker.split_publish(jobs, "example", {}, rates, members, 0)
    assert all(v["ok"] for v in result.values())
    assert seen["tx"]["rows"] == 3 and seen["c2"]["rows"] == 0
    assert seen["tx"]["roster_rows"] == 2 and seen["c2"]["roster_rows"] == 1
    assert seen["c2"]["roster_listed_no_prices"] == 1
    assert seen["tx"]["shared_read"]["combined"] == BASE
