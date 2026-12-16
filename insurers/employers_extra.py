"""Employer lists for insurers beyond the five in catalog.py (Dec 16, 2026; Betsy: the employer list should be national and
cover every insurer whose index we know, not only UnitedHealthcare, Anthem, Cigna, Aetna and HCSC).

catalog.py folds five big insurers' indexes into networks and, on the way, writes each one's employer list. Every other
table of contents the bot already knows has the same federal layout, so the same reader (catalog.read_index) can write
its employer list too. The known ones are:
  - data/insurer_sources.csv rows with result "found toc" (the insurer and administrator searches)
  - insurers/index_watch_extra.csv rows of kind "index" (added by hand)
A "found file" row is a price file, not a table of contents, and is never read here.

For each index this reads the file once as a stream and saves, in the layout insurers/employers.py already joins:
  bot/catalog/<slug>/<YYYY-MM>/{employers.csv.gz, network_sets.csv.gz, catalog.json}   and   bot/catalog/<slug>/latest.json
Employers only: no file checks, no provider samples, nothing for the reading bot. The five catalog insurers are untouched.

A slug is "x_" + the insurer's name + six characters from the link, so two indexes of one insurer stay apart and a slug
is safe to use as a table name. Dated links change every month, so their slugs do too; employers.py only joins the
slugs of the links on file today.

Run:  python insurers/employers_extra.py list
      python insurers/employers_extra.py build [--only TEXT] [--shard I/N] [--max-mb N] [--out DIR]
Output also: bot/catalog/_extra/runs/<date>_<I>of<N>.json (one row per index: read or not, and why not).
Env: R2_* (without them, --out DIR writes the same files locally).
"""

import argparse
import csv
import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import time
import zlib
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import catalog

# Indexes of the five catalog insurers that the searches also found under a state's name: already in catalog.py.
FIVE = re.compile(
    r"anthem|elevance|united ?health|\buhc\b|\bumr\b|cigna|aetna|health care service corp|\bhcsc\b|"
    r"blue cross (and|&) blue shield of (texas|illinois|oklahoma|new mexico|montana)",
    re.IGNORECASE,
)


def slug_of(name, url):
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:44] or "insurer"
    return f"x_{base}_{hashlib.md5(url.split('?')[0].encode()).hexdigest()[:6]}"


def targets(root=None):
    """Every known table-of-contents link outside the five catalog insurers, one row per distinct link."""
    root = root or os.path.dirname(HERE)
    out, seen = [], set()

    def add(name, state, url, src, template=False):
        url, name = (url or "").strip(), (name or "").strip()
        key = url.split("?")[0]
        if (
            not url.startswith("http")
            or ("{" in url and not template)
            or key in seen
            or not name
            or FIVE.search(name)
        ):
            return
        seen.add(key)
        out.append(
            dict(
                slug=slug_of(name, url),
                name=name,
                state=(state or "").strip(),
                url=url,
                source=src,
            )
        )

    with open(os.path.join(root, "data", "insurer_sources.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("result") == "found toc":
                add(
                    r.get("issuer"),
                    r.get("state"),
                    r.get("url"),
                    r.get("source") or "insurer search",
                )
    # Dec 16, 2026 (Betsy: get every administrator's files read): administrators on Zelis's Sapphire MRF Hub post one small
    # index per employer behind a page the searches call "portal only". The page's own data lists every index, so one hub
    # is one target (kind "sapphire") and its single employer indexes found earlier are dropped in its favour.
    # Dec 16, 2026 (Betsy: find employer indexes for Highmark, Independence and the others missing): the pick lists
    # already name a table of contents for about twenty insurers (finder toc_match). Each one is an employer-list source
    # too. A dated link keeps its {date} here, so its slug is the same every month, and is filled in when it is read.
    # Left out: the Oklahoma index other Blues borrow for out-of-state rates (HCSC's own catalog reads it) and the
    # trimmed Kansas copy (the full copy is on the watch list).
    picks = {}
    for path in sorted(glob.glob(os.path.join(HERE, "networks*.csv"))):
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                loc, bar, _ = (r.get("finder_arg") or "").partition("|")
                if r.get("finder") == "toc_match" and bar and (r.get("insurer") or "").strip():
                    names = picks.setdefault(loc.strip(), {})
                    names[r["insurer"].strip()] = names.get(r["insurer"].strip(), 0) + 1
    picks = {
        loc: max(sorted(names), key=names.get)
        for loc, names in picks.items()
        if not re.search(r"Blue-Cross-and-Blue-Shield-of-Oklahoma_index|raw\.githubusercontent\.com", loc)
    }
    hubs = {}
    for loc, name in sorted(picks.items()):
        m = re.match(r"https://([a-z0-9-]+\.sapphiremrfhub\.com)/", loc)
        if m:  # one employer's index on a hub: read the whole hub instead
            hubs.setdefault(m.group(1), dict(issuer=name, state=""))
    with open(os.path.join(root, "data", "insurer_sources.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            m = re.match(r"https://([a-z0-9-]+\.sapphiremrfhub\.com)(/|$)", (r.get("url") or "").strip())
            if m and m.group(1) != "www.sapphiremrfhub.com" and (r.get("issuer") or "").strip():
                hubs.setdefault(m.group(1), r)
    out = [t for t in out if not re.match(r"https://[a-z0-9-]+\.sapphiremrfhub\.com/", t["url"])]
    for host, r in sorted(hubs.items()):
        url = f"https://{host}/"
        out.append(dict(slug=slug_of(r["issuer"].strip(), url), name=r["issuer"].strip(), state=(r.get("state") or "").strip(),
                        url=url, source="Sapphire MRF Hub", kind="sapphire"))
    extra = os.path.join(HERE, "index_watch_extra.csv")
    if os.path.exists(extra):
        with open(extra, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if (r.get("kind") or "index") == "index":
                    add(
                        r.get("insurer"),
                        r.get("state"),
                        r.get("url"),
                        "index_watch_extra",
                        template=True,  # a watch-list link may be dated the pick-list way ({date} in folder and name)
                    )
    for loc, name in sorted(picks.items()):
        if not re.match(r"https://[a-z0-9-]+\.sapphiremrfhub\.com/", loc):
            add(name, "", loc, "pick list", template=True)
    return out


def sapphire_tocs(root):
    """Every employer index a Sapphire MRF Hub page lists. The page is a static site: its file table comes from JSON files
    named in page-data/index/page-data.json (staticQueryHashes), each holding data.allTocsJson.edges[].node.url."""
    def get(u):
        return catalog.requests.get(u, headers={"User-Agent": catalog.UA}, timeout=120).json()
    urls = {}
    for h in get(root + "page-data/index/page-data.json").get("staticQueryHashes") or []:
        try:
            d = get(f"{root}page-data/sq/d/{h}.json")
        except Exception:
            continue
        for e in ((d.get("data") or {}).get("allTocsJson") or {}).get("edges") or []:
            u = (e.get("node") or {}).get("url")
            if u and not (e.get("node") or {}).get("is_suppressed"):
                urls[u] = 1
    return list(urls)


def hub_structures(root, stats, limit=0):
    """Stands in for catalog.blob_structures (same arguments and stats) for one Sapphire hub: newest month's indexes,
    read 8 at a time, their reporting_structure items in order.

    Dec 16, 2026: Allied Benefit's hub gave 239,807 plans in one run and 8,881 in the next, and nothing said so. Each
    index is now tried 4 times. stats["failed"] counts indexes that still did not download (the caller refuses to save
    that list); stats["missing"] counts indexes the hub lists but answers 404 for (gone at the source, list still saved)."""
    from concurrent.futures import ThreadPoolExecutor

    urls = sapphire_tocs(root)
    dated = [(m.group(0), u) for u in urls for m in [re.search(r"\d{4}-\d{2}", u.rsplit("/", 1)[-1])] if m]
    month = max((d for d, _ in dated), default="")
    urls = [u for d, u in dated if d == month] or urls
    if limit:
        urls = urls[:limit]
    stats.update(files=len(urls), failed=0, missing=0, bytes=0, month=month)
    HUB_STATS.clear()
    HUB_STATS.update(stats)
    print(f"  {len(urls):,} employer indexes dated {month or '?'} on the hub", flush=True)

    def get(u):
        for t in range(4):
            try:
                r = catalog.requests.get(u, headers={"User-Agent": catalog.UA}, timeout=120)
                if r.status_code == 200:
                    return r.content
                if r.status_code == 404:
                    return 404
            except Exception:
                pass
            time.sleep(3 * (t + 1))
        return None

    with ThreadPoolExecutor(8) as pool:
        for body in pool.map(get, urls):
            if body == 404:
                stats["missing"] += 1
                HUB_STATS.update(stats)
                continue
            try:
                j = json.loads(body) if body else None
            except ValueError:
                j = None
            if not isinstance(j, dict):
                stats["failed"] += 1
                HUB_STATS.update(stats)
                continue
            stats["bytes"] += len(body)
            if "head" not in stats:
                stats["head"] = {k: j.get(k, "") for k in ("reporting_entity_name", "last_updated_on", "version")}
            yield from j.get("reporting_structure") or []
    HUB_STATS.update(stats)


HUB_STATS = {}  # the last hub's counts (files, failed, missing), for the report


DATED = re.compile(r"\d{4}-\d{2}(-\d{2})?")


def fresh(url):
    """A dated link (…/2026-10-01_Name_index.json) stops answering when the insurer posts the next month. Return the
    same link with the newest month that answers (next month, this month, then the two before), or '' when none does."""
    m = DATED.search(url.split("?")[0])
    if not m:
        return ""
    t = date.today()
    for back in (-1, 0, 1, 2):
        y, mo = t.year, t.month - back
        while mo < 1:
            y, mo = y - 1, mo + 12
        while mo > 12:
            y, mo = y + 1, mo - 12
        u = url[: m.start()] + f"{y:04d}-{mo:02d}" + ("-01" if m.group(1) else "") + url[m.end() :]
        if u == url:
            continue
        try:
            r = catalog.requests.get(u, headers={"User-Agent": catalog.UA, "Range": "bytes=0-0"}, timeout=60)
            if r.status_code in (200, 206):
                return u
        except Exception:
            pass
    return ""


def pick_url(loc, today=None):
    """A pick-list table of contents link, ready to read: a dated one ({date}, {dc}, {ymc}, {ym}, {du}, {y}) filled in
    with the newest day in the last 60 that answers, and a directory file that lists TOC_Files (BCBS Tennessee)
    followed to its first table of contents. The same rule as find_links._toc_url, kept here so the employer jobs
    need none of the link finder's extra packages."""
    today = today or date.today()
    ua = {"User-Agent": catalog.UA}
    url = loc
    if "{" in loc:
        url, tried = "", set()
        for i in range(60):
            d = today - timedelta(days=i)
            u = (loc.replace("{date}", d.isoformat()).replace("{dc}", d.strftime("%Y%m%d"))
                 .replace("{ymc}", d.strftime("%Y%m")).replace("{ym}", d.strftime("%Y-%m"))
                 .replace("{du}", d.strftime("%Y_%m_%d")).replace("{y}", d.strftime("%Y")))
            if u in tried:
                continue
            tried.add(u)
            try:
                if catalog.requests.get(u, headers={**ua, "Range": "bytes=0-0"}, timeout=60).status_code in (200, 206):
                    url = u
                    break
            except Exception:
                pass
        if not url:
            raise ValueError("no table of contents in the last 60 days")
    head = catalog.requests.get(url, headers={**ua, "Range": "bytes=0-2999"}, timeout=60).content[:3000]
    if b'"TOC_Files"' in head:
        url = json.loads(catalog.requests.get(url, headers=ua, timeout=120).content)["TOC_Files"][0]
    return url


def looks_like(url):
    """(kind, gzipped, http status) from the first 64 KB. kind is 'index', 'price file' or '' (can't tell): a price file
    is huge and holds no employer list. gzipped: some insurers send a gzip file under a name that doesn't end in .gz."""
    try:
        r = catalog.requests.get(url, headers={"User-Agent": catalog.UA, "Range": "bytes=0-65535"}, timeout=60)
        hb, gz = r.content, False
        if hb[:2] == b"\x1f\x8b":
            hb, gz = zlib.decompressobj(16 + 15).decompress(hb), True
        t = hb[:200000].decode("utf-8", "replace")
    except Exception:
        return "", False, 0
    code = getattr(r, "status_code", 200)
    if '"reporting_structure"' in t:
        return "index", gz, code
    if '"in_network"' in t or '"provider_references"' in t or '"negotiated_rates"' in t:
        return "price file", gz, code
    return "", gz, code


def one(st, t, a):
    r = dict(
        slug=t["slug"],
        name=t["name"],
        state=t["state"],
        index=t["url"].split("?")[0],
        source=t["source"],
        ok=False,
        month="",
        plan_rows=0,
        ein_rows=0,
        networks=0,
        bytes_read=0,
        error="",
    )
    os.makedirs(a.work, exist_ok=True)
    emp = os.path.join(a.work, f"{t['slug']}_employers.csv.gz")
    sets = emp.replace("_employers.csv.gz", "_network_sets.csv.gz")
    try:
        if t.get("kind") == "sapphire":  # many small employer indexes read as one, the way catalog reads HCSC's
            keep = catalog.FILELIST, catalog.blob_structures
            catalog.FILELIST, catalog.blob_structures = True, hub_structures
            try:
                head, nets, counts = catalog.read_index(t["url"], int(a.max_mb * 1e6) if a.max_mb else 0, emp)
            finally:
                catalog.FILELIST, catalog.blob_structures = keep
            r["index_files"], r["index_files_failed"] = HUB_STATS.get("files", 0), HUB_STATS.get("failed", 0)
            r["index_files_missing"] = HUB_STATS.get("missing", 0)
            r["note"] = (f"{r['index_files'] - r['index_files_failed'] - r['index_files_missing']:,} of {r['index_files']:,} "
                         f"employer indexes read" + (f", {r['index_files_missing']:,} gone at the source (404)" if r["index_files_missing"] else ""))
            if r["index_files_failed"]:
                r["plan_rows"], r["networks"] = counts["plans"], len(nets)
                r["error"] = (f"{r['index_files_failed']:,} of {r['index_files']:,} employer indexes did not download after "
                              f"4 tries; the list is partial and was NOT saved")
                return r
        else:
            url = t["url"]
            if t["source"] == "pick list" or "{" in url:  # this month's dated link, or the index a directory file points to
                url = pick_url(url)
                r["index"] = url.split("?")[0]
            kind, gz, code = looks_like(url)
            if code in (403, 404, 410):  # last month's dated link: look for this month's
                newer = fresh(url)
                if newer:
                    url, r["index"] = newer, newer.split("?")[0]
                    kind, gz, code = looks_like(url)
            if kind == "price file":
                r["error"] = "the link is a price file, not a table of contents"
                return r
            if gz and not url.split("#")[0].endswith(".gz"):
                url += "#.gz"  # catalog.read_index unzips by the link's ending; text after # is never sent to the insurer
            try:
                head, nets, counts = catalog.read_index(url, int(a.max_mb * 1e6) if a.max_mb else 0, emp)
            except Exception as ex:  # a host that ignores the 64 KB peek and then sends gzip under a plain name (Regence)
                if "\\x1f\\x8b" not in repr(ex) or "#.gz" in url:
                    raise
                url += "#.gz"
                # a new file name: the failed read left its half-written list open, and it may still be flushed later
                emp = os.path.join(a.work, f"{t['slug']}_gz_employers.csv.gz")
                sets = emp.replace("_employers.csv.gz", "_network_sets.csv.gz")
                head, nets, counts = catalog.read_index(url, int(a.max_mb * 1e6) if a.max_mb else 0, emp)
        r.update(
            bytes_read=counts["bytes_read"],
            plan_rows=counts["plans"],
            networks=len(nets),
        )
        if not counts["structures"]:
            r["error"] = "no plan groups in the file (not a table of contents?)"
            return r
        month = (head.get("last_updated_on") or "")[:7]
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            month = date.today().isoformat()[:7]
        with gzip.open(emp, "rt", newline="", encoding="utf-8") as f:
            r["ein_rows"] = sum(
                1
                for x in csv.DictReader(f)
                if (x.get("plan_id_type") or "").lower() == "ein"
            )
        base = f"bot/catalog/{t['slug']}/{month}/"
        built = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        st.put(
            base + "catalog.json",
            dict(
                insurer=t["slug"],
                name=t["name"],
                state=t["state"],
                index=r["index"],
                extra=True,
                reporting_entity=head.get("reporting_entity_name", ""),
                last_updated_on=head.get("last_updated_on", ""),
                built=built,
                complete=not a.max_mb,
                counts=counts,
                networks=[
                    dict(
                        network=k,
                        state="",
                        employer_plans=e["plans"],
                        employers=e.get("employers", 0),
                        description=(
                            e["descriptions"].most_common(1)[0][0]
                            if e["descriptions"]
                            else ""
                        ),
                    )
                    for k, e in sorted(nets.items())
                ],
            ),
        )
        for path, name in ((emp, "employers.csv.gz"), (sets, "network_sets.csv.gz")):
            if st.c:
                st.c.upload_file(path, st.b, base + name)
            if st.out or not st.c:
                dest = os.path.join(st.out or ".", base, name)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(path, dest)
        if not a.max_mb:
            st.put(
                f"bot/catalog/{t['slug']}/latest.json",
                dict(
                    month=month,
                    built=built,
                    networks=len(nets),
                    name=t["name"],
                    index=r["index"],
                    extra=True,
                ),
            )
        r.update(ok=True, month=month)
    except Exception as ex:
        r["error"] = repr(ex)[:240]
    finally:
        for p in [os.path.join(a.work, f) for f in os.listdir(a.work) if f.startswith(t["slug"] + "_")]:
            if os.path.exists(p):
                os.remove(p)
    return r


def build(a):
    st = catalog.Store(a.out)
    catalog.STRIP_DATE = True  # network names stay the same from month to month (as for Cigna and UnitedHealthcare)
    i, n = (int(x) for x in a.shard.split("/"))
    ts = targets()
    if a.only:
        ts = [t for t in ts if a.only.lower() in f"{t['slug']} {t['name']}".lower()]
    ts = [t for k, t in enumerate(ts) if k % n == i]
    rows = []
    for t in ts:
        print(f"{t['name']} ({t['state']}): {t['url'].split('?')[0]}", flush=True)
        r = one(st, t, a)
        rows.append(r)
        print(
            f"  -> {'read' if r['ok'] else 'NOT read'}: {r['plan_rows']:,} plans, {r['ein_rows']:,} listed by EIN, "
            f"{r['networks']:,} networks, {r['bytes_read'] / 1e6:.1f} MB {r['error']}",
            flush=True,
        )
    st.put(f"bot/catalog/_extra/runs/{date.today().isoformat()}_{i}of{n}.json", rows)
    ok = [r for r in rows if r["ok"]]
    L = [
        f"## Employer lists beyond the five insurers (part {i + 1} of {n})",
        "",
        f"{len(ok)} of {len(rows)} indexes read; {sum(r['ein_rows'] for r in ok):,} plan rows listed by EIN.",
        "",
        "| Insurer | State | Read | Month | Plans | By EIN | Networks | Why not, or note |",
        "|---|---|---|---|---|---|---|---|",
    ]
    L += [
        f"| {r['name']} | {r['state']} | {'yes' if r['ok'] else 'no'} | {r['month']} | {r['plan_rows']:,} | {r['ein_rows']:,} | "
        f"{r['networks']:,} | {(r["error"] or r.get("note", "")).replace("|", "/")} |"
        for r in rows
    ]
    print("\n".join(L))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a").write("\n".join(L) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["list", "build"])
    ap.add_argument(
        "--only",
        default="",
        help="only indexes whose insurer name or slug contains this text",
    )
    ap.add_argument(
        "--shard",
        default="0/1",
        help="I/N: this run reads every Nth index starting at I (parallel jobs)",
    )
    ap.add_argument(
        "--max-mb",
        type=float,
        default=0,
        help="test: stop after this many MB of each index",
    )
    ap.add_argument(
        "--out", default=None, help="also write files here (always, when R2 isn't set)"
    )
    ap.add_argument("--work", default=os.environ.get("WORK", "/tmp/employers_extra"))
    a = ap.parse_args()
    if a.cmd == "list":
        w = csv.DictWriter(sys.stdout, ["slug", "name", "state", "source", "url"], extrasaction="ignore")
        w.writeheader()
        w.writerows(targets())
    else:
        build(a)
