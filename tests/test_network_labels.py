import ast
from pathlib import Path
import sys
from types import SimpleNamespace

import duckdb
import pytest

SITE = Path(__file__).resolve().parents[1] / 'site'
sys.path.insert(0, str(SITE))
import audit_gate
import network_labels as labels


def sample():
    return '\n'.join([labels.LEGACY,labels.MAP,labels.SCOPE,labels.MESSAGE,labels.LINK])


def test_cached_page():
    page = sample()
    fixed = labels.correct(page)
    assert labels.DISPLAY in fixed and labels.NOTICE in fixed
    assert labels.SCOPED in fixed and labels.ALIAS in fixed
    assert labels.correct(fixed) == fixed
    assert labels.correct('Other|Marketplace (Texas)') == 'Other|Marketplace (Texas)'
    with pytest.raises(ValueError):
        labels.correct(page.replace(labels.MAP, ''))


@pytest.mark.parametrize('blocked', [True, False])
def test_publish_gate(tmp_path,monkeypatch,blocked):
    report = dict(n={'bad': 1} if blocked else {}, ex=[])
    rules = SimpleNamespace(audit_area=lambda args: report, LEVEL={'bad':'Critical'})
    monkeypatch.setitem(sys.modules,'audit_rules',rules)
    monkeypatch.delenv('AUDIT_GATE',raising=False)
    p = tmp_path / 'page.html'
    p.write_text(sample())
    ok, msg, _ = audit_gate.check(p,'example','/price-finder/',{})
    assert ok == (not blocked), msg
    assert p.read_text() == (sample() if blocked else labels.correct(sample()))


@pytest.mark.parametrize('issuer,label,network,source,expected',[
    ('Molina Ohio','File','IN NETWORK PROVIDER','test','Network unverified'),
    ('Molina Texas','File','OUT OF NETWORK','test','Network unverified'),
    ('Aetna','Aetna Network A','B','test','Network A'),
    ('Centene','Ambetter Network A','B','test','Network A'),
    ('Oscar','File','Individual Texas HMO','test','Individual HMO'),
    ('Cigna','File','IFP TEXAS CONNECT','test','IFP Texas Connect (marketplace)'),
    ('Cigna','File','NATIONAL OAP','test','Open Access Plus'),
    ('Cigna','File','PATHWELL OAP','test','Pathwell OAP'),
    ('Cigna','File','LOCALPLUS','test','LocalPlus'),
    ('Blue','File','BCBSTX Plan','test','Plan'),
    ('Wellpoint','File','A','TX_JBLXMED0001','Texas Essential (marketplace)'),
    ('Other','File','A','test','A'),
])
def test_product_case(issuer,label,network,source,expected):
    tree = ast.parse((SITE/'every_code.py').read_text())
    sql = next(ast.literal_eval(x.value) for x in tree.body if isinstance(x,ast.Assign)
               and getattr(x.targets[0],'id',None)=='NET')
    result = duckdb.connect().execute(f'''select {sql} from (select ? reporting_entity_name,
        ? file_label, ? network_name, ? source_file)''',[issuer,label,network,source]).fetchone()
    assert result == (expected,)


def test_price_index_compatibility():
    tree = ast.parse((SITE/'every_code.py').read_text())
    assignment = next(x for x in ast.walk(tree) if isinstance(x,ast.Assign)
                      and getattr(x.targets[0],'id',None)=='projection')
    for trace in (True, False):
        env = {'TRACE': trace}
        exec(compile(ast.Module([assignment],[]),'every_code.py','exec'),env)
        rows = duckdb.connect().execute(f"""select {env['projection']} from (values
            ('Molina','Network unverified',1), ('Molina','Named plan',2),
            ('Other','Network unverified',3)) t(ins,net,v) order by v""").fetchall()
        assert rows == [('Molina','Network unverified' if trace else 'Marketplace (Texas)',1),
                        ('Molina','Named plan',2),('Other','Network unverified',3)]
