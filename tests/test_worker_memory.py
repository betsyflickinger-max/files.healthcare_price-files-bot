"""Dec 2, 2026: Aetna's November Texas HMO files (5.4 billion rows) were read in full four times and the worker was
killed each time while splitting the table between DFW and Texas. The worker's own database steps now stay inside
the machine's memory, and a killed worker leaves a note in its log before the machine is deleted."""
import sys
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
import bounded_db  # noqa: E402
import death_note  # noqa: E402


def setting(con, name):
    return con.execute(f"select current_setting('{name}')").fetchone()[0]


def test_connection_is_bounded_and_spills_to_disk(tmp_path):
    con = bounded_db.connect(tmp_path / "spill")
    assert setting(con, "threads") == 2
    assert setting(con, "preserve_insertion_order") is False
    assert str(tmp_path / "spill") in setting(con, "temp_directory") and (tmp_path / "spill").is_dir()
    limit = con.execute("select value from duckdb_settings() where name = 'memory_limit'").fetchone()[0]
    gib = float(limit.split()[0]) * (1 if "GiB" in limit else 1 / 1024)
    assert 0 < gib <= bounded_db.ram_gb() * 0.5 + 0.1   # never DuckDB's default 80% of the machine


def test_copy_area_keeps_exactly_the_rows_on_the_areas_list(tmp_path):
    src, scope, dest = tmp_path / "rates.parquet", tmp_path / "scope.parquet", tmp_path / "out.parquet"
    w = pq.ParquetWriter(src, pa.schema([("npi", pa.string()), ("billing_code", pa.string()), ("negotiated_rate", pa.float64())]))
    for g in range(40):   # many small row groups, as the reader writes them
        w.write_table(pa.table({"npi": [str(1000 + (g * 7 + i) % 50) for i in range(500)],
                                "billing_code": [f"{g:05d}"] * 500, "negotiated_rate": [float(i) for i in range(500)]}))
    w.close()
    pq.write_table(pa.table({"npi": [1000 + i for i in range(0, 50, 2)] + [1000]}), scope)   # numbers, with a repeat
    bounded_db.copy_area(bounded_db.connect(tmp_path / "spill"), src, scope, dest)
    want = "select * from '%s' where cast(npi as int) %% 2 = 0" % src
    assert duckdb.sql(f"select count(*) from '{dest}'").fetchone()[0] == duckdb.sql(f"select count(*) from ({want})").fetchone()[0] > 0
    assert duckdb.sql(f"select count(*) from (({want}) except all select * from '{dest}')").fetchone()[0] == 0
    assert duckdb.sql(f"select count(*) from (select * from '{dest}' except all ({want}))").fetchone()[0] == 0
    assert pq.ParquetFile(dest).schema_arrow.names == ["npi", "billing_code", "negotiated_rate"]


def test_death_note_names_an_out_of_memory_kill():
    dmesg = "[1.0] boot\n[9.9] Out of memory: Killed process 2470 (python) total-vm:31000000kB, anon-rss:15500000kB\n"
    out = death_note.lines("137", dmesg, "header\nMem: 15988 15800 90 1 98 60\n", "/dev/vda1 310G 120G 190G 39% /\n")
    assert "WORKER DIED: killed (exit 137)" in out[0] and "out-of-memory" in out[0]
    assert any("Killed process 2470 (python)" in l for l in out)
    assert any(l.startswith("  memory: Mem:") for l in out) and any(l.startswith("  disk: /dev/vda1") for l in out)


def test_death_note_says_so_when_the_kernel_shows_no_kill():
    out = death_note.lines("1", "", "", "")
    assert "exited with code 1" in out[0] and out[1] == "  kernel: no out-of-memory line found"


def test_start_up_script_writes_the_note_before_it_deletes_the_machine():
    src = (ROOT / "insurers" / "bot.py").read_text()
    script = src[src.index("def user_data(env):"):src.index("def launch(")]
    assert script.index("insurers/worker.py") < script.index("RC=$?") < script.index("insurers/death_note.py") < script.index("-X DELETE")


# ---- Dec 2, 2026 (second change): the split runs in its own process and is tried again with less memory ----

def _worker(monkeypatch):
    for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        monkeypatch.setenv(k, "x")
    import importlib
    import worker
    return importlib.reload(worker)


def _tables(tmp_path):
    src, scope = tmp_path / "rates.parquet", tmp_path / "scope.parquet"
    pq.write_table(pa.table({"npi": [str(1000 + i % 10) for i in range(2000)], "negotiated_rate": [float(i) for i in range(2000)]}), src)
    pq.write_table(pa.table({"npi": ["1000", "1001", "1002"]}), scope)
    return src, scope


def test_split_program_writes_the_areas_rows_on_both_tries(tmp_path):
    import subprocess
    src, scope = _tables(tmp_path)
    for low in ("0", "1"):
        dest = tmp_path / f"out{low}.parquet"
        p = subprocess.run([sys.executable, str(ROOT / "insurers" / "bounded_db.py"), "copy-area", low, str(tmp_path / "spill"),
                            str(scope), str(src), str(dest)], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        assert duckdb.sql(f"select count(*), count(distinct npi) from '{dest}'").fetchone() == (600, 3)


def test_split_area_really_writes_the_tables(tmp_path, monkeypatch):
    w = _worker(monkeypatch)
    monkeypatch.setattr(w, "DATA", tmp_path / "data")
    monkeypatch.setattr(w, "log", lambda *a: None)
    src, scope = _tables(tmp_path)
    assert w.split_area(scope, [(src, tmp_path / "a.parquet"), (src, tmp_path / "b.parquet")]) == ""
    assert duckdb.sql(f"select count(*) from '{tmp_path / 'b.parquet'}'").fetchone()[0] == 600


def test_a_killed_split_is_tried_again_with_less_memory_and_the_worker_lives(tmp_path, monkeypatch):
    w = _worker(monkeypatch)
    monkeypatch.setattr(w, "DATA", tmp_path / "data")
    logged, calls = [], []
    monkeypatch.setattr(w, "log", lambda *a: logged.append(" ".join(map(str, a))))
    real = w.subprocess.run

    def run(cmd, **kw):
        calls.append(cmd[cmd.index("copy-area") + 1])
        if len(calls) == 1:   # first try: killed, leaving a half-written table behind
            Path(cmd[-1]).write_bytes(b"half")
            return w.subprocess.CompletedProcess(cmd, -9, "", "")
        return real(cmd, **kw)
    monkeypatch.setattr(w.subprocess, "run", run)
    src, scope = _tables(tmp_path)
    dest = tmp_path / "area.parquet"
    assert w.split_area(scope, [(src, dest)]) == ""
    assert calls == ["0", "1"] and any("trying once more with less memory" in l for l in logged)
    assert duckdb.sql(f"select count(*) from '{dest}'").fetchone()[0] == 600


def test_a_split_killed_twice_gives_the_real_reason_and_uploads_nothing_half_written(tmp_path, monkeypatch):
    w = _worker(monkeypatch)
    monkeypatch.setattr(w, "DATA", tmp_path / "data")
    monkeypatch.setattr(w, "log", lambda *a: None)

    def run(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"half")
        return w.subprocess.CompletedProcess(cmd, 137, "", "")
    monkeypatch.setattr(w.subprocess, "run", run)
    src, scope = _tables(tmp_path)
    dest = tmp_path / "area.parquet"
    why = w.split_area(scope, [(src, dest)])
    assert why.startswith("the read itself finished, but splitting the finished table was killed (most likely out of memory)")
    assert "exit 137" in why and "second try with less memory" in why and not dest.exists()


def test_shared_read_one_area_failing_does_not_cost_the_other_area_its_tables(tmp_path, monkeypatch):
    w = _worker(monkeypatch)
    data = tmp_path / "data"
    monkeypatch.setattr(w, "DATA", data)
    monkeypatch.setattr(w, "log", lambda *a: None)
    for sub in ("rates", "membership"):
        (data / sub).mkdir(parents=True)
    src, scope = _tables(tmp_path)
    rates, memb = data / "rates" / "t.parquet", data / "membership" / "t.parquet"
    import shutil
    shutil.copy(src, rates); shutil.copy(src, memb)
    published = {}

    def publish(job, out, new, res, r_, m_, extra, cf, t0):
        published[job["scope"]] = duckdb.sql(f"select count(*) from '{r_}'").fetchone()[0]
        return dict(res, ok=True, rows=published[job["scope"]])
    monkeypatch.setattr(w, "publish", publish)
    real = w.split_area
    monkeypatch.setattr(w, "split_area", lambda sf, pairs: "the read itself finished, but splitting was killed" if "tx" in str(pairs[0][1]) else real(sf, pairs))
    jobs = [dict(id=f"{a}__s", scope=a, slot="s", url="https://example.org/f.json.gz") for a in ("dfw", "tx")]
    out = w.split_publish([(j, scope, f"data/{j['scope']}/") for j in jobs], "t", dict(slot="s", ok=False), rates, memb, 0)
    assert out["dfw__s"]["ok"] and out["dfw__s"]["rows"] == 600 and published == {"dfw": 600}
    assert out["tx__s"]["ok"] is False and out["tx__s"]["error"].startswith("the read itself finished")
    assert out["tx__s"]["shared_read"] == ["dfw", "tx"]
