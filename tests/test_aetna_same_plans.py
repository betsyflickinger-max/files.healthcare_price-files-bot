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
