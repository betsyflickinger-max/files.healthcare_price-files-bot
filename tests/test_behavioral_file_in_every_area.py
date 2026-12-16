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


def test_every_area_with_oscar_has_both_oscar_optum_behavioral_files():
    """Oscar's December 2026 index lists its two Optum behavioral files under all 20 of its issuer ids, so
    they are national. Until Dec 16, 2026 only the DFW list had them."""
    seen = 0
    for f in LISTS:
        if "skipil" in f.name:
            continue
        with open(f, newline="") as fh:
            rows = list(csv.DictReader(fh))
        if not any(r["insurer"] == "Oscar" for r in rows):
            continue
        obh = [r for r in rows if r["slot"].startswith("oscar-optum-behavioral-")]
        assert sorted(r["slot"] for r in obh) == [
            "oscar-optum-behavioral-2014-mrrf-zip",
            "oscar-optum-behavioral-2015-mrrf-zip",
        ], f.name
        for r in obh:
            assert r["enabled"] == "yes" and r["finder"] == "toc_match", f.name
            assert "_OBH_MRRF_PRD_" in r["finder_arg"], f.name
        assert len({x["slot"] for x in rows}) == len(rows), f.name
        seen += 1
    assert seen == 8


def test_every_other_area_with_anthem_has_the_four_carelon_behavioral_files():
    """Anthem's December 2026 catalog lists four Carelon (Beacon) behavioral files, one per employer plan, at
    mrf.beaconhealthoptions.com. Each unzips to more than 4 GB, so they read on 32 GB machines. The DFW list
    (networks.csv) belongs to the DFW task and is not covered here."""
    seen = 0
    for f in LISTS:
        if "skipil" in f.name or f.name == "networks.csv":
            continue
        with open(f, newline="") as fh:
            rows = list(csv.DictReader(fh))
        if not any(r["insurer"].startswith("Anthem") for r in rows):
            continue
        car = [r for r in rows if r["slot"].startswith("anthem-carelon-beacon-")]
        assert len(car) == 4, f.name
        for r in car:
            assert r["enabled"] == "yes" and r["machine_group"] == "big32", f.name
            assert r["current_url"].startswith(
                "https://mrf.beaconhealthoptions.com/files/BEACON_"
            ) and r["current_url"].endswith("_in-network-rates.zip"), f.name
        assert len({x["slot"] for x in rows}) == len(rows), f.name
        seen += 1
    assert seen == 7
