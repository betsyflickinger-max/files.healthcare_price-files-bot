"""The DFW reserve (Dec 9, 2026, Betsy): once card spending is within the reserve of the monthly cap, machines are
rented for, and take, only new DFW files. On Dec 9 website builds and other areas' reads were 92% of the hourly
spending while DFW's files waited."""
import ast
import io
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import droplets  # noqa: E402
import fleet  # noqa: E402


def job(scope, slot, mem=8, backfill=False):
    j = dict(id=f"{scope}__{slot}", scope=scope, slot=slot, mem=mem, size=f"s-{mem}gb",
             enqueued_at="2026-12-08T22:50:24Z", url=f"https://example.org/{slot}.json.gz")
    if backfill:
        j["backfill"] = True
    return j


class Store:
    def __init__(self, body=None):
        self.body = body

    def put_object(self, Bucket, Key, Body):
        assert Key == fleet.RESERVE_NOTE
        self.body = Body

    def get_object(self, Bucket, Key):
        if self.body is None:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.body)}


def test_reserve_is_the_last_dollars_under_the_cap():
    assert not droplets.in_reserve(799.99, 1000, 200)
    assert droplets.in_reserve(800, 1000, 200)
    assert droplets.in_reserve(999.99, 1000, 200)
    assert not droplets.in_reserve(1000, 1000, 200)      # at the cap nothing is rented at all (over_cap)
    assert not droplets.in_reserve(950, 1000, 0)         # 0 switches the reserve off


def test_the_approved_reserve_is_200_dollars_under_a_larger_cap():
    assert droplets.dfw_reserve() == 200
    assert droplets.card_cap() > droplets.dfw_reserve()


def test_only_new_dfw_files_may_start_inside_the_reserve():
    js = [job("c2", "geisinger"), job("dfw", "ambetter"), job("dfw", "re-read", backfill=True), job("tx", "texas")]
    assert [j["id"] for j in fleet.reserve_jobs(js)] == ["dfw__ambetter"]


def test_plan_rents_for_every_area_outside_the_reserve_and_dfw_only_inside():
    jobs = {j["id"]: j for j in [job("c1", "aetna", mem=32), job("dfw", "ambetter"), job("s7", "anthem")]}
    out = {j["id"] for _, j in fleet.plan(jobs, {}, {}, [], 10)}
    assert out == set(jobs)
    inside = [j["id"] for _, j in fleet.plan(jobs, {}, {}, [], 10, reserve=True)]
    assert inside == ["dfw__ambetter"]


def test_a_held_dfw_file_is_still_not_rented_for_inside_the_reserve():
    jobs = {j["id"]: j for j in [job("dfw", "ambetter"), job("c1", "aetna")]}
    assert fleet.plan(jobs, {}, {"dfw": "waiting: a website build is running"}, [], 10, reserve=True) == []


def test_the_note_counts_only_while_it_is_on_and_fresh():
    s = Store()
    assert not fleet.reserve_on(s, "b")                       # no note = off
    fleet.set_reserve(s, "b", True)
    assert fleet.reserve_on(s, "b")
    fleet.set_reserve(s, "b", False)
    assert not fleet.reserve_on(s, "b")
    old = time.time() - (fleet.RESERVE_FRESH_MINS + 1) * 60
    assert not fleet.reserve_on(Store(json.dumps({"on": True, "at": old}).encode()), "b")   # the bot stopped writing it
    assert not fleet.reserve_on(Store(b"not json"), "b")


def _site_fn(name):
    """One function out of site/orchestrate.py without importing it (the module needs storage keys at import)."""
    src = (ROOT / "site" / "orchestrate.py").read_text()
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = {}
    exec(compile(ast.Module([node], []), "orchestrate.py", "exec"), ns)
    return ns[name]


def test_only_the_dfw_monthly_website_build_is_a_dfw_build():
    is_dfw = _site_fn("is_dfw_build")
    assert is_dfw("2026-12") and is_dfw("2026-12a")
    for other in ("tx-2026-12", "stb4-2026-11", "stnc-2026-12", "hosp-v2-dfw-2026-12a", "practice-ga-1", "", None):
        assert not is_dfw(other)


def test_the_worker_and_the_bot_use_the_reserve():
    worker = (ROOT / "insurers" / "worker.py").read_text()
    assert "fleet.reserve_on(s3, B)" in worker and "fleet.reserve_jobs(cand)" in worker
    bot = (ROOT / "insurers" / "bot.py").read_text()
    assert "reserve=reserve" in bot and "fleet.set_reserve(s3, b, reserve)" in bot
