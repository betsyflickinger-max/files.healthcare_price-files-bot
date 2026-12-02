"""The live DFW board's new files are read before the other areas' files (Dec 1, 2026). Before this, DFW files
waited behind every FIRST_SCOPES file: on Dec 1 the first DFW file was at place 4,224 of 4,935."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import fleet  # noqa: E402


def job(scope, slot, mem=8, at="2026-11-30T18:59:00Z", backfill=False):
    j = dict(id=f"{scope}__{slot}", scope=scope, slot=slot, mem=mem, enqueued_at=at)
    if backfill:
        j["backfill"] = True
    return j


def ids(js):
    return [j["id"] for j in fleet.order(js)]


def test_new_dfw_files_go_before_every_other_area():
    js = [job("c2", "big", mem=32, at="2026-11-20T00:00:00Z"), job("c1", "top", mem=32),
          job("tx", "texas", mem=32), job("dfw", "molina", mem=8, at="2026-11-27T18:56:20Z")]
    assert ids(js)[0] == "dfw__molina"


def test_within_dfw_biggest_first_then_oldest():
    js = [job("dfw", "molina-b", at="2026-11-29T00:00:00Z"), job("dfw", "molina-a", at="2026-11-27T00:00:00Z"),
          job("dfw", "aetna", mem=16), job("dfw", "cigna", mem=32)]
    assert ids(js) == ["dfw__cigna", "dfw__aetna", "dfw__molina-a", "dfw__molina-b"]


def test_dfw_re_reads_of_unchanged_files_still_wait_behind_new_files():
    js = [job("dfw", "re-read", backfill=True), job("c3", "new")]
    assert ids(js) == ["c3__new", "dfw__re-read"]


def test_the_other_areas_keep_their_order():
    js = [job("tx", "t"), job("c2", "first"), job("c1", "top"), job("n5", "n", mem=32)]
    assert ids(js) == ["c1__top", "c2__first", "n5__n", "tx__t"]
