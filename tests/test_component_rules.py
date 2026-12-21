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
            self.assertIn("st['components'] = bool(st['fieldrules'])", script)
            self.assertIn("['COMPONENT_RULES'] = '1'", script)


if __name__ == '__main__':
    unittest.main()
