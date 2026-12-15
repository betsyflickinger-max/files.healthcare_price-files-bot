"""The one-time restore of the records blanked on Dec 11, 2026 (insurers/restore_dec11.py): it may only put back what
was lost, and must keep everything recorded since."""

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
import restore_dec11 as R


def t(day, hour):
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)


START, END = t(11, 18), t(12, 12)


def row(slot, status="processed", table="T", **kw):
    return dict(
        slot=slot,
        status=status,
        table=table,
        detail=kw.pop("detail", "read in 5s"),
        **kw,
    )


def test_finds_the_last_copy_before_the_sudden_shrink():
    vs = [
        (t(11, 10), "a", 1000),
        (t(11, 20), "b", 1010),
        (t(12, 1), "c", 300),
        (t(12, 2), "d", 310),
    ]
    assert R.size_drop(vs, START, END, 0.7) == (vs[1], vs[2])


def test_a_shrink_outside_the_window_is_not_picked():
    vs = [(t(9, 10), "a", 1000), (t(10, 1), "b", 300), (t(12, 1), "c", 310)]
    assert R.size_drop(vs, START, END, 0.7) is None


def test_no_shrink_means_nothing_to_restore():
    vs = [(t(11, 10), "a", 1000), (t(12, 1), "b", 990)]
    assert R.size_drop(vs, START, END, 0.7) is None


def test_a_lost_row_comes_back_with_its_dec_11_values():
    old = [row("a", table="2026-12-05_a", rows="18", etag="E1")]
    cur = [row("a", status="running", table="", etag="")]
    rows, restored, no_table = R.merge_records(old, cur, {"2026-12-05_a"})
    assert restored == ["a"] and no_table == []
    assert (
        rows[0]["status"] == "processed"
        and rows[0]["table"] == "2026-12-05_a"
        and rows[0]["etag"] == "E1"
    )
    assert rows[0]["detail"].startswith(R.MARK)


def test_a_row_recorded_since_dec_11_is_kept_as_it_is():
    old = [row("a", table="old_table")]
    cur = [row("a", table="new_table", detail="read in 9s")]
    rows, restored, _ = R.merge_records(old, cur, {"old_table", "new_table"})
    assert restored == [] and rows == cur


def test_a_row_whose_table_is_gone_from_storage_is_left_alone():
    old = [row("a", table="gone")]
    cur = [row("a", status="new", table="")]
    rows, restored, no_table = R.merge_records(old, cur, {"something_else"})
    assert restored == [] and no_table == ["a"] and rows == cur


def test_a_row_that_was_not_read_on_dec_11_is_left_alone():
    old = [row("a", status="failed", table="")]
    cur = [row("a", status="queued", table="")]
    rows, restored, _ = R.merge_records(old, cur, set())
    assert restored == [] and rows == cur


def test_rows_added_since_dec_11_stay_and_no_old_row_is_added():
    old = [row("gone-from-list", table="T")]
    cur = [row("new", status="new", table="")]
    rows, restored, _ = R.merge_records(old, cur, {"T"})
    assert restored == [] and rows == cur


def test_restoring_twice_changes_nothing_the_second_time():
    old = [row("a", table="T")]
    cur = [row("a", status="new", table="")]
    once, _, _ = R.merge_records(old, cur, {"T"})
    twice, restored, _ = R.merge_records(old, once, {"T"})
    assert restored == [] and twice == once


def test_blank_state_is_the_starting_state_only():
    assert R.blank_state({"stage": "wait", "launches": {}, "problems": []})
    assert not R.blank_state({"stage": "build", "launches": {}})
    assert not R.blank_state({"stage": "wait", "launches": {"c1": 2}})
    assert not R.blank_state(
        {"stage": "wait", "launches": {}, "log": ["10:00 started"]}
    )


def test_table_names_match_folders_and_files():
    names = R.table_names(
        [
            "data/az/2026-12-05_pl-4s/part-0.parquet",
            "data/az/fields/2026-12-05_pl-1if.parquet",
        ]
    )
    assert "2026-12-05_pl-4s" in names and "2026-12-05_pl-1if" in names


def tk(area, slot):
    return f"{R.Q}{area}__{slot}.json"


NOW = t(15, 21)


def test_a_leftover_ticket_of_a_file_already_read_is_taken_out():
    old, cur = [row("a")], [row("a")]
    assert R.leftover_tickets("ct", old, cur, {tk("ct", "a"): t(12, 3)}, set(), NOW) == [tk("ct", "a")]


def test_a_ticket_for_a_file_still_waiting_to_be_read_stays():
    old, cur = [row("a")], [row("a", status="running")]
    assert R.leftover_tickets("ct", old, cur, {tk("ct", "a"): t(12, 3)}, set(), NOW) == []


def test_a_ticket_a_machine_holds_stays():
    old, cur = [row("a")], [row("a")]
    held = {f"{R.C}ct__a.json"}
    assert R.leftover_tickets("ct", old, cur, {tk("ct", "a"): t(12, 3)}, held, NOW) == []


def test_a_ticket_written_in_the_last_hours_stays():
    old, cur = [row("a")], [row("a")]
    assert R.leftover_tickets("ct", old, cur, {tk("ct", "a"): t(15, 20)}, set(), NOW) == []


def test_a_ticket_for_a_file_that_was_not_read_on_dec_11_stays():
    old, cur = [row("a", status="failed", table="")], [row("a")]
    assert R.leftover_tickets("ct", old, cur, {tk("ct", "a"): t(12, 3)}, set(), NOW) == []


def test_another_areas_ticket_with_the_same_file_name_stays():
    old, cur = [row("a")], [row("a")]
    assert R.leftover_tickets("ct", old, cur, {tk("dfw", "a"): t(12, 3), tk("n5", "a"): t(12, 3)}, set(), NOW) == []
