"""CMS's public-use files for the states that run their own exchanges, saved in storage (Dec 16, 2026).

Betsy, Dec 16, 2026: "we need them for all 50-51 states", then yes to steps 1 and 2 of the plan. The CMS marketplace
URL list (directory/cms_url_list.py) covers only healthcare.gov states. For the states that run their own exchange,
CMS posts one zip per state per plan year. Each zip has a Networks file: every insurer on that exchange, each of its
networks, and the web address of that network's provider directory (a web page, not a data file). That is the list
of who to look for in those states.

What this saves, for the plan year asked for:
  raw/cms/state-exchange-puf/py<year>/<fetched date>_<first 12 of sha256>_<zip name>   each zip exactly as CMS serves it
  data/marketplace/state_exchange_networks_py<year>.csv   every Networks row from every state, with the insurer's name
                                                          (from the Plans file, when CMS filled it in), how many plans
                                                          use the network, and where the row came from
  data/marketplace/state_exchange_networks_py<year>.json  what was saved: per state the zip's sha256, key and row counts

Nothing in raw/ is deleted or written over; a changed zip gets a new name, an unchanged one is not saved again.
A download that fails or is not a zip, a zip with no Networks file, or storage that does not answer stops the run.
"""
import argparse
import csv
import datetime
import hashlib
import html
import io
import json
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))

PAGE = "https://www.cms.gov/marketplace/resources/data/state-based-public-use-files"
RAW = "raw/cms/state-exchange-puf/py{year}/{day}_{sha12}_{name}"
TABLE = "data/marketplace/state_exchange_networks_py{year}.csv"
NOTE = "data/marketplace/state_exchange_networks_py{year}.json"
UA = {"User-Agent": "files.healthcare price-files-bot (public data collection)"}
FIELDS = ["state", "issuer_id", "issuer_name", "network_id", "network_name", "network_url", "market_coverage",
          "dental_plan_only", "plans_using_network", "import_date", "plan_year", "source_file", "source_zip",
          "source_url", "source_sha256", "fetched_on"]


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r:
        return r.read()


def links(page_html, year):
    """[(label, address)] of the year's state zips on CMS's page. The data-dictionary zip is not a state."""
    out, seen = [], set()
    for href, label in re.findall(r'<a[^>]+href="([^"]+\.zip)"[^>]*>(.*?)</a>', page_html, flags=re.S | re.I):
        href, label = html.unescape(href), re.sub(r"<[^>]+>", "", html.unescape(label)).strip()
        if str(year) not in href or "dictionary" in label.lower() or re.search(r"sbe-puf-files", href, re.I):
            continue
        url = urllib.parse.urljoin(PAGE, href)
        if url not in seen:
            seen.add(url)
            out.append((label, url))
    return out


def _rows(z, name):
    return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig", "replace"))))


def _col(row, *want):
    for k, v in row.items():
        if k and k.strip().upper() in want:
            return (v or "").strip()
    return ""


def networks(body, year, url, sha, day):
    """The Networks rows of one state's zip. Columns are matched by name."""
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = [n for n in z.namelist() if n.lower().endswith(".csv")]
        net = [n for n in names if "network" in Path(n).name.lower()]
        if len(net) != 1:
            raise RuntimeError(f"{url}: expected one Networks file, found {net} among {names}")
        rows = _rows(z, net[0])
        if not rows or not _col(rows[0], "ISSUER ID") or "NETWORK ID" not in {k.strip().upper() for k in rows[0]}:
            raise RuntimeError(f"{url}: {net[0]} has no ISSUER ID / NETWORK ID columns; columns are {list(rows[0]) if rows else []}")
        issuer_name, plans = {}, {}
        for p in [n for n in names if "plans" in Path(n).name.lower()]:
            for r in _rows(z, p):
                i, n = _col(r, "ISSUER ID"), _col(r, "ISSUER NAME")
                if n and i not in issuer_name:
                    issuer_name[i] = n
                key = (i, _col(r, "NETWORK ID"))
                plans[key] = plans.get(key, 0) + 1
    out = []
    for r in rows:
        i, n = _col(r, "ISSUER ID"), _col(r, "NETWORK ID")
        out.append(dict(state=_col(r, "STATE CODE"), issuer_id=i, issuer_name=issuer_name.get(i, ""), network_id=n,
                        network_name=_col(r, "NETWORK NAME"), network_url=_col(r, "NETWORK URL"),
                        market_coverage=_col(r, "MARKET COVERAGE"), dental_plan_only=_col(r, "DENTAL PLAN ONLY"),
                        plans_using_network=str(plans.get((i, n), 0)), import_date=_col(r, "IMPORT DATE"), plan_year=str(year),
                        source_file=net[0], source_zip=Path(urllib.parse.urlparse(url).path).name, source_url=url,
                        source_sha256=sha, fetched_on=day))
    return out


def save(s3, bucket, year, files, day):
    """files: [(label, url, body)]. Saves new or changed zips and rewrites the table. Returns the note."""
    import store
    note_key = NOTE.format(year=year)
    try:
        last = json.loads(s3.get_object(Bucket=bucket, Key=note_key)["Body"].read())
    except Exception as e:
        if not store.missing(e):
            raise      # storage did not answer: stop, do not treat it as "never saved"
        last = {}
    before = {f["source_url"]: f for f in last.get("files", [])}
    table, kept = [], []
    for label, url, body in files:
        sha = hashlib.sha256(body).hexdigest()
        rows = networks(body, year, url, sha, day)
        old = before.get(url, {})
        if old.get("sha256") == sha:
            raw_key, new = old["raw_key"], False
            for r in rows:
                r["fetched_on"] = old.get("fetched_on", day)
        else:
            raw_key, new = RAW.format(year=year, day=day, sha12=sha[:12], name=Path(urllib.parse.urlparse(url).path).name), True
            s3.put_object(Bucket=bucket, Key=raw_key, Body=body, ContentType="application/zip")
        table += rows
        kept.append(dict(label=label, source_url=url, sha256=sha, bytes=len(body), raw_key=raw_key, saved_now=new,
                         fetched_on=day if new else old.get("fetched_on", day), previous_sha256=old.get("sha256", "") if new else old.get("previous_sha256", ""),
                         states=sorted({r["state"] for r in rows}), network_rows=len(rows),
                         issuers=len({r["issuer_id"] for r in rows}), networks_with_an_address=sum(1 for r in rows if r["network_url"])))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS)
    w.writeheader()
    w.writerows(table)
    s3.put_object(Bucket=bucket, Key=TABLE.format(year=year), Body=buf.getvalue().encode(), ContentType="text/csv")
    note = dict(year=str(year), page=PAGE, checked_on=day, table_key=TABLE.format(year=year), rows=len(table),
                states=sorted({r["state"] for r in table}), files=kept)
    s3.put_object(Bucket=bucket, Key=note_key, Body=json.dumps(note, indent=1).encode(), ContentType="application/json")
    return note


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", default="2026")
    ap.add_argument("--dry", action="store_true", help="download and read, save nothing")
    a = ap.parse_args()
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    found = links(get(PAGE).decode("utf-8", "replace"), a.year)
    if not found:
        raise RuntimeError(f"CMS's page lists no {a.year} state zips; the page may have changed")
    files = []
    for label, url in found:
        body = get(url)
        if not body.startswith(b"PK"):
            raise RuntimeError(f"{url} did not return a zip (first bytes {body[:20]!r})")
        files.append((label, url, body))
    if a.dry:
        for label, url, body in files:
            rows = networks(body, a.year, url, "dry", day)
            print(f"{label}: {len(body):,} bytes, {len(rows)} network rows, {len({r['issuer_id'] for r in rows})} insurers (dry run, nothing saved)")
        return
    import store
    s3, bucket = store.r2()
    note = save(s3, bucket, a.year, files, day)
    print(f"py{a.year}: {len(note['files'])} state zips, {note['rows']} network rows, states {' '.join(note['states'])}; "
          f"{sum(f['saved_now'] for f in note['files'])} zips newly saved; table {note['table_key']}")


if __name__ == "__main__":
    main()
