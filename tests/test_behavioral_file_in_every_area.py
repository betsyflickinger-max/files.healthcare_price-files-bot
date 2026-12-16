"""UnitedHealthcare posts one national Optum behavioral (mental health) file. Until Dec 16, 2026 only the DFW list
had it, so no other area read UnitedHealthcare's therapy rates. Every area list with UnitedHealthcare rows carries it."""

import csv
from pathlib import Path

LISTS = sorted(
    (Path(__file__).resolve().parent.parent / "insurers").glob("networks*.csv")
)


def test_every_area_with_unitedhealthcare_has_the_optum_behavioral_file():
    seen = 0
    for f in LISTS:
        if "skipil" in f.name:
            continue
        with open(f, newline="") as fh:
            rows = list(csv.DictReader(fh))
        if not any(r["insurer"] == "UnitedHealthcare" for r in rows):
            continue
        ohbs = [
            r for r in rows if "Optum Behavioral Health (OHBS)" in r["network_label"]
        ]
        assert len(ohbs) == 1, f.name
        r = ohbs[0]
        assert (
            r["enabled"] == "yes"
            and "{date}" in r["url_template"]
            and "Optum-Health-Behavioral" in r["url_template"]
        )
        assert len({x["slot"] for x in rows}) == len(rows), f.name
        seen += 1
    assert seen == 14
