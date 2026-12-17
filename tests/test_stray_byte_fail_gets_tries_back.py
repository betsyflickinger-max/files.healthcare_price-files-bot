"""Dec 17, 2026: Kaiser Southern California failed 3 times on one stray non-UTF-8 byte in a provider name. The reader
was fixed (PR #1381), but the bot had already given up on the file, so it was never read. A file that failed that way
before the fix gets its tries back; the same failure after the fix still counts."""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import bot  # noqa: E402

URL = "https://healthy.kaiserpermanente.org/pricing/innetwork/sc/2027-01-01_KFHP_SC-COMMERCIAL_in-network-rates.zip"
ETAG = "abc"
# the detail as the bot saves it: the first 140 and last 155 characters of the error
DETAIL = ('fb): |   File "/opt/bot/insurers/pipeline/06_filter_payer_file.py", line 165, in roster_items |     for prefix, '
          'event, value in (parse or ijson.parse)(fb, use_float=True): | ijson.common.IncompleteJSO ... roster_items_any')


def row(**kw):
    net = dict(slot="mkt-kaiser-sc-kfhp-sc-commercial", insurer="Kaiser Permanente", network_label="Kaiser SC",
               url_template=URL, current_url=URL, machine_group="bcbstx", enabled="yes", finder="", finder_arg="")
    m = dict(slot=net["slot"], insurer="Kaiser Permanente", network_label="Kaiser SC", machine_group="bcbstx", url=URL,
             url_date="2027-01-01", table="", etag=ETAG, size="194346170", file_last_updated_on="2026-12-01", rows="",
             status="failed", fails="3", detail=DETAIL, launched_at="2026-12-16T08:59:01Z", reader=bot.READER, _net=net)
    m.update(kw)
    return m


def run_check(monkeypatch, m):
    monkeypatch.setattr(bot.find_links, "find", lambda n, today, since: dict(url=URL, how="template", http="200", error="", found=True))
    monkeypatch.setattr(bot, "peek", lambda url: dict(etag=ETAG, size="194346170", file_last_updated_on="2026-12-01"))
    bot.check_all({m["slot"]: m}, date(2026, 12, 17), None)
    return m


def test_failed_before_the_fix_is_queued_again(monkeypatch):
    m = run_check(monkeypatch, row())
    assert m["status"] == "queued" and m["next_url"] == URL and m["fails"] == "0"


def test_same_failure_after_the_fix_still_counts(monkeypatch):
    m = run_check(monkeypatch, row(launched_at="2026-12-17T09:00:00Z"))
    assert m["status"] == "failed" and m["fails"] == "3"


def test_other_failures_are_not_given_back(monkeypatch):
    m = run_check(monkeypatch, row(detail="HTTPError: 404 Client Error: Not Found"))
    assert m["status"] == "failed" and m["fails"] == "3"
