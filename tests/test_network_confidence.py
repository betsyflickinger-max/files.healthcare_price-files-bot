import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
from network_confidence import classify, pairs, tile

KEY = 'Example|Plan (111_22B0)'
URL = 'https://example.org/2026-10_111_22B0_rates.json.gz'
PROOF = pairs([KEY], [URL])


def test_evidence_order():
    assert classify(KEY, [URL], local=PROOF, other=PROOF) == 'build'
    assert classify(KEY, [URL], other=PROOF) == 'cross'
    assert classify(KEY, [URL], identifier='111_22B0') == 'identifier'
    assert classify(KEY, [URL], local=PROOF, conflict=True) == 'unverified'
    assert classify(KEY, [URL], local=pairs([KEY], [URL, None])) == 'unverified'


@pytest.mark.parametrize('url', [URL+'?edition=2', URL.replace('10_', '12_'), '', 'https://', None])
def test_exact_url(url):
    assert classify(KEY, [url], local=PROOF) == 'unverified'


def test_only_filename_and_full_identifier():
    for url in [URL.replace('22B0', '22B00'), 'https://example.org/path?id=111_22B0']:
        assert classify(KEY, [url], identifier='111_22B0') == 'unverified'
    assert classify('Other|Plan', [URL], identifier='111_22B0') == 'unverified'


def test_do_not_infer_pairs():
    assert not pairs([KEY, 'Example|Two'], [URL, URL+'2'])
    assert not pairs([KEY], [])
    assert classify(KEY, [URL], local=pairs(['Example|Two'], [URL])) == 'unverified'


@pytest.mark.parametrize('key,level', [('A|B | C', 'grouped'), ('A|Network unverified', 'unverified'),
                                       ('Molina|Marketplace (Texas)', 'unverified'), ('A|', 'unverified')])
def test_uncertainty_overrides_lookup(key, level):
    assert classify(key, [URL], local=pairs([key], [URL])) == level


def test_tile_is_minimal():
    args = dict(market='Example', state='TX', key=KEY, as_of='2026-11-02',
                build='Example 2026-11', urls=[URL], local=PROOF)
    t = tile(**args)
    assert t['network_confidence'] == dict(version=1, level='build', build=args['build'])
    assert URL not in str(t) and t['places'] == ['US', 'TX']
    with pytest.raises(ValueError):
        tile(**dict(args, build=''))
