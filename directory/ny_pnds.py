"""New York's public quarterly provider-network file, saved in storage as served (Dec 16, 2026).

Betsy, Dec 16, 2026: yes to "a bot job that saves the New York 2025 Q4 zip to Backblaze, the same way the CMS list was
saved". New York is not on CMS's marketplace list (it runs its own exchange), but its health department collects every
insurer's network each quarter (the Provider Network Data System) and posts the result on health.data.ny.gov as one zip
per quarter: individual and institutional providers in Medicaid, commercial and exchange plan networks.

What this saves, for each dataset id asked for:
  raw/ny/pnds/<id>/<fetched date>_<first 12 of sha256>_<file name>      the zip exactly as the state serves it
  raw/ny/pnds/<id>/attachments/<first 12 of sha256>_<file name>         the state's overview and data dictionary PDFs
  data/directory/ny_pnds/<id>.json                                       what was saved: sha256, bytes, the files
                                                                         inside the zip, the state's own description

It only saves and lists. It does not read the rows inside (that is a later step, once we have seen the layout).
Nothing in raw/ is deleted or written over. An unchanged zip is not saved again. A download that fails, comes up short
or is not a zip stops the run, and so does storage that does not answer; neither is recorded as "no file".
"""
import argparse
import datetime
import hashlib
import json
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))

SITE = "https://health.data.ny.gov"
PAGE = SITE + "/d/{id}"
META = SITE + "/api/views/{id}.json"
FILE = SITE + "/api/views/{id}/files/{asset}?filename={name}"
RAW = "raw/ny/pnds/{id}/{day}_{sha12}_{name}"
ATTACH = "raw/ny/pnds/{id}/attachments/{sha12}_{name}"
NOTE = "data/directory/ny_pnds/{id}.json"
UA = {"User-Agent": "files.healthcare price-files-bot (public data collection)"}


def meta(dataset):
    with urllib.request.urlopen(urllib.request.Request(META.format(id=dataset), headers=UA), timeout=120) as r:
        return json.loads(r.read())


def file_url(dataset, asset, name):
    return FILE.format(id=dataset, asset=asset, name=urllib.parse.quote(name))


def download(url, path, chunk=1 << 22):
    """Stream to disk. Returns (bytes, sha256)."""
    h, n = hashlib.sha256(), 0
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r, open(path, "wb") as f:
        while True:
            b = r.read(chunk)
            if not b:
                break
            f.write(b)
            h.update(b)
            n += len(b)
    return n, h.hexdigest()


def check_zip(path, n, expected):
    """The files inside, or stop: a short download or an error page must never be saved as the state's file."""
    if expected and n != int(expected):
        raise RuntimeError(f"download is {n:,} bytes but the state lists {int(expected):,}")
    if not zipfile.is_zipfile(path):
        raise RuntimeError(f"download is not a zip ({n:,} bytes)")
    with zipfile.ZipFile(path) as z:
        return [dict(name=i.filename, bytes=i.file_size, packed_bytes=i.compress_size) for i in z.infolist()]


def last_note(s3, bucket, key):
    import store
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception as e:
        if not store.missing(e):
            raise      # storage did not answer: stop, do not treat it as "never saved"
        return {}


def save(s3, bucket, dataset, info, path, n, sha, inside, attachments, day):
    """Save one quarter's zip and its PDFs. attachments: [(name, local path, sha256, bytes)]."""
    note_key = NOTE.format(id=dataset)
    last = last_note(s3, bucket, note_key)
    if last.get("sha256") == sha:
        return dict(last, changed=False)
    name = info.get("blobFilename") or f"{dataset}.zip"
    raw_key = RAW.format(id=dataset, day=day, sha12=sha[:12], name=name)
    s3.upload_file(str(path), bucket, raw_key, ExtraArgs={"ContentType": "application/zip"})
    kept = []
    for a_name, a_path, a_sha, a_n in attachments:
        k = ATTACH.format(id=dataset, sha12=a_sha[:12], name=a_name)
        s3.upload_file(str(a_path), bucket, k)
        kept.append(dict(name=a_name, key=k, sha256=a_sha, bytes=a_n))
    custom = (info.get("metadata") or {}).get("custom_fields") or {}
    note = dict(dataset=dataset, title=info.get("name", ""), source_page=PAGE.format(id=dataset),
                source_url=file_url(dataset, info.get("blobId", ""), name), file_name=name, sha256=sha, bytes=n,
                raw_key=raw_key, fetched_on=day, state_posted_at=info.get("publicationDate"),
                state_rows_updated_at=info.get("rowsUpdatedAt"), attribution=info.get("attribution", ""),
                description=info.get("description", ""), state_notes=custom, files_inside=inside, attachments=kept,
                previous_sha256=last.get("sha256", ""), previous_raw_key=last.get("raw_key", ""))
    s3.put_object(Bucket=bucket, Key=note_key, Body=json.dumps(note, indent=1).encode(), ContentType="application/json")
    return dict(note, changed=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets", default="nug7-a3af", help="health.data.ny.gov dataset ids, comma separated (nug7-a3af = 2025 Quarter 4)")
    ap.add_argument("--dry", action="store_true", help="read the state's description only; download and save nothing")
    a = ap.parse_args()
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    for dataset in [d.strip() for d in a.datasets.split(",") if d.strip()]:
        info = meta(dataset)
        if not info.get("blobId"):
            raise RuntimeError(f"{dataset} ({info.get('name')}) is not a posted file (no blobId); it is a {info.get('viewType')}")
        name, size = info.get("blobFilename") or f"{dataset}.zip", info.get("blobFileSize")
        print(f"{dataset}: {info.get('name')} | {name} | {int(size or 0):,} bytes listed")
        if a.dry:
            print("  dry run: nothing downloaded, nothing saved")
            continue
        import store
        s3, bucket = store.r2()
        last = last_note(s3, bucket, NOTE.format(id=dataset))
        if last.get("bytes") == int(size or -1) and last.get("state_rows_updated_at") == info.get("rowsUpdatedAt"):
            print("  same size and same state update time as the saved copy: not downloaded again")
            continue
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "file.zip"
            n, sha = download(file_url(dataset, info["blobId"], name), path)
            inside = check_zip(path, n, size)
            attachments = []
            for i, at in enumerate((info.get("metadata") or {}).get("attachments") or []):
                a_name = at.get("filename") or at.get("name") or f"attachment-{i}"
                a_path = Path(tmp) / f"a{i}"
                a_n, a_sha = download(file_url(dataset, at["assetId"], a_name), a_path)
                if a_n == 0:
                    raise RuntimeError(f"attachment {a_name} came back empty")
                attachments.append((a_name, a_path, a_sha, a_n))
            r = save(s3, bucket, dataset, info, path, n, sha, inside, attachments, day)
        print(f"  sha256 {r['sha256']}, {r['bytes']:,} bytes, {len(r['files_inside'])} files inside; "
              + (f"saved {r['raw_key']} and {len(r['attachments'])} attachments" if r["changed"] else "unchanged, nothing written"))
        for f in r["files_inside"]:
            print(f"    {f['name']}  {f['bytes']:,} bytes")


if __name__ == "__main__":
    main()
