"""Turn the stored national provider files into query-ready tables (Dec 17, 2026).

Betsy, Dec 17, 2026: "i want all bullet points completed", including "the big files are stored, not processed".
directory/save_national_files.py saves the CMS National Provider Directory (NPD) and the NPPES monthly file as CMS
serves them. This reads them back from storage, a record at a time, and writes one parquet table per kind of record.
Nothing in raw/ is changed.

Reads   raw/directories/npd/<release>/<NN-Kind>.ndjson.zst      (newest release, unless --release is given)
        raw/directories/nppes/NPPES_Data_Dissemination_*.zip   (newest by name)
Writes  data/directories/npd/<release>/<table>.parquet
            organization, location, endpoint, healthcare_service, insurance_plan, practitioner,
            practitioner_role, organization_affiliation
        data/directories/nppes/<month>/providers.parquet       one row per NPI: name, type, practice address, primary taxonomy
        data/directories/nppes/<month>/practice_locations.parquet, endpoints.parquet   the two side files, as given
        data/directories/<npd|nppes>/<...>/summary.json        rows written per table and when

Run:  python directory/build_directory_tables.py [npd] [nppes] [--release YYYY-MM-DD] [--limit N]
      --limit N stops each table after N records (a quick trial). Counts only are printed; no rows ever are,
      because the logs of this repository are public.
"""

import csv
import datetime
import io
import json
import os
import re
import sys
import tempfile
import zipfile

import boto3
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq
import zstandard
from boto3.s3.transfer import TransferConfig

BATCH = 100_000
CFG = TransferConfig(multipart_chunksize=64 * 1024 * 1024, max_concurrency=4)


def client():
    E = os.environ
    s3 = boto3.client(
        "s3",
        endpoint_url=(
            E.get("STORAGE_ENDPOINT")
            or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
        ),
        aws_access_key_id=E["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=E["R2_SECRET_ACCESS_KEY"],
        region_name=(E.get("STORAGE_REGION") or "auto"),
    )
    return s3, E["R2_BUCKET"]


def keys(s3, bucket, prefix):
    out, token = [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        r = s3.list_objects_v2(**kw)
        out += [o["Key"] for o in r.get("Contents", [])]
        token = r.get("NextContinuationToken")
        if not token:
            return out


# ---------- small helpers for FHIR records ----------


def ref(x):
    r = (x or {}).get("reference") or ""
    return r.split("/", 1)[1] if "/" in r else (r or None)


def refs(xs):
    return "|".join(filter(None, (ref(x) for x in (xs or [])))) or None


def ext_refs(d, name):
    return (
        "|".join(
            filter(
                None,
                (
                    ref(e.get("valueReference"))
                    for e in d.get("extension") or []
                    if e.get("url", "").endswith(name)
                ),
            )
        )
        or None
    )


def ext_bool(d, name):
    for e in d.get("extension") or []:
        if e.get("url", "").endswith(name):
            return e.get("valueBoolean")
    return None


def ext_code(d, name):
    for e in d.get("extension") or []:
        if e.get("url", "").endswith(name):
            for c in (e.get("valueCodeableConcept") or {}).get("coding") or []:
                return c.get("code")
    return None


def codes(concepts):
    out = []
    for c in concepts or []:
        for k in c.get("coding") or []:
            if k.get("code"):
                out.append(k["code"])
    return "|".join(dict.fromkeys(out)) or None


def phone(d):
    for t in d.get("telecom") or []:
        if t.get("system") == "phone":
            return t.get("value")
    return None


def address(a):
    if isinstance(a, list):
        a = next((x for x in a if x.get("type") == "physical"), a[0] if a else None)
    a = a or {}
    return {
        "address_line": " ".join(a.get("line") or []) or None,
        "city": a.get("city"),
        "state": a.get("state"),
        "zip": a.get("postalCode"),
    }


def ident(d, part):
    for i in d.get("identifier") or []:
        if part in (i.get("system") or ""):
            return i.get("value")
    return None


S, B, F = pa.string(), pa.bool_(), pa.float64()
ADDR = [("address_line", S), ("city", S), ("state", S), ("zip", S)]

TABLES = {
    "01-Organization": (
        "organization",
        [
            ("id", S),
            ("npi", S),
            ("name", S),
            ("type_codes", S),
            ("active", B),
            ("verification", S),
            ("phone", S),
        ]
        + ADDR
        + [("part_of", S), ("endpoint_ids", S), ("pseudo_ein", S)],
        lambda d: {
            "id": d["id"],
            "npi": ident(d, "npi"),
            "name": d.get("name"),
            "type_codes": codes(d.get("type")),
            "active": d.get("active"),
            "verification": ext_code(d, "verification-status"),
            "phone": phone(d),
            **address(d.get("address")),
            "part_of": ref(d.get("partOf")),
            "endpoint_ids": refs(d.get("endpoint")),
            "pseudo_ein": ident(d, "pseudo-ein"),
        },
    ),
    "02-Location": (
        "location",
        [("id", S), ("name", S), ("status", S)]
        + ADDR
        + [("lat", F), ("lon", F), ("managing_org", S), ("phone", S)],
        lambda d: {
            "id": d["id"],
            "name": d.get("name"),
            "status": d.get("status"),
            **address(d.get("address")),
            "lat": (d.get("position") or {}).get("latitude"),
            "lon": (d.get("position") or {}).get("longitude"),
            "managing_org": ref(d.get("managingOrganization")),
            "phone": phone(d),
        },
    ),
    "03-Endpoint": (
        "endpoint",
        [
            ("id", S),
            ("connection_type", S),
            ("name", S),
            ("address", S),
            ("status", S),
            ("managing_org", S),
        ],
        lambda d: {
            "id": d["id"],
            "connection_type": (d.get("connectionType") or {}).get("code"),
            "name": d.get("name"),
            "address": d.get("address"),
            "status": d.get("status"),
            "managing_org": ref(d.get("managingOrganization")),
        },
    ),
    "04-HealthcareService": (
        "healthcare_service",
        [
            ("id", S),
            ("name", S),
            ("provided_by", S),
            ("location_ids", S),
            ("network_ids", S),
            ("category_codes", S),
            ("specialty_codes", S),
            ("active", B),
        ],
        lambda d: {
            "id": d["id"],
            "name": d.get("name"),
            "provided_by": ref(d.get("providedBy")),
            "location_ids": refs(d.get("location")),
            "network_ids": ext_refs(d, "network-reference"),
            "category_codes": codes(d.get("category")),
            "specialty_codes": codes(d.get("specialty")),
            "active": d.get("active"),
        },
    ),
    "05-InsurancePlan": (
        "insurance_plan",
        [
            ("id", S),
            ("plan_id", S),
            ("name", S),
            ("type", S),
            ("status", S),
            ("owned_by", S),
            ("administered_by", S),
            ("network_ids", S),
            ("endpoint_ids", S),
            ("period_start", S),
            ("period_end", S),
        ],
        lambda d: {
            "id": d["id"],
            "plan_id": ident(d, "cms_contract_id"),
            "name": d.get("name"),
            "type": ((d.get("type") or [{}])[0]).get("text"),
            "status": d.get("status"),
            "owned_by": ref(d.get("ownedBy")),
            "administered_by": ref(d.get("administeredBy")),
            "network_ids": refs(d.get("network")),
            "endpoint_ids": refs(d.get("endpoint")),
            "period_start": (d.get("period") or {}).get("start"),
            "period_end": (d.get("period") or {}).get("end"),
        },
    ),
    "06-Practitioner": (
        "practitioner",
        [
            ("npi", S),
            ("family_name", S),
            ("given_name", S),
            ("gender", S),
            ("taxonomy_code", S),
            ("taxonomy", S),
            ("other_taxonomy_codes", S),
            ("phone", S),
        ]
        + ADDR
        + [
            ("identity_verified", B),
            ("medicare_enrolled", B),
            ("in_exclusion_list", B),
            ("active", B),
        ],
        lambda d: practitioner(d),
    ),
    "07-PractitionerRole": (
        "practitioner_role",
        [
            ("id", S),
            ("practitioner_npi", S),
            ("organization_id", S),
            ("location_ids", S),
            ("network_ids", S),
            ("role_codes", S),
            ("specialty_codes", S),
            ("healthcare_service_ids", S),
            ("endpoint_ids", S),
            ("active", B),
        ],
        lambda d: {
            "id": d["id"],
            "practitioner_npi": ref(d.get("practitioner")),
            "organization_id": ref(d.get("organization")),
            "location_ids": refs(d.get("location")),
            "network_ids": ext_refs(d, "network-reference"),
            "role_codes": codes(d.get("code")),
            "specialty_codes": codes(d.get("specialty")),
            "healthcare_service_ids": refs(d.get("healthcareService")),
            "endpoint_ids": refs(d.get("endpoint")),
            "active": d.get("active"),
        },
    ),
    "08-OrganizationAffiliation": (
        "organization_affiliation",
        [
            ("id", S),
            ("organization_id", S),
            ("participating_org_id", S),
            ("role_codes", S),
            ("network_ids", S),
            ("location_ids", S),
            ("specialty_codes", S),
            ("active", B),
        ],
        lambda d: {
            "id": d["id"],
            "organization_id": ref(d.get("organization")),
            "participating_org_id": ref(d.get("participatingOrganization")),
            "role_codes": codes(d.get("code")),
            "network_ids": refs(d.get("network")),
            "location_ids": refs(d.get("location")),
            "specialty_codes": codes(d.get("specialty")),
            "active": d.get("active"),
        },
    ),
}


def practitioner(d):
    name = next(
        (n for n in d.get("name") or [] if n.get("use") == "official"),
        (d.get("name") or [{}])[0],
    )
    quals = [
        c
        for q in d.get("qualification") or []
        for c in ((q.get("code") or {}).get("coding") or [])
    ]
    first = quals[0] if quals else {}
    return {
        "npi": ident(d, "npi") or d["id"],
        "family_name": name.get("family"),
        "given_name": " ".join(name.get("given") or []) or None,
        "gender": d.get("gender"),
        "taxonomy_code": first.get("code"),
        "taxonomy": first.get("display"),
        "other_taxonomy_codes": "|".join(
            dict.fromkeys(c.get("code") for c in quals[1:] if c.get("code"))
        )
        or None,
        "phone": phone(d),
        **address(d.get("address")),
        "identity_verified": ext_bool(d, "cms-identity-verified"),
        "medicare_enrolled": ext_bool(d, "cms_medicare_enrollment"),
        "in_exclusion_list": ext_bool(d, "hhs-in-exclusion-list"),
        "active": d.get("active"),
    }


def new_temp():
    with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as tmp:
        return tmp.name


def upload(s3, bucket, path, key):
    s3.upload_file(path, bucket, key, Config=CFG)
    return s3.head_object(Bucket=bucket, Key=key)["ContentLength"]


def build_npd(s3, bucket, release, limit):
    have = [
        k for k in keys(s3, bucket, "raw/directories/npd/") if k.endswith(".ndjson.zst")
    ]
    releases = sorted({k.split("/")[3] for k in have})
    if not releases:
        raise SystemExit(
            "No NPD files in raw/directories/npd/. Run 'Save national provider files' first."
        )
    release = release or releases[-1]
    summary = {
        "release": release,
        "built": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "tables": {},
    }
    for kind, (table, cols, fn) in TABLES.items():
        key = f"raw/directories/npd/{release}/{kind}.ndjson.zst"
        if key not in have:
            raise SystemExit(f"Missing {key}; the release in storage is incomplete.")
        schema = pa.schema(cols)
        body = s3.get_object(Bucket=bucket, Key=key)["Body"]
        text = io.TextIOWrapper(
            zstandard.ZstdDecompressor().stream_reader(body, read_across_frames=True),
            encoding="utf-8",
        )
        n = bad = 0
        with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as tmp:
            path = tmp.name
        writer = pq.ParquetWriter(path, schema, compression="zstd")
        rows = []
        for line in text:
            if not line.strip():
                continue
            try:
                rows.append(fn(json.loads(line)))
            except (ValueError, KeyError, TypeError, IndexError):
                bad += 1
                continue
            n += 1
            if len(rows) >= BATCH:
                writer.write_table(pa.Table.from_pylist(rows, schema=schema))
                rows = []
            if limit and n >= limit:
                break
        if rows:
            writer.write_table(pa.Table.from_pylist(rows, schema=schema))
        writer.close()
        if bad > max(10, n // 1000):
            raise SystemExit(
                f"{kind}: {bad} of {n + bad} records could not be read; stopping before saving a partial table."
            )
        out = f"data/directories/npd/{release}/{table}.parquet"
        size = upload(s3, bucket, path, out)
        os.remove(path)
        summary["tables"][table] = {
            "rows": n,
            "unreadable": bad,
            "bytes": size,
            "key": out,
        }
        print(
            f"npd  {table:26s} {n:>12,} rows  {bad:>6} unreadable  {size / 1e6:9.1f} MB  {out}",
            flush=True,
        )
    s3.put_object(
        Bucket=bucket,
        Key=f"data/directories/npd/{release}/summary.json",
        Body=json.dumps(summary, indent=1).encode(),
    )


NPPES_COLS = {
    "NPI": "npi",
    "Entity Type Code": "entity_type",
    "Provider Organization Name (Legal Business Name)": "organization_name",
    "Provider Other Organization Name": "other_organization_name",
    "Provider Last Name (Legal Name)": "last_name",
    "Provider First Name": "first_name",
    "Provider Credential Text": "credential",
    "Provider First Line Business Practice Location Address": "address_line",
    "Provider Business Practice Location Address City Name": "city",
    "Provider Business Practice Location Address State Name": "state",
    "Provider Business Practice Location Address Postal Code": "zip",
    "Provider Business Practice Location Address Telephone Number": "phone",
    "Provider Enumeration Date": "enumeration_date",
    "Last Update Date": "last_update_date",
    "NPI Deactivation Date": "deactivation_date",
    "NPI Reactivation Date": "reactivation_date",
}
TAX = [
    (
        f"Healthcare Provider Taxonomy Code_{i}",
        f"Healthcare Provider Primary Taxonomy Switch_{i}",
    )
    for i in range(1, 16)
]


def build_nppes(s3, bucket, limit):
    zips = sorted(
        k for k in keys(s3, bucket, "raw/directories/nppes/") if k.endswith(".zip")
    )
    if not zips:
        raise SystemExit(
            "No NPPES zip in raw/directories/nppes/. Run 'Save national provider files' first."
        )
    key = zips[-1]
    m = re.search(r"Dissemination_([A-Za-z]+)_(\d{4})", key)
    months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
    month = f"{m.group(2)}-{months.index(m.group(1).lower()) + 1:02d}" if m and m.group(1).lower() in months else "unknown"
    local = os.path.join(tempfile.gettempdir(), os.path.basename(key))
    s3.download_file(bucket, key, local, Config=CFG)
    summary = {
        "source": key,
        "month": month,
        "built": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "tables": {},
    }
    z = zipfile.ZipFile(local)
    members = {i.filename: i for i in z.infolist()}

    def member(prefix):
        hits = [
            n
            for n in members
            if n.lower().startswith(prefix)
            and n.lower().endswith(".csv")
            and "fileheader" not in n.lower()
        ]
        if len(hits) != 1:
            raise SystemExit(f"Expected one {prefix}*.csv in {key}, found {hits}.")
        return hits[0]

    def save(path, table, n):
        out = f"data/directories/nppes/{month}/{table}.parquet"
        size = upload(s3, bucket, path, out)
        os.remove(path)
        summary["tables"][table] = {"rows": n, "bytes": size, "key": out}
        print(
            f"nppes {table:25s} {n:>12,} rows  {size / 1e6:9.1f} MB  {out}", flush=True
        )

    # main file: chosen columns, plus the primary taxonomy worked out from the 15 code/switch pairs
    name = member("npidata_pfile")
    with z.open(name) as f:
        cols = next(csv.reader([f.readline().decode("utf-8-sig")]))
    wanted = list(NPPES_COLS) + [c for pair in TAX for c in pair]
    missing = [c for c in wanted if c not in cols]
    if missing:
        raise SystemExit(f"NPPES columns not found: {missing}. CMS changed the layout.")
    opts = pacsv.ConvertOptions(
        include_columns=wanted,
        column_types={c: pa.string() for c in wanted},
        strings_can_be_null=True,
    )
    schema = pa.schema(
        [(v, pa.string()) for v in NPPES_COLS.values()]
        + [("primary_taxonomy_code", pa.string()), ("taxonomy_codes", pa.string())]
    )
    path = new_temp()
    writer = pq.ParquetWriter(path, schema, compression="zstd")
    n = 0
    with z.open(name) as f:
        reader = pacsv.open_csv(
            f, read_options=pacsv.ReadOptions(block_size=64 << 20), convert_options=opts
        )
        for batch in reader:
            d = batch.to_pydict()
            size = len(d["NPI"])
            prim, alls = [], []
            for i in range(size):
                codes_i = [d[c][i] for c, _ in TAX if d[c][i]]
                p = next(
                    (d[c][i] for c, s in TAX if d[s][i] == "Y" and d[c][i]),
                    codes_i[0] if codes_i else None,
                )
                prim.append(p)
                alls.append("|".join(codes_i) or None)
            out = {v: d[k] for k, v in NPPES_COLS.items()}
            out["primary_taxonomy_code"], out["taxonomy_codes"] = prim, alls
            writer.write_table(pa.Table.from_pydict(out, schema=schema))
            n += size
            if limit and n >= limit:
                break
    writer.close()
    save(path, "providers", n)

    # side files, every column kept as text
    for prefix, table in (
        ("pl_pfile", "practice_locations"),
        ("endpoint_pfile", "endpoints"),
    ):
        name = member(prefix)
        path = new_temp()
        writer, n = None, 0
        with z.open(name) as f:
            header = next(csv.reader([f.readline().decode("utf-8-sig")]))
        with z.open(name) as f:
            reader = pacsv.open_csv(
                f,
                convert_options=pacsv.ConvertOptions(
                    strings_can_be_null=True, column_types={c: pa.string() for c in header}
                ),
                read_options=pacsv.ReadOptions(block_size=32 << 20),
            )
            for batch in reader:
                t = pa.Table.from_batches([batch]).cast(
                    pa.schema([(c, pa.string()) for c in batch.schema.names])
                )
                writer = writer or pq.ParquetWriter(path, t.schema, compression="zstd")
                writer.write_table(t)
                n += t.num_rows
                if limit and n >= limit:
                    break
        writer.close()
        save(path, table, n)
    os.remove(local)
    s3.put_object(
        Bucket=bucket,
        Key=f"data/directories/nppes/{month}/summary.json",
        Body=json.dumps(summary, indent=1).encode(),
    )


def main():
    args = sys.argv[1:]
    release = args[args.index("--release") + 1] if "--release" in args else None
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 0
    which = [a for a in args if a in ("npd", "nppes")] or ["npd", "nppes"]
    s3, bucket = client()
    if "npd" in which:
        build_npd(s3, bucket, release, limit)
    if "nppes" in which:
        build_nppes(s3, bucket, limit)
    print("done")


if __name__ == "__main__":
    main()
