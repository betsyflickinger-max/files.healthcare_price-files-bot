"""Read New York's saved provider-network zip into tables (Dec 16, 2026).

Betsy, Dec 16, 2026: yes to "a bot job that reads the two New York files into tables in Backblaze (columns kept as the
state names them, every row linked back to the source)". directory/ny_pnds.py saved the zip as served; this reads it.

For each CSV inside the saved zip:
  data/directory/ny_pnds/<id>/<first 12 of the zip's sha256>/<csv name>/part-00000.parquet, part-00001.parquet, ...
and one note for the whole read:
  data/directory/ny_pnds/<id>/<first 12 of sha256>/tables.json   rows, columns, parts and every oddity met, per CSV

Rules it keeps:
- It reads OUR saved copy (the key in data/directory/ny_pnds/<id>.json) and checks its sha256 first.
- Every column is kept, as text, under the state's own name (only spaces around a name are trimmed; the note lists the
  names exactly as the state wrote them). Nothing is converted, rounded, filled in or de-duplicated.
- Every row gets source_file, source_zip_key, source_page, source_sha256 and checked_on.
- A line with the wrong number of columns is not dropped silently: it is counted, and the first 20 are kept in the note.
  Bytes that are not valid text are replaced and counted.
- The table path carries the zip's fingerprint, so a changed file makes new tables and never writes over old ones.
- The zip is "Deflate64", which Python cannot open, so the system `unzip` does the unpacking. If unzip reports any
  error (it checks the file's checksum), or the bytes read do not match the size the zip lists, the run stops and
  the note is not written. Storage that does not answer stops the run too.
"""
import argparse
import codecs
import datetime
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))

SAVED = "data/directory/ny_pnds/{id}.json"
BASE = "data/directory/ny_pnds/{id}/{sha12}"
PART = BASE + "/{stem}/part-{n:05d}.parquet"
NOTE = BASE + "/tables.json"
PAGE = "https://health.data.ny.gov/d/{id}"
ADDED = ["source_file", "source_zip_key", "source_page", "source_sha256", "checked_on"]
PART_ROWS = 2_000_000


class Text(io.RawIOBase):
    """The unpacked bytes as valid UTF-8, counting what went through and what had to be replaced."""

    def __init__(self, raw):
        self.raw, self.dec, self.buf = raw, codecs.getincrementaldecoder("utf-8")(errors="replace"), b""
        self.bytes_in = self.replaced = 0
        self.done = False

    def readable(self):
        return True

    def readinto(self, b):
        while not self.buf and not self.done:
            chunk = self.raw.read(1 << 22)
            if not chunk:
                self.done = True
                text = self.dec.decode(b"", final=True)
            else:
                self.bytes_in += len(chunk)
                self.replaced -= chunk.count(b"\xef\xbf\xbd")   # a replacement mark already in the state's file
                text = self.dec.decode(chunk)
            self.replaced += text.count("�")
            self.buf = text.encode("utf-8")
        n = min(len(b), len(self.buf))
        b[:n], self.buf = self.buf[:n], self.buf[n:]
        return n


def header(zip_path, member):
    """The state's column names, exactly as written, from the first line."""
    import csv
    p = subprocess.Popen(["unzip", "-p", str(zip_path), member], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        first = p.stdout.readline().decode("utf-8", "replace")
    finally:
        p.kill()
        p.wait()
    names = next(csv.reader([first.lstrip("﻿")]))
    if len(names) < 2:
        raise RuntimeError(f"{member}: could not read a header line (got {first[:120]!r})")
    return names


def trimmed(names):
    out = [n.strip() for n in names]
    clash = sorted({n for n in out if out.count(n) > 1} | (set(out) & set(ADDED)))
    if clash:
        raise RuntimeError(f"column names repeat or collide once trimmed: {clash}")
    return out


def read_member(zip_path, member, listed_bytes, source, put, part_rows=PART_ROWS):
    """One CSV into parquet parts. put(local path, n) saves a part and returns its key. Returns the CSV's census."""
    import pyarrow as pa
    import pyarrow.csv as pc
    import pyarrow.parquet as pq
    as_written = header(zip_path, member)
    names = trimmed(as_written)
    bad = dict(count=0, examples=[])

    def odd_row(row):
        bad["count"] += 1
        if len(bad["examples"]) < 20:
            bad["examples"].append(dict(expected=row.expected_columns, got=row.actual_columns, line=row.number, text=(row.text or "")[:500]))
        return "skip"

    proc = subprocess.Popen(["unzip", "-p", str(zip_path), member], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    text = Text(proc.stdout)
    reader = pc.open_csv(
        pa.PythonFile(text, mode="r"),
        read_options=pc.ReadOptions(column_names=names, skip_rows=1, block_size=64 << 20),
        parse_options=pc.ParseOptions(newlines_in_values=True, invalid_row_handler=odd_row),
        convert_options=pc.ConvertOptions(column_types={n: pa.string() for n in names}, strings_can_be_null=False))
    extra = {k: source[k] for k in ADDED}
    schema = pa.schema([(n, pa.string()) for n in names + ADDED])
    rows, parts, in_part, writer, local = 0, [], 0, None, None
    tmp = Path(tempfile.mkdtemp())

    def close():
        nonlocal writer, in_part
        if writer:
            writer.close()
            parts.append(dict(key=put(local, len(parts)), rows=in_part))
            local.unlink()
            writer, in_part = None, 0

    try:
        for batch in reader:
            if batch.num_rows == 0:
                continue
            cols = list(batch.columns) + [pa.array([extra[k]] * batch.num_rows, pa.string()) for k in ADDED]
            if writer is None:
                local = tmp / f"part-{len(parts):05d}.parquet"
                writer = pq.ParquetWriter(local, schema, compression="zstd")
            writer.write_table(pa.Table.from_arrays(cols, schema=schema))
            rows += batch.num_rows
            in_part += batch.num_rows
            if in_part >= part_rows:
                close()
        close()
    finally:
        if writer:
            writer.close()
        err = proc.stderr.read().decode("utf-8", "replace")[-400:]
        rc = proc.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    if rc != 0:
        raise RuntimeError(f"{member}: unzip stopped with code {rc}: {err}")
    if text.bytes_in != listed_bytes:
        raise RuntimeError(f"{member}: read {text.bytes_in:,} bytes but the zip lists {listed_bytes:,}")
    return dict(file=member, rows=rows, columns=len(names), column_names=names, column_names_as_written=as_written,
                bytes_unpacked=text.bytes_in, lines_with_wrong_column_count=bad["count"], wrong_column_examples=bad["examples"],
                invalid_text_bytes_replaced=max(0, text.replaced), parts=parts)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def run(zip_path, dataset, saved, put, day, only="", part_rows=PART_ROWS):
    """Read every CSV in the zip (or those whose name contains `only`). Returns the note."""
    sha = saved["sha256"]
    got = sha256_of(zip_path)
    if got != sha:
        raise RuntimeError(f"the zip's sha256 is {got} but the saved note says {sha}")
    source = dict(source_zip_key=saved.get("raw_key", ""), source_page=PAGE.format(id=dataset), source_sha256=sha, checked_on=day)
    tables = []
    with zipfile.ZipFile(zip_path) as z:
        members = [(i.filename, i.file_size) for i in z.infolist() if i.filename.lower().endswith(".csv") and only.lower() in i.filename.lower()]
    if not members:
        raise RuntimeError("no CSV in the zip matches")
    for name, size in members:
        t = read_member(zip_path, name, size, dict(source, source_file=name), lambda p, n, name=name: put(p, name, n), part_rows)
        print(f"{name}: {t['rows']:,} rows, {t['columns']} columns, {len(t['parts'])} parts, "
              f"{t['lines_with_wrong_column_count']:,} lines with the wrong column count, {t['invalid_text_bytes_replaced']:,} invalid bytes replaced")
        tables.append(t)
    return dict(dataset=dataset, sha256=sha, read_on=day, source_zip_key=source["source_zip_key"], source_page=source["source_page"],
                added_columns=ADDED, tables=tables, complete=not only)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="nug7-a3af")
    ap.add_argument("--only", default="", help="read only CSVs whose name contains this (the note is then marked not complete)")
    ap.add_argument("--zip", default="", help="a local copy of the zip, with --dry: read it, save nothing")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--again", action="store_true", help="read again even if a complete note exists for this zip")
    a = ap.parse_args()
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    if a.dry and a.zip:
        note = run(a.zip, a.dataset, dict(sha256=sha256_of(a.zip), raw_key="(local dry run)"), lambda p, name, n: f"(dry) {Path(name).stem}/part-{n:05d}", day, a.only)
        print(json.dumps({t["file"]: dict(rows=t["rows"], parts=len(t["parts"])) for t in note["tables"]}))
        return
    import store
    s3, bucket = store.r2()
    saved = json.loads(s3.get_object(Bucket=bucket, Key=SAVED.format(id=a.dataset))["Body"].read())   # an error here stops the run
    sha12 = saved["sha256"][:12]
    note_key = NOTE.format(id=a.dataset, sha12=sha12)
    try:
        done = json.loads(s3.get_object(Bucket=bucket, Key=note_key)["Body"].read())
    except Exception as e:
        if not store.missing(e):
            raise
        done = {}
    if done.get("complete") and not a.again:
        print(f"already read: {note_key} ({sum(t['rows'] for t in done['tables']):,} rows). Nothing done.")
        return

    def put(path, name, n):
        key = PART.format(id=a.dataset, sha12=sha12, stem=Path(name).stem, n=n)
        if not a.dry:
            s3.upload_file(str(path), bucket, key)
        return key

    with tempfile.TemporaryDirectory() as tmp:
        zp = Path(tmp) / "file.zip"
        s3.download_file(bucket, saved["raw_key"], str(zp))
        note = run(zp, a.dataset, saved, put, day, a.only)
    if a.dry:
        print("dry run: nothing saved")
        return
    s3.put_object(Bucket=bucket, Key=note_key, Body=json.dumps(note, indent=1).encode(), ContentType="application/json")
    print(f"saved {note_key}")


if __name__ == "__main__":
    main()
