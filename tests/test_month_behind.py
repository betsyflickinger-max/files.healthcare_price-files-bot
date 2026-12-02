"""The control center's "a month behind" list (Dec 2, 2026): every DFW network whose newest finished file is not from
the current month, with the bot's own reason. Rows below are shaped like the bot's manifest on Dec 2, 2026."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
import month_behind as mb  # noqa: E402


def man(slot, table="", inside="", status="processed", detail="", url_date="", **kw):
    return dict(slot=slot, insurer=kw.get("insurer", "X"), network_label=kw.get("label", slot), table=table,
                file_last_updated_on=inside, status=status, detail=detail, url_date=url_date, url="https://example.org/" + slot)


def by(rows):
    return {r["network"]: r for r in rows}


def test_month_comes_from_the_file_name_in_each_shape_insurers_use():
    assert mb.month_of("2026-11-05_pl-4xo-tr25_Aetna-Life-Insurance-Company") == "2026-11"
    assert mb.month_of("2026-12_400_59T0_in-network-rates") == "2026-12"
    assert mb.month_of("20261201-oscar-064-in-network") == "2026-12"
    assert mb.month_of("ModaTXPriceTrans_20261101") == "2026-11"
    assert mb.month_of("OSCAR-HEALTH_2014_OBH_MRRF_PRD_20261119162514") == "2026-11"
    assert mb.month_of("innetwork-G-QMXCT0000617") == ""
    assert mb.month_of("TX_JBLXMED0001") == ""


def test_this_months_file_is_not_behind_and_older_ones_count_the_months():
    r = by(mb.rows([man("dec", "2026-12-01_a"), man("nov", "2026-11-01_b"), man("sep", "2026-09-05_c")], {}, "2026-12-02"))
    assert [r[k]["months_behind"] for k in ("dec", "nov", "sep")] == [0, 1, 3]


def test_furthest_behind_first():
    rs = mb.rows([man("dec", "2026-12-01_a"), man("sep", "2026-09-05_c"), man("nov", "2026-11-01_b")], {}, "2026-12-02")
    assert [r["network"] for r in rs] == ["sep", "nov", "dec"]


def test_file_name_without_a_date_uses_the_date_inside_the_file():
    r = by(mb.rows([man("molina", "innetwork-G-QMXCT03386", inside="2026-09-24")], {}, "2026-12-02"))["molina"]
    assert (r["file_month"], r["months_behind"]) == ("2026-09", 3)


def test_the_name_wins_over_the_inside_date_and_both_are_shown_uncorrected():
    # Moda marketplace, Nov 2026: a November-named file that says 2026-10-01 inside
    r = by(mb.rows([man("moda", "2026-11-01_moda_0244_in-network-rates", inside="2026-10-01")], {}, "2026-12-02"))["moda"]
    assert (r["file_month"], r["file_name_month"], r["inside_date"], r["months_behind"]) == ("2026-11", "2026-11", "2026-10-01", 1)


def test_a_newer_file_being_read_still_counts_by_the_last_finished_file():
    m = man("uhc", "2026-11-01_Core", status="running", url_date="2026-12-01", detail="in the machine queue, waiting for a free machine")
    r = by(mb.rows([m], {}, "2026-12-02"))["uhc"]
    assert (r["months_behind"], r["newer_file"], r["reason"]) == (1, "2026-12-01", "in the machine queue, waiting for a free machine")


def test_a_retry_of_the_same_file_is_not_called_a_newer_file():
    m = man("chc", "2026-08-13_x", status="queued", url_date="2026-08-13", detail="retry 2 of 3")
    assert by(mb.rows([m], {}, "2026-12-02"))["chc"]["newer_file"] == ""


def test_the_bots_reason_is_passed_through_as_written():
    m = man("chc", "", status="failed", detail="insurer's file is cut off: it ends partway through the price list | ")
    r = by(mb.rows([m], {}, "2026-12-02"))["chc"]
    assert r["months_behind"] is None and r["file_month"] == ""
    assert r["reason"] == "insurer's file is cut off: it ends partway through the price list"


def test_a_row_turned_off_in_the_network_list_says_so():
    m = man("aetna-pl-4xo", "2026-11-05_pl-4xo", detail="unchanged (same ETag)")
    r = by(mb.rows([m], {"aetna-pl-4xo": {"enabled": "no"}}, "2026-12-02"))["aetna-pl-4xo"]
    assert r["status"] == "turned off" and r["reason"].startswith("turned off in the network list")
    assert "unchanged (same ETag)" in r["reason"] and r["months_behind"] == 1


def test_january_counts_december_as_one_month_behind():
    r = by(mb.rows([man("dec", "2026-12-01_a")], {}, "2027-01-03"))["dec"]
    assert r["months_behind"] == 1 and r["month"] == "2027-01"


def test_a_finished_file_with_no_date_anywhere_is_not_called_unread():
    # Community Health Choice Ultra, Dec 2, 2026: read in 18 seconds, no date in the name, none recorded from inside
    r = by(mb.rows([man("ultra", "p_price_transparency_inr_ultra_bronze", detail="read in 18s")], {}, "2026-12-02"))["ultra"]
    assert (r["file"], r["file_month"], r["months_behind"]) == ("p_price_transparency_inr_ultra_bronze", "", None)
    unread = by(mb.rows([man("new", "", status="failed")], {}, "2026-12-02"))["new"]
    assert unread["file"] == "" and unread["months_behind"] is None


def test_a_row_with_no_finished_read_uses_the_date_in_the_network_list_and_says_so():
    # Aetna "(pl-1s7)", Dec 2, 2026: October tables are on the site, but this row's own first read is still running
    m = man("pl-1s7", "", status="running", url_date="2026-11-05", detail="being read")
    r = by(mb.rows([m], {"pl-1s7": {"enabled": "yes", "last_updated_on": "2026-10-05"}}, "2026-12-02"))["pl-1s7"]
    assert (r["file_month"], r["months_behind"], r["newer_file"], r["file_note"]) == ("2026-10", 2, "2026-11-05", mb.LISTED)
    bare = by(mb.rows([m], {"pl-1s7": {"enabled": "yes", "last_updated_on": ""}}, "2026-12-02"))["pl-1s7"]
    assert bare["months_behind"] is None and bare["file_note"] == ""
