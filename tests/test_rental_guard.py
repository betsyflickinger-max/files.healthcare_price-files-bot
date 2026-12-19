"""No network, live configuration writes or credentials required."""
import ast
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'insurers')]
import droplets
import rental_guard as guard

NOW = datetime(2026, 12, 31, 1, tzinfo=timezone.utc)


def bill(**updates):
    return dict(dict(generated_at='2026-12-31T00:00:00Z', month_to_date_usage='1200',
                     account_balance='-100', month_to_date_balance='1100'), **updates)


@pytest.fixture
def policy(tmp_path, monkeypatch):
    p = tmp_path / 'policy.json'
    p.write_text(json.dumps({'_new_rentals_enabled': True, '_card_cap': {'usd': 1500},
                             '_dfw_reserve': {'usd': 200}}))
    monkeypatch.setattr(guard, 'POLICY', p)
    return p


@pytest.mark.parametrize('updates', [
    {'month_to_date_usage': 'NaN'}, {'account_balance': '-Infinity'},
    {'month_to_date_balance': None}, {'month_to_date_usage': '-1'},
    {'generated_at': '2026-12-30T00:59:59Z'}, {'generated_at': '2026-12-31T01:01:00Z'},
    {'generated_at': '2026-12-31T00:00:00'}, {'generated_at': None},
    {'month_to_date_balance': '1500'}, {'month_to_date_usage': '1600'},
])
def test_no_new_rentals_without_confirmed_room(policy, updates):
    assert guard.blocked(lambda: bill(**updates), dfw=True, now=NOW)


def test_month_rollover(policy):
    assert guard.blocked(bill, dfw=True, now=datetime(2027, 1, 1, tzinfo=timezone.utc))


def test_reserve_and_credit(policy):
    assert guard.blocked(bill, now=NOW) is None
    for data in [bill(month_to_date_balance='1300'), bill(month_to_date_usage='1400')]:
        assert guard.blocked(lambda: data, now=NOW)
        assert guard.blocked(lambda: data, now=NOW, dfw=True) is None


def test_manual_and_corrupt_policy(policy):
    lookup = Mock()
    for text in ('{', '{}', '{"_new_rentals_enabled":false}', '{"_new_rentals_enabled":"true"}'):
        policy.write_text(text)
        assert guard.blocked(lookup, now=NOW, dfw=True)
    lookup.assert_not_called()


def test_no_post_or_delete_when_api_fails(policy, monkeypatch):
    monkeypatch.setattr(droplets, '_balance', Mock(side_effect=TimeoutError))
    post, delete = Mock(), Mock()
    monkeypatch.setattr(droplets.requests, 'post', post)
    monkeypatch.setattr(droplets.requests, 'delete', delete)
    assert droplets.room(dfw=True) == 0
    with pytest.raises(RuntimeError, match='cannot verify'):
        droplets.create('test', '', dfw=True)
    post.assert_not_called()
    delete.assert_not_called()


def functions(path, names, **values):
    tree = ast.parse((ROOT / path).read_text())
    selected = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(selected, []), path, 'exec'), values)
    return values


def test_site_reserve_and_last_gate(policy):
    report = bill(month_to_date_balance='1320', generated_at=datetime.now(timezone.utc).isoformat())
    api = Mock(return_value=report)
    f = functions('site/orchestrate.py', ['is_dfw_build','rental_block','launch'],
                  BID='tx-2026-12', do=api, log=Mock())
    assert f['launch']('test', '', '', {}) is False
    api.assert_called_once_with('GET', '/customers/my/balance')
    f['BID'] = '2026-12'
    assert f['rental_block']() is None


def test_state_pause_requires_explicit_release():
    import os
    import time
    from types import SimpleNamespace
    path = ROOT / 'site/orchestrate_states.py'
    hold = json.loads((path.parent / 'month_hold.json').read_text())
    assert hold['hold'] and not hold['release_by'] and len(set(hold['pause_scopes'])) == 13
    f = functions('site/orchestrate_states.py', ['month_hold'], os=os, time=time,
                  __file__=str(path), json=json, O=SimpleNamespace(BID='st-2027-01'))
    assert f['month_hold']() == ['files-first']
    f['__file__'] = str(ROOT / 'missing' / 'orchestrate_states.py')
    assert f['month_hold']()
