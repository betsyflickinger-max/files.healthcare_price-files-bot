import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'site'))
import network_labels as labels


def page(url, key=labels.AETNA_KEY):
    data = json.dumps(dict(nets=[key], urls=[url]))
    return '\n'.join(['<script type="application/json" id="data">' + data + '</script>',
                      labels.MAP, labels.SCOPE, labels.MESSAGE, labels.LINK])


def test_exact_dated_source_only():
    for other in ('2026-09-05', '2026-11-05'):
        html = page(labels.AETNA_FILE.replace('2026-10-05', other))
        assert labels.correct(html) == html
    sibling = page(labels.AETNA_FILE, labels.AETNA_KEY + ': other employers')
    assert labels.correct(sibling) == sibling


def test_upgrade_and_preserve_keys():
    raw = page(labels.AETNA_FILE)
    fixed = labels.correct(raw)
    assert fixed.startswith(raw.split(labels.MAP)[0])
    assert labels.AETNA_DISPLAY != labels.DISPLAY
    for fragment in (labels.AETNA_DISPLAY, labels.SCOPED, labels.NOTICE, labels.ALIAS):
        assert fixed.count(fragment) == 1
    assert labels.correct(fixed) == fixed
    cached = fixed.replace(labels.AETNA_DISPLAY, labels.DISPLAY)
    assert labels.correct(cached) == fixed
    with pytest.raises(ValueError):
        labels.correct(cached + labels.DISPLAY)
    with pytest.raises(ValueError):
        labels.correct(raw.replace(labels.MAP, ''))
