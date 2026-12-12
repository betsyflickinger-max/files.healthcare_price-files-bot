"""Dec 12, 2026: the national provider-to-network list (dashboard/build_directory_us.py) and the page/build list sync
(dashboard/page_sync.py) that keeps the network job from stopping when networks are added after a page was deployed."""
import csv
import gzip
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import build_directory_us as BD   # noqa: E402
import page_sync                   # noqa: E402


def _kept(tmp, with_links=True):
    """two areas; provider 1111111111 is in both; area b has no dates/urls (an older build)"""
    areas = ["a", "b"]
    nets = [[["Ins A", "Net 1"], ["Ins A", "Net 2"], ["Ins B", "Net 3"]], [["Ins A", "Net 1"], ["Ins C", "Net 9"]]]
    mem = [np.array([[1, 0, 1], [0, 1, 0], [1, 1, 1]], dtype=bool), np.array([[1, 1], [0, 1]], dtype=bool)]
    npi = [np.array([1111111111, 2222222222, 3333333333], dtype=np.int64), np.array([1111111111, 4444444444], dtype=np.int64)]
    kind = [np.array(["H", "P", "G"]), np.array(["H", "A"])]
    np.savez_compressed(tmp / "kept.npz", **{f"{i}_{f}": v for i in range(2) for f, v in (("npi", npi[i]), ("kind", kind[i]), ("bits", np.packbits(mem[i], axis=1)))})
    meta = {"areas": areas, "nets": nets, "names": {"a": "Area A"}}
    if with_links: meta.update(dates=[["2026-12-01", None, "2026-11-15"], None], urls=[["https://x/1.json.gz", "https://x/2.json.gz", ["https://x/3a", "https://x/3b"]], None])
    (tmp / "kept.json").write_text(json.dumps(meta))
    return mem


def test_every_listing_is_written_once(tmp_path):
    mem = _kept(tmp_path); info = BD.build(tmp_path, tmp_path / "out")
    rows = list(csv.DictReader(gzip.open(tmp_path / "out" / "directory_provider_network.csv.gz", "rt")))
    assert len(rows) == info["rows"] == int(sum(m.sum() for m in mem)) == 9
    assert info["providers"] == 4 and info["by_kind"] == {"H": 1, "P": 1, "G": 1, "A": 1}   # the provider in two areas counts once
    nets = list(csv.DictReader(open(tmp_path / "out" / "directory_networks.csv")))
    assert [n["net_id"] for n in nets] == ["0", "1", "2", "3", "4"]
    by = {n["net_id"]: n for n in nets}
    got = {(r["npi"], by[r["net_id"]]["area"], by[r["net_id"]]["network"]) for r in rows}
    assert ("1111111111", "a", "Net 1") in got and ("1111111111", "a", "Net 3") in got and ("1111111111", "b", "Net 9") in got
    assert ("1111111111", "a", "Net 2") not in got and ("4444444444", "b", "Net 1") not in got
    assert sum(int(n["providers"]) for n in nets) == 9


def test_dates_and_links_follow_their_network_and_blank_when_missing(tmp_path):
    _kept(tmp_path); BD.build(tmp_path, tmp_path / "out")
    nets = list(csv.DictReader(open(tmp_path / "out" / "directory_networks.csv")))
    assert (nets[0]["file_date"], nets[0]["source_url"], nets[0]["area_name"]) == ("2026-12-01", "https://x/1.json.gz", "Area A")
    assert nets[1]["file_date"] == "" and nets[2]["source_url"] == "https://x/3a"
    assert nets[3]["file_date"] == "" and nets[3]["source_url"] == "" and nets[3]["area_name"] == "b"   # never a guessed date or link


def test_older_kept_folder_without_dates_still_builds(tmp_path):
    _kept(tmp_path, with_links=False); info = BD.build(tmp_path, tmp_path / "out")
    assert info["rows"] == 9 and info["with_file_date"] == 0 and info["with_source_url"] == 0


def test_page_list_extended_only_when_networks_were_added_at_the_end():
    D = {"nets": ["A|1", "B|2"], "fac": [1, 2, 3], "dates": ["d1", "d2"]}
    E = {"nets": ["A|1", "B|2", "C|3"], "fac": [1, 2, 3], "dates": ["d1", "d2", "d3"], "urls": ["u1", "u2", "u3"]}
    D2, note = page_sync.use_build_lists(D, E)
    assert D2["nets"] == E["nets"] and D2["dates"][2] == "d3" and D2["urls"][2] == "u3" and "2 networks" in note
    assert D["nets"] == ["A|1", "B|2"]                                   # the caller's copy is not changed
    for bad in ({"nets": ["B|2", "A|1", "C|3"], "fac": [1, 2, 3]},       # reordered: a number would mean another network
                {"nets": ["A|1", "B|2", "C|3"], "fac": [1, 2]},          # another provider list
                {"nets": ["A|1", "B|2"], "fac": [1, 2, 3]},              # nothing added
                None, {}):
        assert page_sync.use_build_lists(D, bad) == (D, None)
