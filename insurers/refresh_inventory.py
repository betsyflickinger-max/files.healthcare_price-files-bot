"""Generate both reports from the same complete inventory snapshot."""
import csv
import json
from collections import Counter

import census_report as report
import report_cards as cards
from area_inventory import view


def main():
    if report.MONTH != cards.MONTH:
        raise ValueError("report month mismatch")
    data = report.load(keyed=True)
    if not data:
        raise ValueError("empty census")
    report.main(data)
    out = cards.main(data, publish=False)
    if {r["scope"] for r in out} != set(cards.SCOPES):
        raise ValueError("missing scope")
    counts = Counter(view(d, d["scope"]) for d in data.values())
    expected = sum(d["rows"] for d in data.values() if view(d, d["scope"]) in ("regional", "regional_totals"))
    with (report.OUT / f"{report.MONTH}.csv").open() as f:
        rows = list(csv.DictReader(f))
    if len(rows) != len(data) or Counter(r["inventory_scope"] for r in rows) != counts:
        raise ValueError("inventory count mismatch")
    for r in rows:
        if r["inventory_scope"] in ("shared_only", "unverified") and r["rows"] != "":
            raise ValueError("unverified count in regional data")
        if r["inventory_scope"] != "regional" and any(r[k] for k in ("npis", "billing_codes", "percent_of_charges_rows")):
            raise ValueError("unmeasured details")
    if sum(int(r["rows"] or 0) for r in rows) != expected:
        raise ValueError("regional total mismatch")
    if report.MONTH == "2026-12":
        for network in ["UnitedHealthcare Choice Plus", "Cigna Open Access Plus"]:
            if not any(r["scope"] == "data_c2" and r["network"] == network and int(r["rows"] or 0) > 0 for r in rows):
                raise ValueError("missing December C2 record")
    print("Verified", len(rows), counts, "regional rows", expected, "cards", len(out), flush=True)
    client = cards.s3c()
    body = json.dumps({"month": cards.MONTH, "built": cards.TODAY.isoformat(), "cards": out}, indent=1).encode()
    key = "site/watch/insurer_report_cards.json"
    client.put_object(Bucket=cards.B, Key=key, Body=body)
    if client.get_object(Bucket=cards.B, Key=key)["Body"].read() != body:
        raise ValueError("card readback failed")
    print("Card readback verified", flush=True)


if __name__ == "__main__":
    main()
