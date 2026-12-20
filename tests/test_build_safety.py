"""Offline controller checks. All provider and storage calls are fakes."""
import ast
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

SITE = Path(__file__).resolve().parents[1] / 'site'
sys.path.insert(0, str(SITE))
import build_safety as safety


def load(script, names, **ns):
    nodes = ast.parse((SITE / script).read_text()).body
    selected = [n for n in nodes if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(selected) == len(names)
    exec(compile(ast.Module(selected, []), script, 'exec'), ns)
    return ns


def item(slug, rate=0.25):
    return dict(slug=slug, price_hourly=rate, regions=['test'], available=True)


def page(*sizes, total=1):
    return dict(sizes=list(sizes), meta={'total': total})


def test_second_page():
    pages = [page(*(item(str(i)) for i in range(200)), total=201),
             page(item('large', 1.25), total=201)]
    api = Mock(side_effect=pages)
    inv = safety.catalog(api)
    assert inv['large']['price_hourly'] == 1.25
    assert api.call_args.args == ('/sizes?per_page=200&page=2',)


@pytest.mark.parametrize('last', [page(total=2), page(item('small'), total=2),
                                  page(item('other'), total=3), TimeoutError()])
def test_incomplete(last):
    with pytest.raises((ValueError, TimeoutError)):
        safety.catalog(Mock(side_effect=[page(item('small'), total=2), last]))


def launcher(bid, get):
    return load('orchestrate.py', ['machine_size', 'launch'], BID=bid, do=get,
                _size_inventory=None, rental_block=lambda: None, log=Mock(),
                userdata=lambda *a: '', REGIONS=['test'])


@pytest.mark.parametrize('value', [None, True, 0, -1, 'NaN', 'inf', 'invalid'])
def test_bad_price_no_create(value):
    api = Mock(return_value=page(item('small', value)))
    assert not launcher('2026-12', api)['launch']('role', 'small', '', {})
    assert [c.args[0] for c in api.call_args_list] == ['GET']


def test_missing_size_and_held():
    api = Mock(return_value=page(item('small')))
    assert not launcher('2026-12', api)['launch']('role', 'large', '', {})
    api.reset_mock()
    for bid in ['stnc-2026-12', 'stnc-2027-01', 'st-2026-12', 'stil-2026-12']:
        assert not launcher(bid, api)['launch']('role', 'small', '', {})
    api.assert_not_called()


def test_eligible_dfw():
    api = Mock(side_effect=[page(item('small')), {'droplet': {'id': 1}}])
    assert launcher('2026-12', api)['launch']('role', 'small', '', {})
    assert [c.args[0] for c in api.call_args_list] == ['GET', 'POST']


def state(tmp_path, stage, scope='ct'):
    saved = dict(stage=stage, launches={}, machines={'example': 1})
    checks = load('build_safety.py', ['month_hold', 'admission'],
                  __file__=str(tmp_path/'build_safety.py'), json=json)
    return load('orchestrate_states.py', ['main'],
                __file__=str(tmp_path/'orchestrate_states.py'), json=json, SCOPE=scope,
                E={'FORCE': '1'}, SP='test/', MONTH='2026-12', log=Mock(),
                getj=lambda *a: saved, build_safety=SimpleNamespace(**checks), defer=Mock(),
                STATES={'EX': 'example'}, UPDATE=True, exists=lambda *a: False,
                tout=str, tadd=str, cost_hold=Mock(side_effect=TimeoutError()),
                putj=Mock(), ensure=Mock(), merge_step=Mock(), O=Mock())


@pytest.mark.parametrize('stage', ['wait', 'split', 'build'])
@pytest.mark.parametrize('text', [None, '{', '[]', '{}', '{"hold":0}', '{"hold":true}'])
def test_invalid_or_held_even_with_force(tmp_path, stage, text):
    if text is not None:
        (tmp_path/'month_hold.json').write_text(text)
    f = state(tmp_path, stage)
    f['main']()
    f['defer'].assert_called_once()
    for key in ('putj', 'ensure', 'merge_step', 'cost_hold'):
        f[key].assert_not_called()
    assert not f['O'].mock_calls


@pytest.mark.parametrize('scope', ['ct', 'nc'])
def test_failure_before_merge_and_nc_interlock(tmp_path, scope):
    (tmp_path/'month_hold.json').write_text('{"hold":false}')
    f = state(tmp_path, 'build', scope)
    f['main']()
    assert f['cost_hold'].call_count == int(scope == 'ct')
    f['defer'].assert_called_once()
    for key in ('ensure', 'merge_step', 'putj'):
        f[key].assert_not_called()
    assert not f['O'].mock_calls


def test_live_inventory_failure_cannot_be_projected_as_empty():
    o = SimpleNamespace(droplets=Mock(side_effect=TimeoutError()))
    f = load('orchestrate_states.py', ['fleet_rate'], O=o)
    with pytest.raises(TimeoutError):
        f['fleet_rate']({}, [])
