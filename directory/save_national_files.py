"""Save the national provider and insurer source files straight into storage, without touching a laptop.

  npd       CMS National Provider Directory: every file in its published list (8 at last look, about 3.1 GB packed)
  nppes     NPPES monthly NPI file (about 1.1 GB zip)
  exchange  healthcare.gov Network and Plan Attributes files, plan years 2026 and 2027 (insurer names and networks)
  medicare  newest Medicare "enrollment by contract" zip and "enrollment by state/county/contract" zip
  medicaid  KFF's Medicaid plan table (the page as served) and CMS's state Medicaid endpoint list

Each file is streamed from CMS into the bucket in pieces, so nothing large sits on the runner's disk.
A file already in the bucket at the same size is skipped, so a rerun only fetches what is missing.
Run with --list to print what would be saved and change nothing (needs no storage keys).

Keys:  raw/directories/npd/<release date>/<file>.zst
       raw/directories/nppes/<file>.zip
       raw/cms/exchange-puf/py<year>/<file>
       raw/cms/medicare-contracts/<zip>
       raw/kff/medicaid-mco/<fetched date>_page.html
       raw/cms/sma-endpoints/<fetched date>_SMAEndpointDirectory.csv
"""
import datetime, os, re, sys
from urllib.parse import urljoin

import requests

NPD_MANIFEST = "https://directory.cms.gov/downloads/manifest.json"
NPPES_PAGE = "https://download.cms.gov/nppes/NPI_Files.html"
UA = {"User-Agent": "Mozilla/5.0 (compatible; files.healthcare archive; public data mirror)"}  # cms.gov refuses unnamed clients
CMS = "https://www.cms.gov"
MA = CMS + "/data-research/statistics-trends-and-reports/medicare-advantagepart-d-contract-and-enrollment-data/"
RAW = dict(UA, **{"Accept-Encoding": "identity"})  # ask for the file itself, not a gzip-wrapped copy, so sizes match what is stored
ALL = ["npd", "nppes", "exchange", "medicare", "medicaid"]


def npd_files():
    r = requests.get(NPD_MANIFEST, headers=UA, timeout=60)
    r.raise_for_status()
    listing = r.json()
    release = re.sub(r"[^0-9-]", "", str(listing.get("generated_at") or "")) or "undated"
    out = []
    for name in sorted(listing.get("files", {})):
        # CMS answers each link with a short-lived redirect to the real file, so ask again at download time.
        out.append((urljoin(NPD_MANIFEST, name + ".zst"), f"raw/directories/npd/{release}/{name}.zst"))
    return out


def nppes_files():
    r = requests.get(NPPES_PAGE, headers=UA, timeout=60)
    r.raise_for_status()
    names = re.findall(r"NPPES_Data_Dissemination_[A-Za-z]+_\d{4}_V2\.zip", r.text)
    if not names:
        raise SystemExit("NPPES page no longer lists a monthly V2 file; open the page and check its name.")
    return [(urljoin(NPPES_PAGE, names[0]), f"raw/directories/nppes/{names[0]}")]


def exchange_files():
    return [(f"https://data.healthcare.gov/datafile/py{y}/{n}", f"raw/cms/exchange-puf/py{y}/{n}")
            for y in (2026, 2027) for n in ("network_PUF.csv", "plan_attributes_PUF.csv")]


def newest_zip(index_url, link_pattern):
    """CMS lists one page per month, newest first; that page links the zip."""
    r = requests.get(index_url, headers=UA, timeout=60)
    r.raise_for_status()
    pages = re.findall(r'href="(/[^"]*' + link_pattern + r'-\d{4}-\d{2})"', r.text)
    if not pages:
        raise SystemExit(f"No monthly page found on {index_url}; CMS may have moved it.")
    r = requests.get(CMS + pages[0], headers=UA, timeout=60)
    r.raise_for_status()
    zips = re.findall(r'href="(/files/zip/[^"]+\.zip)"', r.text)
    if not zips:
        raise SystemExit(f"No zip linked from {CMS + pages[0]}.")
    return CMS + zips[0], "raw/cms/medicare-contracts/" + zips[0].rsplit("/", 1)[1]


def medicare_files():
    return [newest_zip(MA + "monthly-enrollment-contract", "enrollment-contract"),
            newest_zip(MA + "monthly-ma-enrollment-state/county/contract", "ma-enrollment-scc")]


def medicaid_files():
    day = datetime.date.today().isoformat()
    return [("https://www.kff.org/medicaid/state-indicator/medicaid-enrollment-by-mco/", f"raw/kff/medicaid-mco/{day}_page.html"),
            ("https://raw.githubusercontent.com/CMSgov/SMA-Endpoint-Directory/main/SMAEndpointDirectory.csv",
             f"raw/cms/sma-endpoints/{day}_SMAEndpointDirectory.csv")]


GROUPS = {"npd": npd_files, "nppes": nppes_files, "exchange": exchange_files, "medicare": medicare_files, "medicaid": medicaid_files}


def size_of(url):
    with requests.get(url, headers=RAW, stream=True, timeout=120) as r:
        r.raise_for_status()
        return int(r.headers.get("Content-Length") or 0)


def main():
    which = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not which or "all" in which:
        which = ALL
    unknown = [w for w in which if w not in GROUPS]
    if unknown:
        raise SystemExit(f"Unknown group {unknown}; choose from {ALL} or all.")
    todo = [f for w in ALL if w in which for f in GROUPS[w]()]
    if "--list" in sys.argv:
        for url, key in todo:
            print(f"{size_of(url) / 1e6:10.1f} MB  {key}")
        return

    import boto3
    from boto3.s3.transfer import TransferConfig
    from botocore.exceptions import ClientError
    E = os.environ
    s3 = boto3.client("s3", endpoint_url=(E.get("STORAGE_ENDPOINT") or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"),
                      aws_access_key_id=E["R2_ACCESS_KEY_ID"], aws_secret_access_key=E["R2_SECRET_ACCESS_KEY"],
                      region_name=(E.get("STORAGE_REGION") or "auto"))
    bucket = E["R2_BUCKET"]
    cfg = TransferConfig(multipart_chunksize=64 * 1024 * 1024, max_concurrency=4)
    saved = skipped = 0
    for url, key in todo:
        with requests.get(url, headers=RAW, stream=True, timeout=300) as r:
            r.raise_for_status()
            size = int(r.headers.get("Content-Length") or 0)
            try:
                have = s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
            except ClientError:
                have = None
            if have is not None and (size == 0 or have == size):
                print(f"already saved  {key}  ({have / 1e6:.1f} MB)")
                skipped += 1
                continue
            r.raw.decode_content = False
            s3.upload_fileobj(r.raw, bucket, key, Config=cfg)
        got = s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
        if size and got != size:
            raise SystemExit(f"{key}: bucket has {got} bytes, CMS said {size}. Rerun to fetch it again.")
        print(f"saved          {key}  ({got / 1e6:.1f} MB)")
        saved += 1
    print(f"done: {saved} saved, {skipped} already there")


if __name__ == "__main__":
    main()
