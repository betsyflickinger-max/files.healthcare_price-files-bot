"""One-time restore of the records blanked on Dec 11, 2026 (Betsy OK'd writing it, Dec 15, 2026).

What happened: on Dec 11 Backblaze refused downloads (daily cap). The bot read "refused" as "no records yet" and saved
every file of every area as new over its records (bot/insurers/<area>/manifest.csv). The state website builds read it
as "no saved state" and saved a blank 'wait' state over their progress (site/builds/<build>/state.json). Backblaze
keeps the older copies about 30 days, so they can be put back until about Jan 10, 2027.

MODE=look (default) changes nothing. For each file it finds the last copy before the blank one and prints what a
restore would put back. MODE=restore needs CONFIRM to be exactly "restore dec 11" and then:
  - saves the current file as a copy under bot/restore-dec11/<time>/ first (so the restore can be undone),
  - records: puts back ONLY the rows that had a table on Dec 11 and have none now, and only when that table is still
    in storage (data/<area>/rates/<table>.parquet). Everything recorded since Dec 11 stays as it is,
  - builds: puts the Dec 11 state back, only where the current state is still blank,
  - WHAT=tickets (added Dec 15, after the records were restored): takes the leftover tickets of files already read
    out of the queue with no download; see leftover_tickets(). The older TICKETS=remove needs a download per ticket.
  - TICKETS=remove also takes the restored files' waiting tickets out of the queue (never one a machine holds), so
    they are not read again. Default is keep.
DFW is never touched (its records are the DFW task's). Nothing is deleted except those queue tickets, and only when
asked. Run it while no bot run for the area is under way: a bot run that started before the restore saves its own
copy over it. Running "look" again afterwards shows whether the restore held."""

import csv
import io
import json
import os
import sys
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path

AREAS = [
    "tx",
    "s7",
    "nc",
    "ct",
    "il",
    "n5",
    "nyhf",
    "ar",
    "b1",
    "la",
    "b4",
    "az",
    "c1",
    "c2",
    "c3",
]
BUILDS = ["st-2026-12"] + [
    f"st{a}-2026-12"
    for a in ("nc", "ct", "il", "n5", "ar", "b1", "la", "b4", "az", "c1", "c2", "c3")
]
# Dec 11 noon to Dec 12 6 AM Central
START, END = "2026-12-11T18:00:00+00:00", "2026-12-12T12:00:00+00:00"
CONFIRM = "restore dec 11"
MARK = "restored from the Dec 11 record"
BACKUP = "bot/restore-dec11/"
TICKET_MIN_HOURS = 6
Q, C = "bot/fleet/queue/", "bot/fleet/claims/"  # same as fleet.Q, fleet.C


# ---- pure parts (tested in tests/test_restore_dec11.py) ----


def has_table(row):
    return row.get("status") == "processed" and bool((row.get("table") or "").strip())


def read_rows(body):
    return list(csv.DictReader(io.StringIO(body.decode("utf-8"))))


def blank_state(st):
    """The state a build is given when it has no saved state: waiting, nothing launched."""
    return st.get("stage") == "wait" and not st.get("launches") and not st.get("log")


def size_drop(versions, start, end, ratio):
    """versions: [(time, id, size)] oldest first. The first copy inside the window that is smaller than `ratio` times
    the copy before it: returns (the copy before, the smaller copy), or None."""
    for prev, cur in pairwise(versions):
        if start <= cur[0] <= end and prev[2] > 0 and cur[2] < prev[2] * ratio:
            return prev, cur
    return None


def merge_records(old, cur, tables):
    """old, cur: lists of rows. tables: names found in the area's storage folder. Returns (rows to save, restored
    slots, slots left alone because their table is no longer in storage). A row comes back only if it had a table on
    Dec 11 and has none now."""
    was = {r["slot"]: r for r in old}
    out, restored, no_table = [], [], []
    for r in cur:
        o = was.get(r.get("slot"))
        if o is None or not has_table(o) or (r.get("table") or "").strip():
            out.append(r)
        elif o["table"] not in tables:
            out.append(r)
            no_table.append(r["slot"])
        else:
            back = dict(o)
            if MARK not in (back.get("detail") or ""):
                back["detail"] = f"{MARK} | {back.get('detail') or ''}"[:300]
            out.append(back)
            restored.append(r["slot"])
    return out, restored, no_table


def table_names(keys):
    """Every folder or file name in a list of storage paths, with and without its ending."""
    names = set()
    for k in keys:
        for part in k.split("/"):
            names.add(part)
            if "." in part:
                names.add(part.rsplit(".", 1)[0])
    return names


def leftover_tickets(area, old, cur, queued, claimed, now, min_hours=TICKET_MIN_HOURS):
    """Queue tickets left by the Dec 11 blanking: the file was read on Dec 11, its record says read again now (so
    nothing is waiting on a read), no machine holds the ticket, and the ticket has not been written for `min_hours`
    (the bot writes a ticket a few minutes before it saves the record as 'running'; a fresh ticket is left alone).
    queued: {path: when last written}. claimed: paths under the claims folder. Returns the ticket paths."""
    was = {r["slot"] for r in old if has_table(r)}
    out = []
    for r in cur:
        k = f"{Q}{area}__{r.get('slot')}.json"
        if r.get("slot") not in was or not has_table(r) or k not in queued:
            continue
        if f"{C}{area}__{r['slot']}.json" in claimed:
            continue
        if (now - queued[k]).total_seconds() < min_hours * 3600:
            continue
        out.append(k)
    return out


# ---- storage ----


def versions(s3, b, key):
    out = []
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=b, Prefix=key):
        out += [
            (v["LastModified"], v["VersionId"], v["Size"])
            for v in page.get("Versions", [])
            if v["Key"] == key
        ]
    return sorted(out, key=lambda v: v[0])


def get(s3, b, key, vid=None):
    if vid:
        return s3.get_object(Bucket=b, Key=key, VersionId=vid)["Body"].read()
    return s3.get_object(Bucket=b, Key=key)["Body"].read()


def keys(s3, b, prefix):
    out = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=prefix):
        out += [o["Key"] for o in page.get("Contents", [])]
    return out


def keys_when(s3, b, prefix):
    """{path: when it was last written} for everything under a folder (a listing; nothing is downloaded)."""
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=prefix):
        out.update({o["Key"]: o["LastModified"] for o in page.get("Contents", [])})
    return out


def central(t):
    from zoneinfo import ZoneInfo

    return t.astimezone(ZoneInfo("America/Chicago")).strftime("%b %d %I:%M %p CT")


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))
    import store

    env = os.environ.get
    mode = (env("MODE") or "look").strip()
    what = (env("WHAT") or "both").strip()
    tickets = (env("TICKETS") or "keep").strip()
    areas = [
        a for a in (env("AREAS") or ",".join(AREAS)).replace(" ", "").split(",") if a
    ]
    builds = [
        x
        for x in (env("BUILD_IDS") or ",".join(BUILDS)).replace(" ", "").split(",")
        if x
    ]
    start = datetime.fromisoformat(env("WINDOW_START") or START)
    end = datetime.fromisoformat(env("WINDOW_END") or END)
    bad = [a for a in areas if a not in AREAS] + [x for x in builds if x not in BUILDS]
    if bad:
        sys.exit(
            f"Not allowed here (DFW and anything unknown are left alone): {', '.join(bad)}"
        )
    if (
        mode not in ("look", "restore")
        or what not in ("records", "builds", "both", "tickets")
        or tickets not in ("keep", "remove")
    ):
        sys.exit(
            "MODE is look or restore; WHAT is records, builds, both or tickets; TICKETS is keep or remove"
        )
    if mode == "restore" and (env("CONFIRM") or "").strip() != CONFIRM:
        sys.exit(f"Nothing changed. To restore, type exactly: {CONFIRM}")
    s3, b = store.r2()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    print(
        f"MODE {mode} | what {what} | tickets {tickets} | window {central(start)} to {central(end)}"
    )
    if mode == "look":
        print("Nothing is changed in look mode.\n")
    else:
        print(f"Copies of the current files go to {BACKUP}{stamp}/\n")

    def backup(key, body):
        s3.put_object(Bucket=b, Key=f"{BACKUP}{stamp}/{key}", Body=body)

    if what == "tickets":
        # Dec 15, 2026 (Betsy OK): the records are restored but about 9,900 of those files still have a ticket in
        # the queue, and a machine reads any ticket it finds, whatever the record says. Take those tickets out with
        # no download: on Backblaze a removal only hides the file, and the hidden copy is kept about 30 days.
        queued, claimed = keys_when(s3, b, Q), set(keys(s3, b, C))
        now, n_all = datetime.now(timezone.utc), 0
        for a in areas:
            key = f"bot/insurers/{a}/manifest.csv"
            hit = size_drop(versions(s3, b, key), start, end, 0.7)
            if not hit:
                print(f"TICKETS {a}: records were not blanked on Dec 11. Left alone.")
                continue
            old, cur = read_rows(get(s3, b, key, hit[0][1])), read_rows(get(s3, b, key))
            left = leftover_tickets(a, old, cur, queued, claimed, now)
            mine = sum(1 for k in queued if k.startswith(f"{Q}{a}__"))
            print(f"TICKETS {a}: {mine} in the queue; {len(left)} are leftovers of files already read.")
            n_all += len(left)
            if mode == "restore":
                for k in left:
                    s3.delete_object(Bucket=b, Key=k)
                if left:
                    print(f"    took {len(left)} tickets out of the queue")
        verb = "Took out" if mode == "restore" else "Would take out"
        print(f"\nTOTAL. {verb} {n_all} leftover tickets. Tickets a machine holds, tickets written in the last "
              f"{TICKET_MIN_HOURS} hours, DFW's tickets and every other ticket are not touched.")
        return

    total = {"rows": 0, "no_table": 0, "tickets": 0, "builds": 0}
    if what in ("records", "both"):
        queued = set(keys(s3, b, Q))
        claimed = set(keys(s3, b, C))
        for a in areas:
            key = f"bot/insurers/{a}/manifest.csv"
            vs = versions(s3, b, key)
            hit = size_drop(vs, start, end, 0.7)
            if not hit:
                print(
                    f"RECORDS {a}: {len(vs)} copies kept; no sudden shrink in the window. Nothing to restore."
                )
                continue
            old = read_rows(get(s3, b, key, hit[0][1]))
            after = read_rows(get(s3, b, key, hit[1][1]))
            n_old, n_after = sum(map(has_table, old)), sum(map(has_table, after))
            if n_after * 2 > n_old:
                print(
                    f"RECORDS {a}: the copy of {central(hit[1][0])} is smaller but still has {n_after} of {n_old} "
                    "read files. Not a blank. Left alone."
                )
                continue
            cur_body = get(s3, b, key)
            cur = read_rows(cur_body)
            names = table_names(keys(s3, b, f"data/{a}/rates/"))
            rows, restored, no_table = merge_records(old, cur, names)
            wait = [
                s
                for s in restored
                if f"{Q}{a}__{s}.json" in queued and f"{C}{a}__{s}.json" not in claimed
            ]
            print(
                f"RECORDS {a}: blanked {central(hit[1][0])} (read files {n_old} -> {n_after}). Last good copy "
                f"{central(hit[0][0])}. Now {sum(map(has_table, cur))} read. Would put back {len(restored)} rows; "
                f"{len(no_table)} left alone (table no longer in storage); {len(wait)} of the restored are waiting "
                "in the queue."
            )
            for s in restored[:5] + (["..."] if len(restored) > 5 else []):
                print(f"    {s}")
            total["rows"] += len(restored)
            total["no_table"] += len(no_table)
            total["tickets"] += len(wait)
            if mode == "restore" and restored:
                backup(key, cur_body)
                store.write_csv(s3, b, key, rows, list(cur[0].keys()))
                print(f"    RESTORED {len(restored)} rows in {key}")
                if tickets == "remove":
                    for s in wait:
                        k = f"{Q}{a}__{s}.json"
                        backup(k, get(s3, b, k))
                        s3.delete_object(Bucket=b, Key=k)
                    print(
                        f"    took {len(wait)} waiting tickets out of the queue (copies kept)"
                    )
    if what in ("builds", "both"):
        for bid in builds:
            key = f"site/builds/{bid}/state.json"
            vs = versions(s3, b, key)
            hit = size_drop(vs, start, end, 0.5)
            if not hit:
                print(
                    f"BUILD {bid}: {len(vs)} copies kept; no sudden shrink in the window. Nothing to restore."
                )
                continue
            old_body = get(s3, b, key, hit[0][1])
            old, after = json.loads(old_body), json.loads(get(s3, b, key, hit[1][1]))
            cur_body = get(s3, b, key)
            cur = json.loads(cur_body)
            if blank_state(old) or not blank_state(after):
                print(
                    f"BUILD {bid}: the smaller copy of {central(hit[1][0])} is not a blank over progress. Left alone."
                )
                continue
            if not blank_state(cur):
                print(
                    f"BUILD {bid}: blanked {central(hit[1][0])}, but has moved on (stage {cur.get('stage')}). Left alone."
                )
                continue
            done = sum(1 for v in (old.get("launches") or {}).values() if v)
            print(
                f"BUILD {bid}: blanked {central(hit[1][0])}. Last good copy {central(hit[0][0])}: stage "
                f"{old.get('stage')}, {done} launch counts, {len(old.get('log') or [])} log lines. Would put it back."
            )
            total["builds"] += 1
            if mode == "restore":
                backup(key, cur_body)
                s3.put_object(Bucket=b, Key=key, Body=old_body)
                print(f"    RESTORED {key}")
    verb = "Put back" if mode == "restore" else "Would put back"
    tail = (
        " (taken out)."
        if mode == "restore" and tickets == "remove"
        else " (not touched)."
    )
    print(
        f"\nTOTAL. {verb}: {total['rows']} file records, {total['builds']} build states. Left alone, table gone: "
        f"{total['no_table']}. Restored files waiting in the queue: {total['tickets']}{tail}"
    )


if __name__ == "__main__":
    main()
