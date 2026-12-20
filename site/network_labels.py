"""Separate displayed product names from stable Price Finder lookup keys."""
from pathlib import Path

# A historical grouping key spans several products and states. Never infer
# coverage from it. It must continue to resolve old price indexes and links.
LEGACY = 'Molina|Marketplace (Texas)'
UNKNOWN = 'Molina|Network unverified'
MAP = "const NET = D.nets.map(s => { const [i, n] = s.split('|'); return {i, n}; });"
DISPLAY = """const NET = D.nets.map(s => {
  const [i, n] = s.split('|');
  if (s === 'Molina|Marketplace (Texas)' || s === 'Molina|Network unverified')
    return {i, n: 'Network unverified', lookupName: n};
  return {i, n};
});"""
SCOPE = 'function scopeMsg(N) {'
SCOPED = SCOPE + '\n  if (N.lookupName) N = {...N, n: N.lookupName};'
MESSAGE = '${byFac.length ? `' + '${byFac.length.toLocaleString()}'
NOTICE = ("${N.lookupName ? (byFac.length ? 'These rates may come from different plans. "
          "Confirm your network and benefits with Molina.' : 'No rate is available here for this code. "
          "Confirm your network and benefits with Molina.') : " + MESSAGE[2:])
LINK = 'let ni = qn && Array.isArray(D.nets) ? D.nets.indexOf(qn) : -1;'
ALIAS = LINK + """
  if (ni < 0 && (qn === 'Molina|Network unverified' || qn === 'Molina|Marketplace (Texas)'))
    ni = NET.findIndex(x => x.i === 'Molina' && x.lookupName);"""


def correct(html):
    """Patch rendering only, including supplemental rows appended before NET."""
    if LEGACY not in html and UNKNOWN not in html:
        return html
    edits = [(MAP, DISPLAY), (SCOPE, SCOPED), (MESSAGE, NOTICE)]
    if LINK in html:
        edits.append((LINK, ALIAS))
    for old, new in edits:
        if html.count(new) == 1:
            continue
        if html.count(old) != 1 or new in html:
            raise ValueError('Unexpected Price Finder network template')
        html = html.replace(old, new)
    return html


def apply(path):
    p = Path(path)
    raw = p.read_bytes()
    fixed = correct(raw.decode('utf-8')).encode('utf-8')
    if fixed != raw:
        p.write_bytes(fixed)
        return True
    return False
