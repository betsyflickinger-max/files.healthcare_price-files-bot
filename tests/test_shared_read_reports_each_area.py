"""Dec 5, 2026: one read of a national file serves up to six areas, and the areas' tables are written one after
another. Every area's result used to be recorded only after the last area. Cigna's December Open Access Plus and
Pathwell files took 25 hours to read and 3 to 9 hours per area to split: DFW's tables were uploaded at hour 29, but
the bot deletes a machine that has given no result for 48 hours, so DFW was counted failed and queued for another read.
Now each area is recorded as soon as its tables are uploaded, and the 48 hours count from the last area delivered."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "test")
import fleet  # noqa: E402
import worker  # noqa: E402


def setup(monkeypatch, tmp_path, fail=()):
    """A finished shared read for dfw, ct and n5, with the split and the upload replaced by stand-ins that note the
    order things happen in."""
    events = []
    monkeypatch.setattr(worker, "DATA", tmp_path)
    monkeypatch.setattr(worker, "log", lambda *a: None)
    monkeypatch.setattr(worker, "split_area",
                        lambda scope_file, pairs: (events.append(("split", Path(scope_file).stem)), "killed" if Path(scope_file).stem in fail else "")[1])

    def publish(j, out, new, res, r_, m_, extra, cf, t0):
        events.append(("upload", j["scope"]))
        return dict(res, ok=True, rows=len(j["scope"]))
    monkeypatch.setattr(worker, "publish", publish)
    shared = [(dict(id=f"{a}__x", slot="x", url="https://insurer.example/x.json.gz", scope=a), tmp_path / f"{a}.parquet", f"data/{a}/")
              for a in ("dfw", "ct", "n5")]
    return events, shared


def run(shared, tmp_path, done):
    return worker.split_publish(shared, "2026-12-01_x", dict(table="2026-12-01_x"), tmp_path / "rates.parquet",
                                tmp_path / "memb.parquet", 0, done)


def test_each_area_is_recorded_before_the_next_area_is_split(monkeypatch, tmp_path):
    events, shared = setup(monkeypatch, tmp_path)
    out = run(shared, tmp_path, lambda j, r: events.append(("recorded", j["scope"], r["ok"])))
    assert events == [("split", "dfw"), ("upload", "dfw"), ("recorded", "dfw", True),
                      ("split", "ct"), ("upload", "ct"), ("recorded", "ct", True),
                      ("split", "n5"), ("upload", "n5"), ("recorded", "n5", True)]
    assert set(out) == {"dfw__x", "ct__x", "n5__x"} and all(r["ok"] for r in out.values())


def test_an_area_whose_split_fails_is_recorded_failed_and_the_others_still_get_tables(monkeypatch, tmp_path):
    events, shared = setup(monkeypatch, tmp_path, fail=("ct",))
    seen = {}
    out = run(shared, tmp_path, lambda j, r: seen.update({j["scope"]: r["ok"]}))
    assert seen == {"dfw": True, "ct": False, "n5": True}
    assert ("upload", "ct") not in events and ("upload", "n5") in events
    assert "killed" in out["ct__x"]["error"]


def test_a_result_that_cannot_be_recorded_yet_does_not_stop_the_other_areas(monkeypatch, tmp_path):
    events, shared = setup(monkeypatch, tmp_path)

    def done(j, r):
        if j["scope"] == "dfw":
            raise OSError("storage did not answer")
        events.append(("recorded", j["scope"]))
    out = run(shared, tmp_path, done)
    assert ("upload", "n5") in events and ("recorded", "ct") in events and ("recorded", "n5") in events
    assert out["dfw__x"]["ok"]   # still returned, so the worker records it after the last area as before


def test_without_a_recorder_nothing_changes(monkeypatch, tmp_path):
    events, shared = setup(monkeypatch, tmp_path)
    out = run(shared, tmp_path, None)
    assert [e for e in events if e[0] == "upload"] == [("upload", "dfw"), ("upload", "ct"), ("upload", "n5")] and len(out) == 3


class FakeS3:
    def __init__(self):
        self.saved = {}

    def put_object(self, Bucket, Key, Body):
        self.saved[Key] = json.loads(Body)


def test_heartbeat_carries_the_time_of_the_last_area_delivered():
    s3 = FakeS3()
    fleet.heartbeat(s3, "b", "ct__x", dict(name="m1", droplet_id=7), "2026-12-03T12:04:07Z")
    assert "progress_at" not in s3.saved[fleet.C + "ct__x.json"]
    fleet.heartbeat(s3, "b", "ct__x", dict(name="m1", droplet_id=7), "2026-12-03T12:04:07Z", "2026-12-04T16:52:37Z")
    c = s3.saved[fleet.C + "ct__x.json"]
    assert c["claimed_at"] == "2026-12-03T12:04:07Z" and c["progress_at"] == "2026-12-04T16:52:37Z" and c["name"] == "m1"


def test_the_48_hours_count_from_the_last_area_delivered():
    assert fleet.stuck_from(dict(claimed_at="2026-12-03T12:04:07Z")) == "2026-12-03T12:04:07Z"
    assert fleet.stuck_from(dict(claimed_at="2026-12-03T12:04:07Z", progress_at="2026-12-04T16:52:37Z")) == "2026-12-04T16:52:37Z"
    assert fleet.stuck_from(dict(claimed_at="2026-12-03T12:04:07Z", progress_at="")) == "2026-12-03T12:04:07Z"
    assert fleet.stuck_from({}) == ""   # no time at all still reads as "very old" to age_mins, as before
    assert fleet.age_mins(fleet.stuck_from({})) > 48 * 60
