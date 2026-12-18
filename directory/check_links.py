"""Check that each directory link in the national insurer list still answers (Dec 17, 2026).

Betsy, Dec 17, 2026: "i want all bullet points completed", including testing the find-a-provider and data links.
Reads directory/link_check/urls.csv (columns: url, plus any others, kept as they are), asks each distinct address once
and records what came back. A page that refuses scripts (401, 403, 429) is recorded as such, not as dead: it may well
work in a browser.

Writes  link_check_results.csv in the working folder (the workflow keeps it as a run artifact)
        data/directories/link_check/<date>.csv in storage, when the storage keys are set

Columns added: status (HTTP code, or blank), verdict (ok, redirect-ok, blocked, not-found, server-error, error),
final_url, error, checked_at. Only counts are printed: the list itself is public, but the log needs no rows.
"""
import concurrent.futures as cf
import csv
import datetime
import os
import sys

import requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"}


def check(url):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    try:
        r = requests.head(url, headers=UA, allow_redirects=True, timeout=20)
        if r.status_code in (403, 405, 400, 404, 501) or r.status_code >= 500:
            r = requests.get(url, headers=UA, allow_redirects=True, timeout=25, stream=True)
            r.close()
        s = r.status_code
        verdict = ("redirect-ok" if r.history else "ok") if s < 400 else (
            "blocked" if s in (401, 403, 429) else "not-found" if s in (404, 410) else "server-error" if s >= 500 else "error")
        return {"status": s, "verdict": verdict, "final_url": r.url if r.url != url else "", "error": "", "checked_at": now}
    except requests.RequestException as e:
        return {"status": "", "verdict": "error", "final_url": "", "error": type(e).__name__, "checked_at": now}


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "directory/link_check/urls.csv"
    with open(src, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    urls = sorted({r["url"].strip() for r in rows if r.get("url", "").strip()})
    with cf.ThreadPoolExecutor(max_workers=16) as pool:
        res = dict(zip(urls, pool.map(check, urls)))
    out = "link_check_results.csv"
    cols = list(rows[0].keys()) + ["status", "verdict", "final_url", "error", "checked_at"]
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({**r, **res.get(r.get("url", "").strip(), {})})
    tally = {}
    for v in res.values():
        tally[v["verdict"]] = tally.get(v["verdict"], 0) + 1
    print(f"{len(rows)} rows, {len(urls)} distinct addresses: " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))
    E = os.environ
    if E.get("R2_BUCKET"):
        import boto3
        s3 = boto3.client("s3", endpoint_url=(E.get("STORAGE_ENDPOINT") or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"),
                          aws_access_key_id=E["R2_ACCESS_KEY_ID"], aws_secret_access_key=E["R2_SECRET_ACCESS_KEY"],
                          region_name=(E.get("STORAGE_REGION") or "auto"))
        key = f"data/directories/link_check/{datetime.datetime.now(datetime.timezone.utc).date().isoformat()}.csv"
        s3.upload_file(out, E["R2_BUCKET"], key)
        print(f"saved {key}")


if __name__ == "__main__":
    main()
