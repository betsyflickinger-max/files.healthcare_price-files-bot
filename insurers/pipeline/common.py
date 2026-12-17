"""Shared paths and helpers for the Upfront DFW data pipeline (test copy)."""
import csv
import gzip
import io
import os
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = ROOT / "raw"
CODES_FILE = Path(__file__).resolve().parent / "codes.csv"
csv.field_size_limit(sys.maxsize)
USER_AGENT = "UpfrontDFW-research/0.1 (price transparency research)"


def load_codes():
    with open(CODES_FILE, newline="", encoding="utf-8") as f:
        return {r["code"].strip(): r["plain_name"].strip() for r in csv.DictReader(f)}


def open_binary(path):
    path = str(path)
    if path.endswith(".gz"):
        return gzip.open(path, "rb")
    if path.endswith(".zip"):
        z = zipfile.ZipFile(path)
        inner = [n for n in z.namelist() if not n.endswith("/")][0]
        return z.open(inner)
    return open(path, "rb")


def write_csv(path, rows, fields):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def to_num(v):
    if v is None:
        return None
    s = str(v).strip().replace("$", "").replace(",", "")
    if s == "" or s.lower() in ("n/a", "na", "null", "none"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ---- downloading a price file (Oct 22, 2026) ----
# Problems found building the pick lists for the 33 remaining states (claude/pick-lists-oct21.md):
#  - Molina: links on the bare host molinahealthcare.com redirect to the home page; the same paths on www. work.
#  - BCBS Kansas, BCBS South Carolina (CloudFront) and Molina refuse research user agents (403) but serve a browser.
#  - BCBS Massachusetts' server sends an incomplete certificate chain, so a verified download fails.
# download() tries the plain research request first, then a browser user agent, then a Chrome-like request (curl_cffi,
# as the hospital bots do), and drops certificate checking only when the chain itself is the problem (and says so).
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130.0.0.0 Safari/537.36")
HOST_SWAP = {"molinahealthcare.com": "www.molinahealthcare.com"}
_BLOCKED = {401, 403, 406, 409, 429}


def fix_url(url):
    from urllib.parse import urlsplit, urlunsplit
    p = urlsplit(url)
    h = HOST_SWAP.get(p.hostname or "")
    return urlunsplit(p._replace(netloc=h)) if h else url


def _web_page(r, url):
    """A web page instead of the file (a home page after a redirect, a bot wall)."""
    ct = r.headers.get("Content-Type", "").lower()
    return "text/html" in ct and not url.split("?")[0].lower().endswith((".html", ".htm"))


def _page_says(r, limit=120):
    """Dec 16, 2026: the start of a web page sent instead of a file (its title, or else its first words), so the record
    can tell a rate limit from a bot check from "file not posted yet". Regence sent 11 such pages and South Carolina 3,
    and nothing kept what they said. Reads at most 4 KB; never raises."""
    import re
    try:
        raw = next(r.iter_content(4096), b"") or b""
        text = raw.decode("utf-8", "replace")
        m = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        said = m.group(1) if m and m.group(1).strip() else re.sub(r"<(script|style)\b.*?(</\1>|$)", " ", text, flags=re.IGNORECASE | re.DOTALL)
        said = re.sub(r"<[^>]*>", " ", said)
        said = re.sub(r"\s+", " ", said).strip().replace('"', "'")
        return said[:limit]
    except Exception:  # noqa: BLE001
        return ""


class SlowDownload(RuntimeError):
    """Nov 2, 2026: the host sends too little to be worth a rented machine's time (see _Speed)."""


class _Speed:
    """Nov 2, 2026: Geisinger's server (mrf.thehealthplan.com) trickled files at ~0.1 Mbps: a machine sat 12 hours on one
    file at 0% CPU, billing and holding one of the host's 2 slots. A dead connection already fails (300 s read timeout);
    a trickle never did. Now a download that has received less than MIN_MB in the last WINDOW_MIN minutes stops with
    SlowDownload ("download too slow"). Normal hosts send hundreds of MB a minute; 20 MB per 10 min is ~0.27 Mbps.
    Nov 2, 2026 (Betsy: "do it"): 10 min instead of 30, so a failed try costs a third as much and the host can be tried more often."""
    MIN_MB = float(os.environ.get("DL_MIN_MB", "20"))
    WINDOW_MIN = float(os.environ.get("DL_WINDOW_MIN", "10"))

    def __init__(self, url):
        self.url, self.t0, self.marks, self.n = url, time.time(), [(time.time(), 0)], 0

    def add(self, k):
        self.n += k
        now = time.time()
        if now - self.marks[-1][0] >= 60:
            self.marks.append((now, self.n))
        w = self.WINDOW_MIN * 60
        if now - self.t0 < w:
            return
        while len(self.marks) > 1 and now - self.marks[1][0] >= w:
            self.marks.pop(0)
        got = (self.n - self.marks[0][1]) / 1e6
        if got < self.MIN_MB:
            raise SlowDownload(f"download too slow: {got:.0f} MB in the last {self.WINDOW_MIN:.0f} min "
                               f"({self.n / 1e6:.0f} MB in {(now - self.t0) / 60:.0f} min) from {self.url.split('/')[2]}")


def download(url, out, log=print):
    """Save url to out. Returns the address that worked. Raises RuntimeError with every attempt's error
    (SlowDownload at once, without the other ways of asking, when the host trickles)."""
    import requests
    url = fix_url(url)
    errs = []
    for who, ua in (("research", USER_AGENT), ("browser", BROWSER_UA)):
        for verify in (True, False):
            try:
                with requests.get(url, stream=True, timeout=300, verify=verify,
                                  headers={"User-Agent": ua, "Accept": "*/*"}) as r:
                    if r.status_code in _BLOCKED or _web_page(r, url):
                        said = _page_says(r) if _web_page(r, url) else ""
                        if said:
                            log(f"  web page instead of the file ({who}, HTTP {r.status_code}) starts: \"{said}\"")
                        errs.append(f"{who}: HTTP {r.status_code}{' (web page)' if _web_page(r, url) else ''}"
                                    + (f' says "{said[:60]}"' if said and who == "research" else ""))
                        break
                    r.raise_for_status()
                    sp = _Speed(url)
                    with open(out, "wb") as f:
                        for chunk in r.iter_content(1 << 20):   # 1 MB pieces so the speed check runs on a slow host
                            f.write(chunk)
                            sp.add(len(chunk))
                if not verify:
                    log(f"  note: {url.split('/')[2]} sends an incomplete certificate chain; read without verifying it")
                if who != "research":
                    log(f"  note: {url.split('/')[2]} only answers a browser user agent")
                return url
            except SlowDownload:
                Path(out).unlink(missing_ok=True)
                raise
            except requests.exceptions.SSLError as e:
                errs.append(f"{who}: certificate ({str(e)[:80]})")
                continue    # same request without checking the chain
            except Exception as e:  # noqa: BLE001
                errs.append(f"{who}: {type(e).__name__}: {str(e)[:120]}")
                break
    try:
        from curl_cffi import requests as creq
        # Oct 29, 2026: curl_cffi's streamed response is not a context manager ("'Response' object does not support
        # the context manager protocol"), so this fallback never ran (Molina WA files); close it by hand instead.
        r = creq.get(url, impersonate="chrome", stream=True, timeout=300, verify=False)
        try:
            if r.status_code < 400 and "text/html" not in r.headers.get("Content-Type", "").lower():
                sp = _Speed(url)
                with open(out, "wb") as f:
                    for chunk in r.iter_content():
                        f.write(chunk)
                        sp.add(len(chunk))
                log(f"  note: {url.split('/')[2]} only answers a Chrome-like request")
                return url
            errs.append(f"chrome-like: HTTP {r.status_code}")
        finally:
            r.close()
    except SlowDownload:
        Path(out).unlink(missing_ok=True)
        raise
    except Exception as e:  # noqa: BLE001
        errs.append(f"chrome-like: {type(e).__name__}: {str(e)[:120]}")
    raise RuntimeError("; ".join(errs))


def link_name(url):
    """The file name a link points at. Nov 15, 2026: ConnectiCare's links are .../Home/GetFile?FileName=<name>&..., so
    the name is in the query, not the path (path-only naming gave every ConnectiCare file the table name "GetFile").
    Same function in insurers/fleet.py and insurers/pipeline/common.py."""
    from urllib.parse import parse_qs, urlsplit
    u = urlsplit(url)
    q = {k.lower(): v for k, v in parse_qs(u.query).items()}
    return q["filename"][0] if q.get("filename") else u.path.rsplit("/", 1)[-1]


def link_key(url):
    """What makes two links the same file: the link without its query (signed links change), plus the file name when
    the name lives in the query (ConnectiCare)."""
    base = url.split("?")[0]
    n = link_name(url)
    return base if base.endswith("/" + n) else f"{base}?FileName={n}"
