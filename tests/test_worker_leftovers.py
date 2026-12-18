"""Dec 18, 2026: a read that dies leaves its working files behind, and the next file on the same machine started on a
full disk (Aetna's c2 "1if" and b4 "4hi" files, Dec 13: "No space left on device", disk 386 of 387 GB used)."""

import importlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "insurers"))


def _worker(monkeypatch, tmp_path):
    for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        monkeypatch.setenv(k, "x")
    import worker

    w = importlib.reload(worker)
    data = tmp_path / "data"
    for sub in ("rates", "membership", "codes", "ends"):
        (data / sub).mkdir(parents=True)
    monkeypatch.setattr(w, "DATA", data)
    monkeypatch.setattr(w, "SCOPE_FILE", data / "scope.parquet")
    monkeypatch.setattr(w, "log", lambda *a: None)
    return w, data


def _leave_a_dead_read(data, name):
    (data / "tmpab12cd").mkdir()
    (data / "tmpab12cd" / "refmap.tsv").write_text("x" * 1000)
    (data / f"dl_{name}.json.gz").write_text("x")
    (data / "unpacked").mkdir()
    (data / "unpacked" / f"{name}.json").write_text("x")
    (data / "duckdb_spill").mkdir()
    for sub in ("rates", "membership"):
        (data / sub / f"{name}.parquet").write_text("half written")


def test_leftovers_of_a_dead_read_are_cleared_and_what_the_next_read_needs_is_kept(
    monkeypatch, tmp_path
):
    w, data = _worker(monkeypatch, tmp_path)
    _leave_a_dead_read(data, "old-file")
    (data / "scope.parquet").write_text("providers for this area")
    (data / "rates" / "other-file.parquet").write_text("another file's finished table")
    w.clear_leftovers("old-file")
    assert sorted(p.name for p in data.iterdir()) == [
        "codes",
        "ends",
        "membership",
        "rates",
        "scope.parquet",
    ]
    assert [p.name for p in (data / "rates").iterdir()] == ["other-file.parquet"]
    assert not list((data / "membership").iterdir())


def test_a_failed_read_frees_the_disk_before_the_next_file(monkeypatch, tmp_path):
    w, data = _worker(monkeypatch, tmp_path)
    _leave_a_dead_read(data, "earlier-file")  # left by a read before this one
    seen = {}

    def run(cmd, **kw):
        if isinstance(cmd, list) and str(w.PIPE / "06f_full_extract.py") in cmd:
            seen["tmp_dirs_at_start"] = [p.name for p in data.glob("tmp*")]
            (data / "tmpzz99").mkdir()  # this read's own temporary folder
            (data / "rates" / "big-file.parquet").write_text(
                "half"
            )  # and its half-written table
            return subprocess.CompletedProcess(
                cmd, 1, "", "OSError: [Errno 28] No space left on device"
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(w.subprocess, "run", run)
    job = {"slot": "aetna-x", "url": "https://example.com/big-file.json.gz", "network_label": "Aetna x"}
    res = w.one(job)
    assert res["ok"] is False and "No space left" in res["error"]
    assert (
        seen["tmp_dirs_at_start"] == []
    )  # the earlier read's leftovers were gone first
    assert (
        not list(data.glob("tmp*"))
        and not list(data.glob("dl_*"))
        and not (data / "unpacked").exists()
    )
    assert not (data / "rates" / "big-file.parquet").exists()
