"""Synthetic contracts. Keep real provider data out of the repository."""
import datetime
import io
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'site'), str(ROOT / 'insurers')]
import npi_status as ns
import provider_recovery as pr


@pytest.mark.parametrize('off,on,expected', [
    (None, None, 'active'), ('02/01/2008', None, 'inactive'),
    ('02/01/2008', '2011-01-01', 'active'), ('2015-01-01', '2012-01-01', 'inactive'),
    ('2012-01-01', '2012-01-01', 'review'), ('bad', None, 'review'),
    ('2000-01-01', '2021-01-01', 'review'), (None, 'bad', 'review')])
def test_events(off, on, expected):
    assert ns.status(off, on, today=datetime.date(2020, 1, 1)) == expected


def test_legacy_and_explicit_registry_status():
    assert ns.from_record({'deactivated':'02/01/2008'}) == 'review'
    assert ns.from_record({'deactivated':None}) == 'active'
    assert ns.from_record({}) == 'review'
    assert ns.status('02/01/2008', observed='A') == 'active'
    assert ns.status(observed='D') == 'inactive'
    assert ns.status(observed='unknown') == 'review'


def test_reference_guards():
    client = Mock()
    client.get_object.return_value = {'Body': io.BytesIO(b'damaged')}
    with pytest.raises(ValueError, match='reference changed'):
        pr.reference(client, 'test', 'wisconsin')
    assert pr.prepare(None, 'dfw', None, client, None) == []
    assert client.get_object.call_count == 1


def fixture():
    row = [0, 1, 0, 25, 0, 0, 0, 1, [[32, 0]], 0, 0]
    ref = dict(fac=[['Example','Town','H','HI']], npis=['test'], nets=['Plan|Net'], dates=['2020'],
               urls=['url'], labs=['label'], codes={'X':{},'A':{}}, rates={k:{'0':[row]} for k in ('X','A')},
               edition='2020-02')
    d = dict(fac=[['Other','Town','H','HI']], nets=['Other|Net'], dates=['2019'], urls=['other'],
             labs=['other'], codes={'X':{}}, scope={'Other|Net':['X']})
    html = pr.page_slim.TAG + json.dumps(d) + '''</script>
const D = JSON.parse(document.getElementById('data').textContent);
  try {
    // gzip,
D.codes[code].f = J_.f;
  $('#screenNote').hidden
const src = r => '''
    return html, ref


@pytest.mark.parametrize('existing', [True,False])
def test_remap_and_duplicate_suppression(tmp_path, existing):
    html, ref = fixture()
    result, added = pr.render(html, ['test' if existing else 'different'], ref)
    assert added == ([] if existing else ['test'])
    d = pr.page_slim.split(result)[1]
    assert len(d['fac']) == 1
    page = tmp_path/'page'
    page.write_text(result)
    extra = pr.materialize(page, d)
    assert pr.page_slim.scope_sets(d) == {'Plan|Net':{'A','X'}, 'Other|Net':{'X'}}
    key = '0' if existing else '1'
    row = pr.with_history(extra,'X',{})[key][0]
    assert row == [1,1,0,25,0,1,1,1,[[32,1]],0,1]
    fresh = {key:[[1,1,0,50]]}
    assert pr.with_history(extra,'X',fresh) == fresh
    assert pr.with_history(extra,'X',{key:[[1,0]]})[key] == [[1,0],row]
    assert pr.with_history(extra,'A',{})[key] == [row]
    with pytest.raises(ValueError):
        pr.render(result, ['test'], ref)
    with pytest.raises(ValueError):
        pr.render(html, [], ref)
    with pytest.raises(ValueError):
        pr.render(html.replace('J_.f','changed'), ['test'], ref)


def test_wrong_state_or_inactive_held(tmp_path):
    import duckdb
    path = tmp_path/'scope.parquet'
    with duckdb.connect() as con:
        con.execute(f"""copy (select 'test' as npi, 'HI' as state, '2' as entity_type,
                      '02/01/2008' as deactivated, '2019-01-01' as reactivated)
                      to '{path}' (format parquet)""")
    pr.check_scope(path, dict(state='HI', npis=['test']))
    for ref in [dict(state='TN', npis=['test']),dict(state='HI', npis=['other'])]:
        with pytest.raises(ValueError):
            pr.check_scope(path, ref)
    with duckdb.connect() as con:
        con.execute(f"""copy (select 'test' as npi, 'HI' as state, '2' as entity_type,
                      '02/01/2008' as deactivated, NULL as reactivated)
                      to '{path}' (format parquet)""")
    with pytest.raises(ValueError):
        pr.check_scope(path, dict(state='HI', npis=['test']))


def test_monthly_and_api_imports(tmp_path, monkeypatch):
    import csv
    import zipfile
    import build_scope as scope
    import npi_api
    monkeypatch.chdir(tmp_path)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=scope.COLS.values())
    writer.writeheader()
    for i, on in enumerate(('', '01/01/2019')):
        writer.writerow({'NPI':str(i), scope.COLS['state']:'HI', 'NPI Deactivation Date':'01/01/2018',
                         'NPI Reactivation Date':on})
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as z:
        z.writestr('npidata_pfile_01-02.csv', buf.getvalue())
    reply = Mock(text='NPPES_Data_Dissemination_January_2020_V2.zip')
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.iter_content.return_value = [data.getvalue()]
    monkeypatch.setattr(scope.requests, 'get', Mock(side_effect=[reply, response]))
    monkeypatch.setattr(scope.store, 'r2', lambda: (Mock(), 'test'))
    monkeypatch.setattr(sys, 'argv', ['build_scope.py','HI'])
    scope.main()
    rows = scope.pq.read_table('hi_npis_all.parquet').to_pylist()
    assert [r['npi_status'] for r in rows] == ['inactive','active']
    assert rows[1]['deactivated'] == '01/01/2018' and rows[1]['reactivated'] == '01/01/2019'
    for code, expected in [('A','active'),('D','inactive'),(None,'review')]:
        rec = npi_api._row({'number':'example', 'basic':{'status':code, 'deactivation_date':'01/01/2018'}}, 'HI')
        assert rec['npi_status'] == expected and rec['deactivated'] == '01/01/2018'


def test_no_publish_on_corrupt_reference(tmp_path):
    import audit_gate
    page = tmp_path/'index.html'
    page.write_text('original')
    client = Mock()
    client.get_object.return_value = {'Body':io.BytesIO(b'bad')}
    ok, message, _ = audit_gate.check(page, 'hawaii', 'hawaii/price-finder',
                                      {'t':'site/every-st/hawaii/build/t/'}, client, 'test')
    assert not ok and 'reference changed' in message and page.read_text() == 'original'
    client.put_object.assert_not_called()
