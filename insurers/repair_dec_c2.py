"""Restore missing December C2 regional totals only. No rate downloads or price changes.

The full v2 inventory remains eligible for backfill. No production writes unless
--apply is set. Skip existing inventories and verify each new object on readback.
"""
import argparse
import csv
import io
import json
import struct
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pyarrow.parquet as pq
from thrift.protocol.TCompactProtocol import TCompactProtocol
from thrift.Thrift import TType
from thrift.transport.TTransport import TMemoryBuffer

from area_inventory import regional

TABLES = (
    "2026-12-01_UHIC_Insurer_Choice-Plus_C2_in-network-rates",
    "2026-12-01_cigna-health-life-insurance-company_national-oap_in-network-rates",
)
MANIFEST = "bot/insurers/c2/manifest.csv"


def read(s3, bucket, key, limit, span=None):
    opts = {"Range": span} if span else {}
    response = s3.get_object(Bucket=bucket, Key=key, **opts)
    with response["Body"] as body:
        data = body.read(limit + 1)
    if len(data) > limit or len(data) != response["ContentLength"]:
        raise ValueError("unexpected length")
    return data


def count(s3, bucket, key, size):
    # Parquet's Thrift num_rows precedes the hundreds of MB of row group metadata.
    tail = read(s3, bucket, key, 8, f"bytes={size-8}-{size-1}")
    length = struct.unpack("<I", tail[:4])[0]
    if tail[4:] != b"PAR1" or not 0 < length <= size - 12:
        raise ValueError("invalid parquet footer")
    start = size - 8 - length
    n = min(length, 1048576)
    data = read(s3, bucket, key, n, f"bytes={start}-{start+n-1}")
    p = TCompactProtocol(TMemoryBuffer(data))
    p.readStructBegin()
    for _ in range(6):
        _, kind, field = p.readFieldBegin()
        if kind == TType.STOP:
            break
        if field == 3 and kind == TType.I64:
            return p.readI64()
        p.skip(kind)
        p.readFieldEnd()
    raise ValueError("no physical row count")


def missing(s3, bucket, dest):
    try:
        s3.head_object(Bucket=bucket, Key=dest)
    except Exception as e:
        if getattr(e, "response", {}).get("Error", {}).get("Code") in ("404", "NoSuchKey"):
            return True
        raise
    return False


def fingerprint(s3, bucket, keys):
    result = {}
    for key in keys:
        h = s3.head_object(Bucket=bucket, Key=key)
        result[key] = (h["ContentLength"], h["ETag"], h["LastModified"].isoformat())
    return result


def rebuild(s3, bucket, table, apply=False):
    if table not in TABLES:
        raise ValueError("outside repair scope")
    dest = f"bot/insurers/census/2026-12/data_c2/{table}.json"
    if not missing(s3, bucket, dest):
        return {"status": "already present"}
    rates = f"data/c2/rates/{table}.parquet"
    members = f"data/c2/membership/{table}.parquet"
    before = fingerprint(s3, bucket, [rates, members, MANIFEST])
    data = read(s3, bucket, MANIFEST, 32 << 20)
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    m, = [r for r in rows if r["table"].removesuffix(".parquet") == table and r["status"] == "processed"]
    n = count(s3, bucket, rates, before[rates][0])
    roster = pq.read_table(io.BytesIO(read(s3, bucket, members, 128 << 20)),
                           columns=["npi", "priced_rows"])
    prices = [int(x) for x in roster["priced_rows"].to_pylist()]
    if n <= 0 or n != int(m["rows"]) or n != sum(prices) or min(prices) < 0:
        raise ValueError("inconsistent counts")
    npis = len(set(roster["npi"].to_pylist()) - {None})
    now = datetime.now(ZoneInfo("America/Chicago")).isoformat(timespec="seconds")
    info = dict(source_file=table, network=m["network_label"], checked_on=now[:10],
                header={"last_updated_on": m["file_last_updated_on"]})
    item = regional(info, "c2", n, len(prices), prices.count(0), npis)
    item.update(insurer=m["insurer"], inventory_from="stored rates footer, membership and manifest",
                rebuilt_ct=now, source_objects=before, manifest_slot=m["slot"])
    if before != fingerprint(s3, bucket, before):
        raise ValueError("source changed during read")
    if apply:
        if not missing(s3, bucket, dest):
            return {"status": "already present"}
        body = json.dumps(item, sort_keys=True).encode()
        # Match fleet.create_only for B2. Fail closed on all errors except a confirmed
        # missing key. The manifest and both stored tables must also still match.
        endpoint = getattr(getattr(s3, "meta", None), "endpoint_url", "")
        if endpoint.rstrip("/").endswith(".backblazeb2.com"):
            time.sleep(3)
            if before != fingerprint(s3, bucket, before):
                raise ValueError("source changed before creation")
            if not missing(s3, bucket, dest):
                return {"status": "already present"}
            s3.put_object(Bucket=bucket, Key=dest, Body=body)
            time.sleep(3)
        else:
            s3.put_object(Bucket=bucket, Key=dest, Body=body, IfNoneMatch="*")
        if read(s3, bucket, dest, 1 << 20) != body:
            raise ValueError("readback failed")
    return {"status": "created and verified" if apply else "verified dry run", "record": item}


if __name__ == "__main__":
    from report_cards import B, s3c

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    client = s3c()
    for name in TABLES:
        print(name, rebuild(client, B, name, args.apply)["status"], flush=True)
