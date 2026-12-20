"""Offline contracts for the split scheduler and worker."""
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import split_receipts as checks


def obj(key, stamp, tag='abc'):
    return dict(Key=key, LastModified=datetime.fromtimestamp(stamp, timezone.utc),
                ETag='"' + tag + '"', Size=12)


@pytest.fixture
def store():
    client = Mock()
    objects = {k: obj(k, ts) for k, ts in [
        ('data/q/rates/x.parquet', 10), ('data/q/membership/x.parquet', 11),
        ('scope', 8), ('data/q/state/_done/x.json', 12)]}
    client.head_object.side_effect = lambda Bucket, Key: objects[Key]
    client.get_paginator.return_value.paginate.side_effect = lambda Bucket, Prefix: [
        {}, {'Contents': [v for k, v in objects.items() if k.startswith(Prefix)]}]
    receipt = dict(table='x', rows_in=0, metros={})
    client.get_object.side_effect = lambda Bucket, Key: dict(
        objects[Key], Body=io.BytesIO(json.dumps(receipt).encode()))
    return client, objects, receipt


def inspect(store, state, include=True):
    return checks.inspect(store[0], 'b', state, 'data/q/', 'data/q/state/_done/',
                          'scope', lambda t: include)[1:]


def test_new_and_legacy(store):
    client, files, _ = store
    state = {}
    assert inspect(store, state) == ({'x'}, {})
    assert inspect(store, state) == ({'x'}, {})
    assert client.get_object.call_count == 1
    del files['data/q/state/_done/x.json']
    assert inspect(store, state)[1]['x'] == 'receipt disappeared'
    assert inspect(store, {}) == (set(), {})


@pytest.mark.parametrize('key', ['data/q/rates/x.parquet', 'data/q/membership/x.parquet', 'scope'])
def test_input_replaced(store, key):
    client, files, body = store
    body.update(receipt_version=2, inputs=[checks.identity(k, o) for k, o in files.items() if k != 'data/q/state/_done/x.json'])
    state = {}
    assert inspect(store, state) == ({'x'}, {})
    files[key]['ETag'] = '"same-size-replacement"'
    assert inspect(store, state) == (set(), {'x': 'changed'})
    assert inspect(store, state, False) == (set(), {})
    files[key] = obj(key, 13)
    assert inspect(store, state)[1] == {'x': 'older than input'}


def test_tie_and_bad_body(store):
    _, files, body = store
    key = 'data/q/state/_done/x.json'
    files[key] = obj(key, 11.9)
    assert inspect(store, {}) == (set(), {'x': 'stale'})
    for bad in [dict(rows_in=-1), dict(table='other'), dict(metros={'a': None}),
                dict(receipt_version=99)]:
        body.update(table='x', rows_in=12, metros={})
        body.update(bad)
        assert inspect(store, {})[1] == {'x': 'invalid'}


def test_missing_roster_holds_before_launch(store):
    client, files, _ = store
    del files['data/q/membership/x.parquet']
    state = {}
    _, review = inspect(store, state)
    assert checks.hold(state, review, Mock())
    assert state['split_review'] == {'x': 'missing membership'}
    assert not client.get_object.called
    assert not checks.hold(state, {}, Mock())
    assert 'split_review' not in state


def test_storage_failure_is_not_permission_to_reprocess(store):
    client, _, _ = store
    client.get_object.side_effect = ClientError({'Error': {'Code': 'AccessDenied'}}, 'GetObject')
    with pytest.raises(ClientError):
        inspect(store, {})
    client.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
    with pytest.raises(ClientError):
        inspect(store, {})
    assert checks.read_marker(client, 'b', 'missing', 'x', []) == 'missing'


def test_marker_changed_during_read(store):
    client, files, _ = store
    client.get_object.side_effect = lambda Bucket, Key: obj(Key, 99)
    with pytest.raises(RuntimeError, match='changed during'):
        inspect(store, {})


def test_repair_is_bound_to_all_three_inputs():
    keys = ['rates', 'membership', 'scope']
    inputs = [checks.identity(k, obj(k, 3)) for k in keys]
    tag = checks.fingerprint(inputs)
    for i, k in enumerate(keys):
        changed = inputs.copy()
        changed[i] = checks.identity(k, obj(k, 3, 'changed'))
        assert checks.fingerprint(changed) != tag


def test_deleting_stale_marker_cannot_start_replay(store):
    client, files, _ = store
    state = {}
    path = 'data/q/state/_done/x.json'
    files[path] = obj(path, 1)
    assert inspect(store, state)[1]['x'] == 'older than input'
    assert not client.get_object.called
    del files[path]
    assert inspect(store, state)[1]['x'] == 'receipt disappeared'


def test_legacy_token_change_is_not_grandfathered(store):
    state = {}
    assert inspect(store, state) == ({'x'}, {})
    store[1]['scope']['ETag'] = 'different'
    assert inspect(store, state)[1]['x'] == 'legacy signature changed'


@pytest.mark.parametrize('module', ['orchestrate_states', 'orchestrate_tx'])
def test_scheduler_no_launch_on_review(module, monkeypatch):
    """Exercise main without importing the live storage or rental clients."""
    import ast
    import time
    from unittest.mock import mock_open
    path = Path(checks.__file__).with_name(module + '.py')
    tree = ast.parse(path.read_text())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main']
    state = dict(stage='wait', launches={}, problems=[])
    mocked = Mock(return_value=({'x': 3}, set(), {'x': 'older than input'}))
    monkeypatch.setattr(checks, 'inspect', mocked)
    env = dict(build_safety=Mock(admission=Mock(return_value=None)),
               E={'FORCE': '1', 'FORCE_TX': '1'}, EARLY=False, MONTH='2030-01',
               SP='job/', SCOPE='q', getj=lambda *args: state, putj=Mock(), log=Mock(),
               s7_busy=lambda: False, tx_bot_busy=lambda: False, free_slots=lambda: 5,
               O=Mock(), time=time, UPDATE=False, build_defaults=lambda: {},
               update_tables=lambda: None, s3=Mock(), B='test', receipts=checks,
               ensure=Mock(), open=mock_open())
    exec(compile(tree, str(path), 'exec'), env)
    env['main']()
    assert state['stage'] == 'split' and state['receipt_version'] == 2
    assert 'split_review' in state
    env['ensure'].assert_not_called()
    env['putj'].assert_called_once_with('job/state.json', state)
    env['main']()
    env['ensure'].assert_not_called()
    env['O'].bundle.assert_called_once()


@pytest.mark.parametrize('module', ['orchestrate_states', 'orchestrate_tx'])
def test_inflight_split_keeps_existing_plan(module, monkeypatch):
    import ast
    path = Path(checks.__file__).with_name(module + '.py')
    tree = ast.parse(path.read_text())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('main', 'split_environment')]
    state = dict(stage='split', launches={}, split_jobs=[['x']], back_jobs=[])
    monkeypatch.setattr(checks, 'inspect', Mock(side_effect=AssertionError))
    env = dict(build_safety=Mock(admission=Mock(return_value=None)),
               E={'FORCE': '1', 'FORCE_TX': '1'}, EARLY=False, MONTH='2030-01',
               SP='job/', SCOPE='q', getj=lambda *args: state, putj=Mock(), log=Mock(),
               update_tables=lambda: None, PAGE_SKIP=[], page_skip=lambda t: False,
               sizes=lambda p: {'x': 3}, ls=lambda p: [], receipts=checks,
               ensure=Mock(), SIZE='size', RUN_SPLIT='run')
    exec(compile(tree, str(path), 'exec'), env)
    env['main']()
    assert state['stage'] == 'split' and 'receipt_version' not in state
    assert state['split_jobs'] == [['x']]
    env['ensure'].assert_called_once()
