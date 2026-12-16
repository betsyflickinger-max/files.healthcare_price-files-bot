"""Dec 16, 2026: New York's saved zip is read into tables with every column kept as text under the state's name and
every row carrying its source. A line with the wrong column count is counted and kept as an example, never dropped
silently; a zip whose fingerprint does not match the saved note, or that unzip cannot unpack whole, stops the run."""
import hashlib
import os
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

pa = pytest.importorskip("pyarrow")
import pyarrow.parquet as pq  # noqa: E402

for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "x")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "directory"))
sys.path.insert(0, str(ROOT / "bot"))
import ny_pnds_tables as m  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("unzip"), reason="needs the system unzip")

GOOD = ('"LastName","NationalProviderID","RoomOrSuite ","PlanName"\n'
        '"??ECHEVARRIA","1013463652","","VillageCareMAX"\n'
        '"O\'Neil, Jr","0000012345","STE 2","Plan ""A"", Inc"\n'
        '"Two\nLines","1","","P"\n')


def a_zip(tmp, files):
    p = tmp / "q.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for f, text in files.items():
            z.writestr(f, text)
    return p, hashlib.sha256(p.read_bytes()).hexdigest()


def read_all(tmp, files, **kw):
    p, sha = a_zip(tmp, files)
    kept = {}

    def put(path, name, n):
        key = f"{Path(name).stem}/part-{n:05d}"
        kept[key] = pq.read_table(path)
        return key
    note = m.run(p, "d", dict(sha256=sha, raw_key="raw/ny/pnds/d/x.zip"), put, "2026-12-16", **kw)
    return note, kept


def test_every_column_is_text_under_the_states_name_and_every_row_has_its_source(tmp_path):
    note, kept = read_all(tmp_path, {"Providers.csv": GOOD})
    t = note["tables"][0]
    assert t["rows"] == 3 and t["columns"] == 4 and t["lines_with_wrong_column_count"] == 0
    assert t["column_names"] == ["LastName", "NationalProviderID", "RoomOrSuite", "PlanName"]
    assert t["column_names_as_written"][2] == "RoomOrSuite ", "the note keeps the name exactly as the state wrote it"
    tab = kept["Providers/part-00000"]
    assert all(str(f.type) in ("string", "large_string") for f in tab.schema)
    rows = tab.to_pylist()
    assert rows[0]["LastName"] == "??ECHEVARRIA" and rows[1]["NationalProviderID"] == "0000012345", "leading zeros and odd marks are kept"
    assert rows[1]["PlanName"] == 'Plan "A", Inc' and rows[2]["LastName"] == "Two\nLines" and rows[0]["RoomOrSuite"] == ""
    assert rows[0]["source_file"] == "Providers.csv" and rows[0]["source_zip_key"] == "raw/ny/pnds/d/x.zip"
    assert rows[0]["source_page"] == "https://health.data.ny.gov/d/d" and rows[0]["source_sha256"] == note["sha256"] and rows[0]["checked_on"] == "2026-12-16"
    assert note["complete"]


def test_a_line_with_the_wrong_column_count_is_counted_and_kept_as_an_example(tmp_path):
    note, kept = read_all(tmp_path, {"P.csv": GOOD + '"only","three","columns"\n"A","2","","P"\n'})
    t = note["tables"][0]
    assert t["rows"] == 4 and t["lines_with_wrong_column_count"] == 1
    assert t["wrong_column_examples"][0]["got"] == 3 and "only" in t["wrong_column_examples"][0]["text"]


def test_parts_split_and_row_counts_add_up(tmp_path):
    body = '"a","b"\n' + "".join(f'"{i}","x"\n' for i in range(25))
    note, kept = read_all(tmp_path, {"P.csv": body, "Anc.csv": '"a","b"\n"1","2"\n', "readme.txt": "not a table"}, part_rows=10)
    by = {t["file"]: t for t in note["tables"]}
    assert set(by) == {"P.csv", "Anc.csv"}
    assert by["P.csv"]["rows"] == 25 == sum(p["rows"] for p in by["P.csv"]["parts"]) == sum(kept[p["key"]].num_rows for p in by["P.csv"]["parts"])
    assert len(by["P.csv"]["parts"]) >= 1 and by["P.csv"]["bytes_unpacked"] == len(body)


def test_invalid_text_bytes_are_replaced_and_counted(tmp_path):
    p = tmp_path / "q.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("P.csv", b'"a","b"\n"caf\xe9","1"\n')
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    got = []
    note = m.run(p, "d", dict(sha256=sha), lambda path, name, n: got.append(pq.read_table(path)) or "k", "2026-12-16")
    assert note["tables"][0]["invalid_text_bytes_replaced"] == 1 and got[0].to_pylist()[0]["a"] == "caf�"


def test_a_zip_that_is_not_the_saved_one_stops(tmp_path):
    p, sha = a_zip(tmp_path, {"P.csv": GOOD})
    with pytest.raises(RuntimeError, match="sha256"):
        m.run(p, "d", dict(sha256="0" * 64), lambda *a: "k", "2026-12-16")


def test_a_zip_unzip_cannot_unpack_whole_stops(tmp_path):
    body = '"a","b"\n' + "".join(f'"{i}","{"y" * 50}{i}"\n' for i in range(20000))
    p, _ = a_zip(tmp_path, {"P.csv": body})
    raw = bytearray(p.read_bytes())
    mid = len(raw) // 2
    raw[mid:mid + 64] = bytes(64)          # damage the packed data; the listing still reads fine
    p.write_bytes(bytes(raw))
    with pytest.raises(Exception):
        m.run(p, "d", dict(sha256=hashlib.sha256(bytes(raw)).hexdigest()), lambda *a: "k", "2026-12-16")


def test_a_column_name_that_would_collide_stops():
    with pytest.raises(RuntimeError, match="collide"):
        m.trimmed(["a", "a "])
    with pytest.raises(RuntimeError, match="collide"):
        m.trimmed(["a", "source_file"])
