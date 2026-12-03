"""A DuckDB connection that stays inside the machine's memory, for the worker's own steps after a file is read
(Dec 2, 2026).

Why: Aetna's two November Texas HMO files (5.4 billion price rows each) were read in full four times on Dec 2, and
each time the worker was killed right after the read, while it split the finished table between DFW and Texas. The
start-up script then deletes the machine, so the only trace was "the machine reading this file stopped". The split
and the upload step used a plain duckdb.connect(): DuckDB's default lets it take 80% of the machine's memory on every
core. The reader itself has used a bounded connection since October (06f_full_extract.duck); this is the same idea for
the worker.

connect(spill_dir)                  half the machine's memory, 2 threads, spills to disk, no order-keeping buffers
copy_area(con, src, scope, dest)    one area's rows of a shared read: exactly the rows whose NPI is on its list

Run as a program (Dec 2, 2026, second change): the worker runs each area's split in its own process, so that if the
split is killed the worker and the finished read survive and the split is tried once more with less memory
(worker.split_area). The same idea as the reader's inventory step since Oct 29.
  python bounded_db.py copy-area <low: 0 or 1> <spill dir> <scope file> <src> <dest> [<src> <dest> ...]
"""
import os
import sys
from pathlib import Path

import duckdb


def ram_gb():
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (ValueError, OSError):
        return 8


def connect(spill_dir, share=0.5, threads=2):
    con = duckdb.connect()
    Path(spill_dir).mkdir(parents=True, exist_ok=True)
    con.execute(f"set memory_limit='{max(1, int(ram_gb() * share))}GB'")
    con.execute(f"set threads={int(threads)}")
    con.execute("set preserve_insertion_order=false")   # the same rows; DuckDB need not hold batches back to keep file order
    con.execute(f"set temp_directory='{spill_dir}'")
    return con


def copy_area(con, src, scope_file, dest):
    """Write to `dest` the rows of table `src` whose NPI is in `scope_file` (same columns, zstd Parquet)."""
    keep = f"(select distinct cast(npi as varchar) from '{scope_file}')"
    con.execute(f"copy (select * from '{src}' where cast(npi as varchar) in {keep}) to '{dest}' (format parquet, compression zstd)")


def main(argv):
    if len(argv) < 6 or argv[0] != "copy-area" or len(argv[4:]) % 2:
        sys.exit(__doc__)
    low, spill, scope_file, rest = argv[1] == "1", argv[2], argv[3], argv[4:]
    con = connect(spill, share=0.25, threads=1) if low else connect(spill)   # second try: a quarter of the memory, one thread
    for src, dest in zip(rest[::2], rest[1::2]):
        copy_area(con, src, scope_file, dest)


if __name__ == "__main__":
    main(sys.argv[1:])
