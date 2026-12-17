"""One shared work queue for every rented machine (Oct 14, 2026).

Before: each machine was handed a fixed list of files when it was rented. A machine with 12 files worked through them
one by one while machines that had finished deleted themselves, and their slots sat empty until the next pass.

Now: every file waiting to be read is one job in R2 (bot/fleet/queue/). A machine claims the next job it is big
enough for, reads it, marks it done, and claims another. When nothing is left that it can take, it deletes itself.
The launcher (insurers/bot.py, every 10 minutes and whenever a machine finishes) rents one machine per unclaimed
job, up to the account's live machine limit, so every slot stays busy and nothing sits idle.

  bot/fleet/queue/<id>.json    a job: scope, slot, url, which machine size it needs, where its result goes
  bot/fleet/claims/<id>.json   who is reading it: machine id and name, when it started, last heartbeat
  bot/fleet/logs/<machine>.txt each machine's log

A claim is made with a "create only if it doesn't exist yet" write, so two machines can never take the same job.
Machines refresh their claim every few minutes; a claim whose machine is gone is cleared and the job goes back in
line (twice at most, then it is reported as failed so a file that crashes machines can't loop forever).
"""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlsplit

from botocore.exceptions import ClientError

Q, C, L = "bot/fleet/queue/", "bot/fleet/claims/", "bot/fleet/logs/"
NAME = "upfront-fleet-"        # every queue machine's name starts with this (and carries the droplets.TAG tag)
HEARTBEAT_SECS = 300           # machines refresh their claim this often
GONE_MINS = 20                 # a claim with no heartbeat for this long, whose machine no longer exists, is cleared
BOOT_MINS = 20                 # a new machine gets this long to install and claim its first job
MAX_ATTEMPTS = 2               # machines that died mid-file before the file is reported as failed
ST_ROOM = 4                    # while the seven-state website build runs, leave this many slots free for it
# Oct 18, 2026 (Betsy OK'd): small files (jobs that fit 8 GB) are read for free on GitHub's machines
# (.github/workflows/gha-fleet.yml, the repo is public). The launcher leaves them alone for GHA_GRACE_MIN after they are
# queued, so it only rents a DigitalOcean machine for one if the GitHub lane is down or behind.
GHA_LANE = True
GHA_MAX_MEM = 8
GHA_GRACE_MIN = 90


def now():
    return datetime.now(timezone.utc)


def iso(t=None):
    return (t or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_mins(stamp):
    try:
        return (now() - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds() / 60
    except Exception:
        return 1e9


def mem_gb(size):
    """Memory of a DigitalOcean size slug, e.g. s-8vcpu-32gb-amd -> 32."""
    m = re.search(r"(\d+)gb", size or "")
    return int(m.group(1)) if m else 8


def job_id(scope, slot):
    return f"{scope}__{slot}"


# ---- reading and writing the queue ----

def _keys(s3, b, prefix):
    out = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=prefix):
        out += [o["Key"] for o in page.get("Contents", [])]
    return out


def _get(s3, b, key):
    try:
        return json.loads(s3.get_object(Bucket=b, Key=key)["Body"].read())
    except ClientError:
        return None


# Oct 22, 2026: read the queue's job files 32 at a time. One at a time, the 5,100+ Healthfirst jobs took ~15 minutes
# to read, and every machine read the whole queue before each file: 25 machines spent most of their time listing
# (one file being read at a time), and the 10-minute insurer pass ran out its 60 minutes before reaching most areas.
GET_THREADS = 32


def _get_many(s3, b, keys):
    with ThreadPoolExecutor(GET_THREADS) as ex:
        return list(zip(keys, ex.map(lambda k: _get(s3, b, k), keys)))


# Oct 24, 2026: with ~11,000 jobs in line (Healthfirst NY + the western contract files), every machine read every job
# file before each claim, and each of the 16 area passes did too, so machines spent most of their time reading the queue
# and a full check ran ~2 hours. A job file only changes when it is rewritten (then its ETag changes), so jobs() now
# lists the keys with their ETags and fetches only new or changed files. The cache lives in memory (a machine's loop)
# and in a small file (JOB_CACHE), so the area passes of one GitHub run share it.
import os as _os
JOB_CACHE = _os.environ.get("FLEET_JOB_CACHE", "/tmp/fleet_jobs_cache.json")
_JOBS = {}   # key -> [etag, job]
# Dec 15, 2026 (Betsy OK'd): tickets that are listed in the queue but could not be read on the last jobs() call (storage
# answered "SlowDown", a daily cap, or any other error). _get() gives None for those just as for a ticket that is gone,
# so the bot saw "no ticket and no result" for files still waiting in line and counted a failed try. Three of those and
# it gave up on a file no machine had touched (az pl-1if and b1 pl-4hi, Dec 12, while storage was refusing downloads).
_UNREAD = set()   # job ids


def unread_jobs():
    """Job ids whose ticket is in the queue listing but could not be read just now. They are waiting, not gone."""
    return set(_UNREAD)


def jobs(s3, b):
    """Every job in the queue: {id: job}."""
    global _JOBS
    if not _JOBS:
        try:
            _JOBS = json.load(open(JOB_CACHE))
        except Exception:
            _JOBS = {}
    listed = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=Q):
        for o in page.get("Contents", []):
            listed[o["Key"]] = o.get("ETag", "")
    need = [k for k, e in listed.items() if k not in _JOBS or _JOBS[k][0] != e or not e]
    for k, j in _get_many(s3, b, need):
        if j:
            _JOBS[k] = [listed[k], j]
    _JOBS = {k: v for k, v in _JOBS.items() if k in listed}
    _UNREAD.clear()
    _UNREAD.update(k[len(Q):-len(".json")] for k in listed if k not in _JOBS)
    try:
        tmp = JOB_CACHE + ".tmp"
        json.dump(_JOBS, open(tmp, "w"))
        _os.replace(tmp, JOB_CACHE)
    except Exception:
        pass
    return {v[1]["id"]: v[1] for v in _JOBS.values() if v[1]}


def claims(s3, b):
    """Every current claim: {id: claim}."""
    return {k[len(C):-len(".json")]: c for k, c in _get_many(s3, b, _keys(s3, b, C)) if c}


def put_job(s3, b, job):
    job.setdefault("enqueued_at", iso())
    job.setdefault("attempts", 0)
    s3.put_object(Bucket=b, Key=Q + job["id"] + ".json", Body=json.dumps(job).encode())


def _cond_writes():
    """Nov 9, 2026: Backblaze B2 doesn't support "create only if new" (If-None-Match); it drops the connection
    (b2-cutover test). On B2 every create-only write uses the write, wait and check path instead."""
    return "backblaze" not in "".join(_os.environ.get("STORAGE_ENDPOINT", "").split()).lower()


def create_only(s3, b, key, body, owner):
    """Create key with body; True only for the one writer that ends up owning it. owner(content) -> bool says
    whether the stored content is ours. Uses If-None-Match where the storage supports it; otherwise checks
    the key is free, writes, waits 3 s and re-reads (storage is strongly consistent, so the last writer wins
    and every other writer sees someone else's content and backs off)."""
    if _cond_writes():
        try:
            s3.put_object(Bucket=b, Key=key, Body=body, IfNoneMatch="*")
            c = _get(s3, b, key)
            return bool(c) and owner(c)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("PreconditionFailed", "ConditionalRequestConflict") or status in (409, 412):
                return False
            if code not in ("NotImplemented",) and status != 501:
                raise
    if _get(s3, b, key):
        return False
    s3.put_object(Bucket=b, Key=key, Body=body)
    time.sleep(3)
    c = _get(s3, b, key)
    return bool(c) and owner(c)


def claim(s3, b, jid, me):
    """Take a job. True only for the one machine whose write created the claim."""
    body = json.dumps(dict(me, claimed_at=iso(), heartbeat=iso())).encode()
    return create_only(s3, b, C + jid + ".json", body,
                       lambda c: str(c.get("droplet_id")) == str(me.get("droplet_id")) and c.get("name") == me.get("name"))


def heartbeat(s3, b, jid, me, claimed_at, progress_at=""):
    """progress_at (Dec 5, 2026): when this machine last finished an area of the shared read this job belongs to."""
    c = dict(me, claimed_at=claimed_at, heartbeat=iso())
    if progress_at:
        c["progress_at"] = progress_at
    s3.put_object(Bucket=b, Key=C + jid + ".json", Body=json.dumps(c).encode())


def stuck_from(claim):
    """The time the bot's "no result in 48 hours" rule counts from: the start of the read, or, for a shared read that
    has already delivered an area's tables, the last time it delivered one. Dec 5, 2026: a six-area read of Cigna's
    December file took 25 hours to read and up to 9 hours per area to split, so it was deleted at hour 48 while still
    delivering."""
    return max(claim.get("progress_at") or "", claim.get("claimed_at") or "")


# Dec 9, 2026 (Betsy OK'd): a read shared by several areas that has not recorded its first area yet gets 72 hours, not
# 48. Aetna's four December files for 13 areas: about 24 hours to read one file for three areas, then 3 to 5 hours
# per area to write its rows; the six-area reads had recorded no area at hour 36. Once the first area is recorded the
# clock restarts from it (stuck_from) and the usual limit applies again. A file read for one area keeps the usual limit.
SHARED_FIRST_HOURS = 72


def stuck_limit(claim, all_claims, base):
    """Hours a machine may go without a result before the bot counts the read as stuck. `base` is the usual limit."""
    did = claim.get("droplet_id")
    shared = did is not None and sum(1 for c in all_claims.values() if c.get("droplet_id") == did) > 1
    return max(base, SHARED_FIRST_HOURS) if shared and not claim.get("progress_at") else base


def finish(s3, b, jid):
    """The job's result is saved: take it out of the queue."""
    for k in (Q + jid + ".json", C + jid + ".json"):
        try:
            s3.delete_object(Bucket=b, Key=k)
        except ClientError:
            pass


def release(s3, b, jid):
    """Give a job back without finishing it (e.g. a website build started)."""
    try:
        s3.delete_object(Bucket=b, Key=C + jid + ".json")
    except ClientError:
        pass


# ---- what may run right now ----

def held_scopes(s3, b, all_jobs, names):
    """Scopes whose files must not be read right now, with the reason.
    - an area's hold.txt is set (e.g. while a website build reads its tables)
    - a website build is running that reads that area's tables: the seven-state build (upfront-site-st-*) reads only
      s7; any other build reads DFW and Texas tables (same rule the launcher has used since Oct 14)."""
    held, seen = {}, set()
    for j in all_jobs.values():
        sc = j["scope"]
        # Oct 22, 2026: each area's hold file is read once per pass. It was read again for every job of an area that
        # isn't held: 5,100+ reads (~14 minutes) per pass with Healthfirst's files in the queue.
        if sc in held or (sc, j.get("kind", "insurer")) in seen:
            continue
        seen.add((sc, j.get("kind", "insurer")))
        try:
            txt = s3.get_object(Bucket=b, Key=j["hold_key"])["Body"].read().decode().strip()
        except ClientError:
            txt = ""
        if txt:
            held[sc] = f"on hold: {txt[:120]}"
            continue
        if j.get("kind", "insurer") != "insurer":  # website builds read insurer tables only
            continue
        # Oct 15, 2026: hospital-page machines (upfront-site-hosp-*) read hospital files and finished page data, never
        # insurer tables, so they don't hold the queue (four of them held 55 seven-state re-reads for no reason).
        # Oct 16, 2026: each state build reads only its own area's tables: st-* = seven states (s7), stnc-* = North
        # Carolina (nc). The North Carolina build was holding 78 seven-state Anthem files for no reason.
        site = [n for n in names if n.startswith("upfront-site-") and not n.startswith("upfront-site-hosp-")]
        if sc not in ("dfw", "tx"):   # Oct 16: any state scope (s7, nc, ct, ...) is held only by its own build
            pre = "upfront-site-st-" if sc == "s7" else f"upfront-site-st{sc}-"
            builds = [n for n in site if n.startswith(pre)]
        else:
            # Oct 19, 2026: only the DFW monthly build (upfront-site-YYYY-MM-*) and Texas builds (upfront-site-tx-*)
            # read DFW/Texas tables. State builds with other ids (e.g. upfront-site-practice-ga-1-georgia-c3) were
            # counted as DFW builds and held 3 DFW files with 10 slots free.
            builds = [n for n in site if re.match(r"upfront-site-(\d{4}-\d{2}[a-z]?|tx)-", n)]
        if builds:
            held[sc] = f"waiting: a website build is running ({len(builds)} machines)"
    return held


# Oct 20, 2026 (Betsy: "move it ahead of them"): areas whose new files go to the front of the line, ahead of every
# other area's new files. Re-reads of unchanged files still come last. Empty the tuple to go back to plain order.
# Oct 29, 2026: hosts that block when many of our machines download at once. Geisinger's mrf.thehealthplan.com
# turned away 11-20 machines at a time; each sat in download back-off at 1-7% CPU holding a rented slot (DFW and
# Texas files waited behind them) and 700+ files failed. At most this many machines read from such a host at once.
HOST_CAPS = {"mrf.thehealthplan.com": 2, "www.molinahealthcare.com": 3}   # Molina WA: HTTP 403 on some files Oct 24-25


def host(j):
    try:
        return (urlsplit(j.get("url") or "").hostname or "").lower()
    except Exception:
        return ""


# Nov 2, 2026: a host that trickled a download ("download too slow", pipeline/common.py) is paused: no machine starts
# another of its files for PAUSE_HOURS, so its slots go to files that move. Its files keep their place and their tries.
HOST_PAUSE, PAUSE_HOURS = "bot/fleet/host_pause/", 2   # Nov 2, 2026 (Betsy): 6 -> 2 h, with the 10-min speed check


# Dec 17, 2026 (Betsy: "figure out the Geisinger issue so we don't have to deal with it again"): sites whose firewall
# refuses cloud machines outright. Geisinger's mrf.thehealthplan.com answers a home network and sends "403 Request
# blocked" (its CloudFront firewall) to DigitalOcean, GitHub and other data-center networks, whatever the request looks
# like. Trying again 2 hours later changes nothing: for six weeks two machines spent 7.5 minutes each on a refusal every
# 2 hours and ~3,250 files never left the line. After a refusal such a site is left alone for this many hours, so it is
# tried about once a day. The day it answers, its files are read like any others (nothing to switch back on).
HOST_HOLD = {"mrf.thehealthplan.com": 24}


def refusal_hours(h):
    """Hours a site is left alone after it refuses a download (HTTP 401/403/429 on every try)."""
    return HOST_HOLD.get(h, PAUSE_HOURS)


def pause_host(s3, b, h, why="", hours=None):
    until = time.time() + (hours or PAUSE_HOURS) * 3600
    s3.put_object(Bucket=b, Key=HOST_PAUSE + h, Body=json.dumps({"until": until, "until_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until)), "why": why[:300]}).encode())


def paused_hosts(s3, b):
    """{host: until (epoch seconds)} for hosts still paused."""
    out = {}
    try:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=HOST_PAUSE):
            for o in page.get("Contents", []):
                try:
                    u = float(json.loads(s3.get_object(Bucket=b, Key=o["Key"])["Body"].read())["until"])
                except Exception:
                    continue
                if u > time.time():
                    out[o["Key"][len(HOST_PAUSE):]] = u
    except Exception as e:
        print("host pause check failed:", repr(e)[:150], flush=True)
    return out


def host_counts(all_jobs, all_claims):
    """{host: machines reading from it now}, capped hosts only."""
    n = {}
    for jid in all_claims:
        h = host(all_jobs.get(jid) or {})
        if h in HOST_CAPS:
            n[h] = n.get(h, 0) + 1
    return n


def under_cap(js, counts):
    """Keep jobs (in order) while their host is under its cap, counting the ones kept."""
    n, out = dict(counts), []
    for j in js:
        h = host(j)
        if h in HOST_CAPS:
            if n.get(h, 0) >= HOST_CAPS[h]:
                continue
            n[h] = n.get(h, 0) + 1
        out.append(j)
    return out


TOP_SCOPES = ("c1",)   # Oct 24, 2026 (Betsy OK'd): Upper Midwest (MI ND SD IA MN NE KS) ahead of the Northeast and West groups
FIRST_SCOPES = ("ar", "b1", "la", "b4", "az", "c1", "c2", "c3")   # Oct 22, 2026: Maryland, New Mexico, Montana next (Betsy OK'd batches 1-2)


LIVE_SCOPES = ("dfw",)   # Dec 1, 2026: the live DFW board's new files go first. On Dec 1 all 66 DFW files (Molina's since
                         # Nov 27, Aetna's and Christus's November files) sat at places 4,224 to 4,782 of 4,935, behind
                         # every FIRST_SCOPES file, so the live site stayed a month behind while other states were read.


def order(js):
    """Claim and rent in this order: new files before re-reads of unchanged files, then the live DFW board's files
    (LIVE_SCOPES), then FIRST_SCOPES' files, then the biggest first (they take longest), then the oldest in line."""
    return sorted(js, key=lambda j: (bool(j.get("backfill")), j.get("scope") not in LIVE_SCOPES,
                                     j.get("scope") not in FIRST_SCOPES, j.get("scope") not in TOP_SCOPES,
                                     -j.get("mem", 8), j.get("enqueued_at", "")))


def takes(j, mem):
    """Dec 14, 2026 (Betsy OK'd): may a RENTED machine with `mem` GB take job j? Only files that need its size: a
    file that fits a machine half as big waits for that cheaper machine (the launcher rents each file the size it
    asks for). On Dec 12, 18,661 of 18,720 waiting files needed only the smallest machine ($0.07 an hour) while 72 of
    100 slots held the largest ($0.25 an hour), and large machines were reading small files. The live DFW board's
    files (LIVE_SCOPES) are the exception: any machine that fits takes them, so DFW never waits for a new machine."""
    need = j.get("mem", 8)
    return need <= mem and (need * 2 > mem or j.get("scope") in LIVE_SCOPES)


# ---- the launcher's side ----

def reap(s3, b, all_jobs, all_claims, alive, results):
    """Clear claims whose machine is gone. The job goes back in line, or after MAX_ATTEMPTS is reported failed.
    `alive` = ids of machines that exist now. `results(job, res)` saves a result marker for a failed job."""
    notes = []
    for jid, c in list(all_claims.items()):
        j = all_jobs.get(jid)
        if j is None:  # its job is already finished or removed
            if age_mins(c.get("heartbeat", "")) > GONE_MINS:
                release(s3, b, jid)
                all_claims.pop(jid)
            continue
        if str(c.get("droplet_id")) in alive or age_mins(c.get("heartbeat", "")) < GONE_MINS:
            continue
        release(s3, b, jid)
        all_claims.pop(jid)
        j["attempts"] = int(j.get("attempts", 0)) + 1
        if j["attempts"] >= MAX_ATTEMPTS:
            results(j, dict(slot=j["slot"], url=j["url"], ok=False, finished_at=iso(),
                            error=f"the machine reading this file stopped {j['attempts']} times (last: {c.get('name')})"))
            finish(s3, b, jid)
            all_jobs.pop(jid)
            notes.append(f"{jid}: failed after {j['attempts']} machines stopped")
        else:
            put_job(s3, b, j)
            notes.append(f"{jid}: machine {c.get('name')} is gone; back in line")
    return notes


D = "bot/fleet/dedicated/"     # Oct 18, 2026: always-on servers (Hetzner) write <name>.json {mem, at, busy} every minute


def idle_dedicated(s3, b, all_claims):
    """Memory (GB) of each always-on worker that checked in during the last 5 minutes and holds no claim: the launcher
    leaves it a waiting job instead of renting a machine for it."""
    busy = {c.get("name") for c in all_claims.values()}
    out = []
    try:
        for pg in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=D):
            for o in pg.get("Contents", []):
                w = json.loads(s3.get_object(Bucket=b, Key=o["Key"])["Body"].read())
                if age_mins(w.get("at", "")) < 5 and w.get("name") not in busy:
                    out.append(int(w.get("mem", 0)))
    except Exception:
        pass
    return sorted(out, reverse=True)


# Dec 9, 2026 (Betsy): the DFW reserve. When this month's card spending is within the reserve of the cap
# (droplets.reserve_only), the bot writes this note on every pass; while it is fresh, machines are rented for, and rented
# machines take, only new files of RESERVE_SCOPES. On Dec 9 website builds and the other areas' Aetna reads were 92% of
# $8.13 an hour and DFW was $0.
RESERVE_NOTE = "bot/fleet/dfw_only.json"
RESERVE_SCOPES = ("dfw",)
RESERVE_FRESH_MINS = 45        # the bot's fill pass runs every 10 minutes; a note older than this no longer counts


def set_reserve(s3, b, on):
    """The bot records whether the reserve is on (never deleted: off is written as off)."""
    s3.put_object(Bucket=b, Key=RESERVE_NOTE, Body=json.dumps({"on": bool(on), "at": time.time()}).encode())


def reserve_on(s3, b):
    """True while the bot's last note says the reserve is on and is fresh. Unreadable or stale = off."""
    try:
        w = json.loads(s3.get_object(Bucket=b, Key=RESERVE_NOTE)["Body"].read())
        return bool(w.get("on")) and time.time() - float(w.get("at", 0)) < RESERVE_FRESH_MINS * 60
    except Exception:
        return False


def reserve_jobs(js):
    """The jobs that may start while the reserve is on: new files of the live DFW board (not re-reads)."""
    return [j for j in js if j.get("scope") in RESERVE_SCOPES and not j.get("backfill")]


def plan(all_jobs, all_claims, held, machines, free, dedicated=(), reserve=False, paused=()):
    """Which machines to rent. `machines` = this queue's machines that exist now: [(id, name, created_at, size)].
    Machines still starting up (no claim yet, younger than BOOT_MINS) count as already covering a job, so the same
    job never gets two new machines. Returns a list of (size, job) - one machine per unclaimed job, biggest first,
    at most `free` of them."""
    waiting = order([j for jid, j in all_jobs.items() if jid not in all_claims and j["scope"] not in held
                     and not (GHA_LANE and j.get("kind", "insurer") == "insurer" and j.get("mem", 8) <= GHA_MAX_MEM
                              and not j.get("nogha")
                              and age_mins(j.get("enqueued_at", "")) < GHA_GRACE_MIN)])
    waiting = under_cap(waiting, host_counts(all_jobs, all_claims))   # no rented machine for a file over its host's cap
    # Dec 17, 2026: nor for a file whose site is paused (paused_hosts). No machine takes such a file (worker.py), so the
    # ones rented for it started, found nothing they could read and deleted themselves (seen Dec 10, 11 and 17).
    waiting = [j for j in waiting if host(j) not in paused]
    if reserve:   # Dec 9, 2026: inside the DFW reserve, rent for new DFW files only
        waiting = reserve_jobs(waiting)
    busy = {str(c.get("droplet_id")) for c in all_claims.values()}
    booting = sorted((m for m in machines if str(m[0]) not in busy and age_mins(m[2]) < BOOT_MINS),
                     key=lambda m: -mem_gb(m[3]))
    for m in booting:  # each starting machine will take the biggest waiting job it can (fleet.takes)
        for j in waiting:
            if takes(j, mem_gb(m[3])):
                waiting.remove(j)
                break
    for mem in dedicated:  # an idle always-on server takes the biggest waiting job it can, within a couple of minutes
        for j in waiting:
            if j.get("mem", 8) <= mem:
                waiting.remove(j)
                break
    return [(j["size"], j) for j in waiting[:max(free, 0)]]


def build_shortfall(s3, b):
    """Oct 24, 2026: page builds below their machine floor (orchestrate_states.py writes bot/fleet/build_floor.json each
    5-minute pass): {build id: (slots short, gen)}. Notes older than 20 minutes are ignored (build stopped)."""
    try:
        fs = json.loads(s3.get_object(Bucket=b, Key="bot/fleet/build_floor.json")["Body"].read())
    except Exception:
        return {}
    return {bid: (int(v.get("short", 0)), int(v.get("gen", 0))) for bid, v in fs.items()
            if time.time() - float(v.get("at", 0)) < 20 * 60 and int(v.get("short", 0)) > 0}


def link_name(url):
    """The file name a link points at. Nov 15, 2026: ConnectiCare's links are .../Home/GetFile?FileName=<name>&..., so
    the name is in the query, not the path (path-only naming gave every ConnectiCare file the table name "GetFile").
    Same function in insurers/fleet.py and insurers/pipeline/common.py."""
    from urllib.parse import parse_qs, urlsplit
    u = urlsplit(url)
    q = {k.lower(): v for k, v in parse_qs(u.query).items()}
    return q["filename"][0] if q.get("filename") else u.path.rsplit("/", 1)[-1]


def link_key(url):
    """What makes two links the same file: the link without its query (signed links change), plus the file name when
    the name lives in the query (ConnectiCare)."""
    base = url.split("?")[0]
    n = link_name(url)
    return base if base.endswith("/" + n) else f"{base}?FileName={n}"
