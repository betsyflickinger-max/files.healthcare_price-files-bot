"""Read-only admission checks for site machines. No worker lifecycle calls."""
import json
import math
from pathlib import Path


def price(value):
    if isinstance(value, bool):
        raise ValueError('invalid hourly rate')
    rate = float(value)
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError('invalid hourly rate')
    return rate


def catalog(get):
    """Follow the reported count using only fixed provider routes."""
    result = {}
    total = None
    for page in range(1, 51):
        data = get(f'/sizes?per_page=200&page={page}')
        count = data['meta']['total']
        if type(count) is not int or count < 1 or count > 10000:
            raise ValueError('invalid catalog count')
        if total is not None and total != count:
            raise ValueError('catalog changed')
        total = count
        if not data['sizes']:
            break
        for item in data['sizes']:
            slug = item['slug']
            if not isinstance(slug, str) or not slug or slug in result:
                raise ValueError('invalid or duplicate size')
            result[slug] = item
        if len(result) == total and not data.get('links', {}).get('pages', {}).get('next'):
            return result
        if len(result) >= total:
            break
    raise ValueError('incomplete catalog')


def month_hold():
    """The price file hold is global until a reviewed release."""
    from pathlib import Path
    try:
        h = json.loads(Path(__file__).with_name('month_hold.json').read_text())
        if type(h['hold']) is bool:
            return ['files-first'] if h['hold'] else []
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return ['hold configuration unavailable or invalid']


def admission(scope):
    """Check before work and again at launch. FORCE only skips insurer readiness."""
    if scope == 'nc':
        return 'NC storage failures require a separately reviewed restart'
    return ', '.join(month_hold()) or None
