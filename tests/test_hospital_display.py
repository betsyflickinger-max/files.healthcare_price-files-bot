"""Synthetic inputs only. No publisher or storage calls."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import hospital_display as display
import procedure_pages as pp


def test_no_implicit_activation(tmp_path):
    assert not display.markets(tmp_path)
    (tmp_path / 'procedure-release.json').write_text('{"count":1}')
    assert not display.markets(tmp_path)
    display.refresh(tmp_path)


@pytest.mark.parametrize('value', ['all', [None], ['../x'], ['demo', 'demo'], [''], ['*']])
def test_bad_scope(tmp_path, value):
    (tmp_path / 'procedure-release.json').write_text(json.dumps({'hospital_display': value}))
    with pytest.raises(ValueError):
        display.markets(tmp_path)


def test_selected_template_only(tmp_path, monkeypatch):
    (tmp_path / 'procedure-release.json').write_text('{"hospital_display":["demo"]}')
    pages = []
    for slug in ['demo', 'other']:
        path = tmp_path / 'site' / slug / 'price-finder' / 'index.html'
        path.parent.mkdir(parents=True)
        path.write_text('old')
        pages.append(path)
    with pytest.raises(ValueError):
        display.refresh(tmp_path)
    assert pages[0].read_text() == 'old'
    monkeypatch.setattr(display, 'transform', lambda text: text.replace('old', 'new'))
    display.refresh(tmp_path)
    assert [p.read_text() for p in pages] == ['new', 'old']


@pytest.mark.parametrize('partial', ['function guardHospital(h) {}', '<div id="hospitalNotice"></div>'])
def test_partial_patch_is_rejected(partial):
    with pytest.raises(ValueError):
        display.transform(partial)


def test_count_groups_across_sources():
    assert pp.hospital_limits({'r': [], 'c': []}, []) is None
    x = {'r': {'0': 2, '1': 4}, 'c': {'1': 1}}
    assert pp.hospital_limits({'x': x}, [{}, {}]) == {'r': 6, 'c': 1}


@pytest.mark.parametrize('rates', [{}, {'1': 1}, {'00': 1}, {'0': True},
                                   {'0': -1}, {'0': 0}, {'0': 2**53}, []])
def test_invalid_counts_are_not_zero(rates):
    with pytest.raises(pp.HospitalLimitError):
        pp.hospital_limits({'x': {'c': {}, 'r': rates}}, [{}])
