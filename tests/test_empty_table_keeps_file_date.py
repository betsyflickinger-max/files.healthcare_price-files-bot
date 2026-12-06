"""Dec 6, 2026: Community Health Choice's three Ultra files hold no DFW provider, so the tables written from them are
empty. The bot's record took the file's date from those tables and so saved none. The link gives no ETag, so the bot
tells "unchanged" only by the date inside the file: with none saved, all three were queued again at every day's check.
Now the date the reader printed from the file's own header is kept when the tables have no rows."""
import os
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "test")
import worker  # noqa: E402

READER = "Community Health Choice, Inc | Community Health Choice marketplace Ultra Bronze | updated 2026-08-13\n  done: 0 price rows\n"


def test_date_is_read_from_the_readers_first_line():
    assert worker.header_date(READER) == "2026-08-13"


def test_no_date_when_the_file_gives_none():
    assert worker.header_date("Some Plan | Network | updated ?\n") == ""
    assert worker.header_date("Some Plan | Network | updated \n") == ""
    assert worker.header_date("") == "" and worker.header_date(None) == ""


def tables(tmp_path, rows):
    """Rates and membership tables as the reader writes them, with `rows` rows each."""
    r, m = tmp_path / "rates.parquet", tmp_path / "memb.parquet"
    con = duckdb.connect()
    con.execute(f"copy (select 1 as npi from range({rows})) to '{r}' (format parquet)")
    con.execute(f"copy (select 'Plan' as reporting_entity_name, '2026-11-01' as last_updated_on from range({rows})) to '{m}' (format parquet)")
    return r, m


def publish(monkeypatch, tmp_path, rows, res):
    monkeypatch.setattr(worker, "DATA", tmp_path)
    monkeypatch.setattr(worker, "put", lambda f, key: None)
    monkeypatch.setattr(worker, "bounded_db", type("B", (), {"connect": staticmethod(lambda spill: duckdb.connect())}))
    r, m = tables(tmp_path, rows)
    return worker.publish(dict(slot="x"), "data/full/", "t", res, r, m, {}, None, 0)


def test_empty_tables_keep_the_date_from_the_files_header(monkeypatch, tmp_path):
    res = publish(monkeypatch, tmp_path, 0, dict(file_last_updated_on="2026-08-13"))
    assert res["ok"] and res["rows"] == 0 and res["file_last_updated_on"] == "2026-08-13"


def test_tables_with_rows_still_give_their_own_date(monkeypatch, tmp_path):
    res = publish(monkeypatch, tmp_path, 3, dict(file_last_updated_on="2026-08-13"))
    assert res["rows"] == 3 and res["file_last_updated_on"] == "2026-11-01"


def test_empty_tables_and_no_header_date_save_no_date(monkeypatch, tmp_path):
    assert publish(monkeypatch, tmp_path, 0, {})["file_last_updated_on"] == ""
