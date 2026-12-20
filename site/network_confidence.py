"""Build private Research Desk tiles from file-level evidence, never from prices.

Pass the page's unmodified network key, exact source URLs, and lookup pairs
(network key, sole source URL) from the saved build and any comparison builds.
Do not form pairs by crossing lists from multi-source files.
"""
from datetime import date
import re
from urllib.parse import urlsplit

VERSION = 1


def pairs(keys, urls):
    """A lookup piece is usable only when every key refers to one source."""
    unique = set(urls)
    if len(unique) != 1 or not next(iter(unique)):
        return set()
    return {(key, next(iter(unique))) for key in keys}


def classify(key, urls, *, local=(), other=(), identifier='', conflict=False):
    """Report evidence for a label. No level establishes individual coverage."""
    if not isinstance(key, str) or conflict or key == 'Molina|Marketplace (Texas)':
        return 'unverified'
    insurer, _, name = key.partition('|')
    if not insurer.strip() or not name.strip() or name.strip().casefold() in {
            'network unverified', 'unknown', 'out of network', 'oon'}:
        return 'unverified'
    if '|' in name:
        return 'grouped'
    sources = set()
    for u in urls:
        if not isinstance(u, str):
            continue
        try:
            parsed = urlsplit(u)
            if parsed.scheme in ('http', 'https') and parsed.hostname and parsed.path:
                sources.add(u)
        except ValueError:
            continue
    if any(k == key and url in sources for k, url in local):
        return 'build'
    if any(k == key and url in sources for k, url in other):
        return 'cross'
    if identifier and re.fullmatch(r'(?:[A-Z]{2}|[0-9]{3})_[A-Z0-9]+', identifier):
        token = r'(?<![A-Za-z0-9])' + re.escape(identifier) + r'(?![A-Za-z0-9])'
        if re.search(token, name) and any(re.search(token, urlsplit(u).path.rsplit('/', 1)[-1])
                                          for u in sources):
            return 'identifier'
    return 'unverified'


def tile(*, market, state, key, as_of, build, urls, **evidence):
    """Return an optional tile for the private research_index.tiles array."""
    if not re.fullmatch('[A-Z]{2}', state) or not market.strip() or not build.strip():
        raise ValueError('Missing market, state or build')
    date.fromisoformat(as_of)
    level = classify(key, urls, **evidence)
    return dict(label=market, title=key.replace('|', ' · '), places=['US', state], as_of=as_of,
                network_confidence=dict(version=VERSION, build=build,
                                        level=level))
