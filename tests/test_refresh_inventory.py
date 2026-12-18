"""Exercise the paired report path with a small in-memory object store."""
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'insurers'))
import refresh_inventory as refresh


@pytest.mark.parametrize("fault", ["", "missing manifest", "bad readback"])
def test_checked_refresh(tmp_path, monkeypatch, fault):
    class Store:
        reads = 0
        saved = None

        def get_paginator(self, name):
            return self

        def paginate(self, **opts):
            assert opts["Prefix"] == "bot/insurers/census/2026-11/"
            return [{"Contents": [{"Key": opts["Prefix"]+"data_tx/example.json"}]}]

        def get_object(self, Key, **opts):
            if Key.endswith("manifest.csv"):
                if fault == "missing manifest":
                    raise RuntimeError("missing manifest")
                data = b"slot,insurer,table,status\n1,Example,example,processed\n"
            elif Key.endswith("/example.json"):
                self.reads += 1
                data = json.dumps(dict(source_file="example", rows=42, shared_read={"areas":["tx","dfw"]})).encode()
            else:
                data = b"unmatched" if fault == "bad readback" else self.saved
            return {"Body": io.BytesIO(data)}

        def put_object(self, Key, Body, **opts):
            assert Key == "site/watch/insurer_report_cards.json"
            self.saved = Body

    s = Store()
    r, c = refresh.report, refresh.cards
    monkeypatch.setattr(r.boto3, "client", lambda *a, **kw: s)
    for mod in (r,c):
        monkeypatch.setattr(mod, "MONTH", "2026-11")
        monkeypatch.setattr(mod, "OUT", tmp_path/mod.__name__)
    monkeypatch.setattr(c, "SCOPES", {"tx": ("bot/insurers/tx/", "data_tx")})
    monkeypatch.setattr(c, "HERE", tmp_path)
    (tmp_path/"networks.csv").write_text("slot,enabled\n1,yes\n")
    if fault:
        with pytest.raises((RuntimeError, ValueError)):
            refresh.main()
        if fault == "missing manifest":
            assert s.saved is None
    else:
        refresh.main()
        card, = json.loads(s.saved)["cards"]
        assert card["price_rows"] is None and card["files_withheld"] == 1
    assert s.reads == 1
