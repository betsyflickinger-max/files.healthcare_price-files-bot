"""Dec 16, 2026: rows marked "error" are searched again on their own (--retry-errors), and only those rows."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
import find_insurers as fi  # noqa: E402

ROWS = [
    dict(state="AL", issuer="CREDENCE", issuer_id="", source="Form 5500 administrator", result="error"),
    dict(state="WI", issuer="NAVITUS", issuer_id="", source="Form 5500 administrator", result="not found"),
    dict(state="VT", issuer="Blue Cross Blue Shield of Vermont", issuer_id="13627",
         source="state marketplace (Claude's list)", result="error"),
    dict(state="TX", issuer="Some Health Plan", issuer_id="1", source="MLR filing", result="error"),
    dict(state="TX", issuer="Found Co", issuer_id="2", source="CMS marketplace file", result="found toc"),
]


def test_only_error_rows_and_only_this_kind_of_insurer():
    admins = fi.error_targets(ROWS, "admins")
    assert [(t["state"], t["issuer"]) for t in admins] == [("AL", "CREDENCE")]
    assert admins[0]["_kind"] == "admin"            # administrators keep their own search wording
    market = fi.error_targets(ROWS, "marketplace")
    assert [(t["issuer"], t["issuer_id"]) for t in market] == [("Blue Cross Blue Shield of Vermont", "13627")]
    assert "_kind" not in market[0]
    assert [t["issuer"] for t in fi.error_targets(ROWS, "mlr")] == ["Some Health Plan"]


def test_states_filter_applies():
    assert fi.error_targets(ROWS, "admins", {"WI"}) == []
    assert len(fi.error_targets(ROWS, "admins", {"AL"})) == 1


def test_the_workflow_passes_the_switch_through():
    y = (ROOT / ".github" / "workflows" / "insurer-search.yml").read_text(encoding="utf-8")
    assert "retry_errors:" in y and "inputs.retry_errors && '--retry-errors'" in y
