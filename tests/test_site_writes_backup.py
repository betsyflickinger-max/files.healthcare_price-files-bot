"""site_writes_backup copies what the website wrote on R2 into Backblaze: only what is missing, a different size or
newer on R2; it never writes to R2 and never deletes (Dec 14, 2026)."""

import io
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
import site_r2
import site_writes_backup as swb


class Fake:
    """A tiny stand-in for one bucket: {key: (bytes, time)}."""

    def __init__(self, files, clock=1000.0, lose=()):
        self.f, self.clock, self.lose, self.calls = dict(files), clock, set(lose), []

    def get_paginator(self, _name):
        me = self

        class P:
            def paginate(self, Bucket, Prefix):
                import datetime

                yield {
                    "Contents": [
                        {
                            "Key": k,
                            "Size": len(b),
                            "LastModified": datetime.datetime.fromtimestamp(
                                t, datetime.timezone.utc
                            ),
                        }
                        for k, (b, t) in sorted(me.f.items())
                        if k.startswith(Prefix)
                    ]
                }

        return P()

    def get_object(self, Bucket, Key):
        b, _t = self.f[Key]
        return {
            "Body": io.BytesIO(b),
            "ContentLength": len(b),
            "ContentType": "application/json",
        }

    def upload_fileobj(self, body, Bucket, Key, ExtraArgs=None):
        self.calls.append(("upload", Key))
        data = body.read()
        self.f[Key] = (data[:1] if Key in self.lose else data, self.clock)

    def put_object(self, **kw):
        self.calls.append(("put", kw["Key"]))

    def delete_object(self, **kw):
        self.calls.append(("delete", kw["Key"]))


def setup(monkeypatch, r2_files, b2_files, lose=()):
    r2, b2 = Fake(r2_files), Fake(b2_files, lose=lose)
    monkeypatch.setattr(site_r2, "enabled", lambda: True)
    monkeypatch.setattr(site_r2, "src", lambda: (b2, "b2"))
    monkeypatch.setattr(site_r2, "dst", lambda: (r2, "r2"))
    monkeypatch.setattr(
        site_r2,
        "_head",
        lambda c, b, k: (len(c.f[k][0]), c.f[k][1]) if k in c.f else None,
    )
    return r2, b2


R2 = {
    "logs/preview-events/2026-11-18/a.json": (b"aaaa", 100.0),  # only on R2
    "logs/preview-visits/2026-11-18/b.json": (b"bb", 100.0),  # same on both
    "signups/weekly/c.json": (b"cccccc", 100.0),  # different size
    "control/plan.json": (b"plan-new", 900.0),  # same size, R2 newer
    "control/invites.json": (b"inv", 100.0),  # same size, Backblaze copy is later
    "site/deploy/MOVED.txt": (b"marker", 100.0),  # R2-only marker: must not be copied
    "site/every/x.json": (b"site", 100.0),
}  # a copy of a Backblaze file: not ours
B2 = {
    "logs/preview-visits/2026-11-18/b.json": (b"bb", 500.0),
    "signups/weekly/c.json": (b"old", 500.0),
    "control/plan.json": (b"plan-old", 500.0),
    "control/invites.json": (b"inv", 500.0),
}


def test_copies_only_what_backblaze_lacks_or_has_older(monkeypatch):
    r2, b2 = setup(monkeypatch, R2, B2)
    out = swb.backup(log=lambda *a: None)
    assert sorted(k for _op, k in b2.calls) == [
        "control/plan.json",
        "logs/preview-events/2026-11-18/a.json",
        "signups/weekly/c.json",
    ]
    assert (
        b2.f["control/plan.json"][0] == b"plan-new"
        and b2.f["signups/weekly/c.json"][0] == b"cccccc"
    )
    assert "site/deploy/MOVED.txt" not in b2.f and "site/every/x.json" not in b2.f
    assert out["on_r2"] == 5 and out["copied"] == 3 and not out["failed"]
    assert r2.calls == [] and not [
        c for c in b2.calls if c[0] != "upload"
    ]  # R2 untouched; nothing deleted anywhere
    b2.calls.clear()
    assert (
        swb.backup(log=lambda *a: None)["to_copy"] == 0 and b2.calls == []
    )  # a second run has nothing left to do


def test_dry_run_copies_nothing(monkeypatch):
    r2, b2 = setup(monkeypatch, R2, B2)
    out = swb.backup(dry=True, log=lambda *a: None)
    assert out["to_copy"] == 3 and b2.calls == [] and r2.calls == []


def test_a_copy_that_lands_short_fails_the_run(monkeypatch):
    setup(monkeypatch, R2, B2, lose=["signups/weekly/c.json"])
    with pytest.raises(RuntimeError, match="1 of 3 copies failed"):
        swb.backup(log=lambda *a: None)


def test_does_nothing_while_the_bot_still_writes_to_r2(monkeypatch):
    r2, b2 = setup(monkeypatch, R2, B2)
    monkeypatch.setattr(site_r2, "enabled", lambda: False)
    assert swb.backup(log=lambda *a: None) is None and b2.calls == [] and r2.calls == []
