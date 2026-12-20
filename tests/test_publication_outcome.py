import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import hosp_area as h


@pytest.mark.parametrize('value', ['failed: page not published', 'held by the audit gate', 'failed: too big', ''])
def test_failure_is_not_completion(value):
    st = {'published': {'a': value}, 'published_from': {'a': 'old'}}
    h.publication_result(st, 'a', 'new')
    assert st['attempted_from']['a'] == 'new' and not st['published_from']
    assert h.publication_stage(st, ['a']) == 'publication_failed'


def test_required_regions():
    regional = SimpleNamespace(ON={'a'}, REGIONS={'a': {'r': {}}})
    st = {'published': {'a': 'live: landing'}}
    assert h.publication_stage(st, ['a'], regional) == 'publication_failed'
    assert st['unpublished'] == ['r']
    st['published']['r'] = 'live with hospitals'
    h.publication_result(st, 'r', 'new')
    assert st['published_from']['r'] == 'new'
    assert h.publication_stage(st, ['a'], regional) == 'done'


def test_exhausted_no_replay(monkeypatch):
    st = dict(areas=['example'],stage='done',published={'example':'failed: page not published'},
              published_from={'example':'old'}, publish_tries={'example':3}, launches={})
    o = Mock(SP='site/builds/example/', BID='hosp-sample-2026-12')
    o.ls.return_value=[]
    o.exists.return_value=True
    monkeypatch.setattr(h,'newest_build',lambda *a:'new')
    h.state_by_state(o,st)
    assert st['stage']=='publication_failed' and st['publish_tries']['example']==3
    assert st['attempted_from']['example']=='old'
    o.ensure.assert_not_called()
    o.s3.delete_object.assert_not_called()
