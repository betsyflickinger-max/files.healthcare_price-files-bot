from pathlib import Path
import sys
import copy
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import procedure_pages as pp


def sample():
    d = dict(codes={'90832':dict(name='Test', cat='Behavioral health', type='CPT')},
             nets=[pp.AETNA_SELECTOR], dates=['2026-10-05','2026-11-05'],
             urls=[pp.AETNA_DISPUTED,pp.AETNA_DISPUTED.replace('2026-10-05','2026-11-05')],
             fac=[[f'Provider {j}', 'City', 'P'] for j in range(9)])
    f = {str(j):[[0,1,0,100+j,0,0 if j==4 else 1,0 if j==4 else 1]] for j in range(9)}
    return d, {'f':f}


def test_mixed_interior_only():
    d,t = sample()
    original = copy.deepcopy((d,t))
    s = pp.summarize(d,'90832',t,None)
    assert s['networks'][0]['plan']=='Network unverified'
    assert s['networks'][0]['n']==9
    assert [s['lo']['v'],s['hi']['v']]==[100,108]
    assert s['gap'] is None
    assert [r[6] for r in s['csv'] if r[5]=='Network unverified']==[104]
    assert sum(r[5]=='Open Access Select' for r in s['csv'])==8
    assert original==(d,t)


@pytest.mark.parametrize('mode',['other month','sibling','other insurer','different host'])
def test_exact_selector_and_source(mode):
    d,t=sample()
    if mode=='other month':
        d['urls'][0]=d['urls'][1]
    if mode=='sibling':
        d['nets'][0]+=': 102 employers (pl-4hi)'
    if mode=='other insurer':
        d['nets'][0]='Example|Open Access Select'
    if mode=='different host':
        d['urls'][0]=d['urls'][0].replace('mrf.healthsparq.com','example.invalid')
    s=pp.summarize(d,'90832',t,None)
    assert s['networks'][0]['plan']==d['nets'][0].split('|')[1]
    assert all(r[5]!='Network unverified' for r in s['csv'])
    assert s['gap']


def test_doctor_and_facility_must_not_be_combined():
    d,t=sample()
    d['codes']['90832']['cat']='Other'
    for j,fac in enumerate(d['fac']):
        fac[0]=f'Example {j}, MD'
    d['fac'].append(['Example Hospital','City','H'])
    t['f']['9']=[[0,0,0,500,0,1,1]]
    s=pp.summarize(d,'90832',t,None)
    assert s['kind']=='fac'
    assert s['networks'][0]['doc_mid'] is None
    assert not pp.allin_html(s)
    assert s['csv'][0][5]=='Open Access Select'
    d['urls'][0]=d['urls'][1]
    control=pp.summarize(d,'90832',t,None)
    assert control['networks'][0]['doc_mid']==104
