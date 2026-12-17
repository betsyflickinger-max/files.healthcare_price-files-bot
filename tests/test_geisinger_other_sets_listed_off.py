"""Geisinger's seven other file sets are on the Pennsylvania list but switched off (Dec 17, 2026, Betsy: "yes").

Its table of contents (toc.zip, November, downloaded by Betsy from a home network) names 14,092 files in nine sets; the
list held two (FINS1, FINS4). Geisinger's firewall refuses cloud networks, so the other seven are listed with
enabled = no: the check skips them (bot.py) and nothing is queued. If someone switches them on before the server
answers, 10,805 more files join a line that cannot move."""
import csv
import re
from pathlib import Path
from urllib.parse import urlsplit

ROWS = list(csv.DictReader(open(Path(__file__).resolve().parent.parent / "insurers" / "networks_c2.csv", newline="")))
GEISINGER = [r for r in ROWS if urlsplit(r["current_url"]).hostname == "mrf.thehealthplan.com"]
SET = lambda r: re.search(r"/MRF/([A-Z]+\d)_", r["current_url"]).group(1)


def test_the_two_sets_already_read_stay_on_and_the_other_seven_are_off():
    on = {SET(r) for r in GEISINGER if r["enabled"] == "yes"}
    off = {SET(r) for r in GEISINGER if r["enabled"] != "yes"}
    assert on == {"FINS1", "FINS4"}
    assert off == {"FINS3", "FINS5", "GFA1", "GFA2", "ASO1", "ASO2", "ASO3"}
    assert sum(r["enabled"] != "yes" for r in GEISINGER) == 10805


def test_every_file_is_listed_once():
    slots = [r["slot"] for r in ROWS]
    urls = [r["current_url"] for r in GEISINGER]
    assert len(slots) == len(set(slots)) and len(urls) == len(set(urls))
    assert all(r["current_table"] == r["current_url"].rsplit("/", 1)[1][:-5] for r in GEISINGER)
