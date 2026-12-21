import json,sys,os,runpy,duckdb,pytest
from pathlib import Path
from unittest.mock import patch,Mock
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'site'))
import network_attribution as attr

def test_old():
 q=duckdb.connect().execute
 sql=attr.network([])
 for value,expected in [('Mixed | Names','Network unverified'),('OUT OF NETWORK','Network unverified'),('West','West'),(None,'Network unverified')]:
  assert q(f'select {sql} from (select ?::varchar network_name) m',[value]).fetchone()[0]==expected
 with pytest.raises(ValueError):attr.network(['price_network'])

@pytest.mark.parametrize('enabled',[False,True])
@pytest.mark.parametrize('strict',[False,True])
def test_pipeline(tmp_path,monkeypatch,enabled,strict):
 path=ROOT/'insurers/pipeline'
 sys.path.insert(0,str(path))
 reader=Path(os.environ.get('TEST_MRFROWS',str(path/'mrfrows/mrfrows')))
 if not reader.is_file():pytest.skip('compile mrfrows first')
 monkeypatch.setenv('NETWORK_TRACE','1' if enabled else '0')
 mod=runpy.run_path(str(path/'06f_full_extract.py'))
 func=mod['extract'];g=func.__globals__
 for k in ['RATES','MEMB','CODES','CENSUS']:g[k]=tmp_path/k
 g.update(DATA=tmp_path,BIN=reader)
 group=dict(npi=[1234567890],tin=dict(type='ein',value='123456789'))
 refs=[dict(provider_group_id=i,network_name=[n],provider_groups=[group]) for i,n in enumerate(['North','South'],1)]
 rates=[dict(provider_references=r,negotiated_prices=[dict(negotiated_rate=a,negotiated_type='negotiated',billing_class='professional')]) for r,a in [([1],12),([2],25),([1,2],90)]]
 obj=dict(reporting_entity_name='Fixture',last_updated_on='2026-12-01',provider_references=refs,in_network=[dict(billing_code_type='CPT',billing_code='12345',negotiated_rates=rates)])
 f=tmp_path/'fixture.json';f.write_text(json.dumps(obj))
 mock=Mock();mock.Process.return_value.exitcode=0
 with patch('multiprocessing.get_context',return_value=mock):
  func(f,dict(npis={'1234567890'},network='Fixture'))
 q=duckdb.connect().execute
 loc=g['RATES']/'fixture.parquet';mem=attr.membership(g['MEMB']/'fixture.parquet','true')
 cols={x[0] for x in q(f"describe from '{loc}'").fetchall()}
 assert ('price_reference_map' in cols)==enabled
 result=q(f"select negotiated_rate,{attr.network(cols)} from '{loc}' r left join {mem} m using(npi,tin) order by 1").fetchall()
 assert result==[(12,'North' if enabled else 'Network unverified'),(25,'South' if enabled else 'Network unverified'),(90,'Network unverified')]

 # Run the actual stage A SQL against the extractor output.
 import textwrap,blues
 source=(ROOT/'site/every_code.py').read_text()
 env=dict(con=duckdb.connect(),blues=blues,loc=loc,locm=g['MEMB']/'fixture.parquet',
          pf='true',mj=True,FR=True,STRICT_SELECTION=strict,TRACE=enabled,network_attribution=attr,tag='fixture',log=Mock())
 import ast
 for stmt in ast.parse(source).body:
  if isinstance(stmt,ast.Assign) and getattr(stmt.targets[0],'id',None) in ('SHORT','NET','KEY','TYPE'):
   exec(compile(ast.Module([stmt],[]),'every_code.py','exec'),env)
 if enabled:env['NET']='network_name'
 exec(textwrap.dedent(source[source.index('        mem = f"'):source.index("        sd = D / f'stage/src=")]),env)
 if enabled:
  assert env['held']==1
  assert env['con'].execute("select v,net from r2 order by v").fetchall()==[(12,'North'),(25,'South')]
 else:
  assert env['con'].execute("select count(*) from r2").fetchone()==(3,)

def test_legacy_ambiguity(tmp_path):
 q=duckdb.connect().execute
 path=tmp_path/'members.parquet'
 q(f"""copy (select * from (values ('1','a','A'),('1','a','B'),('2','b','B'),('2','b','B'),('3','c','IN NETWORK | OUT OF NETWORK')) as t(npi,tin,network_name)) to '{path}' (format parquet)""")
 assert q(f"select npi,{attr.network(set())} from {attr.membership(path,'true')} m order by npi").fetchall()==[('1','Network unverified'),('2','B'),('3','Network unverified')]

def test_hold_before_comparison():
    con = duckdb.connect()
    con.execute("""create temp view candidate_rates as select * from
        (values ('West',12),('Network unverified',99)) t(net,v)""")
    assert attr.hold_unverified(con) == 1
    assert con.execute('select * from r2').fetchall() == [('West',12)]
    assert con.execute('select count(*) from candidate_rates').fetchone() == (2,)


def test_saved_trace():
    import ast
    tree = ast.parse((ROOT/'site/every_code.py').read_text())
    stmt = next(x for x in tree.body if isinstance(x,ast.Assign) and
                getattr(x.targets[0],'id',None)=='TRACE')
    for saved, ambient, expected in [(None,'1',True),({},'1',False),
                                     ({'env':{'NETWORK_TRACE':'1'}},'0',True)]:
        ns = dict(BENV=saved,E={'NETWORK_TRACE':ambient})
        exec(compile(ast.Module([stmt],[]),'every_code.py','exec'),ns)
        assert ns['TRACE'] is expected


def test_update_keeps_original_mode():
    import ast
    tree=ast.parse((ROOT/'site/orchestrate_states.py').read_text())
    fn=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='base_rules')
    s3=Mock()
    s3.get_paginator.return_value.paginate.return_value=[]
    getj=Mock(return_value={'env':{'NETWORK_TRACE':'1','FIELDRULES':'1'}})
    ns=dict(s3=s3,B='test',REBUILD={'from':'base'},getj=getj)
    exec(compile(ast.Module([fn],[]),'test','exec'),ns)
    state={}
    assert ns['base_rules'](state,'west')=='1'
    getj.return_value={}
    assert ns['base_rules'](state,'west')=='1'
    assert ns['base_rules'](state,'east')==''
    assert state['base_network_trace']=={'west':True,'east':False}
