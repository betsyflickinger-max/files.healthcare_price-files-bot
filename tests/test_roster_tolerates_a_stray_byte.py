"""Dec 16, 2026: Kaiser Southern California's price file failed three times because one provider business name held a
single Latin-1 letter in an otherwise UTF-8 file. The roster is now read through TolerantText: the stray byte becomes
the letter it stands for, it is counted and printed, and valid UTF-8 passes through byte for byte. The four Kaiser
entries on the c3 list follow Kaiser's monthly address, and Kaiser Colorado is on the s7 list."""
import csv
import importlib.util
import io
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "x")
sys.path.insert(0, str(ROOT / "insurers" / "pipeline"))
spec = importlib.util.spec_from_file_location("s6_stray", ROOT / "insurers" / "pipeline" / "06_filter_payer_file.py")
s6 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s6)

FILE = (b'{"reporting_entity_name":"Kaiser","provider_references":['
        b'{"provider_group_id":1,"provider_groups":[{"npi":[1234567890],"tin":{"type":"ein","value":"11","business_name":"ANDREA MARISOL BAY\xd3N DBA MAR Y SOL WELLNESS LLC"}}]},'
        + '{"provider_group_id":2,"provider_groups":[{"npi":[1999999999],"tin":{"type":"ein","value":"22","business_name":"Clínica Ñandú"}}]}'.encode("utf-8")
        + b'],"in_network":[]}')


def test_one_stray_byte_no_longer_fails_the_roster_and_is_counted(capsys):
    items = list(s6.roster_items(io.BytesIO(FILE)))
    names = [i["provider_groups"][0]["tin"]["business_name"] for i in items]
    assert names == ["ANDREA MARISOL BAYÓN DBA MAR Y SOL WELLNESS LLC", "Clínica Ñandú"], "the stray byte is read as its letter; valid text is untouched"
    assert [i["provider_group_id"] for i in items] == [1, 2]
    assert "1 byte(s) were not valid UTF-8" in capsys.readouterr().out


def test_the_plain_reader_still_refuses_that_file_so_this_test_pins_the_fix():
    import ijson
    with pytest.raises(ijson.common.IncompleteJSONError, match="UTF8"):
        list(s6._roster_items(io.BytesIO(FILE)))


def test_valid_text_passes_through_byte_for_byte_and_nothing_is_reported(capsys):
    body = ('{"k":"' + "é€😀Ñ" * 70000 + '"}').encode("utf-8")      # multi-byte letters across many read chunks
    t = s6.TolerantText(io.BytesIO(body))
    out = b"".join(iter(lambda: t.read(65536), b""))
    assert out == body and t.stray == 0
    clean = FILE.replace(b"\xd3", "Ó".encode("utf-8"))
    assert len(list(s6.roster_items(io.BytesIO(clean)))) == 2 and "not valid UTF-8" not in capsys.readouterr().out


def rows(name):
    with open(ROOT / "insurers" / name, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if "kaiser" in r["insurer"].lower()]


def test_kaiser_entries_follow_the_monthly_address():
    c3 = rows("networks_c3.csv")
    assert len(c3) == 4
    for r in c3:
        assert "{date}" in r["url_template"] and r["url_template"].replace("{date}", "2026-10-01") == r["current_url"], r["slot"]
        assert r["slot"].endswith("in-network-rates"), "the slot name is unchanged, so the record of earlier reads stays attached"
    co = [r for r in rows("networks_s7.csv") if "Colorado" in r["network_label"]]
    assert len(co) == 1 and co[0]["url_template"].endswith("/co/{date}_KFHP_CO-COMMERCIAL_in-network-rates.zip") and co[0]["enabled"] == "yes"
