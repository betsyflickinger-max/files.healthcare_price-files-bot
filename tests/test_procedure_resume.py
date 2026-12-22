import datetime
import json
from types import SimpleNamespace
from io import BytesIO
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import procedure_batches as pb
import procedure_exports as pe
import procedure_pages as pp


class Absent(Exception):
    response={'Error':{'Code':'NoSuchKey'}}


class Memory:
    def __init__(self):
        self.files={}

    def get_object(self, Bucket, Key):
        if Key not in self.files:
            raise Absent()
        body,meta=self.files[Key]
        return dict(Body=BytesIO(body),Metadata=meta,ContentLength=len(body))

    def put_object(self,Bucket,Key,Body,Metadata):
        assert Key.startswith('private/procedure-batches/')
        self.files[Key]=(Body,Metadata)


def batch(store,version='a',clock=lambda:0):
    return pb.Batch(store,'fake','snapshot1',version,clock)


def test_full_restart_and_final_barrier():
    store=Memory()
    plan=['city-'+str(j) for j in range(107)]
    calls=[]
    for attempt in range(6):
        b=batch(store)
        b.bind(plan)
        try:
            for city in plan:
                rows=b.restore(city,['123'])
                if rows is None:
                    calls.append(city)
                    b.save(city,['123'],{'123':dict(code='123',csv=[[city]])})
                else:
                    assert rows['123']['csv']==[[city]]
            b.complete()
        except pb.Pending:
            assert attempt<5
        else:
            assert attempt==5
    assert calls==plan


def test_incomplete_or_changed():
    s=Memory()
    b=batch(s)
    b.bind(['a'])
    with pytest.raises(ValueError):
        b.save('a',['x'],{})
    with pytest.raises(ValueError):
        b.complete()
    with pytest.raises(ValueError):
        batch(s,'other').bind(['a'])
    with pytest.raises(ValueError):
        batch(s).bind(['b'])
    b.save('a',['x'],{'x':dict(code='x',csv=None)})
    key=b.root+'a.json.gz'
    s.files[key]=(b'bad',s.files[key][1])
    b=batch(s)
    b.bind(['a'])
    with pytest.raises(ValueError):
        b.restore('a',['x'])


def test_budget_and_time():
    t=[0]
    b=batch(Memory(),clock=lambda:t[0])
    b.bind(['a'])
    t[0]=190*60
    with pytest.raises(pb.Pending):
        b.restore('a',[])
    b.max_bytes=1
    with pytest.raises(ValueError):
        b.save('a',[],{})


def test_exports(monkeypatch):
    monkeypatch.delenv('PROCEDURE_EXPORT_GUARD',raising=False)
    assert not pe.enabled()
    assert 'export:none' in pe.mark('html',None)
    data=pe.csv_bytes(dict(name='Test',type='CPT',code='123',csv=[['a,b','2']]),
                      dict(name='Place'),datetime.date(2026,1,1),dict(name='Test'))
    assert data.endswith(b'"a,b",2\r\n')
    assert pb.digest(data) in pe.mark('html',data)
    with pytest.raises(ValueError):
        pe.mark(pe.mark('html',None),data)


def test_full_gate(tmp_path,monkeypatch):
    root=tmp_path/'site'
    areas=[dict(slug=k,path=k,name=k) for k in ['first','second','third']]
    for a in areas:
        folder=root/a['slug']
        folder.mkdir(parents=True)
        (folder/'index.html').write_text('test')
    (root/'cities.json').write_text(json.dumps(areas))
    (tmp_path/'codes89.csv').write_text('code\n123\n')
    monkeypatch.setattr(pp,'HERE',str(tmp_path))
    monkeypatch.setattr(pp,'SITE',dict(origin='https://example.invalid',name='Example'))
    monkeypatch.setitem(sys.modules,'more_pages',SimpleNamespace())
    for fn in ['site_settings','area_index','national_procedure','costs_index','patch_home',
               'national_section','patch_notes','placeholder_notes','about_page','area_state']:
        monkeypatch.setattr(pp,fn,lambda *args:'')
    monkeypatch.setattr(pp,'page_data',lambda p:({'codes':{'123':{'name':'Demo'}},'fac':[]},'',p))
    monkeypatch.setattr(pp,'load_slugs',lambda *args:{'123':'demo'})
    monkeypatch.setenv('PROCEDURE_EXPORT_GUARD','1')
    rendered=[]
    def render(area,s,*args):
        rendered.append(area['slug'])
        assert s['csv']==[[area['slug']]]
        return 'demo'
    monkeypatch.setattr(pp,'procedure_page',render)
    monkeypatch.setattr(pp,'summarize',lambda d,c,t,*args:dict(code=c,name='Demo',type='CPT',cat='',any=True,csv=[[t]]))
    calls=[]
    def get(a,kind,c):
        if kind=='t':
            calls.append(a['slug'])
            if calls==['first','second']:
                raise TimeoutError
        return a['slug']
    store=SimpleNamespace(local_medicare=lambda *a:{},provider_states=lambda *a:{},
                          proof=lambda *a:(None,None),get=get)
    s=Memory()
    for err in [TimeoutError,pb.Pending]:
        with pytest.raises(err):
            pp.build(str(tmp_path),store,batch=batch(s))
        assert not rendered
    result=pp.build(str(tmp_path),store,batch=batch(s))
    assert result['pages']==3 and calls==['first','second','second','third']
    assert rendered==['first','second','third']
    for k in rendered:
        path=root/'costs'/k/'demo'
        assert k in (path/'prices.csv').read_text()
        assert '<!--procedure-export:' in (path/'index.html').read_text()


def test_release_preserved(tmp_path):
    import procedure_release as pr
    original='  const bare = true;'
    active='const VERSION_ROOT = "test";\nconst PAIRS = {"test/item":["abc",null]};\n'
    path=tmp_path/'functions/costs/[[path]].js'
    path.parent.mkdir(parents=True)
    path.write_text(active)
    with pytest.raises(ValueError):
        pr.checked_router(tmp_path,original)
    (tmp_path/'procedure-release.json').write_text(json.dumps(
        dict(active=pb.digest(active.encode()),original=pb.digest(pe.guarded(original).encode()),count=1)))
    assert pr.checked_router(tmp_path,original)==(active,{'test/item'})
    path.write_text(active+' ')
    with pytest.raises(ValueError):
        pr.checked_router(tmp_path,original)
