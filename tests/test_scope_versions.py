from pathlib import Path
import runpy,sys,datetime,hashlib
from unittest.mock import Mock
import pytest
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'site'))
import scope_versions as versions

def test_queue_pin(monkeypatch):
 launch=runpy.run_path(str(root/'insurers/bot.py'))['launch']
 g=launch.__globals__
 g.update(SCOPE='az',P='test/',fill=Mock(),fleet=Mock())
 store=Mock()
 def submit():
  launch(store,'test',{'x':dict(status='queued',next_url='https://example.org/test',machine_group='small',slot='x',network_label='X')},datetime.datetime.now(),False)
  return g['fleet'].put_job.call_args.args[-1]
 monkeypatch.delenv('PROVIDER_VERSION_AZ',raising=False)
 old=submit()
 monkeypatch.setenv('PROVIDER_VERSION_AZ','a'*64)
 new=submit()
 assert new['scope_key']==versions.key('az','a'*64)
 assert new['scope_sha256']=='a'*64
 assert old['scope_key']=='data/scope/az_npis_all.parquet' and 'scope_sha256' not in old
 monkeypatch.setenv('PROVIDER_VERSION_AZ','bad')
 with pytest.raises(ValueError):submit()
 assert g['fleet'].put_job.call_count==2

def test_checksum(tmp_path):
 p=tmp_path/'list'
 p.write_bytes(b'one')
 digest=hashlib.sha256(b'one').hexdigest()
 versions.verify(p,digest)
 p.write_bytes(b'two')
 with pytest.raises(ValueError):versions.verify(p,digest)

def test_rate_roster_pair(monkeypatch,tmp_path):
 import importlib,time,duckdb
 for k in ('R2_ACCOUNT_ID','R2_ACCESS_KEY_ID','R2_SECRET_ACCESS_KEY','R2_BUCKET'):
  monkeypatch.setenv(k,'local')
 sys.path.insert(0,str(root/'insurers'))
 import worker
 w=importlib.reload(worker)
 monkeypatch.setattr(w,'DATA',tmp_path)
 client=Mock()
 monkeypatch.setattr(w,'s3',client)
 rates=tmp_path/'rates.parquet';members=tmp_path/'members.parquet'
 duckdb.sql(f"copy (select 'x' reporting_entity_name,'2026-01-01' last_updated_on) to '{members}' (format parquet)")
 rates.write_bytes(members.read_bytes())
 w.publish({'scope_sha256':'a'*64},'data/az/','fixture',{},rates,members,{},None,time.time())
 calls=client.upload_file.call_args_list
 assert len(calls)==2
 a,b=[c.kwargs['ExtraArgs']['Metadata'] for c in calls]
 assert a==b and a['scope-sha256']=='a'*64 and a['collection-id']

def test_batch():
 names=["a,b","name's value", "特殊"]
 pins={n:hashlib.sha256(n.encode()).hexdigest() for n in names}
 packet=versions.pack(names,pins)
 assert "'" not in packet
 assert versions.unpack(packet)==(names,pins)
 with pytest.raises(ValueError):versions.unpack(packet[:-4])
 with pytest.raises(ValueError):versions.pack(names+names,pins)
 with pytest.raises(KeyError):versions.pack(names,{})
