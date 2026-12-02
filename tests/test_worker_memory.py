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
