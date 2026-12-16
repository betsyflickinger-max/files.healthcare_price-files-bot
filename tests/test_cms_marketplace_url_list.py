"""Dec 16, 2026: CMS's marketplace URL list is saved in storage as served, plus a table of its rows. A file that has not
changed is not saved again, a changed one gets a new name (nothing in raw/ is written over), and storage that does not
answer stops the run."""
import io
import json
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

openpyxl = pytest.importorskip("openpyxl")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "directory"))
sys.path.insert(0, str(ROOT / "bot"))
import cms_url_list as m  # noqa: E402


def sheet(rows, head=("State", "Issuer ID", "URL Submitted", "Tech POC Email")):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "05.20.2026 MR PUF"
    ws.append(list(head))
    for r in rows:
        ws.append(list(r))
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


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


A = sheet([("TX", 20069, "https://example.org/index.json", "a@example.org"), ("AK", 38344, "https://example.org/ak.json", "")])
B = sheet([("TX", 20069, "https://example.org/index2.json", "a@example.org")])


def test_saves_the_file_as_served_and_a_table_with_its_source():
    s3 = S3()
    r = m.save(s3, "b", "2026", A, "https://cms/x.xlsx", "2026-12-16")
    assert r["changed"] and r["rows"] == 2
    assert s3.o[r["raw_key"]] == A and r["raw_key"].startswith("raw/cms/marketplace-url-list/py2026/2026-12-16_")
    table = s3.o["data/marketplace/url_list_py2026.csv"].decode().splitlines()
    assert table[0] == ",".join(m.FIELDS)
    assert table[1].startswith("TX,20069,https://example.org/index.json,a@example.org,2026,05.20.2026 MR PUF,https://cms/x.xlsx,")
    assert json.loads(s3.o["data/marketplace/url_list_py2026.json"])["sha256"] == r["sha256"]


def test_unchanged_file_is_not_saved_again_and_a_changed_one_gets_a_new_name():
    s3 = S3()
    first = m.save(s3, "b", "2026", A, "u", "2026-12-16")
    again = m.save(s3, "b", "2026", A, "u", "2027-01-06")
    assert not again["changed"] and len([k for k in s3.o if k.startswith("raw/")]) == 1
    second = m.save(s3, "b", "2026", B, "u", "2027-02-06")
    assert second["changed"] and second["raw_key"] != first["raw_key"]
    assert s3.o[first["raw_key"]] == A, "the older copy is kept"
    assert second["previous_sha256"] == first["sha256"]


def test_columns_are_matched_by_name_and_a_missing_one_stops():
    moved = sheet([("a@example.org", "https://example.org/i.json", "TX", 1)], head=("Tech POC Email", "URL Submitted", "State", "Issuer ID"))
    r = m.rows_of(moved, "2026", "u", "s", "d")[0]
    assert (r["state"], r["issuer_id"], r["index_url"]) == ("TX", "1", "https://example.org/i.json")
    with pytest.raises(RuntimeError):
        m.rows_of(sheet([("TX", 1)], head=("State", "Issuer ID")), "2026", "u", "s", "d")


def test_storage_that_does_not_answer_stops_the_run_and_writes_nothing():
    s3 = S3(fail="SlowDown")
    with pytest.raises(ClientError):
        m.save(s3, "b", "2026", A, "u", "2026-12-16")
    assert s3.o == {}
