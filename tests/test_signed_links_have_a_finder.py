"""A signed link stops working on its Expires date, so a list row that holds one must say where to get a fresh one.

Dec 16, 2026: 39 Blue Cross files (Highmark PA, DE and WV, Independence, BCBS Vermont, BCBS Kansas) were given up on
because their rows held a link signed until Nov 21 and no finder. Each row now reads the insurer's own table of contents.
"""

import csv
import json
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
import find_links

LISTS = sorted((ROOT / "insurers").glob("networks*.csv"))
HOSTS = (
    "highmarkbcbspa.",
    "highmarkbspa.",
    "highmarkbcbsde.",
    "highmarkbcbswv.",
    "independencebc.",
    "bcbsvt.",
    "hmhs.com/files/363/pa/",
    "hmhs.com/files/378/pa/",
    "hmhs.com/files/070/del/",
    "hmhs.com/files/443/wv/",
    "hmhs.com/files/320/nd/",  # Dec 16, 2026: BCBS North Dakota, Minnesota and Wyoming had the same gap (208 rows)
    "hmhs.com/files/720/mn/",
    "hmhs.com/files/460/wy/",
)


def rows():
    for f in LISTS:
        with open(f, newline="") as fh:
            for r in csv.DictReader(fh):
                yield f.name, r


def test_every_signed_link_has_a_finder():
    bare = [
        (f, r["slot"])
        for f, r in rows()
        if r["enabled"] == "yes"
        and "Expires=" in r["current_url"]
        and not r["finder"]
        and not r["url_template"]
    ]
    assert bare == []


RESPLIT = "_000005022_in-network-rates_"  # Minnesota's Easy Compare went from 22 parts to 23: its own test below


def fixed():
    return [
        (f, r)
        for f, r in rows()
        if any(h in r["current_url"] for h in HOSTS) and RESPLIT not in r["current_url"]
    ]


def test_the_rows_found_on_dec_16_read_the_table_of_contents():
    got = fixed()
    assert len(got) == 255
    for f, r in got:
        assert r["finder"] == "toc_match", (f, r["slot"])
        loc, pat = r["finder_arg"].split("|", 1)
        assert loc.startswith("https://")
        assert re.search(pat, r["current_url"].split("?")[0]), (
            f,
            r["slot"],
        )  # the pattern is this row's own file


def test_the_newest_month_and_its_fresh_signature_are_taken(monkeypatch):
    for f, r in fixed():
        old = r["current_url"].split("?")[0]
        new = re.sub(r"/2026-(09|10)", "/2026-12", old, count=1)
        assert new != old
        other = old.replace("in-network-rates", "allowed-amounts")
        toc = json.dumps(
            {
                "reporting_structure": [
                    {
                        "in_network_files": [
                            {"location": old + "?Expires=1&Signature=old"},
                            {"location": new + "?Expires=9&Signature=new"},
                            {"location": other + "?Expires=9&Signature=x"},
                        ]
                    }
                ]
            }
        )
        monkeypatch.setattr(find_links, "_toc_url", lambda l, today: l)
        monkeypatch.setattr(find_links, "_get", lambda url, toc=toc, **kw: toc)
        out = find_links.find(r, date(2026, 12, 16), date(2026, 10, 1))
        assert out["found"] and out["url"] == new + "?Expires=9&Signature=new", (
            f,
            r["slot"],
        )


def test_a_file_missing_from_the_table_of_contents_is_reported_not_guessed(monkeypatch):
    r = fixed()[0][1]
    monkeypatch.setattr(find_links, "_toc_url", lambda l, today: l)
    monkeypatch.setattr(
        find_links, "_get", lambda url, **kw: '{"reporting_structure": []}'
    )
    out = find_links.find(r, date(2026, 12, 16), date(2026, 10, 1))
    assert not out["found"] and "table of contents" in out["how"]


def test_a_year_folder_in_an_index_link_follows_the_date():
    t = "https://x.test/mrf/{y}/{date}_index.json"
    assert (
        find_links.fill(t, date(2026, 12, 1))
        == "https://x.test/mrf/2026/2026-12-01_index.json"
    )
    assert (
        find_links.fill(t, date(2027, 1, 1))
        == "https://x.test/mrf/2027/2027-01-01_index.json"
    )


# Dec 16, 2026: BCBS South Carolina, BlueChoice SC and Priority Health put the month in the file name. Their rows held
# October's name and nothing else, so every try got "no such file" (403) while December's file was up.
def month_named():
    return [
        r
        for _, r in rows()
        if "d2vbl1kcu4hfid" in r["current_url"]
        or "priorityhealthtransparencymrfs" in r["current_url"]
    ]


def test_month_named_files_can_move_to_the_next_month():
    got = month_named()
    assert len(got) == 14
    for r in got:
        if "d2vbl1kcu4hfid" in r["current_url"]:
            loc, pat = r["finder_arg"].split("|", 1)
            assert r["finder"] == "toc_match" and loc.endswith("/bcbssc_index.json")
            assert re.search(pat, r["current_url"])
            assert re.search(pat, r["current_url"].replace("2026-10-01", "2026-12-01"))
        else:
            assert (
                find_links.fill(r["url_template"], date(2026, 10, 1))
                == r["current_url"]
            )
            assert "/2026_12_01_priority_health_" in find_links.fill(
                r["url_template"], date(2026, 12, 1)
            )


def test_a_supplement_file_is_not_taken_for_the_main_file():
    main = [
        r
        for r in month_named()
        if r["current_url"].endswith("_bluecross_AI_in-network-rates_1_of_1.json.gz")
    ]
    assert len(main) == 1
    pat = main[0]["finder_arg"].split("|", 1)[1]
    assert not re.search(
        pat,
        main[0]["current_url"].replace(
            "in-network-rates_1_of_1", "in-network-rates_CB_1_of_1"
        ),
    )


# Dec 16, 2026: BCBS Kansas's own index refuses the bot (403). Oklahoma's index lists Kansas's BlueCard files too
# (Betsy remembered this), so the two Kansas files found there are read from Oklahoma's index. The other two
# (150_20L0, 150_20K0) are not in it and still depend on Kansas's index.
def kansas():
    return [
        r
        for _, r in rows()
        if urlparse(r["current_url"]).hostname == "bcbsks.mrf.bcbs.com"
    ]


def test_kansas_files_listed_by_oklahoma_are_found_there(monkeypatch):
    via = {
        c: r
        for r in kansas()
        for c in ("150_20B0", "150_20D0", "150_20L0", "150_20K0")
        if f"_{c}_" in r["current_url"]
    }
    assert len(via) == 4
    for code in ("150_20B0", "150_20D0"):
        loc = via[code]["finder_arg"].split("|", 1)[0]
        assert "Oklahoma_index.json" in loc and via[code]["finder"] == "toc_match"
        new = f"https://bcbsok.mrf.bcbs.com/2026-12_{code}_in-network-rates.json.gz"
        toc = json.dumps(
            {
                "reporting_structure": [
                    {
                        "in_network_files": [
                            {"location": new + "?Expires=9&Signature=new"},
                            {
                                "location": new.replace(code, "150_20Z9")
                                + "?Expires=9&Signature=x"
                            },
                        ]
                    }
                ]
            }
        )
        monkeypatch.setattr(find_links, "_toc_url", lambda l, today: l)
        monkeypatch.setattr(find_links, "_get", lambda url, toc=toc, **kw: toc)
        out = find_links.find(via[code], date(2026, 12, 16), date(2026, 10, 1))
        assert out["found"] and out["url"] == new + "?Expires=9&Signature=new"
    for code in ("150_20L0", "150_20K0"):
        assert (
            urlparse(via[code]["finder_arg"].split("|", 1)[0]).hostname
            == "raw.githubusercontent.com"  # Dec 16, 2026: the copy Betsy downloaded by hand (Kansas's index refuses the bot)
        )


# Dec 16, 2026: Rhode Island and Regence also put the month in the file name and had no template (28 rows).
# Massachusetts' PPO and PAR networks and Independence's Personal Choice PPO were on no list; Oklahoma's index
# lists them (same files as the plans' own: nine Highmark files compared byte for byte by size and ETag).
def test_rhode_island_and_regence_follow_the_month():
    got = [
        r
        for _, r in rows()
        if urlparse(r["current_url"]).hostname
        in ("api.bcbsri.com", "tic-mrf.regence.com")
        and "/2026-10" in r["current_url"]
    ]
    assert len(got) == 28
    for r in got:
        assert (
            find_links.fill(r["url_template"], date(2026, 10, 1)) == r["current_url"]
        ), r["slot"]
        assert "/2026-12" in find_links.fill(r["url_template"], date(2026, 12, 1))


def test_new_rows_from_oklahomas_index():
    every = [r for _, r in rows()]
    new = [
        r
        for r in every
        if "-bluecard-700-" in r["slot"] or "-bluecard-362-52s0-" in r["slot"]
    ]
    assert len(new) == 4
    assert (
        len({r["slot"] for r in every}) == len(every)
        or len({r["slot"] for r in new}) == 4
    )
    for r in new:
        loc, pat = r["finder_arg"].split("|", 1)
        assert (
            r["finder"] == "toc_match"
            and "Oklahoma_index.json" in loc
            and r["enabled"] == "yes"
        )
        assert (
            re.search(pat, r["current_url"]) and "BlueCard file" in r["network_label"]
        )
        assert not r["current_table"]  # never read: the bot fills this in


# Dec 16, 2026: Minnesota re-split Blue Plus Easy Compare (5022) from 22 parts into 23. A row asks for one exact
# part of an exact total, so a re-split shows up as "not in the insurer's table of contents" instead of a part
# going missing quietly. The 22 rows now ask for "_of_23" and part 23 has its own row.
def test_minnesota_easy_compare_has_all_23_parts(monkeypatch):
    got = [r for _, r in rows() if RESPLIT in r["current_url"]]
    assert len(got) == 23 and len({r["slot"] for r in got}) == 23
    base = "https://mrfdata.hmhs.com/files/720/mn/inbound/local/inn/2026-11-28_000005022_in-network-rates_"
    listed = [f"{base}{i:02d}_of_23.json.gz" for i in range(1, 24)]
    toc = json.dumps(
        {
            "reporting_structure": [
                {"in_network_files": [{"location": u} for u in listed]}
            ]
        }
    )
    monkeypatch.setattr(find_links, "_toc_url", lambda loc, today: loc)
    monkeypatch.setattr(find_links, "_get", lambda url, toc=toc, **kw: toc)
    found = {
        find_links.find(r, date(2026, 12, 16), date(2026, 9, 1))["url"] for r in got
    }
    assert found == set(listed)


def test_kansas_by_hand_copy_holds_its_two_own_files_with_a_live_signature():
    """Dec 16, 2026: Kansas's own index refuses the bot, so Solutions Choice and Solutions Cap read the copy Betsy
    downloaded by hand (insurers/toc_by_hand/). The copy must really list both files, and the rows must point at it."""
    body = (ROOT / "insurers" / "toc_by_hand" / "bcbs-kansas_own-files.json").read_text()
    rows_ = {c: r for r in kansas() for c in ("150_20L0", "150_20K0") if f"_{c}_" in r["current_url"]}
    assert len(rows_) == 2
    for code, r in rows_.items():
        loc, pat = r["finder_arg"].split("|", 1)
        assert loc.endswith("/insurers/toc_by_hand/bcbs-kansas_own-files.json")
        hits = [u for u in re.findall(r'"location"\s*:\s*"([^"]+)"', body) if re.search(pat, u.split("?")[0])]
        assert len(hits) == 1 and f"_{code}_" in hits[0] and "Signature=" in hits[0]
        assert int(re.search(r"Expires=(\d+)", hits[0]).group(1)) > 1797400000  # signed past Dec 16, 2026


# Dec 16, 2026: Blue Cross Massachusetts' two files on its own host had October's name and no template, so the bot
# kept asking for 2026-10-01 and got "link broken (404)". Same gap as Rhode Island and Regence above.
def test_massachusetts_own_files_follow_the_month():
    got = [
        r
        for _, r in rows()
        if urlparse(r["current_url"]).hostname
        == "transparency-in-coverage.bluecrossma.com"
    ]
    assert len(got) == 2
    for r in got:
        assert (
            find_links.fill(r["url_template"], date(2026, 10, 1)) == r["current_url"]
        ), r["slot"]
        assert "/2026-12-01_" in find_links.fill(r["url_template"], date(2026, 12, 1))
