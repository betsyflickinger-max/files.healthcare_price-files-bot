"""Aetna gives every file a new "pl-" id each month and re-uses old ids for other networks (Nov 30, 2026).
The finder follows the plans that use a file, never the id."""
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import find_links  # noqa: E402

A = find_links.AETNA
WHO = "Aetna-Life-Insurance-Company.json.gz"


def f(day, pid, plans):
    name = f"{day}_{pid}_{WHO}"
    return dict(fileName=name, filePath=f"{day}/inNetworkRates/{name}", fileSchema="IN_NETWORK_RATES",
                reportingPlans=[dict(planId=i, planName=n) for i, n in plans])


BIG = [(str(i), f"EMPLOYER {i}Aetna Choice POS II") for i in range(30)]
FUND = [("999", "ONE UNION FUNDOpen Access Aetna Health Network Option")]
EXCH = [("40733CA011", "Aetna Exchange_Aetna Open Access Managed Choice_1555")]
LISTS = {
    "ALICSI/2026-10-05/": [f("2026-10-05", "pl-1s7-tr25", BIG), f("2026-10-05", "pl-9zz-tr25", FUND)],
    # November: the 30 employers (28 stayed, 3 joined) are on pl-sk; the id pl-1s7 now belongs to the union fund
    "ALICSI/": [f("2026-11-05", "pl-sk-tr25", BIG[:28] + [("x1", "NEW ONEAetna Choice POS II"), ("x2", "B"), ("x3", "C")]),
                f("2026-11-05", "pl-1s7-tr25", FUND)],
    "ALICFI/2026-10-05/": [f("2026-10-05", "pl-2ua-hr23", EXCH)],
    # November: Aetna lists the one insured plan on many files (its number at the end also changed)
    "ALICFI/": [f("2026-11-05", f"pl-{k}-hr23", [("40733CA011", "Aetna Exchange_Aetna Open Access Managed Choice_1551")])
                for k in ("a1", "a2", "a3")],
}


def lists(monkeypatch, drop=()):
    def get(url, **kw):
        key = url.replace(A, "").replace("latest_metadata.json", "")
        return json.dumps(dict(files=[x for x in LISTS[key] if x["fileName"] not in drop]))
    monkeypatch.setattr(find_links, "_get", get)


def link(brand, day, pid):
    return f"{A}{brand}/{day}/inNetworkRates/{day}_{pid}_{WHO}"


def test_follows_the_plans_to_the_renamed_file_not_the_reused_id(monkeypatch):
    lists(monkeypatch)
    r = find_links.aetna_same_plans(link("ALICSI", "2026-10-05", "pl-1s7-tr25"))
    assert r["found"] and r["url"] == link("ALICSI", "2026-11-05", "pl-sk-tr25")
    assert "28 of the 30 plans" in r["how"]


def test_catalog_row_for_aetna_uses_the_plans_even_before_its_first_read(monkeypatch):
    lists(monkeypatch)
    row = dict(finder="catalog", finder_arg=f"aetna|pl-1s7-tr25_{WHO[:-8]}|1", current_url="", last_updated_on="2026-10-05")
    r = find_links.find(row, date(2026, 11, 30), date(2026, 10, 5))
    assert r["found"] and r["url"] == link("ALICSI", "2026-11-05", "pl-sk-tr25")


def test_says_so_when_many_files_carry_the_same_plan(monkeypatch):
    lists(monkeypatch)
    row = dict(finder="aetna_plans", finder_arg=f"2026-10-05|2026-10-05_pl-2ua-hr23_{WHO}", current_url="")
    r = find_links.find(row, date(2026, 11, 30), date(2026, 10, 5))
    assert not r["found"] and "3 files" in r["how"] and r["error"]


def test_says_so_when_the_plans_are_on_no_newer_file(monkeypatch):
    lists(monkeypatch, drop=(f"2026-11-05_pl-sk-tr25_{WHO}",))
    have = link("ALICSI", "2026-10-05", "pl-1s7-tr25")
    r = find_links.aetna_same_plans(have)
    assert not r["found"] and r["url"] == have and "no file" in r["how"]


def test_keeps_the_file_we_have_when_it_is_already_the_newest(monkeypatch):
    lists(monkeypatch)
    have = link("ALICSI", "2026-11-05", "pl-sk-tr25")
    r = find_links.aetna_same_plans(have)
    assert r["found"] and r["url"] == have and "nothing newer" in r["how"]


def test_december_test_pair_rows_are_new_pinned_and_on_32gb():
    """Dec 5, 2026 (Betsy: "do it"): Aetna split November's pl-sk file, our "(pl-1s7)" network, into December's pl-4s
    and pl-jp. Both halves are read once, on 32 GB machines, to see whether they hold the same prices. Each row must
    start as a network with no table (so it is read once), name its own dated file, and never share a table name."""
    import csv
    rows = [r for r in csv.DictReader(open(ROOT / "insurers" / "networks.csv")) if r["slot"].startswith("aetna-2026-12-half-")]
    rows = [r for r in rows if "-pl-4s-" in r["slot"] or "-pl-jp-" in r["slot"]]
    assert sorted(r["slot"] for r in rows) == ["aetna-2026-12-half-pl-4s-tr25-aetna-life-insurance-company",
                                                "aetna-2026-12-half-pl-jp-tr25-aetna-life-insurance-company"]
    for r in rows:
        pl = r["slot"].split("-half-")[1].split("-tr25")[0]
        name = f"2026-12-05_{pl}-tr25_Aetna-Life-Insurance-Company.json.gz"
        assert r["current_url"].endswith("/ALICSI/2026-12-05/inNetworkRates/" + name)
        assert r["finder"] == "aetna_plans" and r["finder_arg"] == "2026-12-05|" + name
        # Dec 8, 2026: (pl-jp) is turned off once read (same prices as pl-4s); see the last test in this file
        assert r["current_table"] == "" and r["enabled"] == ("no" if pl == "pl-jp" else "yes") and r["machine_group"] == "big32"
        assert f"({pl})" in r["network_label"] and r["network_label"].startswith("Aetna Choice POS II")
    every = list(csv.DictReader(open(ROOT / "insurers" / "networks.csv")))
    assert len({r["slot"] for r in every}) == len(every)


def test_december_one_half_for_the_other_three_split_files():
    """Dec 7, 2026: the test pair came back the same for DFW (89 Price Finder codes: 17,557,417 and 17,557,390 distinct
    price lines, 267 and 240 not in the other; same 48,409 providers). Betsy's rule (Dec 5): same prices -> follow one
    half per network. So the larger December half of the other three split files is read, on 32 GB machines:
    (pl-2hl) -> pl-1if, (pl-41i) -> pl-4hi, (pl-vk) -> pl-3xg. The old rows and their tables are left as they are."""
    import csv
    every = list(csv.DictReader(open(ROOT / "insurers" / "networks.csv")))
    rows = {r["slot"].split("-half-")[1].split("-tr25")[0]: r for r in every if r["slot"].startswith("aetna-2026-12-half-")}
    assert sorted(rows) == ["pl-1if", "pl-3xg", "pl-4hi", "pl-4s", "pl-jp"]
    want = {"pl-1if": "Aetna Choice POS II: 55 employers (pl-1if)", "pl-4hi": "Open Access Aetna Select: 102 employers (pl-4hi)",
            "pl-3xg": "Aetna Choice POS II: 96 employers (pl-3xg)"}
    for pl, label in want.items():
        r, name = rows[pl], f"2026-12-05_{pl}-tr25_Aetna-Life-Insurance-Company.json.gz"
        assert r["network_label"] == label and r["insurer"] == "Aetna"
        assert r["current_url"].endswith("/ALICSI/2026-12-05/inNetworkRates/" + name)
        assert r["finder"] == "aetna_plans" and r["finder_arg"] == "2026-12-05|" + name
        assert r["current_table"] == "" and r["enabled"] == "yes" and r["machine_group"] == "big32"
    assert len({r["slot"] for r in every}) == len(every)
    aet = [r["network_label"] for r in every if r["insurer"] == "Aetna" and r["enabled"] == "yes"]
    assert len(set(aet)) == len(aet)   # no two Aetna rows share a name on the board
    old = {r["slot"]: r for r in every if r["slot"].startswith("aetna-national-pl-")}
    assert len(old) == 4   # still listed; turned off Dec 8, 2026 (last test in this file)


def test_december_halves_in_every_area_list_and_elect_choice_test_pair():
    """Dec 7, 2026 (Betsy: "do it all but I want to make it national"): the four old "(pl-...)" Aetna employer rows are
    stuck in every area's list, not only DFW's. Each of the 13 other lists gets the same four December halves DFW follows
    (pl-4s, pl-1if, pl-4hi, pl-3xg), on 32 GB machines, so one read of a file serves every area. Old rows are untouched.
    DFW's list also gets two of the 16 December files Aetna lists for the Elect Choice plan (17210NY009), read once each
    to see whether those files hold the same prices."""
    import csv
    want = {"pl-4s": "Aetna Choice POS II: 253 employers (pl-4s)", "pl-1if": "Aetna Choice POS II: 55 employers (pl-1if)",
            "pl-4hi": "Open Access Aetna Select: 102 employers (pl-4hi)", "pl-3xg": "Aetna Choice POS II: 96 employers (pl-3xg)"}
    dfw = {r["slot"]: r for r in csv.DictReader(open(ROOT / "insurers" / "networks.csv", newline=""))}
    for a in "ar az b1 b4 c1 c2 c3 ct il la n5 nc s7".split():
        every = list(csv.DictReader(open(ROOT / "insurers" / f"networks_{a}.csv", newline="")))
        assert len({r["slot"] for r in every}) == len(every), a
        rows = {r["slot"].split("-half-")[1].split("-tr25")[0]: r for r in every if r["slot"].startswith("aetna-2026-12-half-")}
        assert sorted(rows) == sorted(want), a
        for pl, r in rows.items():
            d = dfw[r["slot"]]   # same slot, link, name and finder as DFW's row, so the read is shared
            assert r["network_label"] == want[pl] == d["network_label"]
            assert r["current_url"] == d["current_url"] and r["finder"] == "aetna_plans" and r["finder_arg"] == d["finder_arg"]
            assert r["current_table"] == "" and r["enabled"] == "yes" and r["machine_group"] == "big32"
        assert len([r for r in every if r["slot"].startswith("aetna-national-pl-") and r["enabled"] == "yes"]) == 4, a
    test = [r for r in dfw.values() if r["slot"].startswith("aetna-2026-12-elect-test-")]
    assert sorted(r["slot"].split("-test-")[1].split("-hr23")[0] for r in test) == ["pl-13q", "pl-1e6"]
    for r in test:
        pl = r["slot"].split("-test-")[1].split("-hr23")[0]
        name = f"2026-12-05_{pl}-hr23_Aetna-Life-Insurance-Company.json.gz"
        assert r["current_url"].endswith("/ALICFI/2026-12-05/inNetworkRates/" + name)
        assert r["finder"] == "aetna_plans" and r["finder_arg"] == "2026-12-05|" + name
        assert r["current_table"] == "" and r["enabled"] == "yes" and r["machine_group"] == "big32"
        assert "test file" in r["network_label"] and f"({pl})" in r["network_label"]


def test_old_split_rows_and_second_half_are_turned_off_in_dfw_and_texas_only():
    """Dec 8, 2026 (Betsy, Dec 7: "yes" to turning these off once the new rows are read): all four December halves and
    (pl-jp) are read for DFW and Texas (one shared list). The four old "(pl-...)" rows can never match a December file
    (Aetna split each in two), and (pl-jp) holds the same prices as (pl-4s). So those five rows are set to not enabled:
    the bot stops following them and stops calling them failed. No row is removed and no table is touched. The 13 other
    area lists keep their old rows on until their own December halves are read."""
    import csv
    every = list(csv.DictReader(open(ROOT / "insurers" / "networks.csv", newline="")))
    off = sorted(r["slot"] for r in every if r["insurer"] == "Aetna" and r["enabled"] != "yes")
    assert off == sorted(["aetna-2026-12-half-pl-jp-tr25-aetna-life-insurance-company",
                          "aetna-national-pl-1s7-tr25-aetna-life-insurance-company-part-1",
                          "aetna-national-pl-2hl-tr25-aetna-life-insurance-company-part-1",
                          "aetna-national-pl-41i-tr25-aetna-life-insurance-company-part-1",
                          "aetna-national-pl-vk-tr25-aetna-life-insurance-company-part-1",
                          "aetna-pl-4xo-tr25-aetna-life-insurance-company-json-gz",      # these two: off since Dec 1 (#796)
                          "aetna-pl-7-tr25-aetna-life-insurance-company-json-gz"])
    on = {r["slot"].split("-half-")[1].split("-tr25")[0] for r in every
          if r["slot"].startswith("aetna-2026-12-half-") and r["enabled"] == "yes"}
    assert on == {"pl-4s", "pl-1if", "pl-4hi", "pl-3xg"}   # one followed half for each of the four old networks
    assert len(every) == 112   # nothing removed
