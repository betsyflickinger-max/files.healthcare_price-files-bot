"""Keep a second copy, in Backblaze, of the files the website itself writes to Cloudflare R2 (Dec 14, 2026; Betsy asked).

Why: since the bot moved to Backblaze (Nov 11, 2026) R2 is only the website's bucket. Almost everything on it is a
copy of a Backblaze file (bot/site_r2.py). The exception is what the website writes there itself, which exists
nowhere else: tester visits and events, sign-ups, and the control center's editable plan and invite list
(site_r2.SITE_WRITES). A Dec 14 check found 259 tester logs and 1 sign-up on R2 only.

What it does (R2 -> Backblaze, copy only, never deletes on either side, never writes to R2):
  for every file under site_r2.SITE_WRITES, copy it to the same name in Backblaze when Backblaze lacks it, its size
  differs, or R2's copy is newer than Backblaze's. Each copy's size is checked afterwards.
R2 stays the original: the website and the bot keep reading and writing these files on R2 (board/visitors.py), and
site_r2 never copies them back (it skips SITE_WRITES). site/deploy/MOVED.txt is NOT copied: it is a marker that
belongs on R2 only (site/pages_spill.py).
While STORAGE_ENDPOINT is empty the bot's storage IS R2 and this does nothing.

  python bot/site_writes_backup.py [--dry]
Env: the same as bot/site_r2.py.
"""

import sys
import time

from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError

import site_r2


def _all(c, b, name):
    """{key: (size, time)} for one SITE_WRITES name: a folder (ends in /) is listed, a single file is looked up."""
    if not name.endswith("/"):
        h = site_r2._head(c, b, name)
        return {name: h} if h else {}
    out = {}
    for pg in c.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=name):
        for o in pg.get("Contents", []):
            out[o["Key"]] = (o["Size"], o["LastModified"].timestamp())
    return out


def _copy(r2, rb, b2, bb, k):
    """Stream one file R2 -> Backblaze with the same content type etc., then check the size that landed."""
    r = r2.get_object(Bucket=rb, Key=k)
    extra = {
        n: r[n]
        for n in (
            "ContentType",
            "CacheControl",
            "ContentEncoding",
            "ContentDisposition",
        )
        if r.get(n)
    }
    if r.get("Metadata"):
        extra["Metadata"] = r["Metadata"]
    b2.upload_fileobj(r["Body"], bb, k, ExtraArgs=extra)
    got = site_r2._head(b2, bb, k)
    if not got or got[0] != r["ContentLength"]:
        raise RuntimeError(
            f"{k}: Backblaze has {got and got[0]} bytes, R2 sent {r['ContentLength']}"
        )


def backup(dry=False, log=site_r2._say):
    if not site_r2.enabled():
        log("site_writes_backup: the bot still uses R2 directly; nothing to copy")
        return None
    t0 = time.time()
    (b2, bb), (r2, rb) = site_r2.src(), site_r2.dst()
    todo, seen = [], 0
    for name in site_r2.SITE_WRITES:
        on_r2, on_b2 = (
            _all(r2, rb, name),
            _all(b2, bb, name),
        )  # a listing error raises: never copy from a partial picture
        seen += len(on_r2)
        need = [
            k
            for k, (sz, t) in on_r2.items()
            if k not in on_b2 or on_b2[k][0] != sz or t > on_b2[k][1]
        ]
        log(
            f"site_writes_backup:   {name}  {len(on_r2):,} on R2, {len(need):,} to copy"
        )
        todo += need
    stats = {"on_r2": seen, "to_copy": len(todo), "copied": 0, "failed": []}
    if dry:
        stats["sample"] = todo[:10]
        log(f"site_writes_backup (dry run): {stats}")
        return stats
    for k in todo:
        try:
            _copy(r2, rb, b2, bb, k)
            stats["copied"] += 1
        except (
            Boto3Error,
            BotoCoreError,
            ClientError,
            RuntimeError,
            OSError,
        ) as e:  # keep going; report at the end
            stats["failed"].append(f"{k}: {repr(e)[:160]}")
    stats["seconds"] = round(time.time() - t0)
    log(
        f"site_writes_backup: {stats['copied']:,} of {len(todo):,} files copied to Backblaze, "
        f"{len(stats['failed'])} failed, {stats['seconds']} s"
    )
    if stats["failed"]:
        raise RuntimeError(
            f"site_writes_backup: {len(stats['failed'])} of {len(todo)} copies failed, e.g. {stats['failed'][0]}"
        )
    return stats


if __name__ == "__main__":
    backup(dry="--dry" in sys.argv[1:])
