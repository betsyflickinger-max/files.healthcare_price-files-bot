"""DFW networks a month behind (Dec 2, 2026; Betsy, Nov 29: "every insurer network on its newest file").

One list, rebuilt every 15 minutes with the board status: every DFW network whose newest file on the site is not
from the current month, with the bot's own reason. It reads only what the bot already records
(bot/insurers/manifest.csv, one row per network) and insurers/networks.csv (which rows are turned off). It downloads
no insurer files, changes no table, and deletes nothing.

Which month a network is on:
  the date in the name of the last file the bot read (the manifest's "table", e.g. 2026-11-01_...); when the file
  name has no date (Molina, Wellpoint, Community Health Choice), the date the insurer wrote inside the file
  ("last_updated_on"). Both dates are shown as the insurer gave them; neither is corrected.
A network that is being read, or waiting for a machine, still counts by its last finished file; the newer file's
date is shown beside it. When the bot's row has no finished read of its own but the network list records the date of
the file already on the site (the four Aetna "(pl-…)" networks, Dec 2, 2026), that date is used and marked as such.

Output: out/board/month_behind.json (one row per DFW network, the ones furthest behind first), copied by the Board
status workflow to R2 control/data/month_behind.json and shown on the control center's Changes tab
(site/control_changes/tab.html, files.healthcare/control#changes).
Run:  python insurers/month_behind.py   (needs the storage secrets)
"""
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
OFF = "turned off in the network list, so the bot no longer follows this file; its last tables stay on the site"


def month_of(text):
    """'2026-11' from the first date in a file name or date string ('2026-11-05_…', '2026-12_400…', '20261201-oscar…')."""
    for pat in (r"(?<!\d)(20\d{2})-(\d{2})(?:-\d{2})?(?!\d)", r"(?<!\d)(20\d{2})(\d{2})(\d{2})"):
        for m in re.finditer(pat, text or ""):
            if 1 <= int(m.group(2)) <= 12 and (len(m.groups()) < 3 or 1 <= int(m.group(3)) <= 31):
                return f"{m.group(1)}-{m.group(2)}"
    return ""


def months_between(old, new):
    return (int(new[:4]) - int(old[:4])) * 12 + int(new[5:7]) - int(old[5:7])


LISTED = "date from the network list; the bot's row has no finished read of its own yet"


def rows(manifest, nets, today, as_of=""):
    """One row per network. months_behind: 0 on this month's file, 1+ behind, None when the month is not known: either
    no file has been read yet (file is ''), or the finished file has no date in its name or inside it.
    manifest: the bot's rows; nets: {slot: its networks.csv row}; today: 'YYYY-MM-DD' (US Central)."""
    month, out = today[:7], []
    for m in manifest:
        if not m.get("slot"):
            continue
        named, inside = month_of(m.get("table", "")), month_of(m.get("file_last_updated_on", ""))
        net = nets.get(m["slot"], {})
        on = (named or inside) if m.get("table") else ""
        listed = "" if m.get("table") else net.get("last_updated_on", "")   # the file on the site when the row was listed
        note = LISTED if month_of(listed) else ""
        on = on or month_of(listed)
        behind = max(months_between(on, month), 0) if on else None
        status, detail = m.get("status", ""), (m.get("detail") or "").strip(" |")
        newer = ""
        if status in ("queued", "running") and month_of(m.get("url_date", "")) > on:
            newer = m.get("url_date", "")
        off = net.get("enabled", "yes") != "yes"
        out.append(dict(
            insurer=m.get("insurer", ""), network=m.get("network_label") or m["slot"], file=m.get("table", ""), file_month=on,
            file_name_month=named if m.get("table") else "", inside_date=m.get("file_last_updated_on", "") if m.get("table") else listed, file_note=note,
            months_behind=behind, status="turned off" if off else status, newer_file=newer,
            reason=(OFF + (f" (bot's last note: {detail})" if detail else "")) if off else detail,
            last_checked=m.get("last_checked", ""), link=m.get("url", ""), month=month, as_of=as_of))
    out.sort(key=lambda r: (-(99 if r["months_behind"] is None else r["months_behind"]), r["insurer"], r["network"]))
    return out


def main():
    sys.path.insert(0, str(HERE.parent / "bot"))
    import store
    s3, b = store.r2()
    man = store.read_csv(s3, b, "bot/insurers/manifest.csv")
    if not man:
        sys.exit("STOP: the DFW manifest is empty or unreadable; the list was not rewritten")
    nets = {r["slot"]: r for r in csv.DictReader(open(HERE / "networks.csv", encoding="utf-8"))}
    now = datetime.now(ZoneInfo("America/Chicago"))
    out = rows(man, nets, now.date().isoformat(), now.isoformat(timespec="minutes"))
    Path("out/board").mkdir(parents=True, exist_ok=True)
    Path("out/board/month_behind.json").write_text(json.dumps(out, separators=(",", ":")))
    late = [r for r in out if r["months_behind"] != 0]
    print(f"DFW: {len(out) - len(late)} of {len(out)} networks are on a {out[0]['month']} file; {len(late)} are not")
    for r in late:
        when = r["file_month"] or ("no date" if r["file"] else "no file")
        print(f"  {when:8} {r['insurer']} | {r['network']} | {r['status']}{'' if r['file_month'] else ' | file ' + repr(r['file'][:70]) + ' inside ' + repr(r['inside_date'])}{' | ' + r['file_note'] if r['file_note'] else ''}"
              f"{' | newer file ' + r['newer_file'] if r['newer_file'] else ''} | {r['reason'][:140]}")


if __name__ == "__main__":
    main()
