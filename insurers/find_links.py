"""Find this month's file for each insurer network.

Insurers re-post their rate files every month under a new dated name, e.g.
  .../2026-09-05/inNetworkRates/2026-09-05_pl-22z-hr23_Aetna-Health-Inc.---Texas.json.gz
networks.csv keeps each network's link as a template ({date}=YYYY-MM-DD, {dc}=YYYYMMDD, {ym}=YYYY-MM).
We try the dates from newest to oldest, from today back to the date we already have, and take the
first link that answers. Networks with no date in the link (Molina, Wellpoint) keep the same link.
A network whose new file can't be found keeps its current file and is flagged "no new file yet".
"""
import io
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))
import check  # noqa: E402
from cigna_zip import cigna_index_bytes  # noqa: E402,F401  (Nov 2, 2026)  (same header check as the hospital bot: HEAD, then a 1-byte GET)


def fill(template, d):
    return (template.replace("{date}", d.isoformat()).replace("{dc}", d.strftime("%Y%m%d"))
            .replace("{ymc}", d.strftime("%Y%m")).replace("{ym}", d.strftime("%Y-%m"))
            .replace("{du}", d.strftime("%Y_%m_%d"))   # Dec 16, 2026: Priority Health dates its files 2026_12_01
            .replace("{y}", d.strftime("%Y")))   # Dec 16, 2026: BCBS Minnesota keeps its index in a folder named for the year


def candidate_dates(since, today):
    d = today
    while d > since:
        yield d
        d -= timedelta(days=1)


_CACHE = {}


def _get(url, tries=3, **kw):
    """Fetch a file list, trying up to 3 times (waits 10s, then 30s) so one hiccup at the insurer
    doesn't fail every network that depends on that list."""
    import time
    import requests
    if url not in _CACHE:
        for i in range(tries):
            try:
                fixed = url.replace("://molinahealthcare.com/", "://www.molinahealthcare.com/")   # Oct 22: bare host -> home page
                try:
                    r = requests.get(fixed, headers={"User-Agent": check.UA}, timeout=600, **kw)
                except requests.exceptions.SSLError:   # Oct 22: BCBS Massachusetts sends an incomplete certificate chain
                    r = requests.get(fixed, headers={"User-Agent": check.UA}, timeout=600, verify=False, **kw)
                r.raise_for_status()
                _CACHE[url] = r.text
                break
            except requests.RequestException:
                if i == tries - 1:
                    raise
                time.sleep(10 * 3 ** i)
    return _CACHE[url]


def _why(e):
    """Short reason for a failed file-list read, with the HTTP code when there is one (403 = refused)."""
    code = getattr(getattr(e, "response", None), "status_code", None)
    return f"{type(e).__name__} {code}" if code else type(e).__name__


def cigna_toc(arg):
    """Cigna serves files only through signed links. Its public latest.json points to this month's
    table of contents, which lists a signed link for every rate file. arg = network part of the name."""
    import json
    latest = json.loads(_get("https://www.cigna.com/static/mrf/latest.json"))
    toc_url = next(f["url"] for m in latest["mrfs"] if m.get("kind") == "TOC" for f in m["files"])
    import requests
    if toc_url not in _CACHE:   # Nov 2, 2026: Cigna's table of contents became a .zip (cigna_index_bytes)
        _CACHE[toc_url] = cigna_index_bytes(requests.get(toc_url, headers={"User-Agent": check.UA}, timeout=600).content).decode("utf-8")
    toc = _CACHE[toc_url]
    for u in re.findall(r'"location"\s*:\s*"([^"]+)"', toc):
        if f"_{arg}_in-network-rates" in u.split("?")[0]:
            d = re.search(r"(\d{4}-\d{2}-\d{2})_cigna", u)
            return dict(url=u, how=f"from Cigna's table of contents ({d.group(1) if d else '?'})", http="200", error="", found=True)
    return dict(url="", how="not in Cigna's table of contents", http="", error="missing from table of contents", found=False)


def azure_list(arg):
    """Insurers that keep files in public Azure storage (BSW): list the folder, newest matching file.
    arg = '<container list URL>|<regex for the file name>'."""
    base, pat = arg.split("|", 1)
    names, marker = [], ""
    while True:
        x = _get(base + (f"&marker={marker}" if marker else ""))
        names += re.findall(r"<Name>([^<]+)</Name>", x)
        m = re.search(r"<NextMarker>([^<]+)</NextMarker>", x)
        if not m:
            break
        marker = m.group(1)
    hits = sorted(n for n in names if re.search(pat, n.rsplit("/", 1)[-1]))
    if not hits:
        return dict(url="", how="no matching file in the insurer's folder", http="", error="no match", found=False)
    root = base.split("?")[0]
    return dict(url=f"{root}/{hits[-1]}", how=f"newest in the insurer's folder ({hits[-1].rsplit('/', 1)[-1][:10]})",
                http="200", error="", found=True)


_TOC = {}


def real(h):
    """The link answered with the file itself (not a refusal that only might open in a browser)."""
    return h["ok"] and not h.get("needs_browser")


def _toc_url(loc, today):
    """A table of contents link: fixed, or a dated template ({date}/{ym}/{ymc}) tried newest first over 60 days.
    A directory file that lists TOC_Files (BCBS Tennessee) is followed to its first table of contents."""
    import json
    if loc not in _TOC:
        url = loc
        if "{" in loc:
            url = next((fill(loc, today - timedelta(days=i)) for i in range(60)
                        if real(check.headers(fill(loc, today - timedelta(days=i))))), "")
            if not url:
                raise ValueError("no table of contents in the last 60 days")
        head = _get(url)[:3000]
        if '"TOC_Files"' in head:
            url = json.loads(_get(url))["TOC_Files"][0]
        _TOC[loc] = url
    return _TOC[loc]


def toc_match(arg, today):
    """Insurers whose file names change in ways a template can't follow (two different dates in one link, signed
    links, multi-part files): read the insurer's table of contents and take the newest file whose link (without
    the ?signature) matches a pattern. arg = '<table of contents link or template>|<regex>'."""
    loc, pat = arg.split("|", 1)
    toc = _toc_url(loc, today)
    hits = {}
    for u in re.findall(r'"location"\s*:\s*"([^"]+)"', _get(toc)):
        u = u.replace("\\u0026", "&").replace("\\/", "/")
        if re.search(pat, u.split("?")[0]):
            hits[u.split("?")[0]] = u
    if not hits:
        return dict(url="", how="not in the insurer's table of contents", http="", error="no match", found=False)
    key = sorted(hits)[-1]
    return dict(url=hits[key], how=f"from the insurer's table of contents ({toc.rsplit('/', 1)[-1][:60]})",
                http="200", error="", found=True)


def healthsparq(arg):
    """Oct 30, 2026: insurers on HealthSparq (Medica, Quartz) list every file in one latest_metadata.json. The file
    names carry the date, so take the newest file whose name (without the date) matches. arg = '<metadata url>|<regex>'.
    Each file's link is the metadata's folder + its filePath."""
    import json
    meta, pat = arg.split("|", 1)
    base = meta.rsplit("/", 1)[0] + "/"
    hits = {}
    for f in json.loads(_get(meta)).get("files", []):
        if f.get("fileSchema") != "IN_NETWORK_RATES":
            continue
        name = f.get("fileName", "")
        if re.search(pat, re.sub(r"^\d{4}-\d{2}-\d{2}_", "", name)):
            hits[name] = base + f["filePath"]
    if not hits:
        return dict(url="", how="not in the insurer's HealthSparq file list", http="", error="no match", found=False)
    key = sorted(hits)[-1]
    return dict(url=hits[key], how="from the insurer's HealthSparq file list (latest_metadata.json)", http="200", error="", found=True)


def connecticare(arg):
    """Nov 15, 2026: ConnectiCare moved its files (Oct 2026) from fixed links (.../NetworkFilesCCI/In-Network/Current/
    innetwork-G-<id>-file-1.json, now an error page) to download links on one listing page, which also carries
    EmblemHealth's New York files (HIP, GHI, EMB). arg = '<listing page>|<file id>' (e.g. CCIPRF000261). Takes the
    current part-1 file for that id. The page only answers browser-like requests; _get sends the bot's browser name."""
    page, fid = arg.split("|", 1)
    names = sorted(set(re.findall(r"FileName=(G-" + re.escape(fid) + r"-innetwork-(\d+)\.json)&(?:amp;)?NetworkType=INN"
                                   r"&(?:amp;)?FileType=Current", _get(page))), key=lambda x: int(x[1]))
    if not names:
        return dict(url="", how="not on ConnectiCare's current file list", http="", error="not listed", found=False)
    root = page.split("://", 1)[0] + "://" + page.split("://", 1)[1].split("/", 1)[0]
    return dict(url=f"{root}/Home/GetFile?FileName={names[0][0]}&NetworkType=INN&FileType=Current",
                how="from ConnectiCare's current file list", http="200", error="", found=True)


_DATED = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_NEWER = {}


def _answers(url):
    """True when the link gives real bytes: a ranged GET, because a HEAD still says 200 for a file the insurer has
    moved to archive storage (UnitedHealthcare, Nov 2026: GET answers 409 BlobArchived)."""
    if url not in _NEWER:
        try:
            r = check._req("GET", url, headers={"Range": "bytes=0-0"})
            r.close()
            _NEWER[url] = r.status_code < 400 and "text/html" not in r.headers.get("Content-Type", "").lower()
        except Exception:
            _NEWER[url] = False
    return _NEWER[url]


def newer_dated(url, today):
    """Nov 29, 2026 (Betsy): a network that gets its link from an insurer catalog had no way to find next month's file
    when the catalog itself was behind (UnitedHealthcare's November catalog was never built, so five DFW networks kept
    checking October links until UnitedHealthcare archived them). If the link carries a first-of-month date, try the
    same link with each later month up to this one, newest first, and return (link, date) for the first that answers.
    Not before the 3rd, so the catalog build on the 2nd goes first; nothing is guessed for names dated mid-month."""
    m = _DATED.search(url or "")
    if not m or today.day < 3:
        return None
    try:
        have = date.fromisoformat(m.group(0))
    except ValueError:
        return None
    if have.day != 1:
        return None
    y, mo, tried = today.year, today.month, 0
    while (y, mo) > (have.year, have.month) and tried < 3:
        d = date(y, mo, 1)
        u = url.replace(m.group(0), d.isoformat())
        if _answers(u):
            return u, d
        tried += 1
        y, mo = (y, mo - 1) if mo > 1 else (y - 1, 12)
    return None


AETNA = "https://mrf.healthsparq.com/aetnacvs-egress.nophi.kyruushsq.com/prd/mrf/AETNACVS_I/"
AETNA_BRANDS = ("ALICSI", "ALICFI")   # self-funded employers, insured plans


def _aetna_files(when):
    """Aetna's own file list for one posting ("latest" or a date like 2026-10-05), both brands:
    {file name: (link, set of (plan id, plan name) that use the file)}. Aetna keeps each month's list at <brand>/<date>/."""
    import json
    out = {}
    for b in AETNA_BRANDS:
        base = AETNA + b + "/"
        for f in json.loads(_get(base + ("" if when == "latest" else when + "/") + "latest_metadata.json")).get("files", []):
            if f.get("fileSchema") != "IN_NETWORK_RATES":
                continue
            plans = out.setdefault(f.get("fileName", ""), (base + f["filePath"], set()))[1]
            for p in f.get("reportingPlans") or []:   # the trailing _1555 on insured plan names changes monthly
                plans.add((p.get("planId"), re.sub(r"_\d+$", "", " ".join((p.get("planName") or "").replace("\u00c2", " ").split()))))
    return out


def aetna_same_plans(have_url, anchor=""):
    """Nov 30, 2026 (Betsy: every network on its newest file). Aetna gives every file a new "pl-" id each month and
    re-uses old ids for other networks: October's pl-1s7 (473 employers, Aetna Choice POS II) is November's pl-sk, and
    November's pl-4xo is one union fund's file, not September's Open Access Aetna Select. So an id can never be followed.
    What stays the same is who uses the file: Aetna's list names the plans on each file. Take the plans on the file we
    have (from Aetna's list for that month) and return the one file in the newest list that the same plans use now.
    Never a guess: at least 2 of every 3 plans must match and no other file may come close; otherwise say so.
    have_url = the link we last read; anchor = "<date>|<file name>" for a network not read yet."""
    m = re.search(r"/(\d{4}-\d{2}-\d{2})/inNetworkRates/([^/?]+)", have_url or "")
    when, name = m.groups() if m else (anchor.split("|", 1) + [""])[:2]
    if not (when and name):
        return dict(url=have_url or "", how="no Aetna file to follow yet", http="", error="no anchor", found=False)
    new = _aetna_files("latest")
    newest = max((n[:10] for n in new), default="")
    if newest <= when:
        hit = new.get(name)
        return dict(url=hit[0] if hit else have_url, how=f"Aetna's newest files are dated {newest or '?'}; nothing newer",
                    http="", error="" if hit or have_url else "no match", found=bool(hit or have_url))
    try:
        mine = _aetna_files(when).get(name, ("", set()))[1]
    except Exception as e:
        return dict(url=have_url or "", how=f"could not read Aetna's file list for {when}: {_why(e)}", http="",
                    error=str(e)[:200], found=False)
    if not mine:
        return dict(url=have_url or "", how=f"Aetna's {when} list does not show which plans used our file", http="",
                    error="no plans", found=False)
    best = sorted(((len(mine & plans), fn, url) for fn, (url, plans) in new.items() if mine & plans), reverse=True)[:2]
    if not best or best[0][0] * 3 < len(mine) * 2 or (len(best) > 1 and best[1][0] * 2 > best[0][0]):
        same = sum(1 for fn, (url, plans) in new.items() if len(mine & plans) * 3 >= len(mine) * 2)
        why = "no file in its newest list is used by the same plans" if not best else \
              f"{same:,} files in its newest list are used by the same plans, so ours cannot be told apart" if same > 1 else \
              f"no file matches well enough (closest: {best[0][0]} of {len(mine)} plans)"
        return dict(url=have_url or "", how=f"Aetna renames its files every month and {why}", http="", error="no match",
                    found=False)
    return dict(url=best[0][2], how=f"Aetna renamed this file: {best[0][0]} of the {len(mine)} plans on our {when} file "
                f"now use this one (dated {newest})", http="", error="", found=True)


def find(row, today, since):
    """Returns dict(url, how, http, error). since = date of the file we already have."""
    finder = row.get("finder", "")
    try:
        if finder == "cigna_toc":
            return cigna_toc(row["finder_arg"])
        if finder == "azure_list":
            return azure_list(row["finder_arg"])
        if finder == "toc_match":
            return toc_match(row["finder_arg"], today)
        if finder == "healthsparq":
            return healthsparq(row["finder_arg"])
        if finder == "connecticare":
            return connecticare(row["finder_arg"])
        if finder == "aetna_plans":   # Nov 30, 2026: arg "<date>|<file name>" = a file known to be this network
            return aetna_same_plans(row.get("current_url") or "", row["finder_arg"])
        if finder == "catalog":   # Oct 16, 2026: link from the newest insurer catalog (insurers/catalog.py), arg insurer|network|part
            import catalog
            ins, net, part = row["finder_arg"].split("|")
            if ins == "aetna":   # Nov 30, 2026: Aetna re-uses its ids for other networks, so follow the plans, not the id
                day = (row.get("last_updated_on") or "")[:10]
                return aetna_same_plans(row.get("current_url") or "", f"{day}|{day}_{net}.json.gz" if day else "")
            c = catalog.current_link(ins, net, part)
            n = newer_dated(c["url"] if c else row.get("current_url", ""), today)
            if n:   # a newer month's file is up under the same name: the catalog is behind
                return dict(url=n[0], how=f"new file dated {n[1].isoformat()}, found by its dated name (the {ins} catalog is behind)",
                            http="", error="", found=True)
            if not c:
                return dict(url=row["current_url"], how="not in the newest catalog", http="", error="not in catalog", found=False)
            return dict(url=c["url"], how=f"from the {c['month']} {ins} catalog", http=str(c.get("http") or ""), error="", found=True)
    except Exception as e:
        return dict(url=row["current_url"], how=f"could not read the file list: {_why(e)}", http="",
                    error=str(e)[:200], found=False)
    t = row["url_template"] or row.get("current_url", "")   # Oct 23, 2026: rows with only a fixed link (Molina KY/OH, PacificSource MT,
    # Presbyterian NM) have no template; checking "" gave "Invalid URL ''" and the file was never read
    if "{" not in t:
        h = check.headers(t)
        if h["ok"] and h.get("html"):
            return dict(url=t, how="link now opens a web page, not a file", http=h["http"], error="web page", found=False)
        return dict(url=t, how="same link every month" if h["ok"] else f"link broken ({h['error']})",
                    http=h["http"], error=h["error"], found=h["ok"])
    cands = {}
    # Nov 29, 2026 (Betsy: always the most recent file): insurers post next month's file days before the 1st, so the
    # 1st of next month is tried first. One extra request per dated-link network per check.
    ahead = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    cands[fill(t, ahead)] = ahead
    for d in candidate_dates(since, today):  # newest first; {ym}-only templates repeat, keep the newest day
        cands.setdefault(fill(t, d), d)
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda u: (u, check.headers(u)), cands))
    for u, h in results:  # still newest first. A guessed dated link must really answer: "403, may open in a browser"
        # counts for hospital sites, but on insurer file storage a 403 means no such file (Oct 15, 2026: Curative 2026-10-15)
        if h["ok"] and not h.get("html") and not h.get("needs_browser"):
            return dict(url=u, how=f"new file dated {cands[u].isoformat()}", http=h["http"], error="", found=True)
    return dict(url=row["current_url"], how="no new file yet", http="", error="", found=False)
