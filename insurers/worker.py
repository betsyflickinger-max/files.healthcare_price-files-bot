"""Runs on a rented machine: read insurer files and replace their tables in R2, then delete itself.

Queue mode (Oct 14, 2026; the default): claim the next job from the shared queue (insurers/fleet.py) that this
machine is big enough for, read it, save its result, and claim another, until nothing is left that it can take.
Old mode (a fixed list, RUN_ID + GROUP set): R2 bot/insurers/runs/<RUN_ID>/<GROUP>.csv (slot, url, network_label, prev_table).
For each file:
  1. 06f_full_extract.py (unchanged pipeline code): download, read the roster, stream every price for
     every in-scope provider into data/rates/<name>.parquet and data/membership/<name>.parquet.
  2. Upload both to R2 data/full/rates/ and data/full/membership/.
  3. Double-count fix: if this network's previous table had a different name (insurers date their file
     names), move the old tables to history/insurers/<yyyy-mm>/ (kept permanently) so a build over data/full/rates/*.parquet
     counts each network once. The old table is only moved after the new one is safely uploaded.
  4. Upload the file's inventory (06f census) to bot/insurers/census/<yyyy-mm>/<scope>/<table>.json.
  5. Write a result marker: bot/insurers/runs/<RUN_ID>/done/<slot>.json
"""
import csv
import io
import json
import re
import shutil
import os
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path

import boto3
import duckdb
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import area_inventory  # noqa: E402
import bounded_db  # noqa: E402

HERE = Path(__file__).resolve().parent
PIPE, DATA = HERE / "pipeline", HERE / "data"
E = {k: "".join(os.environ.get(k, "").split()) for k in
     ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "DIGITALOCEAN_TOKEN", "RUN_ID", "GROUP",
      "BOT_GITHUB_TOKEN")}
# Oct 15, 2026: BCBSTX tables are several GB. With boto3's defaults (60 s read timeout, 8 MB parts, 10 at a time) their
# uploads failed (InvalidPart / upload failed), and moving an old table hit "EntityTooLarge" (a one-step copy is capped
# at 5 GB) or timed out. Now: long timeouts with retries, bigger parts a few at a time, a multipart copy, and a whole
# upload is retried before the file is called failed.
from boto3.s3.transfer import TransferConfig  # noqa: E402
from botocore.config import Config  # noqa: E402

s3 = boto3.client("s3", endpoint_url=(os.environ.get("STORAGE_ENDPOINT") or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"),
                  aws_access_key_id=E["R2_ACCESS_KEY_ID"], aws_secret_access_key=E["R2_SECRET_ACCESS_KEY"],
                  region_name=(os.environ.get("STORAGE_REGION") or "auto"),
                  config=Config(connect_timeout=60, read_timeout=900, retries={"max_attempts": 10, "mode": "adaptive"}))
BIG = TransferConfig(multipart_threshold=64 << 20, multipart_chunksize=256 << 20, max_concurrency=4)
B = E["R2_BUCKET"]


def put(path, key, tries=3, metadata=None):
    """Upload a local file; on failure wait and start the whole upload again (a failed multipart upload can't resume)."""
    for i in range(tries):
        try:
            s3.upload_file(str(path), B, key, Config=BIG, **({"ExtraArgs":{"Metadata":metadata}} if metadata else {}))
            return
        except Exception as e:
            if i == tries - 1:
                raise
            print(f"upload of {key} failed ({type(e).__name__}); retrying in {60 * (i + 1)} s", flush=True)
            time.sleep(60 * (i + 1))
RUN = os.environ.get("RUN_PREFIX", "bot/insurers/") + f"runs/{E['RUN_ID']}/"
OUT = os.environ.get("OUT_PREFIX", "data/full/")  # data/full/ = DFW tables, data/tx/ = all of Texas (set per job in queue mode)
SCOPE_KEY = os.environ.get("SCOPE_KEY", "reference/publisher/7a2ad8ad2fc6ba59e15d78f9e61db08797164a49453ceaf2ab5d8ab593b2446e/scope.parquet")
SCOPE_FILE = DATA / "scope.parquet"
LOG = []
LOG_KEY = RUN + f"log_{E['GROUP']}.txt"


def log(*a):
    m = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(m, flush=True)
    LOG.append(m)
    try:
        s3.put_object(Bucket=B, Key=LOG_KEY, Body="\n".join(LOG[-3000:]).encode())
    except Exception:
        pass


def stem(name):  # same naming as 06f
    for ext in (".gz", ".json", ".zip", ".7z"):
        if name.endswith(ext):
            name = name[: -len(ext)]
    return name[:180]


def exists(key):
    try:
        s3.head_object(Bucket=B, Key=key)
        return True
    except Exception:
        return False


SHARE_READS = os.environ.get("SHARE_READS", "1") != "0"   # Oct 24, 2026: one read of a file for every area waiting on it
SHARE_MAX = 6                                             # at most this many areas per read (memory for the provider lists)
# Dec 16, 2026 (Betsy: "yes split aetna"): the biggest files (the 32 GB tier: Aetna's national files, billions of rows per
# area) are read one area per machine again. On Dec 9-11 a read shared by 4 or 5 areas took days and ran out of memory
# writing each area's rows, while one area alone took 3 to 13 hours. Smaller files still share one read.
SHARE_BELOW_MEM = int(os.environ.get("SHARE_BELOW_MEM", "32"))   # a job that needs this much memory or more is never shared


def may_share(job, machine_mem, gha=False):
    """True when this job's file may be read once for several areas on this machine."""
    return bool(SHARE_READS and job.get("kind", "insurer") == "insurer" and job.get("fields_only") != "1"
                and not gha and machine_mem >= 16 and int(job.get("mem", 8) or 8) < SHARE_BELOW_MEM)
HISTORY = "history/insurers/"   # every replaced insurer table, by month replaced; kept permanently


def move(src, dst):
    """Copy then delete. s3.copy does a multipart copy for big tables (copy_object stops at 5 GB); the old table is
    deleted only once the copy exists at the full size."""
    s3.copy({"Bucket": B, "Key": src}, B, dst, Config=BIG)
    if s3.head_object(Bucket=B, Key=dst)["ContentLength"] != s3.head_object(Bucket=B, Key=src)["ContentLength"]:
        raise RuntimeError(f"copy of {src} came out a different size; old table left in place")
    s3.delete_object(Bucket=B, Key=src)


def header_date(out):
    """The file's own last_updated_on, from the reader's first line ("<insurer> | <network> | updated 2026-08-13").
    Dec 6, 2026: the date used to come only from the finished tables. Community Health Choice's three Ultra files hold
    no DFW provider, so their tables are empty and no date was saved. Their link gives no ETag, so the bot's only
    "unchanged" test is the date inside the file: with none saved it queued all three again at every day's check."""
    m = re.search(r"\| updated (\d{4}-\d{2}-\d{2})[ \t]*$", out or "", re.M)
    return m.group(1) if m else ""


def clear_leftovers(new=""):
    """Dec 18, 2026: a read that dies (disk full, out of memory) leaves its working files on the machine: the reader's
    temporary folder, the half-written table, the downloaded or unpacked file. The next file on the same machine then
    starts on a full disk and fails too (Aetna's c2 "1if" file failed on Dec 13 before reading a byte, disk 386 of 387
    GB used). Each machine reads one file at a time in its own folder, so before a read nothing here is in use.
    `new` = the table name of a read that just failed: its half-written tables go too."""
    for p in DATA.glob("tmp*"):
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    for pat in ("dl_*", "dl.7z", "cs_*.json.gz"):
        for p in DATA.glob(pat):
            p.unlink(missing_ok=True)
    for d in ("unpacked", "duckdb_spill"):
        shutil.rmtree(DATA / d, ignore_errors=True)
    if new:
        for sub in ("rates", "membership", "codes", "ends"):
            (DATA / sub / f"{new}.parquet").unlink(missing_ok=True)


def one(job, shared=None, done=None):
    """Read one insurer file. shared (Oct 24, 2026): [(job, scope file, out prefix)] for every area this read serves;
    the extractor then runs once with all their providers and split_publish() writes each area's own tables."""
    clear_leftovers()
    t0 = time.time()
    url, label = job["url"], job["network_label"]
    src, extra = url, []
    if url.split("?")[0].endswith(".7z"):  # BSW posts 7-Zip archives: unpack the rate file first
        src, extra = unpack_7z(url), ["--source-url", url.split("?")[0]]
    elif url.split("?")[0].lower().endswith(".zip") and "caresource.com/" not in url:
        # Nov 30, 2026: Oscar's Optum Behavioral files are a .zip holding one .json. The reader (mrfrows) opens .gz and
        # plain .json only, so unpack first. CareSource zips keep their own path (pipeline/caresource.py).
        src, extra = unpack_zip(url), ["--source-url", url.split("?")[0]]
    import fleet
    new = stem(fleet.link_name(src) if src.startswith("http") else Path(src).name)
    res = dict(slot=job["slot"], url=url, table=new, prev_table=job.get("prev_table", ""), ok=False)
    if job.get("fields_only") == "1":
        return fields_only(job, src, label, extra, new, res, t0)
    for sub in ("rates", "membership", "codes", "ends"):
        (DATA / sub / f"{new}.parquet").unlink(missing_ok=True)
    p = subprocess.run([sys.executable, str(PIPE / "06f_full_extract.py"), src, "--network", label,
                        "--scope", str(SCOPE_FILE)] + extra, cwd=PIPE, capture_output=True, text=True,
                       env=dict(os.environ,NETWORK_TRACE=job.get("network_trace","0")))
    if src != url:
        Path(src).unlink(missing_ok=True)
    res["file_last_updated_on"] = header_date(p.stdout)   # publish() prefers the date saved in the tables
    tail = (p.stdout + p.stderr).strip().splitlines()[-6:]
    if p.returncode != 0:  # record why: the program's own error, plus any out-of-memory kill
        err = p.stderr.strip().splitlines()[-12:]
        oom = subprocess.run("dmesg 2>/dev/null | grep -iE 'out of memory|killed process' | tail -2; df -h / | tail -1",
                             shell=True, capture_output=True, text=True).stdout.strip().splitlines()
        tail = tail + [f"exit code {p.returncode}"] + err + oom
    log(f"[{job['slot']}]", *tail)
    rates, memb = DATA / "rates" / f"{new}.parquet", DATA / "membership" / f"{new}.parquet"
    if p.returncode != 0 or not rates.exists() or not memb.exists():
        res["error"] = " | ".join(tail)[-1500:] or f"06f exit {p.returncode}"
        if "premature EOF" in res["error"]:  # Oct 15, 2026: Community Health Choice's server stops every file at 128,000 bytes
            res["error"] = ("insurer's file is cut off: it ends partway through the price list (a problem with the "
                            "insurer's file, not the reader) | " + res["error"])[:1500]
        clear_leftovers(new)   # Dec 18: free the disk now, not only when the next file starts
        return res
    if not shared:
        return publish(job, OUT, new, res, rates, memb, {s: DATA / s / f"{new}.parquet" for s in ("codes", "ends")},
                       DATA / "census" / f"{new}.json", t0)
    return split_publish(shared, new, res, rates, memb, t0, done)


def publish(job, out, new, res, rates, memb, extra_files, census_file, t0):
    """Upload one area's tables (rates, membership, codes, ends, census) under `out` and move the area's previous table
    to history. The local files are removed once uploaded. (Split out of one() on Oct 24, 2026 for shared reads.)"""
    con = bounded_db.connect(DATA / "duckdb_spill")   # Dec 2, 2026: stays inside the machine's memory (see bounded_db.py)
    res["rows"] = con.execute(f"select count(*) from '{rates}'").fetchone()[0]
    res["roster_rows"] = con.execute(f"select count(*) from '{memb}'").fetchone()[0]
    meta = con.execute(f"select any_value(reporting_entity_name), any_value(last_updated_on) from '{memb}'").fetchone()
    # Dec 6, 2026: a file with no rows for this area has empty tables, so no date in them: keep the reader's (header_date)
    res["reporting_entity_name"], res["file_last_updated_on"] = meta[0] or "", meta[1] or res.get("file_last_updated_on", "")
    opts = {}
    if job.get("scope_sha256"):
        import uuid
        opts["metadata"] = {"scope-sha256": job["scope_sha256"], "collection-id": uuid.uuid4().hex}
    put(rates, f"{out}rates/{new}.parquet", **opts)
    put(memb, f"{out}membership/{new}.parquet", **opts)
    rates.unlink(); memb.unlink()
    for sub in ("codes", "ends"):   # code descriptions once per code; per-provider contract end dates
        f = extra_files.get(sub)
        if f and f.exists():
            put(f, f"{out}{sub}/{new}.parquet")
            f.unlink()
    cen = census_file   # "what's in the file" inventory; kept per month so history builds up
    if cen and cen.exists():
        try:
            put(cen, f"bot/insurers/census/{date.today().strftime('%Y-%m')}/{out.strip('/').replace('/', '_')}/{new}.json")
        except Exception as e:
            log(f"[{job['slot']}] census upload failed: {e}")
        cen.unlink()
    old = job.get("prev_table", "")
    if old and old != new:
        month = date.today().strftime("%Y-%m")
        for sub in ("rates", "membership", "codes", "ends"):
            k = f"{out}{sub}/{old}.parquet"
            if exists(k):
                # Oct 15, 2026 (Betsy): never delete a table; old months are kept for price history in history/insurers/
                # (outside work/, which has a 60-day cleanup rule). If archiving keeps failing, the file is reported as
                # failed and the old table stays where it is until the next try; nothing is removed.
                dst = f"{HISTORY}{month}/{out.strip('/').replace('/', '_')}/{sub}/{old}.parquet"
                for i in range(3):
                    try:
                        move(k, dst)
                        break
                    except Exception as e:
                        if i == 2:
                            raise RuntimeError(f"could not archive old table {k} after 3 tries ({type(e).__name__}); "
                                               "it was left in place, nothing deleted")
                        time.sleep(60 * (i + 1))
        res["retired"] = old
    res.update(ok=True, secs=round(time.time() - t0))
    return res


def split_area(scope_file, pairs):
    """Write one area's rows of each (source table, area table) pair, in a process of its own. Dec 2, 2026: when this
    step ran inside the worker and was killed (Aetna's November Texas HMO files, 5.4 billion rows), the worker died
    with it, the machine deleted itself and the 5 to 7 hour read was thrown away, four times. Now a killed split
    leaves the worker and the finished read in place and is tried once more with a quarter of the memory on one
    thread. Returns "" when the area's tables are written, else why not (the area is then reported failed with that
    reason, and the other areas still get their tables)."""
    why = ""
    for low in (False, True):
        p = subprocess.run([sys.executable, str(HERE / "bounded_db.py"), "copy-area", "1" if low else "0",
                            str(DATA / "duckdb_spill"), str(scope_file)] + [str(x) for pair in pairs for x in pair],
                           capture_output=True, text=True)
        if p.returncode == 0:
            return ""
        last = " ".join((p.stderr or p.stdout or "").strip().splitlines()[-3:])[-300:]
        killed = p.returncode in (-9, 137)
        why = (f"splitting the finished table was {'killed (most likely out of memory)' if killed else 'stopped by an error'} "
               f"(exit {p.returncode}{', second try with less memory' if low else ''}): {last or 'no message'}")
        log(f"  ! split {'failed again' if low else 'failed, trying once more with less memory'} (exit {p.returncode}) {last[:200]}")
        for _, dest in pairs:   # a half-written area table must not be uploaded
            Path(dest).unlink(missing_ok=True)
        shutil.rmtree(DATA / "duckdb_spill", ignore_errors=True)
    return "the read itself finished, but " + why


def split_publish(shared, new, res0, rates, memb, t0, done=None):
    """Oct 24, 2026 (Betsy OK'd): one read of a national file serves every area waiting for it. The read used the union
    of the areas' provider lists; here each area gets exactly the rows whose NPI is on its own list (the same rows a
    read with only that list writes: rates, membership and contract end dates all carry the NPI; code names are the
    same for every area). Returns {job id: result}.
    Dec 5, 2026: done(job, result) is called as soon as each area's tables are uploaded (or have failed), so the area
    is recorded right then. Before, every area's result waited for the last area. Cigna's December Open Access Plus
    and Pathwell files took 25 hours to read and 3 to 9 hours per area to split; DFW's tables were uploaded at hour 29,
    but the bot deletes a machine with no result after 48 hours, so DFW was counted failed and the file went back
    in line for another full read."""
    out_res = {}

    def tell(j):
        if done:
            try:
                done(j, out_res[j["id"]])
            except Exception as e:   # not recorded now: the worker records it after the last area, as before
                log(f"[{j['id']}] could not record {j['scope']}'s result yet ({type(e).__name__}); will try again at the end")
    # Dec 2, 2026: each area's split runs in its own process with bounded memory (split_area, bounded_db.py). Before,
    # it ran here on a plain duckdb.connect() (80% of the machine's memory, every core) and a kill took the worker,
    # the machine and the finished read with it.
    ends, codes, cen = DATA / "ends" / f"{new}.parquet", DATA / "codes" / f"{new}.parquet", DATA / "census" / f"{new}.json"
    areas = [j["scope"] for j, _, _ in shared]
    for j, scope_file, out in shared:
        d = DATA / "split" / j["scope"]
        for sub in ("rates", "membership", "ends", "codes", "census"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        r_, m_ = d / "rates" / f"{new}.parquet", d / "membership" / f"{new}.parquet"
        log(f"[{j['id']}] shared read: writing {j['scope']}'s rows")   # so the log shows which step a machine died in
        extra = {}
        if ends.exists():
            extra["ends"] = d / "ends" / f"{new}.parquet"
        res = dict(res0, slot=j["slot"], url=j["url"], prev_table=j.get("prev_table", ""), shared_read=areas)
        why = split_area(scope_file, [(rates, r_), (memb, m_)] + ([(ends, extra["ends"])] if "ends" in extra else []))
        if why:   # this area is reported failed with the real reason; the worker, the read and the other areas carry on
            out_res[j["id"]] = dict(res, ok=False, error=why)
            log(f"[{j['id']}] shared read: {j['scope']} not written: {why[:200]}")
            tell(j)
            continue
        if codes.exists():
            extra["codes"] = d / "codes" / f"{new}.parquet"
            shutil.copy(codes, extra["codes"])
        # Count only the split tables. A missing combined census must not suppress local totals.
        cf = None
        try:
            base = json.loads(cen.read_text()) if cen.exists() else {
                "source_file": new, "network": j.get("network_label", ""),
                "checked_on": date.today().isoformat(),
                "header": {"last_updated_on": res.get("file_last_updated_on", "")}}
            with bounded_db.connect(DATA / "duckdb_spill") as con:
                rows = con.execute("select count(*) from read_parquet(?)", [str(r_)]).fetchone()[0]
                roster, no_prices, npis = con.execute(
                    "select count(*), count(*) filter (where try_cast(priced_rows as bigint)=0), "
                    "count(distinct npi) from read_parquet(?)", [str(m_)]).fetchone()
            region = out.strip("/").split("/")[-1]
            c = area_inventory.regional(base, region, rows, roster, no_prices, npis, areas)
            path = d / "census" / f"{new}.json"
            path.write_text(json.dumps(c))
            cf = path
        except Exception as e:
            log(f"[{j['id']}] regional inventory unavailable ({type(e).__name__})")
        try:
            out_res[j["id"]] = publish(j, out, new, res, r_, m_, extra, cf, t0)
        except Exception as e:
            out_res[j["id"]] = dict(res, ok=False, error=f"{type(e).__name__}: {str(e)[:400]}")
        log(f"[{j['id']}] shared read: {out_res[j['id']].get('rows', '')} rows for {j['scope']}")
        tell(j)
    for f in (rates, memb, ends, codes, cen):
        f.unlink(missing_ok=True)
    return out_res


def fields_only(job, src, label, extra, new, res, t0):
    """Oct 15, 2026: an unchanged file whose tables came from an older reader. Instead of re-writing every price row
    (billions for Aetna, 3+ hours), stream the file once and keep only the fields the reader has kept since Oct 13
    (06f --fields-only -> data/fields/). Saved next to the existing tables under the existing table's name; the rates
    and membership tables are not touched."""
    name = job.get("prev_table") or new
    f = DATA / "fields" / f"{new}.parquet"
    f.unlink(missing_ok=True)
    p = subprocess.run([sys.executable, str(PIPE / "06f_full_extract.py"), src, "--network", label, "--scope", str(SCOPE_FILE),
                        "--fields-only"] + extra, cwd=PIPE, capture_output=True, text=True)
    if src != job["url"]:
        Path(src).unlink(missing_ok=True)
    tail = (p.stdout + p.stderr).strip().splitlines()[-6:]
    if p.returncode != 0:
        tail += [f"exit code {p.returncode}"] + p.stderr.strip().splitlines()[-12:]
    log(f"[{job['slot']}] (new fields only)", *tail)
    if p.returncode != 0 or not f.exists():
        res["error"] = " | ".join(tail)[-1500:] or f"06f exit {p.returncode}"
        return res
    put(f, f"{OUT}fields/{name}.parquet")
    f.unlink()
    res.update(ok=True, fields_only=True, table=name, secs=round(time.time() - t0))
    return res


def unpack_7z(url):
    """Download a .7z and extract its rate file (the largest .json inside). Returns the local path."""
    import py7zr
    arc = DATA / "dl.7z"
    with requests.get(url, stream=True, timeout=600) as r:
        r.raise_for_status()
        with open(arc, "wb") as f:
            for ch in r.iter_content(8 << 20):
                f.write(ch)
    out = DATA / "unpacked"
    out.mkdir(exist_ok=True)
    with py7zr.SevenZipFile(arc) as z:
        member = max((i for i in z.list() if i.filename.endswith(".json")), key=lambda i: i.uncompressed).filename
        z.extract(path=out, targets=[member])
    arc.unlink()
    return str(out / member)


def unpack_zip(url):
    """Download a .zip and extract its rate file (the largest .json inside). The extracted file is named after the
    zip, not the inner file, so the table name keeps the insurer (Oscar's inner names start "2014_OBH_MRRF_...").
    Returns the local path."""
    import zipfile
    name = stem(url.split("?")[0].rsplit("/", 1)[-1])
    arc = DATA / f"dl_{name}.zip"
    with requests.get(url, stream=True, timeout=600) as r:
        r.raise_for_status()
        with open(arc, "wb") as f:
            for ch in r.iter_content(8 << 20):
                f.write(ch)
    out = DATA / "unpacked"
    out.mkdir(exist_ok=True)
    dst = out / f"{name}.json"
    with zipfile.ZipFile(arc) as z:
        member = max((i for i in z.infolist() if i.filename.lower().endswith(".json")), key=lambda i: i.file_size)
        with z.open(member) as fi, open(dst, "wb") as fo:
            shutil.copyfileobj(fi, fo, 8 << 20)
    arc.unlink()
    return str(dst)


def wake_github():
    """Tell GitHub this machine is done, so a waiting file starts right away instead of at the next 10-minute pass."""
    if not E["BOT_GITHUB_TOKEN"]:
        return
    try:
        r = requests.post("https://api.github.com/repos/betsyflickinger-max/price-files-bot/actions/workflows/insurers.yml/dispatches",
                          headers={"Authorization": f"Bearer {E['BOT_GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"},
                          json={"ref": "main", "inputs": {"dry_run": "false", "fill": "true"}}, timeout=30)
        log(f"asked GitHub to fill this slot: HTTP {r.status_code}")
    except Exception as e:
        log("could not reach GitHub (the 10-minute pass will fill the slot):", e)


def self_delete():
    try:
        did = requests.get("http://169.254.169.254/metadata/v1/id", timeout=5).text.strip()
        requests.delete(f"https://api.digitalocean.com/v2/droplets/{did}",
                        headers={"Authorization": f"Bearer {E['DIGITALOCEAN_TOKEN']}"}, timeout=30)
    except Exception as e:
        log("self-delete failed (the GitHub side deletes leftover machines after 2 days):", e)


def me():
    """This machine: its DigitalOcean id, name and memory (read from DigitalOcean, since the launcher may have had to
    take a different size than it asked for)."""
    if os.environ.get("GHA_WORKER"):   # Oct 18, 2026: a free GitHub Actions machine (gha-fleet.yml) takes only small files
        tag = f"gha-{os.environ.get('GITHUB_RUN_ID', '0')}-{os.environ.get('GHA_INDEX', '1')}"
        return dict(droplet_id=tag, name="upfront-fleet-" + tag, mem=int(os.environ.get("WORKER_MEM", "8")))
    if os.environ.get("WORKER_NAME"):   # Oct 18, 2026: an always-on server (dedicated/setup.sh), one worker per slot
        n = os.environ["WORKER_NAME"]
        return dict(droplet_id=n, name="upfront-fleet-" + n, mem=int(os.environ.get("WORKER_MEM", "16")))
    meta = "http://169.254.169.254/metadata/v1/"
    did = requests.get(meta + "id", timeout=5).text.strip()
    name = requests.get(meta + "hostname", timeout=5).text.strip()
    mem = 0
    try:
        d = requests.get(f"https://api.digitalocean.com/v2/droplets/{did}", timeout=30,
                         headers={"Authorization": f"Bearer {E['DIGITALOCEAN_TOKEN']}"}).json()["droplet"]
        mem = int(d["memory"]) // 1024
    except Exception:
        kb = int(open("/proc/meminfo").read().split()[1])
        mem = round(kb / 1024 / 1024 * 1.05)
    return dict(droplet_id=did, name=name, mem=mem)


def machine_names():
    try:
        r = requests.get("https://api.digitalocean.com/v2/droplets", params={"per_page": 200}, timeout=60,
                         headers={"Authorization": f"Bearer {E['DIGITALOCEAN_TOKEN']}"})
        return [d["name"] for d in r.json()["droplets"]]
    except Exception:
        return []



CODE_CHECK_SECS = 600   # Oct 24, 2026: queue machines look for new bot code between files this often


def code_update():
    """True after pulling newer bot code. Machines clone the repo once at boot and used to keep that code for their
    whole life, so fixes pushed while they ran (e.g. 496f695, Mountain Health's long ids) never reached them and the
    same files failed again. Only on rented machines (GitHub runs check out fresh code every time)."""
    if os.environ.get("GHA_WORKER"):
        return False
    import subprocess
    root = str(HERE.parent)
    try:
        here = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30).stdout.strip()
        there = subprocess.run(["git", "-C", root, "ls-remote", "origin", "refs/heads/main"], capture_output=True, text=True,
                               timeout=60).stdout.split()[:1]
        if not here or not there or there[0] == here:
            return False
        subprocess.run(["git", "-C", root, "fetch", "-q", "--depth", "1", "origin", "main"], check=True, timeout=300)
        subprocess.run(["git", "-C", root, "reset", "-q", "--hard", "FETCH_HEAD"], check=True, timeout=60)
        subprocess.run(["go", "build", "-o", "mrfrows", "."], cwd=root + "/insurers/pipeline/mrfrows", timeout=900,
                       env=dict(os.environ, PATH=os.environ.get("PATH", "") + ":/usr/local/go/bin"))
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", root + "/insurers/requirements-worker.txt",
                        "-r", root + "/requirements.txt"], timeout=900)
        return True
    except Exception as e:
        print("code update check failed (keeping the current code):", e, flush=True)
        return False

def _yield_token(key, who):
    """True for the one machine whose write created this token (same create-only write as a queue claim, kept apart
    from bot/fleet/claims/ so it never counts as a file being read)."""
    try:
        import fleet   # create_only: If-None-Match where supported, write/wait/check on Backblaze (Nov 9, 2026)
        tok = dict(who, at=time.time())
        return fleet.create_only(s3, B, key, json.dumps(tok).encode(),
                                 lambda c: c.get("name") == who.get("name") and c.get("at") == tok["at"])
    except Exception:
        return False


def queue_main():
    """Keep claiming the next job this machine can take until none are left."""
    global OUT, SCOPE_FILE, LOG_KEY
    sys.path.insert(0, str(HERE))
    import fleet
    who = me()
    LOG_KEY = fleet.L + f"{who['name']}.txt"
    log(f"machine {who['name']} ({who['mem']} GB) taking jobs from the queue")
    (DATA / "rates").mkdir(parents=True, exist_ok=True)
    (DATA / "membership").mkdir(parents=True, exist_ok=True)
    have_scope, done_n, t_start = {}, 0, time.time()
    stop_after = float(os.environ.get("MAX_CLAIM_MINUTES", "0") or 0) * 60   # GitHub jobs end at 6 hours: stop claiming before
    last_code_check = time.time()
    while True:
        if time.time() - last_code_check > CODE_CHECK_SECS:   # between files only: nothing is claimed here
            last_code_check = time.time()
            if code_update():
                log(f"new bot code on GitHub: updated, restarting the worker ({done_n} files read so far)")
                os.execv(sys.executable, [sys.executable] + sys.argv)
        # Oct 24, 2026 (Betsy OK'd): a page build below its machine floor gets this machine's slot. Between files only,
        # and at most as many machines as the build is short (one token each per half hour), so nothing is cut off mid-read.
        if not (os.environ.get("GHA_WORKER") or os.environ.get("WORKER_NAME")):
            for bid, (short, gen) in fleet.build_shortfall(s3, B).items():
                if any(_yield_token(f"bot/fleet/yield/{bid}/{gen}/{k}.json", who) for k in range(short)):
                    log(f"stepping aside for page build {bid} (below its machine floor); {done_n} files read")
                    return
        if stop_after and time.time() - t_start > stop_after:
            log(f"time limit for new files reached ({done_n} files read); leaving the rest for the next run")
            return
        js = fleet.jobs(s3, B)
        cl = fleet.claims(s3, B)
        held = fleet.held_scopes(s3, B, js, machine_names())
        # Dec 14, 2026 (Betsy OK'd): a rented machine takes only files that need its size (fleet.takes), so small
        # files go to the smallest machines. Free GitHub machines and always-on servers still take anything that fits.
        rented = not (os.environ.get("GHA_WORKER") or os.environ.get("WORKER_NAME"))
        cand = fleet.order([j for jid, j in js.items()
                            if jid not in cl and j["scope"] not in held
                            and (fleet.takes(j, who["mem"]) if rented else j.get("mem", 8) <= who["mem"])
                            and not (os.environ.get("GHA_WORKER") and (j.get("kind", "insurer") != "insurer" or j.get("nogha")))])
        if not os.environ.get("GHA_WORKER") and fleet.reserve_on(s3, B):   # Dec 9, 2026: DFW reserve (free GitHub machines cost nothing)
            cand = fleet.reserve_jobs(cand)
        hc = fleet.host_counts(js, cl)   # Oct 29, 2026: skip files whose host already has its most machines (HOST_CAPS)
        cand = [j for j in cand if fleet.host(j) not in fleet.HOST_CAPS or hc.get(fleet.host(j), 0) < fleet.HOST_CAPS[fleet.host(j)]]
        paused = fleet.paused_hosts(s3, B)   # Nov 2, 2026: hosts that trickled a download wait out their pause
        cand = [j for j in cand if fleet.host(j) not in paused]
        job = next((j for j in cand if fleet.claim(s3, B, j["id"], who)), None)
        if job is None:
            left = len([j for jid, j in js.items() if jid not in cl])
            log(f"nothing left this machine can take ({done_n} files read; {left} unclaimed need a different size machine "
                f"or are held: {held or 'none held'})")
            return
        claimed_at = fleet.iso()
        stop = threading.Event()
        # Oct 24, 2026 (Betsy OK'd): a national file waiting for several areas (e.g. Aetna's for Texas, the seven states,
        # the Northeast and the West) is read once for all of them instead of once per area on separate machines.
        sibs = []
        if may_share(job, who["mem"], bool(os.environ.get("GHA_WORKER"))):
            base = fleet.link_key(job["url"])
            cl2 = fleet.claims(s3, B)
            for jid2, j2 in js.items():
                if len(sibs) >= SHARE_MAX - 1:
                    break
                if (jid2 != job["id"] and jid2 not in cl2 and j2.get("kind", "insurer") == "insurer"
                        and j2.get("fields_only") != "1" and fleet.link_key(j2["url"]) == base
                        and j2.get("network_trace") == job.get("network_trace") and j2["scope"] != job["scope"] and j2["scope"] not in held
                        and j2["scope"] not in {x["scope"] for x in sibs} and j2.get("mem", 8) <= who["mem"]
                        and fleet.claim(s3, B, jid2, who)):
                    sibs.append(j2)
        mine = [job] + sibs
        # Dec 5, 2026: areas of a shared read are recorded one by one (see split_publish). reported = job ids already
        # recorded; progress["at"] = when the last area finished, sent with the heartbeat so the bot's 48-hour "no
        # result" rule counts from the last finished area, not from the start of a read that is still delivering.
        reported, progress = set(), {"at": ""}

        def area_done(j, r, rep=reported, prog=progress):
            r.update(finished_at=fleet.iso(), machine=who["name"])
            s3.put_object(Bucket=B, Key=j["done_key"], Body=json.dumps(r).encode())
            rep.add(j["id"])   # before finish(), so the heartbeat stops for it first
            fleet.finish(s3, B, j["id"])
            prog["at"] = fleet.iso()
            log(f"[{j['id']}] {'ok' if r['ok'] else 'FAILED'} {r.get('rows', '')} rows {r.get('error', '')[:200]}")

        def beat(jids=tuple(j["id"] for j in mine), st=stop, at=claimed_at, rep=reported, prog=progress):
            while not st.wait(fleet.HEARTBEAT_SECS):
                for jid in jids:
                    if jid in rep:
                        continue
                    try:
                        fleet.heartbeat(s3, B, jid, who, at, prog["at"])
                    except Exception as e:
                        print("heartbeat failed:", e, flush=True)
        threading.Thread(target=beat, daemon=True).start()
        if sibs:
            log(f"[{job['id']}] same file also claimed for {', '.join(j['scope'] for j in sibs)}: one read for all")
        log(f"[{job['id']}] claimed ({job['size']} job, attempt {int(job.get('attempts', 0)) + 1})")
        try:
            if job.get("kind") == "hospital":  # an oversized hospital file: the hospital bot's own steps (bot/run.py)
                sys.path.insert(0, str(HERE.parent / "bot"))
                import run as hospital_run
                res = hospital_run.run_on_machine(job, s3, B, log)
            else:
                for j in mine:
                    if have_scope.get(j["scope"]) != j["scope_key"]:
                        s3.download_file(B, j["scope_key"], str(DATA / f"scope_{j['scope']}.parquet"))
                        have_scope[j["scope"]] = j["scope_key"]
                    if j.get("scope_sha256") or j["scope_key"].startswith("data/scope/versions/"):
                        import hashlib
                        digest = j["scope_sha256"]
                        if j["scope_key"] != f"data/scope/versions/{j['scope']}/{digest}.parquet":
                            raise RuntimeError("Unexpected scope key")
                        h = hashlib.sha256()
                        with open(DATA / f"scope_{j['scope']}.parquet", "rb") as src:
                            for chunk in iter(lambda:src.read(1<<20),b""):
                                h.update(chunk)
                        if h.hexdigest() != digest:
                            have_scope.pop(j["scope"],None)
                            raise RuntimeError("Provider list checksum mismatch")
                OUT = job["out_prefix"]
                SCOPE_FILE = DATA / f"scope_{job['scope']}.parquet"
                if sibs:
                    SCOPE_FILE = DATA / "scope_shared.parquet"
                    files = ", ".join(f"'{DATA / ('scope_' + j['scope'] + '.parquet')}'" for j in mine)
                    duckdb.execute(f"copy (select distinct cast(npi as varchar) as npi from read_parquet([{files}],union_by_name=true)) "
                                   f"to '{SCOPE_FILE}' (format parquet)")
                    res = one(job, [(j, DATA / f"scope_{j['scope']}.parquet", j["out_prefix"]) for j in mine], area_done)
                    if isinstance(res, dict) and "slot" in res:   # the read itself failed
                        # don't count one failure against every area: the others go back in line to be read on their own
                        for j in sibs:
                            fleet.release(s3, B, j["id"])
                        log(f"[{job['id']}] shared read failed; {', '.join(j['scope'] for j in sibs)} back in line")
                        mine, sibs = [job], []
                else:
                    res = one(job)
        except Exception as e:
            res = dict(slot=job["slot"], url=job["url"], ok=False, error=f"{type(e).__name__}: {str(e)[:400]}",
                       kind=job.get("kind", "insurer"), state=job.get("state", ""), ccns=job.get("ccns", []))
            for j in sibs:
                if j["id"] not in reported:
                    fleet.release(s3, B, j["id"])
            mine, sibs = [job], []
        stop.set()
        done_n += len(reported)
        if job["id"] in reported and not sibs:   # its own tables were recorded before a later area's step stopped
            continue
        if sibs:   # one result per area
            for j in mine:
                if j["id"] in reported:
                    continue
                r = res.get(j["id"]) or dict(slot=j["slot"], url=j["url"], ok=False, error="shared read gave no result")
                r.update(finished_at=fleet.iso(), machine=who["name"])
                s3.put_object(Bucket=B, Key=j["done_key"], Body=json.dumps(r).encode())
                fleet.finish(s3, B, j["id"])
                done_n += 1
                log(f"[{j['id']}] {'ok' if r['ok'] else 'FAILED'} {r.get('rows', '')} rows {r.get('error', '')[:200]}")
            continue
        err = str(res.get("error", ""))
        if os.environ.get("GHA_WORKER") and not res.get("ok") and any(x in err for x in (
                "No space left", "MemoryError", "Killed", "exit code -9", "exit code 137", "Out of Memory", "OutOfMemory")):
            # too big for a GitHub machine: hand it back to the queue for a rented machine instead of reporting a failure
            job["nogha"] = True
            job["enqueued_at"] = "2000-01-01T00:00:00Z"   # past the GitHub grace period, so the launcher rents for it now
            fleet.put_job(s3, B, job)
            fleet.release(s3, B, job["id"])
            log(f"[{job['id']}] too big for this GitHub machine ({err[:120]}); back in line for a rented machine")
            shutil.rmtree(DATA / "rates", ignore_errors=True); (DATA / "rates").mkdir(parents=True, exist_ok=True)
            continue
        if not res.get("ok") and "download too slow" in err and fleet.host(job):
            fleet.pause_host(s3, B, fleet.host(job), err[-300:])
            log(f"[{job['id']}] {fleet.host(job)} is trickling; no new files from it for {fleet.PAUSE_HOURS} h")
        elif (not res.get("ok") and "download failed after" in err and fleet.host(job)
              and any(c in err for c in ("HTTP 403", "HTTP 429", "HTTP 401"))):
            # Nov 3, 2026: a host refusing every try (Geisinger 403s) burned ~7.5 min per file on two
            # machines for hours, and the stall watch saw only idle CPU. Same pause as a trickling host.
            # Dec 17, 2026: a site known to refuse cloud machines (fleet.HOST_HOLD) is tried once a day, not every 2 hours
            hrs = fleet.refusal_hours(fleet.host(job))
            fleet.pause_host(s3, B, fleet.host(job), err[-300:], hrs)
            log(f"[{job['id']}] {fleet.host(job)} is refusing downloads; no new files from it for {hrs} h")
        res.update(finished_at=fleet.iso(), machine=who["name"])
        s3.put_object(Bucket=B, Key=job["done_key"], Body=json.dumps(res).encode())
        fleet.finish(s3, B, job["id"])
        done_n += 1
        log(f"[{job['id']}] {'ok' if res['ok'] else 'FAILED'} {res.get('rows', '')} rows {res.get('error', '')[:200]}")


def main():
    if not (E["RUN_ID"] and E["GROUP"]):
        queue_main()
        log("ALL DONE")
        return
    body = s3.get_object(Bucket=B, Key=RUN + f"{E['GROUP']}.csv")["Body"].read().decode()
    jobs = list(csv.DictReader(io.StringIO(body)))
    (DATA / "rates").mkdir(parents=True, exist_ok=True)
    (DATA / "membership").mkdir(parents=True, exist_ok=True)
    s3.download_file(B, SCOPE_KEY, str(SCOPE_FILE))
    log(f"group {E['GROUP']}: {len(jobs)} files")
    for job in jobs:
        key = RUN + f"done/{job['slot']}.json"
        if exists(key):  # finished before a restart
            continue
        try:
            res = one(job)
        except Exception as e:
            res = dict(slot=job["slot"], url=job["url"], ok=False, error=f"{type(e).__name__}: {str(e)[:400]}")
        res["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        s3.put_object(Bucket=B, Key=key, Body=json.dumps(res).encode())
        log(f"[{job['slot']}] {'ok' if res['ok'] else 'FAILED'} {res.get('rows', '')} rows {res.get('error', '')[:200]}")
    log("ALL DONE")


if __name__ == "__main__":
    try:
        main()
    finally:
        if os.environ.get("NO_SELF_DELETE") != "1":
            self_delete()
            time.sleep(20)  # let the machine's deletion register before GitHub counts free slots
            wake_github()
