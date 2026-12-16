"""Dec 16, 2026: CMS's state-exchange zips are saved as served with one table of every insurer network, and the
51-state checklist is built only from what is saved. Unchanged zips are not saved again, a changed one keeps the old
copy, a zip without a Networks file stops the run, and storage that does not answer is never read as "not saved"."""
import csv
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "x")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "directory"))
sys.path.insert(0, str(ROOT / "bot"))
import sbe_puf as m  # noqa: E402
import state_checklist as c  # noqa: E402

NET = "BUSINESS YEAR,STATE CODE,ISSUER ID,SOURCE NAME,VERSION NUMBER,IMPORT DATE,NETWORK ID,NETWORK NAME,NETWORK URL,MARKET COVERAGE,DENTAL PLAN ONLY\n"
PLANS = "STATE CODE,ISSUER NAME,ISSUER ID,NETWORK ID\n"


def state_zip(st, nets, plans="", folder=""):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(f"{folder}{st}Networks05052026.csv", NET + nets)
        z.writestr(f"{folder}{st}Plans05052026.csv", PLANS + plans)
        z.writestr(f"{folder}{st}Rates05052026.csv", "x\n1\n")
    return b.getvalue()


WA = state_zip("WA", "2026,WA,111,SERFF,1,05-05-2026,WAN001,Big Net,https://ins.example/find,Individual,No\n"
                     "2026,WA,111,SERFF,1,05-05-2026,WAN002,Small Net,,Individual,No\n",
               "WA,,111,WAN001\nWA,Acme Health,111,WAN001\nWA,Acme Health,111,WAN002\n")
KY = state_zip("KY", "2026,KY,222,SERFF,1,05-06-2026,KYN001,Blue,https://k.example,SHOP,Yes\n", folder="KentuckySBEPUF2026/")


class S3:
    def __init__(self, fail=None):
        self.o, self.fail = {}, fail

    def get_object(self, Bucket, Key):
        if self.fail:
            raise ClientError({"Error": {"Code": self.fail}}, "GetObject")
        if Key not in self.o:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.o[Key])}

    def put_object(self, Bucket, Key, Body, **kw):
        self.o[Key] = Body if isinstance(Body, bytes) else Body.encode()

    def get_paginator(self, name):
        s = self

        class P:
            def paginate(self, Bucket, Prefix):
                return [{"Contents": [{"Key": k} for k in s.o if k.startswith(Prefix)]}]
        return P()


def test_links_takes_the_years_state_zips_and_skips_the_dictionary_and_other_years():
    page = ('<a href="/files/zip/sbe-puf-files-2026.zip">2026-SBE-QHP-PUF-DataDictionary (ZIP)</a>'
            '<a href="/files/zip/washingtonsbepuf2026.zip"><span>Washington-SBE-QHP-PUF (ZIP)</span></a>'
            '<a href="/files/zip/washingtonsbepuf2026.zip">again</a><a href="/files/zip/washingtonsbepuf2025.zip">old</a>')
    assert m.links(page, "2026") == [("Washington-SBE-QHP-PUF (ZIP)", "https://www.cms.gov/files/zip/washingtonsbepuf2026.zip")]


def test_saves_each_zip_as_served_and_one_table_with_names_plan_counts_and_source():
    s3 = S3()
    note = m.save(s3, "b", "2026", [("Washington", "https://cms/wa2026.zip", WA), ("Kentucky", "https://cms/ky2026.zip", KY)], "2026-12-16")
    assert note["rows"] == 3 and note["states"] == ["KY", "WA"]
    f = {x["label"]: x for x in note["files"]}
    assert s3.o[f["Washington"]["raw_key"]] == WA and f["Washington"]["raw_key"].startswith("raw/cms/state-exchange-puf/py2026/2026-12-16_")
    assert f["Washington"]["networks_with_an_address"] == 1 and f["Kentucky"]["issuers"] == 1
    rows = list(csv.DictReader(io.StringIO(s3.o["data/marketplace/state_exchange_networks_py2026.csv"].decode())))
    big = [r for r in rows if r["network_id"] == "WAN001"][0]
    assert big["issuer_name"] == "Acme Health" and big["plans_using_network"] == "2" and big["network_url"] == "https://ins.example/find"
    assert big["source_url"] == "https://cms/wa2026.zip" and big["source_file"] == "WANetworks05052026.csv" and len(big["source_sha256"]) == 64
    assert [r for r in rows if r["state"] == "KY"][0]["source_file"] == "KentuckySBEPUF2026/KYNetworks05052026.csv"


def test_unchanged_zip_is_not_saved_again_and_a_changed_one_keeps_the_old_copy():
    s3 = S3()
    a = m.save(s3, "b", "2026", [("Washington", "u", WA)], "2026-12-16")
    b = m.save(s3, "b", "2026", [("Washington", "u", WA)], "2027-01-10")
    assert not b["files"][0]["saved_now"] and b["files"][0]["fetched_on"] == "2026-12-16" and len([k for k in s3.o if k.startswith("raw/")]) == 1
    wa2 = state_zip("WA", "2026,WA,111,SERFF,2,06-01-2026,WAN001,Big Net,https://new.example,Individual,No\n")
    d = m.save(s3, "b", "2026", [("Washington", "u", wa2)], "2027-02-10")
    assert d["files"][0]["saved_now"] and d["files"][0]["previous_sha256"] == a["files"][0]["sha256"]
    assert s3.o[a["files"][0]["raw_key"]] == WA, "the older copy is kept"


def test_a_zip_without_a_networks_file_stops():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("WAPlans.csv", PLANS)
    with pytest.raises(RuntimeError, match="Networks"):
        m.networks(b.getvalue(), "2026", "u", "s", "d")


def test_storage_that_does_not_answer_stops_both_jobs():
    with pytest.raises(ClientError):
        m.save(S3(fail="SlowDown"), "b", "2026", [("Washington", "u", WA)], "2026-12-16")
    with pytest.raises(ClientError):
        c.table(S3(fail="SlowDown"), "b", "data/marketplace/url_list_py2026.csv")
    assert c.table(S3(), "b", "data/marketplace/url_list_py2026.csv") is None


def test_checklist_has_51_rows_built_only_from_what_is_saved():
    url_list = [dict(state="TX", issuer_id="1", index_url="https://a/i.json"), dict(state="TX", issuer_id="2", index_url="https://a/i.json")]
    exchange = [dict(state="WA", issuer_id="111", network_id="WAN001", network_url="https://x"), dict(state="WA", issuer_id="111", network_id="WAN002", network_url="")]
    rows = c.build(url_list, exchange, {"NY": (2, 18656726)}, "2026")
    by = {r["state"]: r for r in rows}
    assert len(rows) == 51 and len(by) == 51 and "DC" in by
    assert by["TX"]["insurer_list_source"] == "marketplace list" and by["TX"]["marketplace_list_insurers"] == 2 and by["TX"]["marketplace_list_index_addresses"] == 1
    assert by["WA"]["insurer_list_source"] == "state-exchange file" and by["WA"]["exchange_file_networks"] == 2 and by["WA"]["exchange_file_networks_with_an_address"] == 1
    assert by["NY"]["state_file_rows"] == 18656726 and by["IL"]["insurer_list_source"] == "none" and by["IL"]["notes"].startswith("on neither CMS list for 2026")
    not_saved = {r["state"]: r for r in c.build(url_list, None, {}, "2026")}
    assert "state-exchange file py2026 not saved" in not_saved["WA"]["notes"], "a missing source is named, not shown as a plain zero"


def test_state_file_counts_only_complete_reads():
    s3 = S3()
    s3.o["data/directory/ny_pnds/d/aaa/tables.json"] = json.dumps(dict(dataset="d", complete=True, read_on="2026-12-16", tables=[dict(rows=10), dict(rows=5)])).encode()
    s3.o["data/directory/ny_pnds/d/bbb/tables.json"] = json.dumps(dict(dataset="d", complete=False, read_on="2026-12-17", tables=[dict(rows=99)])).encode()
    assert c.state_file(s3, "b", "data/directory/ny_pnds/") == (2, 15)


def test_a_state_on_no_current_list_takes_the_newest_older_list_and_says_so():
    older = {2025: [dict(state="IL", issuer_id="9", index_url="https://il/i.json"), dict(state="IL", issuer_id="8", index_url="https://il/i.json")],
             2024: [dict(state="IL", issuer_id="7", index_url="https://old"), dict(state="GA", issuer_id="5", index_url="https://ga")], 2023: None}
    by = {r["state"]: r for r in c.build([dict(state="TX", issuer_id="1", index_url="u")], [dict(state="GA", issuer_id="5", network_id="n", network_url="")], {}, "2026", older, {})}
    assert by["IL"]["insurer_list_source"] == "older marketplace list (py2025)" and by["IL"]["older_list_insurers"] == 2 and by["IL"]["older_list_index_addresses"] == 1
    assert "taken from the 2025 marketplace list" in by["IL"]["notes"]
    assert by["GA"]["insurer_list_source"] == "state-exchange file" and by["GA"]["older_list_year"] == "2024", "an older list is still shown beside the state-exchange file"
    assert by["TX"]["older_list_year"] == "" and by["WA"]["insurer_list_source"] == "none"


def test_roster_column_counts_the_tables_of_every_area_that_reads_the_state():
    by = {r["state"]: r for r in c.build([], [], {}, "2026", {}, {"n5": 10, "nyhf": 3, "c3": 7, "dfw": 0, "tx": 0})}
    assert by["NY"]["roster_areas"] == "n5 nyhf" and by["NY"]["roster_tables_in_those_areas"] == 13
    assert by["WA"]["roster_tables_in_those_areas"] == 7 and by["TX"]["roster_areas"] == "dfw tx" and by["TX"]["roster_tables_in_those_areas"] == 0
    assert all(r["roster_areas"] for r in by.values()), "every one of the 51 is read by some area"
    unknown = {r["state"]: r for r in c.build([], [], {}, "2026")}
    assert "roster tables not counted in this run" in unknown["NY"]["notes"]


def test_roster_counts_saved_tables_and_a_failed_listing_stops():
    s3 = S3()
    for k in ("data/c3/membership/a.parquet", "data/c3/membership/b.parquet", "data/c3/rates/a.parquet", "data/full/membership/x.parquet"):
        s3.o[k] = b"x"
    got = c.roster(s3, "b")
    assert got["c3"] == 2 and got["dfw"] == 1 and got["ar"] == 0 and set(got) == set(c.AREAS)

    class Down(S3):
        def get_paginator(self, name):
            raise ClientError({"Error": {"Code": "SlowDown"}}, "ListObjectsV2")
    with pytest.raises(ClientError):
        c.roster(Down(), "b")
