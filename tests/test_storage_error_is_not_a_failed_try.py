"""Dec 15, 2026: the bot gave up on two Aetna December files (az pl-1if, b1 pl-4hi) that no machine had read. Each of the
three "fails" was counted on a pass where storage did not answer: a ticket that is in line but cannot be read looked the
same as a ticket that is gone, and a result that cannot be read looked the same as no result. Now only "no such file"
counts; on any other storage error the file is left as it is until the next pass."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import bot  # noqa: E402
import fleet  # noqa: E402

NOW = datetime(2026, 12, 12, 20, 0, tzinfo=timezone.utc)
SLOT = "aetna-2026-12-half-pl-1if"


def err(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "GetObject")


class S3:
    """objects: key -> dict (readable), or a ClientError to raise when it is read. Every key is listed."""
    def __init__(self, objects):
        self.objects = objects

    def get_paginator(self, _):
        s = self

        class Pg:
            def paginate(self, Bucket, Prefix):
                return [{"Contents": [{"Key": k, "ETag": "e-" + k} for k in s.objects if k.startswith(Prefix)]}]
        return Pg()

    def get_object(self, Bucket, Key):
        o = self.objects.get(Key)
        if o is None:
            raise err("NoSuchKey")
        if isinstance(o, Exception):
            raise o

        class Body:
            def read(self_inner):
                return json.dumps(o).encode()
        return {"Body": Body()}

    def put_object(self, **kw):
        pass

    def delete_object(self, **kw):
        pass


def setup(monkeypatch, tmp_path, objects):
    monkeypatch.setattr(fleet, "JOB_CACHE", str(tmp_path / "jobs.json"))
    monkeypatch.setattr(fleet, "_JOBS", {})
    monkeypatch.setattr(bot.droplets, "mine", lambda: [])
    monkeypatch.setattr(bot, "SCOPE", "az")
    m = dict(slot=SLOT, status="running", run_id="20261212-1059", launched_at="2026-12-12T10:59:09Z", fails="2",
             detail="in the machine queue, waiting for a free machine")
    return S3(objects), m


def ticket():
    return fleet.Q + fleet.job_id("az", SLOT) + ".json"


def result_key():
    return f"{bot.P}runs/20261212-1059/done/{SLOT}.json"


def test_ticket_in_line_but_unreadable_is_not_a_failed_try(monkeypatch, tmp_path):
    s3, m = setup(monkeypatch, tmp_path, {ticket(): err("SlowDown")})
    bot.collect(s3, "b", {SLOT: m}, NOW, False)
    assert m["status"] == "running" and m["fails"] == "2"


def test_result_that_cannot_be_read_is_not_a_failed_try(monkeypatch, tmp_path):
    s3, m = setup(monkeypatch, tmp_path, {result_key(): err("AccessDenied")})   # ticket gone: the machine finished
    bot.collect(s3, "b", {SLOT: m}, NOW, False)
    assert m["status"] == "running" and m["fails"] == "2"


def test_ticket_really_gone_and_no_result_still_counts(monkeypatch, tmp_path):
    s3, m = setup(monkeypatch, tmp_path, {})
    bot.collect(s3, "b", {SLOT: m}, NOW, False)
    assert m["status"] == "failed" and m["fails"] == "3"


def test_readable_ticket_is_still_waiting(monkeypatch, tmp_path):
    s3, m = setup(monkeypatch, tmp_path, {ticket(): dict(id=fleet.job_id("az", SLOT), slot=SLOT)})
    bot.collect(s3, "b", {SLOT: m}, NOW, False)
    assert m["status"] == "running" and m["fails"] == "2" and fleet.unread_jobs() == set()


def test_jobs_lists_what_it_could_not_read(monkeypatch, tmp_path):
    s3, _ = setup(monkeypatch, tmp_path, {ticket(): err("SlowDown")})
    assert fleet.jobs(s3, "b") == {}
    assert fleet.unread_jobs() == {fleet.job_id("az", SLOT)}
