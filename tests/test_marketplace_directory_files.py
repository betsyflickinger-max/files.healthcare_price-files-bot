"""Dec 16, 2026: insurers' marketplace directory files are saved exactly as served (packed, and checked to unpack to the
same bytes), read into tables in the same run, and counted by the state in each plan id. A refusal is recorded as a
refusal, a website that refuses three times in a row is left alone, an unchanged file is not saved again, a file the
table step cannot read still keeps its raw copy, and storage that does not answer stops the run."""
import hashlib
import io
import json
import os
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

pa = pytest.importorskip("pyarrow")
pytest.importorskip("zstandard")
pytest.importorskip("ijson")
import pyarrow.parquet as pq  # noqa: E402
import zstandard  # noqa: E402

for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "x")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "directory"))
sys.path.insert(0, str(ROOT / "bot"))
import marketplace_files as m  # noqa: E402

IDX = "https://ins.example/cms/index.json"
PROV = [dict(npi="1234567890", type="INDIVIDUAL", name=dict(first="Ana", last="Bayón"), specialty=["Family Medicine"], accepting="accepting",
             addresses=[dict(address="1 Main", city="Reno", state="NV", zip="89501")], languages=["Spanish"], extra_thing=7,
             plans=[dict(plan_id_type="HIOS-PLAN-ID", plan_id="11111NV0010001", network_tier="PREFERRED", years=[2026]),
                    dict(plan_id_type="HIOS-PLAN-ID", plan_id="11111WA0020001", network_tier="PREFERRED", years=[2026])], last_updated_on="2026-12-01"),
        dict(npi="1999999999", type="FACILITY", facility_name="Reno Clinic", facility_type=["Clinic"], addresses=[],
             plans=[dict(plan_id_type="HIOS-PLAN-ID", plan_id="11111NV0010001", network_tier="PREFERRED", years=[2026])]),
        "not a record"]
PLANS = [dict(plan_id_type="HIOS-PLAN-ID", plan_id="11111NV0010001", marketing_name="Silver NV", network=[dict(network_tier="PREFERRED")], years=[2026]),
         dict(plan_id_type="HIOS-PLAN-ID", plan_id="KP-MAS-MD-HealthChoice", marketing_name="Not a marketplace id")]
SITE = {IDX: json.dumps(dict(plan_urls=["plans.json"], provider_urls=["https://ins.example/cms/providers-0.json"], formulary_urls=["drugs.json"])).encode(),
        "https://ins.example/cms/plans.json": json.dumps(PLANS).encode(),
        "https://ins.example/cms/providers-0.json": json.dumps(PROV).encode()}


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

    def upload_file(self, path, bucket, key, **kw):
        self.o[key] = Path(path).read_bytes()

    def get_paginator(self, name):
        s = self

        class P:
            def paginate(self, Bucket, Prefix):
                return [{"Contents": [{"Key": k} for k in s.o if k.startswith(Prefix)]}]
        return P()


def web(site, asked=None):
    def opener(url):
        if asked is not None:
            asked.append(url)
        if url not in site:
            raise OSError("HTTP Error 403: Forbidden")
        return io.BytesIO(site[url])
    return m.Web(pause=0, opener=opener, sleep=lambda s: None)


def test_saves_each_file_as_served_packed_and_builds_the_tables_in_the_same_run():
    s3 = S3()
    note = m.pull_index(s3, "b", web(SITE), IDX, "2026", "2026-12-16")
    assert note["index_result"] == "ok" and note["counts"]["got"] == 2 and note["files_listed"]["drug_lists_not_pulled"] == 1
    prov = [f for f in note["files"] if f["kind"] == "providers"][0]
    body = SITE["https://ins.example/cms/providers-0.json"]
    assert prov["result"] == "saved" and prov["sha256"] == hashlib.sha256(body).hexdigest() and prov["bytes"] == len(body)
    assert prov["raw_key"].startswith(f"raw/marketplace/files/{m.key_of(IDX)}/providers/2026-12-16_") and prov["raw_key"].endswith("_providers-0.json.zst")
    assert zstandard.ZstdDecompressor().stream_reader(io.BytesIO(s3.o[prov["raw_key"]])).read() == body, "the packed copy unpacks to the original bytes"
    t = pq.read_table(io.BytesIO(s3.o[prov["table"]["parts"][0]["key"]])).to_pylist()
    assert len(t) == 2 and prov["table"]["records_that_were_not_objects"] == 1
    ana = t[0]
    assert ana["npi"] == "1234567890" and ana["name_last"] == "Bayón" and ana["specialty"] == ["Family Medicine"] and ana["plan_states"] == ["NV", "WA"]
    assert ana["plan_ids"] == ["11111NV0010001", "11111WA0020001"] and json.loads(ana["addresses_json"])[0]["city"] == "Reno"
    assert json.loads(ana["other_fields_json"]) == {"extra_thing": 7}, "a field we do not name is kept, not dropped"
    assert ana["source_url"].endswith("providers-0.json") and ana["source_index"] == IDX and ana["source_sha256"] == prov["sha256"] and ana["fetched_on"] == "2026-12-16"
    assert t[1]["facility_name"] == "Reno Clinic" and t[1]["type"] == "FACILITY"
    assert note["provider_records_by_state"] == {"NV": 2, "WA": 1} and note["plans_by_state"] == {"NV": 1}
    plans = pq.read_table(io.BytesIO(s3.o[[f for f in note["files"] if f["kind"] == "plans"][0]["table"]["parts"][0]["key"]])).to_pylist()
    assert [p["plan_state"] for p in plans] == ["NV", ""], "an id that is not a marketplace plan id gets no state, not a guessed one"


def test_unchanged_file_is_not_saved_or_read_again_and_a_changed_one_keeps_the_old_copy():
    s3 = S3()
    a = m.pull_index(s3, "b", web(SITE), IDX, "2026", "2026-12-16")
    n = len(s3.o)
    b = m.pull_index(s3, "b", web(SITE), IDX, "2026", "2027-01-16")
    assert [f["result"] for f in b["files"]] == ["unchanged", "unchanged"] and len(s3.o) == n
    assert b["provider_records_by_state"] == a["provider_records_by_state"] and b["files"][1]["fetched_on"] == "2026-12-16"
    changed = dict(SITE, **{"https://ins.example/cms/providers-0.json": json.dumps(PROV[:1]).encode()})
    c = m.pull_index(s3, "b", web(changed), IDX, "2026", "2027-02-16")
    old, new = a["files"][1]["raw_key"], c["files"][1]["raw_key"]
    assert c["files"][1]["result"] == "saved" and new != old and old in s3.o and c["provider_records_by_state"] == {"NV": 1, "WA": 1}


def test_a_refusal_is_recorded_as_a_refusal_and_three_in_a_row_leaves_the_website_alone():
    many = {IDX: json.dumps(dict(provider_urls=[f"https://ins.example/p{i}.json" for i in range(6)])).encode()}
    asked = []
    note = m.pull_index(S3(), "b", web(many, asked), IDX, "2026", "2026-12-16")
    res = [f["result"] for f in note["files"]]
    assert all(r.startswith("refused or failed: OSError: HTTP Error 403") for r in res[:3]) and all(r.startswith("not tried: ins.example refused 3") for r in res[3:])
    assert len(asked) == 1 + 3, "the website is not asked again after three refusals"
    assert note["counts"] == dict(listed=6, got=0, refused_or_failed=3, not_tried=3, table_failed=0, bytes=0, packed_bytes=0)
    gone = m.pull_index(S3(), "b", web({}), IDX, "2026", "2026-12-16")
    assert gone["index_result"].startswith("could not be read: OSError") and gone["files"] == []


def test_a_file_the_table_step_cannot_read_still_keeps_its_raw_copy():
    bad = dict(SITE, **{"https://ins.example/cms/providers-0.json": b'[{"npi": "1", "plans": [}]'})
    s3 = S3()
    note = m.pull_index(s3, "b", web(bad), IDX, "2026", "2026-12-16")
    f = note["files"][1]
    assert f["result"] == "saved" and f["raw_key"] in s3.o and f["table"]["rows"] is None and "error" in f["table"] and note["counts"]["table_failed"] == 1
    wrapped = dict(SITE, **{"https://ins.example/cms/providers-0.json": b'{"providers": []}'})
    w = m.pull_index(S3(), "b", web(wrapped), IDX, "2026", "2026-12-16")
    assert w["files"][1]["table"]["rows"] == 0 and "not a JSON list" in w["files"][1]["table"]["note"]


def test_storage_that_does_not_answer_stops_the_run():
    with pytest.raises(ClientError):
        m.pull_index(S3(fail="SlowDown"), "b", web(SITE), IDX, "2026", "2026-12-16")
    with pytest.raises(ClientError):
        m.index_addresses(S3(fail="SlowDown"), "b", "2026")
    with pytest.raises(RuntimeError, match="not saved"):
        m.index_addresses(S3(), "b", "2026")


def test_index_addresses_take_the_current_list_then_only_new_ones_from_older_lists():
    s3 = S3()
    s3.o["data/marketplace/url_list_py2026.csv"] = b"state,issuer_id,index_url\nTX,1,https://a/i.json\nTX,2,https://a/i.json\nFL,3,not submitted\n"
    s3.o["data/marketplace/url_list_py2025.csv"] = b"state,issuer_id,index_url\nIL,9,https://il/i.json\nTX,1,https://a/i.json\n"
    assert m.index_addresses(s3, "b", "2026") == [("https://a/i.json", "2026"), ("https://il/i.json", "2025")]


def test_batches_split_by_website_and_plan_state_only_from_a_real_plan_id():
    assert m.batch_of("https://x.example/a/index.json", 6) == m.batch_of("https://x.example/b/other.json", 6)
    assert {m.batch_of(f"https://s{i}.example/i.json", 6) for i in range(60)} == set(range(6))
    assert m.plan_state("90296MD0610010") == "MD" and m.plan_state("KP-MAS-MD-HealthChoice") == "" and m.plan_state(None) == ""


def test_summary_adds_up_every_index_by_state():
    s3 = S3()
    m.pull_index(s3, "b", web(SITE), IDX, "2026", "2026-12-16")
    other = {k.replace("ins.example", "two.example"): v for k, v in SITE.items()}
    other["https://two.example/cms/index.json"] = SITE[IDX].replace(b"ins.example", b"two.example")
    m.pull_index(s3, "b", web(other), "https://two.example/cms/index.json", "2026", "2026-12-16")
    s = m.summarize(s3, "b", "2026")
    by = {r["state"]: r for r in s["by_state"]}
    assert s["indexes"] == 2 and by["NV"] == dict(state="NV", plans=2, provider_records=4, insurer_indexes=2) and by["WA"]["provider_records"] == 2
    assert s["totals"]["got"] == 4 and s["states_with_provider_records"] == ["NV", "WA"] and b"NV,2,4,2" in s3.o["data/marketplace/pull/py2026/by_state.csv"]
