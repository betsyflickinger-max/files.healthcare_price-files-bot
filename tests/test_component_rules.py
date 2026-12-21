"""Exercise the publisher definitions without starting a worker or opening storage."""
import ast
import re
import unittest
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'site/every_code.py').read_text()


def rules(enabled=True, field=True):
    ns = dict(COMPONENTS=enabled, FR=field, CUT='2026-12-01', re=re)
    exec(SOURCE[SOURCE.index('MOD = {'):SOURCE.index('def provider(npi):')], ns)
    tree = ast.parse((ROOT / 'dashboard/build_prices.py').read_text())
    check = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'partial_fee')
    exec(compile(ast.Module(body=[check], type_ignores=[]), 'dashboard', 'exec'), ns)
    return ns


class ComponentRules(unittest.TestCase):
    def test_selection(self):
        for enabled, field, expected in [(False, False, 100), (False, True, 10), (True, True, 100)]:
            r = rules(enabled, field)
            rows = [(10, 'a', '56', 'outpatient', 'derived'), (100, 'a', '', 'outpatient', 'derived')]
            self.assertEqual(r['hpick'](rows)[0], expected)
            self.assertEqual(r['hpick'](rows[:1])[0], 10)
            self.assertEqual(len(rows), 2)
            with duckdb.connect() as c:
                c.execute("create table x(v int, modi varchar, st varchar, nt varchar)")
                c.executemany("insert into x values (?, ?, ?, ?)", [(a, *b) for a, _, *b in rows])
                self.assertEqual(c.execute('select v from x order by ('+r['HR_SQL']+'), v limit 1').fetchone()[0], expected)

    def test_labels_and_reporting(self):
        for enabled in (False, True):
            r = rules(enabled)
            for m in ['56', 'GT|56', '55', '54', '26', 'tc', '52', '53', 'AS', '80', '81', '82']:
                label = r['label_str'](m, 'outpatient', 'derived', False)
                self.assertEqual(r['partial_fee']([label], [0]*11), enabled)
            for m in ['', 'LT', '50', '156', '560', 'AA']:
                self.assertFalse(r['partial_fee']([r['label_str'](m, '', 'derived', False)], [0]*11))
            self.assertFalse(r['partial_fee'](['partial service only'], [0]*10+[-1]))
            self.assertFalse(r['partial_fee']([], []))

    def test_sql_python_agree(self):
        r = rules()
        terms = ['negotiated', 'fee schedule', 'derived', 'per day', 'bundle',
                 'derived|exp:2026-11-30', 'derived|exp:2026-12-01']
        rows = [(m, s, t) for m in ['', '56', 'LT|55', '26', 'RT', 'AS', 'tc', '156']
                for s in ['outpatient', 'facility setting'] for t in terms]
        with duckdb.connect() as c:
            c.execute("create table x(modi varchar, st varchar, nt varchar)")
            c.executemany("insert into x values (?, ?, ?)", rows)
            for m, s, t, rank in c.execute('select *, '+r['HR_SQL']+' from x').fetchall():
                self.assertEqual(rank, r['_hr']((10, '', m, s, t)))
                self.assertLess(rank, 9)
        full = (100, '', '', 'outpatient', 'derived')
        part = (10, '', '56', 'outpatient', 'negotiated')
        self.assertEqual(r['hpick']([part, full]), full)
        expired = (*full[:-1], 'derived|exp:2026-11-30')
        self.assertEqual(r['hpick']([part, expired]), part)

    def test_pinned(self):
        self.assertIn("'COMPONENT_RULES'", SOURCE.split('KEEP = (')[1].split(')')[0])
        for name in ('orchestrate', 'orchestrate_tx', 'orchestrate_states'):
            script = (ROOT / ('site/'+name+'.py')).read_text()
            self.assertIn("st['components'] = 3 if st['fieldrules'] else 0", script)
            self.assertIn("['COMPONENT_RULES'] = str(int(", script)



class ComparableFees(unittest.TestCase):
    def setUp(self):
        self.ns = rules(2)
        self.a = (10, 'billing-a', '56', 'outpatient', 'derived', '2026-10-01', 'file-a')
        self.b = (100, 'billing-a', '', 'outpatient', 'derived', '2026-10-01', 'file-a')

    def test_intervening_modifier(self):
        discontinued = (50, 'billing-a', '73', *self.b[3:])
        rows = [self.a, discontinued, self.b]
        self.assertEqual(rules(1)['choose_fee'](rows, 0), (discontinued, ''))
        self.assertEqual(self.ns['choose_fee'](rows, 0), (self.b, ''))
        self.assertEqual(self.ns['choose_fee'](rows[:2], 0)[0], self.a)
        self.assertTrue(self.ns['choose_fee'](rows[:2], 0)[1])
        self.assertEqual(self.ns['choose_fee']([self.a,self.b,self.b],0), (self.b,''))
        self.assertTrue(self.ns['choose_fee']([self.a,self.b],1)[1])

    def test_different_context_and_conflict(self):
        for idx, val in [(1,'billing-b'), (3,'inpatient'), (4,'derived|exp:2027-02-01'),
                         (5,'2026-10-02'), (6,'file-b'), (0,99999)]:
            altered = list(self.b)
            altered[idx] = val
            for rows in ([self.a,tuple(altered)], [self.a,self.b,tuple(altered)]):
                winner, hold = self.ns['choose_fee'](rows,0)
                self.assertEqual(winner, self.a)
                self.assertTrue(hold)
        self.assertTrue(self.ns['choose_fee']([self.a,self.b,(110,*self.b[1:])],0)[1])
        self.assertEqual(self.ns['choose_fee']([self.b,(110,*self.b[1:])],0),(self.b,''))

    def test_terms(self):
        for term in ['derived|exp:2026-11-30','fee schedule|exp:2027-02-30','per unit','bundle','', 'derived|exp:']:
            self.assertFalse(self.ns['basis_current'](term))
        self.assertTrue(self.ns['basis_current']('derived|exp:2026-12-01'))
        for mod in ['56|LT','73,74','99','QZ']:
            self.assertTrue(self.ns['choose_fee']([(10,self.a[1],mod,*self.a[3:]),self.b],0)[1])
            label = self.ns['hold_label'](self.ns['label_str'](mod,'outpatient','derived',False))
            self.assertTrue(self.ns['partial_fee']([label],[0]*11))

    def test_practice_query(self):
        r = self.ns
        r.update(dates=['2026-10-01'],urls=['file-a'])
        bounds, include = r['practice_bounds'](2)
        query = SOURCE.split('bounds, include = practice_bounds(COMPONENTS)')[1].split('f"""')[1].split('"""')[0]
        with duckdb.connect() as db:
            db.execute('create table x(code varchar,tin varchar,ni int,fee int,t int,pi int,v double,modi varchar,st varchar,nt varchar,di int,ui int,doc boolean)')
            db.execute('create table fl2(pi int,ni int,v double)')
            for pi, options in enumerate([[(10,'56'),(50,'73'),(100,'')],[(10,'56'),(100,''),(125,'')],[(10,'56')],[(100,'')]]):
                for amount, mod in options:
                    db.execute("insert into x values ('a','billing-a',1,0,0,?,?,?,'outpatient','derived',0,0,true)",[pi,amount,mod])
            for version in (0,1,2):
                bounds, include = r['practice_bounds'](version)
                result = db.execute(query.format(bounds=bounds, include=include, HR_SQL=rules(version)['HR_SQL'])).fetchall()
                self.assertEqual(sum(len(line[9]) for line in result),4)
                if version != 2:continue
                for line in result:
                    h, reason = r['practice_choice'](line[5],line[1],line[4],*line[10:])
                    for pi in line[9]:
                        self.assertEqual(bool(reason),pi in (1,2))
                        self.assertEqual(h['v'],10 if reason else 100)


    def test_competing_plain_amounts(self):
        r = rules(3)
        for extra in [(120,*self.b[1:]), (120,'other','',*self.b[3:]),
                      (120,'other','','inpatient','derived','2026-10-01','file-b')]:
            rows = [self.b]*12 + [extra]
            before = list(rows)
            self.assertEqual(r['choose_fee'](rows,0),(self.b,'competing amounts'))
            self.assertEqual(rows, before)
            self.assertEqual(rules(2)['choose_fee'](rows,0),(self.b,''))
            self.assertEqual(r['choose_fee'](rows,1),(self.b,''))
        for extra in [self.b, (100,'other','',*self.b[3:]), (120,'other','26',*self.b[3:])]:
            self.assertEqual(r['choose_fee']([self.b,extra],0),(self.b,''))

    def test_practice_conflicts(self):
        r = rules(3)
        r.update(dates=['2026-10-01'],urls=['file-a'])
        h = dict(v=100,modi='',st='outpatient',nt='derived',di=0,ui=0)
        for other, held in [(dict(h,v=120),True),(dict(h,st='inpatient'),False),(h,False)]:
            row, reason = r['practice_choice'](h,'a',0,h,other)
            self.assertEqual(row,h)
            self.assertEqual(bool(reason),held)
        self.assertEqual(r['practice_bounds'](3), r['practice_bounds'](2))

    def test_v3_keeps_component_rules_and_exclusions(self):
        r = rules(3)
        self.assertEqual(r['choose_fee']([self.a,self.b],0),(self.b,''))
        self.assertTrue(r['choose_fee']([self.a,self.b,(125,*self.b[1:])],0)[1])
        for label in ['', 'outpatient', 'derived']:
            self.assertTrue(r['partial_fee']([r['hold_label'](label)],[0]*11))
        self.assertIn("'comparison withheld' in lb_", (ROOT/'site/procedure_pages.py').read_text())
        self.assertIn("if COMPONENTS >= 2:\n    SORTV = '2'", SOURCE)

if __name__ == '__main__':
    unittest.main()
