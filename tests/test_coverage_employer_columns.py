"""The coverage checklist says, per company, whether its employers are listed (Dec 14, 2026).

Price files and the employer list are separate steps. On Oct 16 the employer list was built for five insurers; the
checklist went on saying "reading" for dozens more, and nothing showed that their employers were never pulled out.
"""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import catalog  # noqa: E402
import coverage  # noqa: E402
import employers  # noqa: E402


def test_every_catalog_insurer_is_named_in_the_checklist():
    # Add an insurer to the catalog or the join and this fails until the checklist knows its company name.
    assert set(catalog.INSURERS) == set(employers.INSURERS) == set(coverage.EMPLOYER_PARENT)


def test_company_names_are_the_ones_on_the_federal_list():
    parents = {r["parent_group"] for r in csv.DictReader(open(ROOT / "insurers" / "mlr" / "parents.csv"))}
    assert set(coverage.EMPLOYER_PARENT.values()) <= parents


def test_reading_prices_is_not_the_same_as_listing_employers():
    listed = coverage.employer_listed()
    assert coverage.steps("UnitedHealth Group", "reading", listed) == dict(
        index_found="yes", prices_read="yes", employers_listed="yes")
    assert coverage.steps("Kaiser Permanente", "reading", listed) == dict(
        index_found="yes", prices_read="yes", employers_listed="no")
    assert coverage.steps("Some Plan", "not searched", listed) == dict(
        index_found="no", prices_read="no", employers_listed="no")


def test_the_gap_is_files_known_but_employers_not_listed_biggest_first():
    rows = [dict(company="A", members=5, index_found="yes", employers_listed="no"),
            dict(company="B", members=9, index_found="yes", employers_listed="no"),
            dict(company="C", members=99, index_found="yes", employers_listed="yes"),
            dict(company="D", members=50, index_found="no", employers_listed="no")]
    assert [c["company"] for c in coverage.employer_gap(rows)] == ["B", "A"]
