"""Dec 3, 2026: seven Molina DFW files were read from an older copy (2026-10-22 inside) although the link answers with
the November file (2026-11-13 inside). The bot had saved the new file's ETag, so it called them "unchanged" for good.
The check now reads such a file again, once per version of the file."""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import bot  # noqa: E402

URL = "https://www.molinahealthcare.com/PricingTransparency/263574/TX/INN/innetwork-G-QMXCT03305.json"
ETAG = "4df2bccb2c3cbaff1887d5a28eef5a20:1795621850.102693"


def row(**kw):
    net = dict(slot="molina-x", insurer="Molina", network_label="Molina Marketplace TX (x)", url_template=URL,
               current_url=URL, machine_group="small", enabled="yes", finder="", finder_arg="")
    m = dict(slot="molina-x", insurer="Molina", network_label=net["network_label"], machine_group="small", url=URL,
             url_date="", table="innetwork-G-QMXCT03305", etag=ETAG, size="7387069", file_last_updated_on="2026-10-22",
             rows="2365830", status="processed", fails="0", reader=bot.READER, _net=net)
    m.update(kw)
    return m


def run_check(monkeypatch, m, inside="2026-11-13", etag=ETAG):
    monkeypatch.setattr(bot.find_links, "find", lambda n, today, since: dict(url=URL, how="fixed link", http="200", error="", found=True))
    monkeypatch.setattr(bot, "peek", lambda url: dict(etag=etag, size="7387069", file_last_updated_on=inside))
    bot.check_all({m["slot"]: m}, date(2026, 12, 3), None)
    return m


def test_file_read_from_an_older_copy_is_read_again(monkeypatch):
    m = run_check(monkeypatch, row())
    assert m["status"] == "queued" and m["next_url"] == URL
    assert m["recheck_etag"] == ETAG
    assert "2026-11-13" in m["detail"] and "2026-10-22" in m["detail"] and "reading it again" in m["detail"]
    assert m["table"] == "innetwork-G-QMXCT03305" and m["file_last_updated_on"] == "2026-10-22"   # nothing dropped


def test_only_one_extra_read_per_version_of_the_file(monkeypatch):
    m = run_check(monkeypatch, row(recheck_etag=ETAG))   # already read again once; the reader got the old copy again
    assert m["status"] == "processed"
    assert m["detail"].startswith("unchanged (same ETag)") and "twice" in m["detail"]


def test_a_new_version_of_the_file_is_queued_the_usual_way(monkeypatch):
    m = run_check(monkeypatch, row(recheck_etag=ETAG), inside="2026-12-11", etag="new-etag")
    assert m["status"] == "queued" and m["etag"] == "new-etag" and "internal date 2026-12-11" in m["detail"]


def test_matching_dates_stay_unchanged(monkeypatch):
    m = run_check(monkeypatch, row(file_last_updated_on="2026-11-13"))
    assert m["status"] == "processed" and m["detail"] == "unchanged (same ETag)" and not m.get("recheck_etag")


def test_missing_or_odd_dates_never_cause_a_read(monkeypatch):
    for inside, ours in (("", "2026-10-22"), ("2026-11-13", ""), ("11/13/2026", "2026-10-22"),
                         ("2026-11-13", "10/22/2026"), ("2026-10-01", "2026-10-22")):
        m = run_check(monkeypatch, row(file_last_updated_on=ours), inside=inside)
        assert m["status"] == "processed" and m["detail"] == "unchanged (same ETag)", (inside, ours)
