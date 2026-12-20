"""Normalize individual registry responses. Enumerate scopes only from monthly files.

The old name-prefix search could drop punctuation, short names and failed pages.
For an offline build use python insurers/npi_api.py MT out.parquet nppes.zip.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from npi_status import status


def _row(r, st):
    b = r.get("basic", {})
    loc = next((a for a in r.get("addresses", []) if a.get("address_purpose") == "LOCATION"), {})
    tax = next((t for t in r.get("taxonomies", []) if t.get("primary")), (r.get("taxonomies") or [{}])[0])
    if r.get("enumeration_type") == "NPI-2":
        name = b.get("organization_name", "")
    else:
        name = f"{b.get('first_name', '')} {b.get('last_name', '')}".strip()
    return dict(npi=str(r["number"]), entity_type="2" if r.get("enumeration_type") == "NPI-2" else "1", name=name,
                credential=(b.get("credential") or "").replace(".", "").strip() or None, taxonomy_1=tax.get("code") or None,
                address=loc.get("address_1", ""), city=loc.get("city", ""), zip5=(loc.get("postal_code") or "")[:5],
                phone=loc.get("telephone_number") or None, deactivated=b.get("deactivation_date") or None,
                reactivated=b.get("reactivation_date") or None, npi_status=status(observed=b.get("status") or "review"),
                state=(loc.get("state") or st).upper())


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("A monthly archive is required: npi_api.py STATES OUTPUT NPPES_ZIP")
    from build_scope import build_monthly
    print(build_monthly(sys.argv[3], sys.argv[1].split(","), sys.argv[2]))
