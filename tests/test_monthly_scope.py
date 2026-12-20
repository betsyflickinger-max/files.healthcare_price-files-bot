"""Offline checks for complete enumeration and safe failure."""
import csv
import io
from pathlib import Path
import sys
from unittest.mock import Mock
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'insurers'))
import build_scope as scope


def archive(tmp_path, rows):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(scope.COLS.values()))
    writer.writeheader()
    for row in rows:
        writer.writerow({scope.COLS[key]: value for key, value in row.items()})
    path = tmp_path / 'test.zip'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('npidata_pfile_01-02.csv', buf.getvalue())
    return path


def test_dense_group_keeps_every_name_and_zip(tmp_path):
    names = ["O'Neil", "D’Arcy", "Li", "X", "O Smith", "Émile", "A-B"]
    rows = [dict(npi=str(i), state='HI', zip='96801', entity_type='1', last='Smith')
            for i in range(65536)]
    rows.extend(dict(npi=str(i), state='HI', zip='96801', entity_type='1', last=name)
                for i, name in enumerate(names, len(rows)))
    rows.extend([dict(npi='other', state='OR'),
                 dict(npi='org', state='HI', org='9 Health', entity_type='2')])
    out = tmp_path / 'out.parquet'
    assert scope.build_monthly(archive(tmp_path, rows), {'HI'}, out) == (len(rows), len(rows)-1)
    table = scope.pq.read_table(out)
    assert table['name'].to_pylist()[65536:] == names + ['9 Health']
    assert table['npi'].to_pylist() == [r['npi'] for r in rows if r['state'] == 'HI']


@pytest.mark.parametrize('rows', [
    [], [dict(npi='a', state='WA')], [dict(state='OR')],
    [dict(npi='a', state='OR'), dict(npi='a', state='OR')]])
def test_invalid_scope_preserves_old_file(tmp_path, rows):
    out = tmp_path / 'scope.parquet'
    out.write_bytes(b'old')
    with pytest.raises(ValueError):
        scope.build_monthly(archive(tmp_path, rows), {'OR'}, out)
    assert out.read_bytes() == b'old'


def test_no_monthly_listing_never_uses_partial_search_or_storage(monkeypatch):
    http = Mock(return_value=Mock(text='Maintenance'))
    storage = Mock()
    monkeypatch.setattr(scope.requests, 'get', http)
    monkeypatch.setattr(scope.store, 'r2', storage)
    monkeypatch.setattr(sys, 'argv', ['build_scope.py', 'OR'])
    with pytest.raises(RuntimeError, match='No scope changed'):
        scope.main()
    http.assert_called_once_with(scope.INDEX, timeout=60)
    storage.assert_not_called()
