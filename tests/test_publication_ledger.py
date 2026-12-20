import hashlib
import io
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import publication_ledger as ledger
import audit_gate


@pytest.mark.parametrize('ids,expected', [
    (['1234567890'], 'indexed'), (['9876543210'], 'absent from index'),
    ([], 'unknown'), ([''], 'unknown'), (['1234567890'] * 2, 'unknown')])
def test_observe_only_on_publication(tmp_path, monkeypatch, ids, expected):
    ref = b'{"example":{"1234567890":["TX","Open","test"]}}'
    monkeypatch.setattr(ledger, 'DIGEST', hashlib.sha256(ref).hexdigest())
    s = Mock()
    s.get_object.return_value = {'Body': io.BytesIO(ref)}
    snap = tmp_path / 'work' / 'snap'
    ledger.stage(s, 'bucket', 'example', 'prefix', snap / 'example', ids, {})
    s.put_object.assert_not_called()
    audit_gate.save_snapshot(s, 'bucket', 'example', str(snap))
    assert json.loads(s.put_object.call_args.kwargs['Body'])['rows'][0][-1] == expected
    s.upload_file.assert_not_called()


def test_unavailable_ledger_preserves_snapshot(tmp_path):
    snap = tmp_path / 'work' / 'snap'
    d = snap / 'example'
    d.mkdir(parents=True)
    (d / 'ledger.pending').write_text('{}')
    (d / 'insurer.parquet').write_bytes(b'example')
    s = Mock()
    s.put_object.side_effect = IOError()
    audit_gate.save_snapshot(s, 'bucket', 'example', str(snap))
    s.upload_file.assert_called_once()
    assert s.upload_file.call_args.args[2].endswith('/example/insurer.parquet')


def test_bad_reference(tmp_path):
    s = Mock()
    s.get_object.return_value = {'Body': io.BytesIO(b'{}')}
    with pytest.raises(ValueError):
        ledger.stage(s, 'bucket', 'example', '', tmp_path, [], {})
    assert not list(tmp_path.iterdir())
