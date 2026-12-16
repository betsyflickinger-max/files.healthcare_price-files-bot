"""CMS's list of marketplace insurers and where each one posts its machine-readable directory files (Dec 16, 2026).

Betsy, Dec 16, 2026: "pull the CMS file you referenced and save in backblaze". The file is the Machine-readable URL
Public Use File: one row per marketplace issuer with the address of its index file, which leads to that issuer's
provider directory, plan and drug files. It is the starting list for pulling insurers' own provider directories.

What this saves, for each plan year asked for:
  raw/cms/marketplace-url-list/py<year>/<fetched date>_<first 12 of sha256>.xlsx   the file exactly as CMS serves it
  data/marketplace/url_list_py<year>.csv                                          the same rows as a table, with where
                                                                                   they came from and when
  data/marketplace/url_list_py<year>.json                                         what was saved (sha256, rows, keys)

Nothing is deleted or written over in raw/: a changed file gets a new name (its date and fingerprint). An unchanged
file is not saved again. A download that fails stops the run; it is never recorded as "no file".
"""
import argparse
import csv
import datetime
import hashlib
import io
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))

URL = "https://data.healthcare.gov/datafile/py{year}/machine_readable_PUF.xlsx"
RAW = "raw/cms/marketplace-url-list/py{year}/{day}_{sha12}.xlsx"
TABLE = "data/marketplace/url_list_py{year}.csv"
NOTE = "data/marketplace/url_list_py{year}.json"
FIELDS = ["state", "issuer_id", "index_url", "tech_contact_email", "plan_year", "source_sheet", "source_url",
          "source_sha256", "fetched_on"]
COLUMNS = {"state": "state", "issuer id": "issuer_id", "url submitted": "index_url", "tech poc email": "tech_contact_email"}


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "files.healthcare price-files-bot (public data collection)"})
    with urllib.request.urlopen(req, timeout=120) as r:
        body = r.read()
    if not body.startswith(b"PK"):   # an .xlsx is a zip; an error page is not
        raise RuntimeError(f"{url} did not return a spreadsheet (first bytes {body[:20]!r})")
    return body


def rows_of(body, year, url, sha, day):
    """The sheet's rows as dicts. Columns are matched by name, so a new column order does not shift the data."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(body), read_only=True)
    ws = wb[wb.sheetnames[0]]
    it = ws.iter_rows(values_only=True)
    head = [str(c or "").strip().lower() for c in next(it)]
    missing = [c for c in COLUMNS if c not in head]
    if missing:
        raise RuntimeError(f"the sheet has no column {missing}; columns are {head}")
    at = {COLUMNS[c]: head.index(c) for c in COLUMNS}
    out = []
    for r in it:
        if not any(r):
            continue
        d = {k: ("" if r[i] is None else str(r[i]).strip()) for k, i in at.items()}
        d.update(plan_year=str(year), source_sheet=wb.sheetnames[0], source_url=url, source_sha256=sha, fetched_on=day)
        out.append(d)
    return out


def save(s3, bucket, year, body, url, day):
    """Save one year's file. Returns what was done. The raw copy is written only when its fingerprint is new."""
    import store
    sha = hashlib.sha256(body).hexdigest()
    rows = rows_of(body, year, url, sha, day)
    if not rows:
        raise RuntimeError(f"{url} has no rows")
    note_key = NOTE.format(year=year)
    try:
        last = json.loads(s3.get_object(Bucket=bucket, Key=note_key)["Body"].read())
    except Exception as e:
        if not store.missing(e):
            raise      # storage did not answer: stop, do not treat it as "never saved"
        last = {}
    if last.get("sha256") == sha:
        return dict(year=year, changed=False, sha256=sha, rows=len(rows), raw_key=last.get("raw_key", ""))
    raw_key = RAW.format(year=year, day=day, sha12=sha[:12])
    s3.put_object(Bucket=bucket, Key=raw_key, Body=body,
                  ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS)
    w.writeheader()
    w.writerows(rows)
    s3.put_object(Bucket=bucket, Key=TABLE.format(year=year), Body=buf.getvalue().encode(), ContentType="text/csv")
    note = dict(year=year, sha256=sha, rows=len(rows), raw_key=raw_key, table_key=TABLE.format(year=year),
                source_url=url, fetched_on=day, bytes=len(body), previous_sha256=last.get("sha256", ""))
    s3.put_object(Bucket=bucket, Key=note_key, Body=json.dumps(note, indent=1).encode(), ContentType="application/json")
    return dict(note, changed=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", default="2026", help="plan years, comma separated")
    ap.add_argument("--dry", action="store_true", help="download and read, save nothing")
    a = ap.parse_args()
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    s3 = bucket = None
    if not a.dry:
        import store
        s3, bucket = store.r2()
    for year in [y.strip() for y in a.years.split(",") if y.strip()]:
        url = URL.format(year=year)
        body = fetch(url)
        if a.dry:
            sha = hashlib.sha256(body).hexdigest()
            print(f"py{year}: {len(body):,} bytes, sha256 {sha}, {len(rows_of(body, year, url, sha, day))} rows (dry run, nothing saved)")
            continue
        r = save(s3, bucket, year, body, url, day)
        print(f"py{year}: {r['rows']} rows, sha256 {r['sha256']}; "
              + (f"saved {r['raw_key']} and {r['table_key']}" if r["changed"] else "unchanged since the last run, nothing written"))


if __name__ == "__main__":
    main()
