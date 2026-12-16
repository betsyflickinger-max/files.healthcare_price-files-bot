"""Five Regence files (Oregon OPAR and OPPP, Washington WRCN, WPAR and WPPO; about 770 MB zipped each) ran out of
memory on the 16 GB "bcbs" machines on Dec 12, 2026 (killed at about 15 GB) and were given up on after three tries.
They read on the 32 GB "big32" machines, which bot.py also treats as the cue to retry an out-of-memory failure."""

import csv
from pathlib import Path

C3 = Path(__file__).resolve().parent.parent / "insurers" / "networks_c3.csv"
CODES = ("(OPAR)", "(OPPP)", "(WRCN)", "(WPAR)", "(WPPO)")


def test_the_five_regence_files_that_ran_out_of_memory_are_on_32gb_machines():
    with open(C3, newline="") as fh:
        rows = [
            r
            for r in csv.DictReader(fh)
            if "Regence" in r["insurer"] and any(c in r["network_label"] for c in CODES)
        ]
    assert len(rows) == 5
    assert {r["machine_group"] for r in rows} == {"big32"}
