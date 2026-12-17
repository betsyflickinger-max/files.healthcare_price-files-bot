"""Pull insurers' own marketplace directory files, keep them as served (packed), and build tables (Dec 16, 2026).

Betsy, Dec 16, 2026: yes to one snapshot of the insurers' directory files, packed, and "why would we not do the table
when we read the files?" - so one job does both. "i want all 50+ states": the job tries every index address on the
current CMS marketplace list AND on the three earlier lists (Illinois, Georgia, Virginia and anything else that left),
then counts what each state really got. Every plan id carries its state (characters 6-7), so coverage is counted, not
assumed. States no insurer publishes for stay visible as gaps.

Each index file lists three kinds of file. This pulls two: provider files (the directory) and plan files (plan names;
small; they tie a provider to a plan and a state). Drug-list files are not pulled. None of these hold prices.

Saved, per index address (key = <website>_<10 of sha1 of the address>):
  raw/marketplace/files/<key>/<kind>/<date>_<sha12>_<name>.zst      the file exactly as served, packed with zstd; the
                                                                   note keeps the sha256 and size of the ORIGINAL bytes,
                                                                   and the packed copy is unpacked and re-checked
                                                                   against that sha256 before it is saved
  data/marketplace/providers/<key>/<sha12>/part-NNNNN.parquet       one row per provider record, every value as text
  data/marketplace/plans/<key>/<sha12>.parquet                      one row per plan
  data/marketplace/pull/py<year>/<key>.json                         what happened to every file: saved, unchanged,
                                                                   refused (with the reason), odd layout; and counts
                                                                   of plans and provider records per state
and, from --summary:
  data/marketplace/pull/py<year>/summary.json and by_state.csv      all indexes together, one row per state

Rules it keeps:
- One request at a time per website, with a pause between requests. After 3 refusals in a row a website is left alone
  for the rest of the run and that is recorded. A refusal is never recorded as "no file", and never worked around.
- The table is built from the saved bytes. If the table step fails for a file, the raw copy is already saved and the
  failure is recorded for that file only; the run goes on.
- Nothing in raw/ is written over; a changed file gets a new name. A file whose sha256 matches the last pull is not
  saved or read again.
- Storage that does not answer stops the run.
"""
import argparse
import csv
import datetime
import hashlib
import io
import json
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))

URL_LIST = "data/marketplace/url_list_py{year}.csv"
RAW = "raw/marketplace/files/{key}/{kind}/{day}_{sha12}_{name}.zst"
PROVIDERS = "data/marketplace/providers/{key}/{sha12}/part-{n:05d}.parquet"
PLANS = "data/marketplace/plans/{key}/{sha12}.parquet"
NOTE = "data/marketplace/pull/py{year}/{key}.json"
SUMMARY = "data/marketplace/pull/py{year}/"
UA = {"User-Agent": "files.healthcare price-files-bot (public data collection)"}
PAUSE, REFUSALS_BEFORE_LEAVING, PART_ROWS = 1.0, 3, 500_000
PLAN_ID = re.compile(r"^\d{5}([A-Z]{2})\d")
SOURCE = ["source_url", "source_index", "source_raw_key", "source_sha256", "fetched_on"]
PROVIDER_COLS = ["npi", "type", "name_first", "name_middle", "name_last", "name_suffix", "facility_name", "facility_type",
                 "specialty", "accepting", "gender", "languages", "addresses_json", "plan_ids", "plan_states",
                 "network_tiers", "plan_years", "last_updated_on", "other_fields_json"] + SOURCE
PLAN_COLS = ["plan_id_type", "plan_id", "plan_state", "marketing_name", "summary_url", "marketing_url", "formulary_url",
             "network_tiers", "years", "last_updated_on", "other_fields_json"] + SOURCE


def site(url):
    return (urllib.parse.urlparse(url).hostname or "unknown").lower()


def key_of(index_url):
    return re.sub(r"[^a-z0-9.-]", "-", site(index_url)) + "_" + hashlib.sha1(index_url.encode()).hexdigest()[:10]


def batch_of(index_url, n):
    """Which of n batches an index is in. By website, so one website is never asked by two machines at once."""
    return int(hashlib.sha1(site(index_url).encode()).hexdigest(), 16) % n


def plan_state(plan_id):
    m = PLAN_ID.match(str(plan_id or "").strip().upper())
    return m.group(1) if m else ""


def text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, sort_keys=True, default=str)
    return str(v)


def listed(v):
    """A list of texts, whatever shape the insurer used (one value, a list, or nothing)."""
    if v is None or v == "":
        return []
    return [text(x) for x in (v if isinstance(v, list) else [v])]


def provider_row(rec, src):
    name = rec.get("name") if isinstance(rec.get("name"), dict) else {}
    plans = [p for p in (rec.get("plans") or []) if isinstance(p, dict)] if isinstance(rec.get("plans"), list) else []
    ids = [text(p.get("plan_id")) for p in plans if p.get("plan_id")]
    known = {"npi", "type", "name", "facility_name", "facility_type", "specialty", "speciality", "accepting", "gender",
             "languages", "addresses", "plans", "last_updated_on"}
    return dict(npi=text(rec.get("npi")), type=text(rec.get("type")), name_first=text(name.get("first")),
                name_middle=text(name.get("middle")), name_last=text(name.get("last")), name_suffix=text(name.get("suffix")),
                facility_name=text(rec.get("facility_name")) or (text(rec.get("name")) if isinstance(rec.get("name"), str) else ""),
                facility_type=listed(rec.get("facility_type")), specialty=listed(rec.get("specialty", rec.get("speciality"))),
                accepting=text(rec.get("accepting")), gender=text(rec.get("gender")), languages=listed(rec.get("languages")),
                addresses_json=text(rec.get("addresses") or []), plan_ids=ids,
                plan_states=sorted({s for s in map(plan_state, ids) if s}),
                network_tiers=sorted({text(p.get("network_tier")) for p in plans if p.get("network_tier")}),
                plan_years=sorted({text(y) for p in plans for y in listed(p.get("years"))}),
                last_updated_on=text(rec.get("last_updated_on")),
                other_fields_json=text({k: v for k, v in rec.items() if k not in known}) if set(rec) - known else "", **src)


def plan_row(rec, src):
    known = {"plan_id_type", "plan_id", "marketing_name", "summary_url", "marketing_url", "formulary_url", "network", "years", "last_updated_on"}
    net = rec.get("network") if isinstance(rec.get("network"), list) else []
    return dict(plan_id_type=text(rec.get("plan_id_type")), plan_id=text(rec.get("plan_id")), plan_state=plan_state(rec.get("plan_id")),
                marketing_name=text(rec.get("marketing_name")), summary_url=text(rec.get("summary_url")),
                marketing_url=text(rec.get("marketing_url")), formulary_url=text(rec.get("formulary_url")),
                network_tiers=sorted({text(n.get("network_tier")) for n in net if isinstance(n, dict) and n.get("network_tier")}),
                years=listed(rec.get("years")), last_updated_on=text(rec.get("last_updated_on")),
                other_fields_json=text({k: v for k, v in rec.items() if k not in known}) if set(rec) - known else "", **src)


LISTS = {"facility_type", "specialty", "languages", "plan_ids", "plan_states", "network_tiers", "plan_years", "years"}


def schema(cols):
    import pyarrow as pa
    return pa.schema([(c, pa.list_(pa.string()) if c in LISTS else pa.string()) for c in cols])


def records(path):
    """Every top-level record of a JSON array file, one at a time. Yields dicts; anything else is yielded as-is."""
    import ijson
    with open(path, "rb") as f:
        yield from ijson.items(f, "item", use_float=True)


def build_table(path, kind, src, put, part_rows=PART_ROWS):
    """Table(s) for one saved file. put(local parquet path, part number) -> key. Returns counts."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    cols, make = (PROVIDER_COLS, provider_row) if kind == "providers" else (PLAN_COLS, plan_row)
    sch = schema(cols)
    rows, n, odd, parts, by_state, states_rows = [], 0, 0, [], {}, {}
    tmp = Path(tempfile.mkdtemp())

    def flush():
        nonlocal rows
        if rows:
            local = tmp / f"p{len(parts)}.parquet"
            pq.write_table(pa.Table.from_pylist(rows, schema=sch), local, compression="zstd")
            parts.append(dict(key=put(local, len(parts)), rows=len(rows)))
            local.unlink()
            rows = []

    for rec in records(path):
        if not isinstance(rec, dict):
            odd += 1
            continue
        row = make(rec, src)
        rows.append(row)
        n += 1
        for s in (row["plan_states"] if kind == "providers" else [row["plan_state"]]):
            if s:
                by_state[s] = by_state.get(s, 0) + 1
        if len(rows) >= part_rows:
            flush()
    flush()
    return dict(rows=n, records_that_were_not_objects=odd, parts=parts, by_state=dict(sorted(by_state.items())))


class Web:
    """One request at a time, a pause between requests to the same website, and a count of refusals in a row."""

    def __init__(self, pause=PAUSE, opener=None, sleep=time.sleep):
        self.pause, self.opener, self.sleep, self.last, self.refused = pause, opener or self._open, sleep, {}, {}

    @staticmethod
    def _open(url):
        return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180)

    def left_alone(self, url):
        return self.refused.get(site(url), 0) >= REFUSALS_BEFORE_LEAVING

    def fetch(self, url, path):
        """Stream url to path. Returns (bytes, sha256). Raises on any failure, after counting it for the website."""
        s = site(url)
        wait = self.pause - (time.time() - self.last.get(s, 0))
        if wait > 0:
            self.sleep(wait)
        h, n = hashlib.sha256(), 0
        try:
            with self.opener(url) as r, open(path, "wb") as f:
                for b in iter(lambda: r.read(1 << 22), b""):
                    f.write(b)
                    h.update(b)
                    n += len(b)
        except Exception:
            self.refused[s] = self.refused.get(s, 0) + 1
            raise
        finally:
            self.last[s] = time.time()
        self.refused[s] = 0
        return n, h.hexdigest()


def pack(src, dst, sha):
    """zstd-pack src to dst, then unpack dst and check it is byte-for-byte the original. Returns packed bytes."""
    import zstandard
    with open(src, "rb") as i, open(dst, "wb") as o:
        zstandard.ZstdCompressor(level=10).copy_stream(i, o)
    h = hashlib.sha256()
    with open(dst, "rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as r:
        for b in iter(lambda: r.read(1 << 22), b""):
            h.update(b)
    if h.hexdigest() != sha:
        raise RuntimeError("the packed copy does not unpack to the original bytes")
    return Path(dst).stat().st_size


def safe(name):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[-80:] or "file"


def pull_index(s3, bucket, web, index_url, year, day, max_files=0, dry=False):
    """Everything for one index address. Returns the note (and saves it unless dry)."""
    import store
    key, note_key = key_of(index_url), NOTE.format(year=year, key=key_of(index_url))
    last = {}
    if not dry:
        try:
            last = json.loads(s3.get_object(Bucket=bucket, Key=note_key)["Body"].read())
        except Exception as e:
            if not store.missing(e):
                raise      # storage did not answer: stop
    before = {f["url"]: f for f in last.get("files", []) if f.get("result") in ("saved", "unchanged")}
    note = dict(index_url=index_url, key=key, plan_year=str(year), pulled_on=day, files=[], index_result="ok")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        try:
            web.fetch(index_url, tmp / "index.json")
            idx = json.loads((tmp / "index.json").read_text("utf-8-sig"))
            if not isinstance(idx, dict):
                raise ValueError("the index is not a JSON object")
        except Exception as e:
            note["index_result"] = f"could not be read: {type(e).__name__}: {str(e)[:200]}"
            idx = {}
        todo = [("plans", u) for u in idx.get("plan_urls") or []] + [("providers", u) for u in idx.get("provider_urls") or []]
        note["files_listed"] = dict(plans=len(idx.get("plan_urls") or []), providers=len(idx.get("provider_urls") or []),
                                    drug_lists_not_pulled=len(idx.get("formulary_urls") or []))
        for i, (kind, url) in enumerate(todo):
            url = urllib.parse.urljoin(index_url, str(url))
            f = dict(kind=kind, url=url)
            note["files"].append(f)
            if max_files and i >= max_files:
                f["result"] = "not tried: over this run's file limit"
                continue
            if web.left_alone(url):
                f["result"] = f"not tried: {site(url)} refused {REFUSALS_BEFORE_LEAVING} requests in a row, left alone for this run"
                continue
            local = tmp / "file.json"
            try:
                n, sha = web.fetch(url, local)
            except Exception as e:
                f["result"] = f"refused or failed: {type(e).__name__}: {str(e)[:200]}"
                continue
            f.update(bytes=n, sha256=sha)
            old = before.get(url, {})
            if old.get("sha256") == sha and old.get("table", {}).get("rows") is not None:
                f.update(result="unchanged", raw_key=old["raw_key"], packed_bytes=old.get("packed_bytes"),
                         fetched_on=old.get("fetched_on"), table=old["table"])
                continue
            raw_key = RAW.format(key=key, kind=kind, day=day, sha12=sha[:12], name=safe(Path(urllib.parse.urlparse(url).path).name))
            if not dry:
                f["packed_bytes"] = pack(local, tmp / "file.zst", sha)
                s3.upload_file(str(tmp / "file.zst"), bucket, raw_key)
            f.update(result="saved" if not dry else "read only (dry run)", raw_key=raw_key, fetched_on=day)
            src = dict(source_url=url, source_index=index_url, source_raw_key=raw_key, source_sha256=sha, fetched_on=day)

            def put(p, part, kind=kind, sha=sha):
                k = PROVIDERS.format(key=key, sha12=sha[:12], n=part) if kind == "providers" else PLANS.format(key=key, sha12=sha[:12])
                if not dry:
                    s3.upload_file(str(p), bucket, k)
                return k
            try:
                f["table"] = build_table(local, kind, src, put)
                if f["table"]["rows"] == 0:
                    f["table"]["note"] = "no records found: the file is not a JSON list of records"
            except Exception as e:
                if hasattr(e, "response"):
                    raise      # a storage error: stop
                f["table"] = dict(rows=None, error=f"{type(e).__name__}: {str(e)[:200]}")
    done = [f for f in note["files"] if f.get("result") in ("saved", "unchanged", "read only (dry run)")]
    note["counts"] = dict(listed=len(note["files"]), got=len(done), refused_or_failed=sum(1 for f in note["files"] if f.get("result", "").startswith("refused")),
                          not_tried=sum(1 for f in note["files"] if f.get("result", "").startswith("not tried")),
                          table_failed=sum(1 for f in done if f.get("table", {}).get("rows") is None),
                          bytes=sum(f.get("bytes", 0) for f in done), packed_bytes=sum(f.get("packed_bytes") or 0 for f in done))
    for kind, name in (("plans", "plans_by_state"), ("providers", "provider_records_by_state")):
        tot = {}
        for f in done:
            if f["kind"] == kind:
                for s, c in (f.get("table", {}).get("by_state") or {}).items():
                    tot[s] = tot.get(s, 0) + c
        note[name] = dict(sorted(tot.items()))
    if not dry:
        s3.put_object(Bucket=bucket, Key=note_key, Body=json.dumps(note, indent=1).encode(), ContentType="application/json")
    return note


def index_addresses(s3, bucket, year, older=3):
    """[(address, list year)]: every address on the current list, then addresses only on an earlier list."""
    import store
    out, seen = [], set()
    for y in range(int(year), int(year) - older - 1, -1):
        try:
            body = s3.get_object(Bucket=bucket, Key=URL_LIST.format(year=y))["Body"].read()
        except Exception as e:
            if store.missing(e):
                if y == int(year):
                    raise RuntimeError(f"the CMS marketplace list for {year} is not saved; run the list job first")
                continue
            raise
        for r in csv.DictReader(io.StringIO(body.decode("utf-8-sig"))):
            u = (r.get("index_url") or "").strip()
            if u.lower().startswith("http") and u not in seen:
                seen.add(u)
                out.append((u, str(y)))
    return out


def summarize(s3, bucket, year):
    notes = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=SUMMARY.format(year=year)):
        for o in page.get("Contents", []):
            if o["Key"].endswith(".json") and not o["Key"].endswith("summary.json"):
                notes.append(json.loads(s3.get_object(Bucket=bucket, Key=o["Key"])["Body"].read()))
    states = {}
    for n in notes:
        for field, col in (("plans_by_state", "plans"), ("provider_records_by_state", "provider_records")):
            for s, c in (n.get(field) or {}).items():
                d = states.setdefault(s, dict(state=s, plans=0, provider_records=0, indexes=set()))
                d[col] += c
                d["indexes"].add(n["key"])
    rows = [dict(state=s, plans=d["plans"], provider_records=d["provider_records"], insurer_indexes=len(d["indexes"])) for s, d in sorted(states.items())]
    tot = {k: sum(n.get("counts", {}).get(k, 0) for n in notes) for k in ("listed", "got", "refused_or_failed", "not_tried", "table_failed", "bytes", "packed_bytes")}
    summary = dict(plan_year=str(year), indexes=len(notes), indexes_not_readable=[n["index_url"] for n in notes if n.get("index_result") != "ok"],
                   totals=tot, states_with_provider_records=[r["state"] for r in rows if r["provider_records"]], by_state=rows,
                   note="provider_records counts a record once for every state it has a plan in; one provider can be several records")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["state", "plans", "provider_records", "insurer_indexes"])
    w.writeheader()
    w.writerows(rows)
    s3.put_object(Bucket=bucket, Key=SUMMARY.format(year=year) + "by_state.csv", Body=buf.getvalue().encode(), ContentType="text/csv")
    s3.put_object(Bucket=bucket, Key=SUMMARY.format(year=year) + "summary.json", Body=json.dumps(summary, indent=1).encode(), ContentType="application/json")
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", default="2026")
    ap.add_argument("--batch", default="0/1", help="i/n: this machine takes batch i of n (split by website)")
    ap.add_argument("--only", default="", help="only index addresses containing this")
    ap.add_argument("--index-url", default="", help="one index address, instead of the saved lists")
    ap.add_argument("--max-files", type=int, default=0, help="per index, for a small first run (0 = all)")
    ap.add_argument("--dry", action="store_true", help="download and read, save nothing")
    ap.add_argument("--summary", action="store_true", help="only add up the saved notes into summary.json and by_state.csv")
    a = ap.parse_args()
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    s3 = bucket = None
    if not (a.dry and a.index_url):
        import store
        s3, bucket = store.r2()
    if a.summary:
        s = summarize(s3, bucket, a.year)
        print(f"{s['indexes']} indexes; files listed {s['totals']['listed']:,}, got {s['totals']['got']:,}, refused or failed "
              f"{s['totals']['refused_or_failed']:,}, not tried {s['totals']['not_tried']:,}; {s['totals']['bytes']:,} bytes as served, "
              f"{s['totals']['packed_bytes']:,} packed; states with provider records ({len(s['states_with_provider_records'])}): "
              f"{' '.join(s['states_with_provider_records'])}")
        return
    i, n = (int(x) for x in a.batch.split("/"))
    todo = [(a.index_url, a.year)] if a.index_url else index_addresses(s3, bucket, a.year)
    todo = [(u, y) for u, y in todo if a.only.lower() in u.lower() and (a.index_url or batch_of(u, n) == i)]
    print(f"batch {i} of {n}: {len(todo)} index addresses")
    web = Web()
    for u, y in todo:
        note = pull_index(s3, bucket, web, u, a.year, day, a.max_files, a.dry)
        c = note["counts"]
        print(f"{u} (list {y}): {note['index_result']}; listed {c['listed']}, got {c['got']}, refused or failed {c['refused_or_failed']}, "
              f"not tried {c['not_tried']}, table failed {c['table_failed']}; {c['bytes']:,} bytes, {c['packed_bytes']:,} packed; "
              f"provider records by state {note['provider_records_by_state']}")


if __name__ == "__main__":
    main()
