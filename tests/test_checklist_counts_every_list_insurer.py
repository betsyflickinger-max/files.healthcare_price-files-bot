"""Dec 16, 2026: the coverage checklist said 35 of 173 insurers were read while the bot's own records showed Blue Cross
Blue Shield of Michigan, Regence, Premera, Horizon, SelectHealth, UPMC and others being read. A pick-list insurer with no
name pattern in find_insurers.ALIASES was left out of the comparison. Now every list insurer is compared, by its pattern
when it has one and by name when it does not."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import coverage  # noqa: E402
import find_insurers as fi  # noqa: E402


def test_every_list_insurer_is_compared_not_only_those_with_a_pattern():
    with_pattern = {n for _, n in fi.known_networks()}
    every = {n for _, n in fi.known_networks(every=True)}
    assert with_pattern <= every and with_pattern <= set(fi.ALIASES)
    assert every - set(fi.ALIASES), "the lists hold insurers with no pattern; they must not be dropped"
    names = {n for _, n, _ in coverage.read_list()[0]}
    assert "Blue Cross Blue Shield of Michigan" in names and "Premera Blue Cross" in names


def test_same_company_under_its_legal_or_brand_name():
    same = [("Blue Cross Blue Shield of Michigan", "Blue Cross Blue Shield of Michigan Mutual Insurance Company"),
            ("Wellmark Blue Cross and Blue Shield", "Wellmark, Inc."),
            ("SelectHealth", "SelectHealth, Inc."),
            ("Medica", "Medica Insurance Company"),
            ("Health Alliance Plan", "Health Alliance Plan of Michigan"),
            ("Security Health Plan", "Security Health Plan of Wisconsin, Inc.")]
    for a, b in same:
        assert coverage.name_alike(a, [b]), (a, b)


def test_different_companies_stay_apart():
    apart = [("Blue Cross and Blue Shield of Kansas", "Blue Cross and Blue Shield of Kansas City"),
             ("Health Alliance Plan", "Health Alliance Midwest, Inc."),
             ("Blue Cross of Idaho", "Regence BlueShield of Idaho, Inc."),
             ("Medica", "Medical Mutual of Ohio")]
    for a, b in apart:
        assert not coverage.name_alike(a, [b]), (a, b)
    assert not coverage.name_alike("Health Plan", ["Any Company"])   # nothing left of the name: never a match
