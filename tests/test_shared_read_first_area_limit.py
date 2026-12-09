"""Dec 9, 2026: a shared read that has recorded no area yet gets 72 hours before the bot counts it stuck; a single-area
read, and a shared read that has already recorded an area, keep the usual 48."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "insurers"))
import fleet  # noqa: E402


def test_shared_read_with_no_area_yet_gets_72_hours():
    cl = {"ar__x": dict(droplet_id=1, claimed_at="2026-12-08T08:07:20Z"),
          "az__x": dict(droplet_id=1, claimed_at="2026-12-08T08:07:20Z"),
          "c2__y": dict(droplet_id=2, claimed_at="2026-12-08T19:33:15Z")}
    assert fleet.stuck_limit(cl["ar__x"], cl, 48) == 72
    assert fleet.stuck_limit(cl["az__x"], cl, 48) == 72


def test_single_area_read_keeps_the_usual_limit():
    cl = {"ar__x": dict(droplet_id=1), "az__x": dict(droplet_id=1), "c2__y": dict(droplet_id=2)}
    assert fleet.stuck_limit(cl["c2__y"], cl, 48) == 48
    assert fleet.stuck_limit(dict(name="m"), {"a": dict(name="m"), "b": dict(name="m")}, 48) == 48   # no machine id: usual


def test_shared_read_that_recorded_an_area_keeps_the_usual_limit():
    cl = {"nc__x": dict(droplet_id=1, progress_at="2026-12-09T10:17:08Z"),
          "s7__x": dict(droplet_id=1, progress_at="2026-12-09T10:17:08Z")}
    assert fleet.stuck_limit(cl["s7__x"], cl, 48) == 48
