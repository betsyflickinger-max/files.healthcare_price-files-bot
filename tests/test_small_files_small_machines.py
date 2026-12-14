"""Small files go to the smallest machines (Dec 14, 2026, Betsy). On Dec 12, 18,661 of 18,720 waiting files needed
only the smallest machine ($0.07 an hour) while 72 of 100 rented slots held the largest ($0.25 an hour) and large
machines were reading small files."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import fleet  # noqa: E402


def job(scope, slot, mem=8):
    return dict(id=f"{scope}__{slot}", scope=scope, slot=slot, mem=mem, size=f"s-{mem}gb",
                enqueued_at="2026-12-12T07:00:00Z", url=f"https://example.org/{slot}.json.gz")


def test_a_rented_machine_takes_only_files_that_need_its_size():
    for mem in (8, 16, 32):
        assert fleet.takes(job("ny", "f", mem=mem), mem)
    assert not fleet.takes(job("ny", "small", mem=8), 32)
    assert not fleet.takes(job("ny", "small", mem=8), 16)
    assert not fleet.takes(job("ny", "middle", mem=16), 32)


def test_a_file_never_goes_to_a_machine_too_small_for_it():
    assert not fleet.takes(job("ny", "big", mem=32), 16)
    assert not fleet.takes(job("dfw", "big", mem=32), 8)


def test_any_machine_that_fits_takes_a_live_dfw_file():
    assert fleet.takes(job("dfw", "molina", mem=8), 32)


def test_a_large_machine_starting_up_does_not_cover_a_small_file():
    """The launcher still rents a small machine for the small file while a large machine is starting up."""
    small, big = job("ny", "small", mem=8), job("ny", "big", mem=32)
    jobs = {small["id"]: small, big["id"]: big}
    booting = [(1, "upfront-fleet-32g-x", fleet.iso(), "s-8vcpu-32gb-amd")]
    want = fleet.plan(jobs, {}, set(), booting, free=10)
    assert [(size, j["id"]) for size, j in want] == [("s-8gb", "ny__small")]


def test_the_worker_uses_the_same_rule():
    src = (ROOT / "insurers" / "worker.py").read_text()
    assert 'fleet.takes(j, who["mem"]) if rented else' in src
