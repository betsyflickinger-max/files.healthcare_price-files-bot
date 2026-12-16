"""One row per state: which provider-directory sources we actually hold in storage (Dec 16, 2026).

Betsy, Dec 16, 2026: "we need them for all 50-51 states please confirm how we will accomplish this." This is the
checklist that answers "do we have every state" from what is saved, not from memory. It reads only notes and tables
other jobs saved, and writes:
  data/directory/state_checklist.csv    51 rows (50 states and DC)
  data/directory/state_checklist.json   the same, with totals and what this version does not count yet

Columns, each from a saved file:
  marketplace_list_*      CMS's healthcare.gov list (data/marketplace/url_list_py<year>.csv): insurers and index addresses
  exchange_file_*         CMS's state-exchange file (data/marketplace/state_exchange_networks_py<year>.csv): insurers, networks
  state_file_*            a state's own posted network file read into tables (New York: data/directory/ny_pnds/)
  older_list_*            for a state on neither current list: the newest earlier CMS marketplace list that names it
                          (Illinois 2025, also Georgia 2024 and Virginia 2023), so its insurers' addresses are not lost
  roster_areas, roster_tables_in_those_areas
                          the price-file roster: which of the bot's areas read this state's insurer price files, and how
                          many roster tables (data/<area>/membership/*.parquet) are saved for those areas. The count is
                          for the WHOLE area (an area can hold several states), not providers in this state alone.
  insurer_list_source     which CMS list names this state's exchange insurers, or "none"

NOT counted yet (said in the output, so nobody reads a blank as "we have nothing"): Medicare / Medicaid feeds and
insurers' own directory files. A source that is not saved shows 0 with the reason in `notes`.
Storage that does not answer stops the run; it is never shown as "not saved".
"""
import argparse
import csv
import datetime
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))

STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
          "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()
URL_LIST = "data/marketplace/url_list_py{year}.csv"
EXCHANGE = "data/marketplace/state_exchange_networks_py{year}.csv"
STATE_FILES = {"NY": "data/directory/ny_pnds/"}     # state -> prefix holding <id>/<sha12>/tables.json
OLDER_YEARS = 3                                     # how many earlier plan years to look back for a state on no current list
# The bot's areas (insurers/bot.py SCOPES, insurers/change_ledger.py AREAS): where each area's tables are, and its states.
AREAS = {"dfw": ("data/full/", "TX"), "tx": ("data/tx/", "TX"), "s7": ("data/s7/", "TN CO OK AL MS MO GA"), "nc": ("data/nc/", "NC"),
         "ct": ("data/ct/", "CT"), "il": ("data/il/", "IL"), "n5": ("data/n5/", "NY CA VA DC FL WI"), "nyhf": ("data/nyhf/", "NY"),
         "ar": ("data/ar/", "AR"), "b1": ("data/b1/", "MD NM MT"), "la": ("data/la/", "LA"), "b4": ("data/b4/", "IN KY OH"),
         "az": ("data/az/", "AZ"), "c1": ("data/c1/", "MI ND SD IA MN NE KS"),
         "c2": ("data/c2/", "PA DE WV NJ MA RI VT NH ME SC"), "c3": ("data/c3/", "WA OR ID UT AK NV HI WY")}
OUT = "data/directory/state_checklist"
FIELDS = ["state", "insurer_list_source", "marketplace_list_insurers", "marketplace_list_index_addresses",
          "exchange_file_insurers", "exchange_file_networks", "exchange_file_networks_with_an_address",
          "older_list_year", "older_list_insurers", "older_list_index_addresses",
          "roster_areas", "roster_tables_in_those_areas", "state_file_tables", "state_file_rows", "notes"]
NOT_COUNTED = ["Medicare Advantage and Medicaid plan directory feeds", "insurers' own directory files (listed, not yet pulled)",
               "providers per state in the roster (the roster column counts whole-area tables)"]


def roster(s3, bucket):
    """{area: number of roster tables saved}. A listing that fails stops the run."""
    out = {}
    for area, (prefix, _) in AREAS.items():
        n = 0
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "membership/"):
            n += sum(1 for o in page.get("Contents", []) if o["Key"].endswith(".parquet"))
        out[area] = n
    return out


def table(s3, bucket, key):
    """Rows of a saved CSV, or None when it was never saved. Any other storage answer stops the run."""
    import store
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as e:
        if store.missing(e):
            return None
        raise
    return list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))


def state_file(s3, bucket, prefix):
    """(tables, rows) from every complete tables.json under a state's prefix; the newest read per dataset counts."""
    best = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []):
            if o["Key"].endswith("/tables.json"):
                n = json.loads(s3.get_object(Bucket=bucket, Key=o["Key"])["Body"].read())
                if n.get("complete") and n.get("read_on", "") >= best.get(n.get("dataset"), {}).get("read_on", ""):
                    best[n.get("dataset")] = n
    tabs = [t for n in best.values() for t in n.get("tables", [])]
    return len(tabs), sum(t.get("rows", 0) for t in tabs)


def build(url_list, exchange, state_files, year, older=None, roster_tables=None):
    """older: {plan year: rows of that year's marketplace list or None}. roster_tables: {area: tables saved} or None."""
    rows = []
    for st in STATES:
        ul = [r for r in (url_list or []) if r.get("state") == st]
        ex = [r for r in (exchange or []) if r.get("state") == st]
        tabs, n = state_files.get(st, (0, 0))
        notes = []
        if url_list is None:
            notes.append(f"CMS marketplace list py{year} not saved")
        if exchange is None:
            notes.append(f"CMS state-exchange file py{year} not saved")
        old_year, old = "", []
        if not ul:
            for y in sorted(older or {}, reverse=True):
                old = [r for r in (older[y] or []) if r.get("state") == st]
                if old:
                    old_year = str(y)
                    break
        if not ul and not ex and url_list is not None and exchange is not None:
            notes.append(f"on neither CMS list for {year}" + (f"; insurer list taken from the {old_year} marketplace list" if old else ""))
        areas = [a for a, (_, sts) in AREAS.items() if st in sts.split()]
        if roster_tables is None:
            notes.append("roster tables not counted in this run")
        elif not areas:
            notes.append("no area reads this state's price files yet")
        source = "marketplace list" if ul else "state-exchange file" if ex else f"older marketplace list (py{old_year})" if old else "none"
        rows.append(dict(state=st, insurer_list_source=source, older_list_year=old_year,
                         older_list_insurers=len({r.get("issuer_id") for r in old}),
                         older_list_index_addresses=len({r.get("index_url") for r in old if r.get("index_url")}),
                         roster_areas=" ".join(areas), roster_tables_in_those_areas=sum((roster_tables or {}).get(a, 0) for a in areas),
                         marketplace_list_insurers=len({r.get("issuer_id") for r in ul}),
                         marketplace_list_index_addresses=len({r.get("index_url") for r in ul if r.get("index_url")}),
                         exchange_file_insurers=len({r.get("issuer_id") for r in ex}),
                         exchange_file_networks=len({(r.get("issuer_id"), r.get("network_id")) for r in ex}),
                         exchange_file_networks_with_an_address=len({(r.get("issuer_id"), r.get("network_id")) for r in ex if r.get("network_url")}),
                         state_file_tables=tabs, state_file_rows=n, notes="; ".join(notes)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", default="2026")
    ap.add_argument("--dry", action="store_true", help="read and print, save nothing")
    a = ap.parse_args()
    import store
    s3, bucket = store.r2()
    older = {y: table(s3, bucket, URL_LIST.format(year=y)) for y in range(int(a.year) - 1, int(a.year) - 1 - OLDER_YEARS, -1)}
    tables = roster(s3, bucket)
    rows = build(table(s3, bucket, URL_LIST.format(year=a.year)), table(s3, bucket, EXCHANGE.format(year=a.year)),
                 {st: state_file(s3, bucket, p) for st, p in STATE_FILES.items()}, a.year, older, tables)
    by = {k: [r["state"] for r in rows if r["insurer_list_source"].startswith(k)] for k in ("marketplace list", "state-exchange file", "older marketplace list", "none")}
    note = dict(made_on=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"), plan_year=a.year, states=len(rows),
                insurer_list_from_marketplace_list=by["marketplace list"], insurer_list_from_state_exchange_file=by["state-exchange file"],
                insurer_list_from_an_older_marketplace_list=by["older marketplace list"], no_insurer_list=by["none"],
                older_marketplace_lists_saved={str(y): v is not None for y, v in older.items()}, roster_tables_by_area=tables,
                states_with_roster_tables=[r["state"] for r in rows if r["roster_tables_in_those_areas"]],
                states_without_roster_tables=[r["state"] for r in rows if not r["roster_tables_in_those_areas"]],
                states_with_a_state_file=[r["state"] for r in rows if r["state_file_tables"]],
                not_counted_yet=NOT_COUNTED, rows=rows)
    print(f"{len(rows)} states: {len(by['marketplace list'])} on the marketplace list, {len(by['state-exchange file'])} from the "
          f"state-exchange file, {len(by['older marketplace list'])} from an older marketplace list "
          f"({' '.join(by['older marketplace list']) or 'none'}), {len(by['none'])} with no insurer list ({' '.join(by['none']) or 'none'}); "
          f"state file read for: {' '.join(note['states_with_a_state_file']) or 'none'}")
    print(f"Price-file roster: {len(note['states_with_roster_tables'])} states have roster tables saved for their area; "
          f"without: {' '.join(note['states_without_roster_tables']) or 'none'}. Tables by area: "
          + ", ".join(f"{k} {v:,}" for k, v in tables.items()))
    print("Older marketplace lists saved: " + ", ".join(f"{y} {'yes' if ok else 'NO'}" for y, ok in note["older_marketplace_lists_saved"].items()))
    print("Not counted yet: " + "; ".join(NOT_COUNTED))
    if a.dry:
        return
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS)
    w.writeheader()
    w.writerows(rows)
    s3.put_object(Bucket=bucket, Key=OUT + ".csv", Body=buf.getvalue().encode(), ContentType="text/csv")
    s3.put_object(Bucket=bucket, Key=OUT + ".json", Body=json.dumps(note, indent=1).encode(), ContentType="application/json")
    print(f"saved {OUT}.csv")


if __name__ == "__main__":
    main()
