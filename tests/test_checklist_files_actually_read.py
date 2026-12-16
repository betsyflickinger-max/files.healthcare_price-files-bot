"""Dec 16, 2026: "on a pick list" is not "read". The checklist now also says, from the bot's own records of every area,
how many of a company's listed files have been read. Storage that does not answer gives blanks, never zeros."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import coverage  # noqa: E402
import store  # noqa: E402

ROWS = {"bot/insurers/c1/manifest.csv": [
            dict(insurer="Blue Cross Blue Shield of Michigan", status="processed", table="t1"),
            dict(insurer="Blue Cross Blue Shield of Michigan", status="running", table="t0"),   # older table, being re-read
            dict(insurer="Priority Health", status="failed", table=""),
            dict(insurer="Priority Health", status="failed", table="")],
        "bot/insurers/c2/manifest.csv": [
            dict(insurer="Horizon BCBS of New Jersey", status="processed", table="h1"),
            dict(insurer="Horizon BCBS of New Jersey", status="new", table=""),
            dict(insurer="", status="processed", table="x")]}


def test_counts_files_read_per_list_insurer(monkeypatch):
    monkeypatch.setattr(store, "read_csv", lambda s3, b, key: ROWS.get(key, []))
    recs = coverage.read_records("s3", "b")
    assert recs["Blue Cross Blue Shield of Michigan"] == [2, 2, 0]
    assert recs["Priority Health"] == [2, 0, 2]
    assert recs["Horizon BCBS of New Jersey"] == [2, 1, 0]
    assert coverage.files_read(["Blue Cross Blue Shield of Michigan"], recs) == (2, 2, 0, "all")
    assert coverage.files_read(["Priority Health"], recs) == (2, 0, 2, "none")
    assert coverage.files_read(["Horizon BCBS of New Jersey", "Priority Health"], recs) == (4, 1, 2, "some")
    assert coverage.files_read(["Not On Record"], recs) == (0, 0, 0, "")


def test_storage_that_does_not_answer_gives_blanks_not_zeros(monkeypatch):
    def boom(s3, b, key):
        raise RuntimeError("SlowDown")
    monkeypatch.setattr(store, "read_csv", boom)
    assert coverage.read_records("s3", "b") is None
    assert coverage.files_read(["Priority Health"], None) == ("", "", "", "")
