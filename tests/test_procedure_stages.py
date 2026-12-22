import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

from test_procedure_resume import Memory, Absent
import procedure_batches as pb
from procedure_disk import DiskBatch
from procedure_snapshot import Snapshot, Missing


class Storage(Memory):
    def head_object(self, Bucket, Key):
        return self.get_object(Bucket, Key)


def snapshot(s):
    raw = pb.encode(dict(edition='fixture1', archive='v1', day='2026-01-01', sources={
        'source': dict(key='reviewed', sha256=pb.digest(b'good')), 'absent': None}))
    s.files['private/procedure-inputs/fixture1.json'] = raw, {}
    return Snapshot(s, 'test', 'fixture1', pb.digest(raw), 'v1', datetime.date(2026,1,1))


def test_source_guard():
    s = Storage()
    snap = snapshot(s)
    s.files['reviewed'] = b'good', {}
    assert snap.get_object(Bucket='test', Key='source')['Body'].read() == b'good'
    with pytest.raises(Missing):
        snap.get_object(Bucket='test', Key='absent')
    snap.check()
    s.files['reviewed'] = b'changed', {}
    with pytest.raises(ValueError):
        snap.get_object(Bucket='test', Key='source')
    with pytest.raises(ValueError):
        snap.check()
    with pytest.raises(ValueError):
        snapshot(s).get_object(Bucket='test', Key='unknown')


def test_serial_stages(tmp_path):
    s = Storage()
    plan = ['area-'+str(i) for i in range(107)]
    snap = snapshot(s)
    def start(render=False):
        batch = (DiskBatch if render else pb.Batch)(s, 'test', 'fixture1', 'same')
        batch.configure('render' if render else 'stage', snap)
        batch.bind(plan)
        return batch
    counts = []
    for i in range(5):
        b = start()
        with pytest.raises(pb.Pending):
            for slug in plan:
                if b.already_saved(slug):
                    continue
                assert b.restore(slug, ['123']) is None
                b.save(slug, ['123'], {'123': dict(code='123', csv=[[slug]], details=slug)})
            b.complete()
        counts.append(b.count)
        if i == 0:
            with pytest.raises(ValueError):
                start(True).restore(plan[-1], ['123'])
    assert counts == [24,24,24,24,11]
    assert start().existing == set(plan)
    b = start(True)
    summaries = {}
    for slug in plan:
        summaries[slug,'123'] = b.restore(slug,['123'])['123']
    b.complete()
    for slug in plan:
        b.load_area(slug, summaries)
        assert summaries[slug,'123']['csv'] == [[slug]]
        b.finish_area(slug, summaries, ['123'])
    b.stream(tmp_path/'out', {'pages':107}, plan)
    state = json.loads((tmp_path/'out').read_bytes())
    assert state['summaries'] == {slug+'|123':dict(code='123', details=slug) for slug in plan}


def test_workflow_plan():
    text = (Path(__file__).resolve().parents[1]/'.github/workflows/procedure-pages.yml').read_text()
    assert "PROCEDURE_BATCH_EDITION: ''" in text and "PROCEDURE_BATCH_RELEASE: '0'" in text
    import textwrap
    code = textwrap.dedent(text.split("<<'PYTHON'")[1].split('\n',1)[1].split('PYTHON')[0])
    def plan(edition='', areas=''):
        env = dict(os.environ, IN=areas, FORCE='false', PROCEDURE_BATCH_EDITION=edition,
                   PROCEDURE_SOURCE_SHA='f'*64, PROCEDURE_REPORT_DAY='2026-01-01')
        out = subprocess.check_output([sys.executable,'-c',code],env=env,text=True)
        return json.loads(out.split('batches=')[1])
    assert plan() == [dict(area='', phase='', slot=0)]
    assert [j['area'] for j in plan('', 'a,b; c')] == ['a,b','c']
    assert [j['phase'] for j in plan('fixture1')] == ['stage']*5+['render']
    with pytest.raises(subprocess.CalledProcessError):
        plan('fixture1', 'a')
