"""Texas publish retry (Dec 5, 2026): a Texas city page whose publish step fails is tried again on later runs, up to
PUBLISH_TRIES times in all. Before this, Wichita Falls was marked failed once and never retried, and the run's stage went
to 'done'. Runs site/hosp_area.py run() against an in-memory orchestrator; city_page.py is faked."""
import copy, importlib, json, os, sys, types, unittest
from unittest import mock

SITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'site')


class FakeO(types.SimpleNamespace):
    def __init__(self, areas, h2_done):
        super().__init__(BID='hosp-tx-2026-11', SP='site/builds/hosp-tx-2026-11/', logs=[])
        self.files = {}
        for a in h2_done:
            self.files[f'{self.SP}h2/{a}.json'] = {}
        self.files[self.SP + 'areas.json'] = {a: {'prefix': a} for a in areas}
        self.files[self.SP + 'state.json'] = {'stage': 'publish', 'areas': areas, 'published': {}, 'names_fixed': True}

    def getj(self, path, default=None):
        return copy.deepcopy(self.files.get(path, default))

    def putj(self, path, value):
        self.files[path] = copy.deepcopy(value)

    def ls(self, prefix):
        return [k for k in self.files if k.startswith(prefix)]

    def log(self, *a):
        self.logs.append(' '.join(str(x) for x in a))


def load_hosp_area():
    sys.path.insert(0, SITE)
    try:
        return importlib.reload(importlib.import_module('hosp_area'))
    finally:
        sys.path.pop(0)


def fake_city_page(results):
    """results: area -> list of return codes, one per call; the last code repeats."""
    calls = {}

    def run(cmd, **kw):
        area = cmd[2]
        seq = results[area]
        rc = seq[min(calls.get(area, 0), len(seq) - 1)]
        calls[area] = calls.get(area, 0) + 1
        return types.SimpleNamespace(returncode=rc, stdout='', stderr='' if rc == 0 else 'publish error: test\n')
    run.calls = calls
    return run


class TexasPublishRetry(unittest.TestCase):
    def setUp(self):
        self.h = load_hosp_area()
        self.patches = [mock.patch.object(self.h, 'fix_names', lambda *a, **k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_once(self, O, results):
        fake = fake_city_page(results)
        with mock.patch.object(self.h.subprocess, 'run', fake), mock.patch.dict(sys.modules, {'orchestrate': O}):
            self.h.run()
        return fake

    def st(self, O):
        return O.files[O.SP + 'state.json']

    def test_failed_page_is_retried_on_the_next_run(self):
        O = FakeO(['abilene', 'wichita-falls'], ['abilene', 'wichita-falls'])
        self.run_once(O, {'abilene': [0], 'wichita-falls': [1]})
        self.assertEqual(self.st(O)['published']['wichita-falls'], 'failed: page not published (try 1 of 3)')
        self.assertIn('publish error', self.st(O)['publish_errors']['wichita-falls'])
        self.assertEqual(self.st(O)['stage'], 'publish', 'a failed page keeps the stage open for a retry')
        fake = self.run_once(O, {'abilene': [0], 'wichita-falls': [0]})
        self.assertEqual(fake.calls.get('abilene'), None, 'a live page is not published again')
        self.assertEqual(self.st(O)['published']['wichita-falls'], 'live with hospitals')
        self.assertNotIn('wichita-falls', self.st(O)['publish_errors'])
        self.assertEqual(self.st(O)['stage'], 'done')

    def test_done_stage_with_a_failed_page_gets_its_retry(self):
        # Wichita Falls as it stood on Dec 5: stage 'done', one failed entry from the old code (no try count yet)
        O = FakeO(['wichita-falls'], ['wichita-falls'])
        O.files[O.SP + 'state.json'].update(stage='done', published={'wichita-falls': 'failed: kept the page without hospitals'})
        fake = self.run_once(O, {'wichita-falls': [0]})
        self.assertEqual(fake.calls.get('wichita-falls'), 1, 'the old failure is retried once')
        self.assertEqual(self.st(O)['published']['wichita-falls'], 'live with hospitals')
        self.assertEqual(self.st(O)['stage'], 'done')

    def test_gives_up_after_publish_tries(self):
        O = FakeO(['wichita-falls'], ['wichita-falls'])
        results = {'wichita-falls': [1]}
        for expected_try in (1, 2, 3):
            self.run_once(O, results)
            self.assertEqual(self.st(O)['published']['wichita-falls'], f'failed: page not published (try {expected_try} of 3)')
        fake = self.run_once(O, results)
        self.assertIsNone(fake.calls.get('wichita-falls'), 'no fourth try')
        self.assertEqual(self.st(O)['stage'], 'done', 'after the last try the stage is done and the failure stays on record')
        self.assertEqual(self.st(O)['published']['wichita-falls'], 'failed: page not published (try 3 of 3)')

    def test_area_not_built_yet_is_left_alone(self):
        O = FakeO(['abilene', 'wichita-falls'], ['abilene'])
        fake = self.run_once(O, {'abilene': [0], 'wichita-falls': [1]})
        self.assertIsNone(fake.calls.get('wichita-falls'))
        self.assertEqual(self.st(O)['stage'], 'done')


if __name__ == '__main__':
    unittest.main()
