"""Fleet check (Oct 24, 2026): prints every rented queue machine with its claim, idle sighting and the end of its log,
so a machine that sits idle can be explained from one run (read-only; changes nothing)."""
import json, os, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / "bot"))
import droplets, fleet, store  # noqa: E402

s3, b = store.r2()
# Oct 26, 2026: when R2 itself is down, still list every machine on the account with its CPU (is money being wasted?)
try:
    cl = fleet.claims(s3, b)
except Exception as e:
    print("R2 NOT REACHABLE:", repr(e)[:200])
    import time as _t, requests as _rq
    r = _rq.get(f"{droplets.API}/droplets", params={"per_page": 200}, headers=droplets._h(), timeout=60).json()["droplets"]
    print(f"=== ALL MACHINES: {len(r)}")
    for d in r:
        try:
            end = int(_t.time()); q = dict(host_id=str(d["id"]), start=str(end - 1800), end=str(end))
            res = _rq.get(f"{droplets.API}/monitoring/metrics/droplet/cpu", params=q, headers=droplets._h(), timeout=60).json()["data"]["result"]
            tot = {x["metric"].get("mode"): float(x["values"][-1][1]) - float(x["values"][0][1]) for x in res if len(x["values"]) >= 2}
            cpu = f"{100 * (1 - (tot.get('idle', 0) + tot.get('iowait', 0)) / sum(tot.values())):.0f}%" if sum(tot.values()) else "?"
        except Exception:
            cpu = "?"
        print(f"  {d['name']}  made {d['created_at']}  {d['size_slug']}  ${d['size']['price_hourly']}/h  CPU {cpu}")
    sys.exit(0)
by_did = {}
for jid, c in cl.items():
    by_did.setdefault(str(c.get("droplet_id")), []).append((jid, c.get("name"), c.get("heartbeat") or c.get("at")))
only = [x for x in os.environ.get("ONLY", "").split(",") if x]
for did, name, created in droplets.mine():
    if only and not any(o in name for o in only):
        continue
    seen = fleet._get(s3, b, f"bot/fleet/idle_seen/{did}.json")
    print(f"=== {name} (id {did}, made {created})")
    print("  claims by droplet id:", by_did.get(str(did), "none"))
    print("  claims by name:", [jid for jid, c in cl.items() if c.get("name") == name] or "none")
    print("  idle first seen:", seen or "never")
    # Oct 24: is it working? CPU busy share and download speed over the last 30 minutes (DigitalOcean monitoring agent)
    try:
        import time as _t, requests as _rq
        end = int(_t.time()); q = dict(host_id=str(did), start=str(end - 1800), end=str(end))
        cpu = _rq.get(f"{droplets.API}/monitoring/metrics/droplet/cpu", params=q, headers=droplets._h(), timeout=60).json()
        tot = {}
        for r in cpu["data"]["result"]:
            v = r["values"]; tot[r["metric"].get("mode")] = float(v[-1][1]) - float(v[0][1])
        busy = 1 - (tot.get("idle", 0) + tot.get("iowait", 0)) / max(sum(tot.values()), 1e-9)
        bw = _rq.get(f"{droplets.API}/monitoring/metrics/droplet/bandwidth", params=dict(q, interface="public", direction="inbound"),
                     headers=droplets._h(), timeout=60).json()["data"]["result"]
        pts = [float(x[1]) for x in bw[0]["values"]] if bw else []
        print(f"  last 30 min: CPU busy {busy:.0%}, iowait {tot.get('iowait', 0) / max(sum(tot.values()), 1e-9):.0%}; "
              f"download avg {sum(pts) / max(len(pts), 1):.1f} Mbps, last {pts[-1] if pts else 0:.1f} Mbps")
    except Exception as e:
        print("  activity: could not read monitoring:", repr(e)[:200])
    try:
        log = s3.get_object(Bucket=b, Key=fleet.L + f"{name}.txt")["Body"].read().decode(errors="replace")
        print("  log tail:\n    " + "\n    ".join(log.strip().splitlines()[-25:]))
    except Exception as e:
        print("  no log:", e)

for bid in [x for x in os.environ.get("BUILDS", "").split(",") if x and not x.startswith(("tables:", "logs:", "ctl:", "queue", "manifest:"))]:   # e.g. stn5-2026-10: a page build's saved state
    try:
        st = json.loads(s3.get_object(Bucket=b, Key=f"site/builds/{bid}/state.json")["Body"].read())
        print(f"=== build {bid}: stage {st.get('stage')}, machines {st.get('machines')}")
        print("  price check:", json.dumps(st.get("cost_check")))
        print("  last log:", *(st.get("log") or [])[-12:], sep="\n    ")
        # Nov 3, 2026: launch counts and problems were hidden as "..." (too long); show the parts that say why a machine isn't starting
        print("  launches:", {k: v for k, v in (st.get("launches") or {}).items() if v})
        print("  problems (last 8):", *(st.get("problems") or [])[-8:], sep="\n    ")
        print("  full state keys:", {k: (v if len(json.dumps(v)) < 300 else "...") for k, v in st.items() if k != "log"})
        # Oct 24: each build machine uploads its own log to site/builds/<bid>/logs/<role>.log when it ends
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=f"site/builds/{bid}/logs/"):
            for o in sorted(page.get("Contents", []), key=lambda o: o["LastModified"])[-8:]:
                txt = s3.get_object(Bucket=b, Key=o["Key"])["Body"].read().decode(errors="replace")
                print(f"  --- {o['Key']} ({o['LastModified']:%m-%d %H:%M}, {o['Size']} bytes)")
                print("    " + "\n    ".join(txt.strip().splitlines()[-15:]))
    except Exception as e:
        print(f"=== build {bid}: no state ({e})")
# Every machine on the account that isn't a queue machine (site builds, the R2 -> B2 copy, ...)
import requests as _rq
_q = {n for _, n, _ in droplets.mine()}
for d in _rq.get(f"{droplets.API}/droplets", params={"per_page": 200}, headers=droplets._h(), timeout=60).json()["droplets"]:
    if d["name"] not in _q:
        print(f"other machine: {d['name']} ({d['size_slug']}, {d['status']}, made {d['created_at']})")

# Oct 24: insurer tables an area's page build reads (data/<scope>/rates/, the per-state split, split markers)
def _count(prefix):
    n = sz = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=prefix):
        for o in page.get("Contents", []): n += 1; sz += o["Size"]
    return n, round(sz / 1e9, 1)
for sc in [x[7:] for x in os.environ.get("BUILDS", "").split(",") if x.startswith("tables:")]:   # builds input "tables:n5"
    print(f"=== tables for {sc}: rates {_count(f'data/{sc}/rates/')} (files, GB); split markers {_count(f'data/{sc}/state/_done/')}")
    states = sorted({k.split('/')[3] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=f"data/{sc}/state/", Delimiter="/") for k in [c["Prefix"] + "x" for c in page.get("CommonPrefixes", [])]})
    for slug in states:
        print(f"  {slug}: rates {_count(f'data/{sc}/state/{slug}/rates/')}, npis {_count(f'data/{sc}/state/{slug}/npis.parquet')}")
    try:
        st = json.loads(s3.get_object(Bucket=b, Key=f"site/builds/st{sc}-2026-10/state.json")["Body"].read())
        print("  split_failed:", len(st.get("split_failed") or []), (st.get("split_failed") or [])[:10])
        print("  split_jobs:", [len(j) for j in st.get("split_jobs", [])], "back_jobs:", [len(j) for j in st.get("back_jobs", [])])
        print("  problems:", (st.get("problems") or [])[-8:])
    except Exception as e:
        print("  no build state:", e)

# Oct 24: "logs:<build id>:<part of machine role>" prints those machines' logs (first and last lines)
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("logs:")]:
    _, bid, part = x.split(":", 2)
    # Oct 30: the newest 4 matching logs (was the first 4 by name, which showed week-old logs), plus every match's name and date
    objs = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=f"site/builds/{bid}/logs/")
            for o in page.get("Contents", []) if part in o["Key"].rsplit("/", 1)[1]]
    objs.sort(key=lambda o: o["LastModified"])
    print(f"=== logs {bid} '{part}': " + ", ".join(f"{o['Key'].rsplit('/', 1)[1]} {o['LastModified']:%m-%d %H:%M}" for o in objs))
    if True:
        for o in objs[-4:]:
            lines = s3.get_object(Bucket=b, Key=o["Key"])["Body"].read().decode(errors="replace").strip().splitlines()
            print(f"--- {o['Key']} ({o['LastModified']:%m-%d %H:%M}, {len(lines)} lines)")
            print("    " + "\n    ".join(lines[:12] + ["..."] + lines[-30:]))

# Oct 24: "ctl:<text>" prints the lines of the live control center page (site/control/index.html in the deployed site)
# around each place that text appears, so a change to the page can be written against what is really there
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("ctl:")]:
    import tarfile
    s3.download_file(b, "site/deploy/current.tgz", "/tmp/current.tgz")
    with tarfile.open("/tmp/current.tgz") as t:
        m = next(m for m in t.getmembers() if m.name.lstrip("./").endswith("control/index.html"))
        page = t.extractfile(m).read().decode("utf-8", errors="replace")
    lines = page.splitlines(); hit = x[4:]
    print(f"=== control page {m.name}: {len(page)} chars, {len(lines)} lines; '{hit}':")
    for i, l in enumerate(lines):
        if hit in l:
            for j in range(max(0, i - 3), min(len(lines), i + 4)): print(f"  {j + 1}: {lines[j][:400]}")
            print("  ...")

# Oct 24: "queue" prints every queued insurer file in the order the machines take them (fleet.order), one line each
if "queue" in os.environ.get("BUILDS", "").split(","):
    qj, qc = fleet.jobs(s3, b), fleet.claims(s3, b)
    rows = fleet.order(list(qj.values()))
    print(f"=== QUEUE {len(rows)} jobs, {len(qc)} claimed")
    for i, j in enumerate(rows, 1):
        c = qc.get(j["id"], {})
        print("Q\t" + "\t".join(str(x) for x in (i, "reading" if c else "waiting", j.get("scope"), j.get("network_label", "")[:90],
              j["id"].split("__", 1)[-1][:110], j.get("mem", 8), "re-read" if j.get("backfill") else "new",
              j.get("enqueued_at", ""), c.get("name", ""), c.get("claimed_at", ""))))

# Dec 3, 2026: DFW's records sit at bot/insurers/ with no area folder, so "manifest:dfw" and "result:dfw:..." found
# nothing. _pre() gives the right folder for every area.
def _pre(sc):
    return "bot/insurers/" if sc in ("dfw", "") else f"bot/insurers/{sc}/"


# Oct 25: "manifest:<area>" prints that area's insurer manifest rows that are not processed (what a page build waits on)
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("manifest:")]:
    import csv as _csv, io as _io
    sc = x.split(":", 1)[1]
    m = list(_csv.DictReader(_io.StringIO(s3.get_object(Bucket=b, Key=_pre(sc) + "manifest.csv")["Body"].read().decode())))
    from collections import Counter as _C
    print(f"=== manifest {sc}: {len(m)} rows", dict(_C(r.get("status") for r in m)))
    for r in m:
        if r.get("status") in ("running", "queued"):
            print("  ", {k: (v[:120] if isinstance(v, str) else v) for k, v in r.items() if v})

# Oct 29, 2026: "fleetlogs:<start of machine name>" prints the logs of queue machines that are already gone (newest 4),
# plus any page build below its machine floor (queue machines step aside for those), so a machine that deleted itself
# without reading a file can be explained after the fact.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("fleetlogs:")]:
    pre = fleet.L + x.split(":", 1)[1]
    print("=== page builds below their machine floor:", fleet.build_shortfall(s3, b) or "none")
    objs = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=pre) for o in page.get("Contents", [])]
    print(f"=== {len(objs)} machine logs starting {pre}")
    for o in sorted(objs, key=lambda o: o["LastModified"])[-4:]:
        lines = s3.get_object(Bucket=b, Key=o["Key"])["Body"].read().decode(errors="replace").strip().splitlines()
        print(f"--- {o['Key']} ({o['LastModified']:%m-%d %H:%M}, {len(lines)} lines)")
        print("    " + "\n    ".join(lines[-20:]))

# Oct 29, 2026: "joblog:<part of a file id>" finds that file's reads in queue machine logs from the last 3 days and prints
# the end of each read (from its "claimed" line to the next file), so a file that failed after reading can be explained.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("joblog:")]:
    import datetime as _dt
    want = x.split(":", 1)[1]
    since = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=3)
    objs = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=fleet.L)
            for o in page.get("Contents", []) if o["LastModified"] >= since]
    print(f"=== joblog {want}: searching {len(objs)} machine logs from the last 3 days")
    for o in sorted(objs, key=lambda o: o["LastModified"]):
        lines = s3.get_object(Bucket=b, Key=o["Key"])["Body"].read().decode(errors="replace").splitlines()
        starts = [i for i, l in enumerate(lines) if want in l and "claimed" in l]
        for s in starts:
            e = next((i for i in range(s + 1, len(lines)) if "] claimed (" in lines[i]), len(lines))
            seg = lines[s:e]
            print(f"--- {o['Key']} lines {s + 1}-{e} ({len(seg)} lines)")
            print("    " + "\n    ".join(l[:300] for l in (seg[:3] + ["    ..."] + seg[-30:] if len(seg) > 34 else seg)))

# Oct 29, 2026: "result:<area>:<part of slot>" prints the saved result of that file's last read (the full error, not
# the 300-character cut the status board shows).
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("result:")]:
    import csv as _csv, io as _io
    _, sc, part = x.split(":", 2)
    m = list(_csv.DictReader(_io.StringIO(s3.get_object(Bucket=b, Key=_pre(sc) + "manifest.csv")["Body"].read().decode())))
    for r in [r for r in m if part in r.get("slot", "")]:
        print(f"=== result {sc} {r['slot']}: status {r.get('status')}, fails {r.get('fails')}, run {r.get('run_id')}, launched {r.get('launched_at')}")
        k = f"{_pre(sc)}runs/{r.get('run_id')}/done/{r['slot']}.json"
        try:
            print("   ", json.dumps(json.loads(s3.get_object(Bucket=b, Key=k)["Body"].read()), indent=1)[:4000])
        except Exception as e:
            print(f"    no saved result at {k}: {type(e).__name__}")

# Dec 3, 2026: "row:<area>:<part of slot>" prints the bot's whole record for that file (links without their ?signature),
# so a finished file whose date looks wrong can be checked: which file, which table, when read, what the bot noted.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("row:")]:
    import csv as _csv, io as _io
    _, sc, part = x.split(":", 2)
    m = list(_csv.DictReader(_io.StringIO(s3.get_object(Bucket=b, Key=_pre(sc) + "manifest.csv")["Body"].read().decode())))
    for r in [r for r in m if part in r.get("slot", "")]:
        print(f"=== row {sc} {r['slot']}")
        for k, v in r.items():
            if v:
                print(f"    {k}: {v.split('?')[0][:200] if 'url' in k else v[:300]}")


# Dec 7, 2026: "cmp:<area folder>:<table A>|<table B>" compares two finished price tables of one area (read-only), to
# answer "do these two insurer files hold the same prices?" (Aetna split each big employer file in two in December).
# Whole tables: price rows per billing code. For the 89 Price Finder codes: every distinct price line (provider, tax id,
# code, modifier, class, setting, place of service, type, rate) in A and not B, in B and not A. Nothing is written.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("cmp:")]:
    import csv as _csv, duckdb as _dk, skip_check as _sk
    _, sc, pair = x.split(":", 2)
    ta, tb, *only_codes = pair.split("|")   # optional third part: codes joined by "+", used in place of the 89 (skips the whole-table count)
    con = _dk.connect()
    con.execute("install httpfs; load httpfs; set memory_limit='10GB'; set threads=4; set temp_directory='/tmp/duck_cmp'; "
                "set preserve_insertion_order=false; set http_retries=10; set http_retry_wait_ms=3000; set http_retry_backoff=2")
    def _mk(sql, tries=4):   # storage answers 503 now and then on a long read: try the whole step again
        for i in range(tries):
            try:
                return con.execute(sql)
            except Exception as e:
                if i == tries - 1 or "HTTP" not in repr(e):
                    raise
                print(f"    storage hiccup, trying this step again ({repr(e)[:80]})", flush=True)
    sch = _sk._duck_store(con, os.environ["R2_ACCESS_KEY_ID"], os.environ["R2_SECRET_ACCESS_KEY"], os.environ.get("R2_ACCOUNT_ID", ""))
    A, B = (f"{sch}://{b}/data/{sc}/rates/{t}.parquet" for t in (ta, tb))
    print(f"=== cmp {sc}: A = {ta} | B = {tb}", flush=True)
    for nm, src in (() if only_codes else (("a", A), ("b", B))):
        _mk(f"create or replace temp table n_{nm} as select billing_code_type t, billing_code c, count(*) n from '{src}' group by all")
        print(f"  {nm.upper()}: {con.execute(f'select sum(n), count(*) from n_{nm}').fetchone()} (price rows, codes)", flush=True)
    if only_codes:
        con.execute("create temp table n_a (t varchar, c varchar, n bigint); create temp table n_b (t varchar, c varchar, n bigint)")
    print("  codes: in both, same row count / in both, different count / only A / only B:", con.execute(
        "select count(*) filter (where a.n = b.n), count(*) filter (where a.n <> b.n), count(*) filter (where b.n is null), "
        "count(*) filter (where a.n is null) from n_a a full join n_b b on a.t is not distinct from b.t and a.c = b.c").fetchone(), flush=True)
    print("  biggest count gaps (type, code, A rows, B rows):", con.execute(
        "select coalesce(a.t, b.t), coalesce(a.c, b.c), a.n, b.n from n_a a full join n_b b on a.t is not distinct from b.t and a.c = b.c "
        "where a.n is distinct from b.n order by abs(coalesce(a.n, 0) - coalesce(b.n, 0)) desc limit 12").fetchall(), flush=True)
    codes = [r["code"] for r in _csv.DictReader(open(HERE.parent / "reference" / "codes89.csv", encoding="utf-8"))]
    if only_codes:
        codes = only_codes[0].split("+")
        print("  (below, '89 codes' means these codes:", codes, ")")
    inl = ", ".join("'" + c.replace("'", "") + "'" for c in codes)
    K = "npi, tin, billing_code_type, billing_code, billing_code_modifier, billing_class, setting, service_code, negotiated_type"
    for nm, src in (("a", A), ("b", B)):
        _mk(f"create or replace temp table p_{nm} as select distinct {K}, negotiated_rate from '{src}' where billing_code in ({inl})")
        print(f"  89 codes, {nm.upper()}: {con.execute(f'select count(*), count(distinct npi), count(distinct billing_code) from p_{nm}').fetchone()} "
              "(distinct price lines, providers, codes)", flush=True)
    print("  89 codes: price lines in A not in B:", con.execute("select count(*) from (select * from p_a except select * from p_b)").fetchone()[0],
          "| in B not in A:", con.execute("select count(*) from (select * from p_b except select * from p_a)").fetchone()[0], flush=True)
    print("  89 codes: providers in both / only A / only B:", con.execute(
        "select count(*) filter (where a.npi is not null and b.npi is not null), count(*) filter (where b.npi is null), "
        "count(*) filter (where a.npi is null) from (select distinct npi from p_a) a full join (select distinct npi from p_b) b using (npi)").fetchone(), flush=True)
    for nm in ("a", "b"):
        con.execute(f"create temp table k_{nm} as select {K}, count(*) n, min(negotiated_rate) lo, max(negotiated_rate) hi, "
                    f"sum(negotiated_rate) tot from p_{nm} group by all")
    J = " and ".join(f"a.{c} is not distinct from b.{c}" for c in K.split(", "))
    con.execute(f"create temp table kj as select a.npi, a.billing_code, a.billing_code_modifier m, a.billing_class bc, a.negotiated_type nt, "
                f"a.n an, a.lo alo, a.hi ahi, a.tot atot, b.n bn, b.lo blo, b.hi bhi, b.tot btot from k_a a join k_b b on {J}")
    print("  89 codes: provider-code lines in both files / with the very same prices / with different prices:", con.execute(
        "select count(*), count(*) filter (where an = bn and alo = blo and ahi = bhi and abs(atot - btot) < 0.005), "
        "count(*) filter (where not (an = bn and alo = blo and ahi = bhi and abs(atot - btot) < 0.005)) from kj").fetchone(), flush=True)
    print("  provider-code lines only in A / only in B:", con.execute(f"select count(*) from k_a a anti join k_b b on {J}").fetchone()[0],
          con.execute(f"select count(*) from k_b b anti join k_a a on {J}").fetchone()[0], flush=True)
    print("  examples of different prices (npi, code, modifier, class, type, A count/low/high, B count/low/high):")
    for r in con.execute("select npi, billing_code, m, bc, nt, an, alo, ahi, bn, blo, bhi from kj "
                         "where not (an = bn and alo = blo and ahi = bhi and abs(atot - btot) < 0.005) order by npi, billing_code limit 15").fetchall():
        print("    ", r)
    print("  differences by code (code, lines that differ, lines in both), top 15:", con.execute(
        "select billing_code, count(*) filter (where not (an = bn and alo = blo and ahi = bhi and abs(atot - btot) < 0.005)) d, count(*) "
        "from kj group by 1 order by d desc limit 15").fetchall(), flush=True)

# Oct 30: "work:<slug>:<yyyymm>" counts a state page build's finished stage-B results (work/every-st/<slug>/v<yyyymm>/B/):
# whole batches ("k.json") vs slices of a batch ("k_s.json"), with when they landed. A slice-only batch counts as 0 in
# the build's "N of 256 batches done", so this shows progress the counter can't.
import collections as _c, datetime as _dt
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("work:")]:
    _, slug, ym = x.split(":", 2)
    objs = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=f"work/every-st/{slug}/v{ym}/B/")
            for o in page.get("Contents", []) if o["Key"].endswith(".json")]
    names = [o["Key"].rsplit("/", 1)[1][:-5] for o in objs]
    whole = {n for n in names if "_" not in n}
    sl = [n for n in names if "_" in n]
    open_b = _c.Counter(n.split("_")[0] for n in sl if n.split("_")[0] not in whole)
    by_day = _c.Counter(o["LastModified"].strftime("%m-%d %H:00") for o in objs)
    print(f"=== work {slug} v{ym}: {len(whole)} whole batches, {len(sl)} slices ({len(open_b)} batches with slices but not whole)")
    print("  slices per unfinished batch (first 20):", dict(list(sorted(open_b.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0))[:20]))
    print("  results landed per hour (last 24):", dict(sorted(by_day.items())[-24:]))

# Nov 2, 2026: "tail:<R2 prefix>" prints the last 40 lines of every live log.txt under that prefix (a page build machine
# flushes its log there every minute, e.g. tail:site/builds/stc3-2026-10/washington-c), newest first. Read-only.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("tail:")]:
    pre = x.split(":", 1)[1]
    objs = [o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=pre)
            for o in page.get("Contents", []) if o["Key"].endswith("log.txt")]
    print(f"=== tail {pre}: {len(objs)} live logs")
    for o in sorted(objs, key=lambda o: o["LastModified"], reverse=True)[:16]:
        lines = s3.get_object(Bucket=b, Key=o["Key"])["Body"].read().decode(errors="replace").strip().splitlines()
        print(f"--- {o['Key']} ({o['LastModified']:%m-%d %H:%M} UTC, {len(lines)} lines)")
        print("    " + "\n    ".join(l[:300] for l in lines[-40:]))

# Nov 2, 2026: "ls:<R2 prefix>" counts the files under a prefix (total size, newest 15 with dates), and prints the text of
# up to 3 newest small ones (claims, error tracebacks). Read-only.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("ls:")]:
    pre = x.split(":", 1)[1]
    objs = sorted([o for page in s3.get_paginator("list_objects_v2").paginate(Bucket=b, Prefix=pre) for o in page.get("Contents", [])],
                  key=lambda o: o["LastModified"], reverse=True)
    print(f"=== ls {pre}: {len(objs)} files, {sum(o['Size'] for o in objs) / 1e9:.2f} GB")
    for o in objs[:15]: print(f"  {o['LastModified']:%m-%d %H:%M} {o['Size']:>14,} {o['Key'][len(pre):]}")
    for o in [o for o in objs if o["Size"] < 20000][:3]:
        print(f"--- {o['Key']}:\n    " + "\n    ".join(s3.get_object(Bucket=b, Key=o["Key"])["Body"].read().decode(errors="replace").strip().splitlines()[-12:]))

# Nov 2, 2026: "mon:<part of a machine name>" prints, for every machine on the account whose name has it (page-build
# machines too), CPU busy share and memory (lowest free and its time, plus the free-memory trace) over the last 60 min
# from DigitalOcean monitoring, so a worker killed for memory can be seen from outside. Read-only.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("mon:")]:
    import time as _t, requests as _rq
    part = x.split(":", 1)[1]
    ds = [d for d in _rq.get(f"{droplets.API}/droplets", params={"per_page": 200}, headers=droplets._h(), timeout=60).json()["droplets"]
          if part in d["name"]]
    print(f"=== mon '{part}': {len(ds)} machines")
    for d in sorted(ds, key=lambda d: d["name"]):
        end = int(_t.time()); q = dict(host_id=str(d["id"]), start=str(end - 3600), end=str(end))
        try:
            res = _rq.get(f"{droplets.API}/monitoring/metrics/droplet/cpu", params=q, headers=droplets._h(), timeout=60).json()["data"]["result"]
            tot = {r["metric"].get("mode"): float(r["values"][-1][1]) - float(r["values"][0][1]) for r in res if len(r["values"]) >= 2}
            cpu = f"{100 * (1 - (tot.get('idle', 0) + tot.get('iowait', 0)) / sum(tot.values())):.0f}%" if sum(tot.values()) else "?"
            av = _rq.get(f"{droplets.API}/monitoring/metrics/droplet/memory_available", params=q, headers=droplets._h(), timeout=60).json()["data"]["result"]
            tt = _rq.get(f"{droplets.API}/monitoring/metrics/droplet/memory_total", params=q, headers=droplets._h(), timeout=60).json()["data"]["result"]
            pts = [(int(t_), float(v_) / 1e9) for t_, v_ in (av[0]["values"] if av else [])]
            total = float(tt[0]["values"][-1][1]) / 1e9 if tt else 0
            lo = min(pts, key=lambda p: p[1]) if pts else (0, 0)
            trace = " ".join(f"{p[1]:.0f}" for p in pts[::max(1, len(pts) // 20)])
            print(f"  {d['name']}: CPU {cpu}; memory {total:.0f} GB, lowest free {lo[1]:.1f} GB at "
                  f"{_t.strftime('%H:%M', _t.gmtime(lo[0]))} UTC; free GB over the hour: {trace}")
        except Exception as e:
            print(f"  {d['name']}: monitoring failed {repr(e)[:150]}")

# Nov 3, 2026: "sizes:<slug>" (in builds) prints where DigitalOcean offers a machine size and the account limit (read-only)
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("sizes:")]:
    import requests as _rq
    slug = x.split(":", 1)[1]
    z = [s for s in _rq.get(f"{droplets.API}/sizes", params={"per_page": 200}, headers=droplets._h(), timeout=60).json()["sizes"] if s["slug"] == slug]
    print(f"=== size {slug}:", (f"regions {z[0]['regions']}, available {z[0]['available']}, ${z[0]['price_hourly']}/h, "
                                 f"{z[0]['memory']} MB, {z[0]['disk']} GB disk") if z else "not offered")
    acct = _rq.get(f"{droplets.API}/account", headers=droplets._h(), timeout=60).json()["account"]
    print("  account droplet limit:", acct.get("droplet_limit"), "| status:", acct.get("status"))

# Nov 8, 2026 (Betsy OK'd): "stop:<exact machine name>" deletes that one page-build machine (only names starting
# "upfront-site-"), so its build relaunches it on the next pass with today's code. Storage is not touched.
for x in [x for x in os.environ.get("BUILDS", "").split(",") if x.startswith("stop:")]:
    import requests as _rq
    name = x.split(":", 1)[1].strip()
    if not name.startswith("upfront-site-"):
        print(f"=== stop {name}: refused (only page-build machines, upfront-site-...)"); continue
    ds = [d for d in _rq.get(f"{droplets.API}/droplets", params={"per_page": 200}, headers=droplets._h(), timeout=60).json()["droplets"]
          if d["name"] == name]
    if not ds: print(f"=== stop {name}: no such machine")
    for d in ds:
        r = _rq.delete(f"{droplets.API}/droplets/{d['id']}", headers=droplets._h(), timeout=60)
        print(f"=== stop {name} ({d.get('size_slug')}): HTTP {r.status_code}")
