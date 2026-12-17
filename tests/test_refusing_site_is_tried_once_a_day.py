"""A site that refuses cloud machines is tried once a day, and no machine is rented for a paused site's files
(Dec 17, 2026, Betsy: "figure out the Geisinger issue so we don't have to deal with it again").

Geisinger's mrf.thehealthplan.com sends "403 Request blocked" to data-center networks. Before this, its ~3,250 files
were tried every 2 hours (two machines, 7.5 minutes each, always refused), and the launcher kept renting small machines
for files no machine would take while the site was paused."""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import fleet  # noqa: E402

GEISINGER = "mrf.thehealthplan.com"


def job(slot, host="example.org", mem=8):
    return dict(id=f"c2__{slot}", scope="c2", slot=slot, mem=mem, size=f"s-{mem}gb", nogha=True,
                enqueued_at="2026-12-12T07:00:00Z", url=f"https://{host}/content/MRF/{slot}.json")


class Store:
    def __init__(self):
        self.put = {}

    def put_object(self, Bucket, Key, Body):
        self.put[Key] = json.loads(Body)


def test_no_machine_is_rented_for_a_paused_sites_files():
    js = {j["id"]: j for j in (job("g1", GEISINGER), job("g2", GEISINGER), job("other"))}
    want = fleet.plan(js, {}, set(), [], free=10, paused={GEISINGER: time.time() + 3600})
    assert [j["slot"] for _, j in want] == ["other"]


def test_once_the_pause_is_over_its_files_get_machines_again_up_to_the_sites_limit():
    js = {j["id"]: j for j in (job("g1", GEISINGER), job("g2", GEISINGER), job("g3", GEISINGER))}
    want = fleet.plan(js, {}, set(), [], free=10, paused={})
    assert len(want) == fleet.HOST_CAPS[GEISINGER]


def test_a_site_that_refuses_cloud_machines_is_left_alone_for_a_day_and_others_for_two_hours():
    assert fleet.refusal_hours(GEISINGER) == 24
    assert fleet.refusal_hours("www.molinahealthcare.com") == fleet.PAUSE_HOURS == 2


def test_the_pause_is_written_for_the_hours_asked():
    s3 = Store()
    fleet.pause_host(s3, "b", GEISINGER, "HTTP 403", fleet.refusal_hours(GEISINGER))
    fleet.pause_host(s3, "b", "slow.example.org", "download too slow")
    left = lambda h: (s3.put[fleet.HOST_PAUSE + h]["until"] - time.time()) / 3600
    assert 23.9 < left(GEISINGER) <= 24
    assert 1.9 < left("slow.example.org") <= 2
