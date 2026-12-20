"""Build the provider list ("scope") for a state from the federal NPI registry (NPPES) monthly file.

Same columns as data/2026-09-29/dfw_npis_all.parquet, so 06f reads it the same way:
  npi, entity_type, name, credential, taxonomy_1, address, city, zip5, phone, deactivated
Keeps every NPI whose practice location is in the state. Streams the ~1 GB zip without unpacking it.

  python insurers/build_scope.py TX            -> R2 data/scope/tx_npis_all.parquet
  python insurers/build_scope.py TN,CO,OK,AL,MS,MO,GA s7   -> R2 data/scope/s7_npis_all.parquet
A list of states builds one combined list (one download of the registry file); the extra "state"
column says which state each provider practices in. 06f only reads the npi column.
"""
import csv
import io
import re
import sys
import zipfile
import tempfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pyarrow.compute as pc
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from npi_status import status
import store  # noqa: E402

INDEX = "https://download.cms.gov/nppes/NPI_Files.html"
COLS = dict(npi="NPI", entity_type="Entity Type Code", org="Provider Organization Name (Legal Business Name)",
            last="Provider Last Name (Legal Name)", first="Provider First Name", credential="Provider Credential Text",
            taxonomy_1="Healthcare Provider Taxonomy Code_1",
            address="Provider First Line Business Practice Location Address",
            city="Provider Business Practice Location Address City Name",
            state="Provider Business Practice Location Address State Name",
            zip="Provider Business Practice Location Address Postal Code",
            phone="Provider Business Practice Location Address Telephone Number",
            deactivated="NPI Deactivation Date", reactivated="NPI Reactivation Date")


def main():
    states = {x.strip().upper() for x in sys.argv[1].split(",") if x.strip()}
    label = sys.argv[2].lower() if len(sys.argv) > 2 and sys.argv[2].strip() else "_".join(sorted(states)).lower()
    st = ",".join(sorted(states))
    if not states:
        raise ValueError("No states requested")
    response = requests.get(INDEX, timeout=60)
    response.raise_for_status()
    names = re.findall(r"NPPES_Data_Dissemination_[A-Za-z]+_\d{4}_V2\.zip", response.text)
    if not names:
        # Search pagination cannot prove complete coverage, even after subdividing names.
        raise RuntimeError("Monthly NPPES download unavailable. No scope changed.")
    name = names[0]
    url = f"https://download.cms.gov/nppes/{name}"
    out = Path(f"{label}_npis_all.parquet")
    with tempfile.TemporaryDirectory(dir=".") as folder:
        zp = Path(folder) / "nppes.zip"
        with requests.get(url, stream=True, timeout=600) as r:
            r.raise_for_status()
            with zp.open("wb") as f:
                for chunk in r.iter_content(16 << 20):
                    f.write(chunk)
        seen, kept = build_monthly(zp, states, out)
    s3, b = store.r2()
    key = f"data/scope/{out.name}"
    s3.upload_file(str(out), b, key)
    s3.put_object(Bucket=b, Key=key + ".source.txt", Body=f"{url}\n{seen} NPIs read, {kept} in {st}\n".encode())
    print(f"done: {kept:,} {st} providers of {seen:,} -> R2 {key} (from {name})")


FIELDS = ("npi", "entity_type", "name", "credential", "taxonomy_1", "address",
          "city", "zip5", "phone", "deactivated", "state", "reactivated", "npi_status")


def build_monthly(archive, states, out):
    """Build locally, verifying the complete file before replacing any output."""
    states = {s.strip().upper() for s in states if s.strip()}
    if not states:
        raise ValueError("No states requested")
    out = Path(out)
    schema = pa.schema([(key, pa.string()) for key in FIELDS])
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        candidate = Path(folder) / "candidate.parquet"
        with zipfile.ZipFile(archive) as z:
            files = [n for n in z.namelist() if re.fullmatch(r"npidata_pfile_\d+-\d+\.csv", n)]
            if len(files) != 1:
                raise ValueError("Expected one monthly provider file")
            with z.open(files[0]) as fb, pq.ParquetWriter(candidate, schema, compression="zstd") as writer:
                seen, kept = _stream(fb, states, writer, schema)
        check = pq.read_table(candidate, columns=["npi", "state"])
        if set(check["state"].unique().to_pylist()) != states:
            raise ValueError("Requested state missing from monthly file")
        if len(check) != kept or pc.count_distinct(check["npi"]).as_py() != kept:
            raise ValueError("Provider count mismatch or duplicate NPI")
        candidate.replace(out)
    return seen, kept


def _stream(fb, states, writer, schema):
    rows = {k: [] for k in FIELDS}
    seen = kept = 0
    with io.TextIOWrapper(fb, encoding="utf-8-sig", errors="replace", newline="") as text:
        rd = csv.reader(text, strict=True)
        hdr = next(rd)
        ix = {k: hdr.index(v) for k, v in COLS.items()}
        for row in rd:
            if len(row) != len(hdr):
                raise ValueError("Malformed monthly provider row")
            seen += 1
            pst = row[ix["state"]].strip().upper()
            if pst not in states:
                continue
            if not row[ix["npi"]].strip():
                raise ValueError("Provider identifier missing")
            kept += 1
            org = row[ix["org"]].strip()
            rows["npi"].append(row[ix["npi"]])
            rows["entity_type"].append(row[ix["entity_type"]])
            rows["name"].append(org or f"{row[ix['first']].strip()} {row[ix['last']].strip()}".strip())
            rows["credential"].append(row[ix["credential"]].replace(".", "").strip() or None)
            rows["taxonomy_1"].append(row[ix["taxonomy_1"]] or None)
            rows["address"].append(row[ix["address"]])
            rows["city"].append(row[ix["city"]])
            rows["zip5"].append(row[ix["zip"]][:5])
            rows["phone"].append(row[ix["phone"]] or None)
            rows["deactivated"].append(row[ix["deactivated"]] or None)
            rows["reactivated"].append(row[ix["reactivated"]] or None)
            rows["npi_status"].append(status(rows["deactivated"][-1], rows["reactivated"][-1]))
            rows["state"].append(pst)
            if kept % 65536 == 0:
                writer.write_table(pa.table(rows, schema=schema))
                rows = {k: [] for k in FIELDS}
        if rows["npi"]:
            writer.write_table(pa.table(rows, schema=schema))
    return seen, kept


if __name__ == "__main__":
    main()
