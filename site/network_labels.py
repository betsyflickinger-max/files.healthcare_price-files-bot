"""Separate displayed product names from stable Price Finder lookup keys."""
import json
from pathlib import Path

# A historical grouping key spans several products and states. Never infer
# coverage from it. It must continue to resolve old price indexes and links.
LEGACY = 'Molina|Marketplace (Texas)'
UNKNOWN = 'Molina|Network unverified'
MAP = "const NET = D.nets.map(s => { const [i, n] = s.split('|'); return {i, n}; });"
OLD_DISPLAY = """const NET = D.nets.map(s => {
  const [i, n] = s.split('|');
  if (s === 'Molina|Marketplace (Texas)' || s === 'Molina|Network unverified')
    return {i, n: 'Network unverified', lookupName: n};
  return {i, n};
});"""
SCOPE = 'function scopeMsg(N) {'
OLD_SCOPED = SCOPE + '\n  if (N.lookupName) N = {...N, n: N.lookupName};'
MESSAGE = '${byFac.length ? `' + '${byFac.length.toLocaleString()}'
OLD_NOTICE = ("${N.lookupName ? (byFac.length ? 'These rates may come from different plans. "
          "Confirm your network and benefits with Molina.' : 'No rate is available here for this code. "
          "Confirm your network and benefits with Molina.') : " + MESSAGE[2:])
LINK = 'let ni = qn && Array.isArray(D.nets) ? D.nets.indexOf(qn) : -1;'
OLD_ALIAS = LINK + """
  if (ni < 0 && (qn === 'Molina|Network unverified' || qn === 'Molina|Marketplace (Texas)'))
    ni = NET.findIndex(x => x.i === 'Molina' && x.lookupName);"""


# These legacy editions were cached under one Texas name before the
# state-specific publisher rules. Scope the compatibility fix to the inputs.
DISPLAY = r"""const NET = (() => {
  const files = (D.urls || []).map(u => String(u).split('?')[0].split('/').pop().toLowerCase());
  const amb = files.filter(f => f.includes('ambetter-'));
  const mixedExchange = amb.length === 6 && ['al','ga','mo','ms','ok','tn'].every(st =>
    amb.some(f => f === '2026-09-28_centene-management-company-llc_ambetter-' + st + '_in-network.json'));
  const oldBlues = mixedExchange && ['051_06b0','102_11b0','510_01b0','230_30b0'].every(code =>
    files.some(f => f.startsWith('2026-10_' + code))) && files.filter(f =>
    f.startsWith('2026-09-14_blue-cross-and-blue-shield-of-oklahoma_')).length === 8 &&
    !files.some(f => f.includes('blue-cross-and-blue-shield-of-texas'));
  const okPlans = new Set(['Blue Advantage PPO','Blue Choice PPO','Blue Preferred PPO',
    'Blue Traditional PAR','BlueLincs HMO','BlueOptions PPO','BlueSolutions PPO','MyBlue HMO']);
  return D.nets.map((s, j) => {
    const cut = s.indexOf('|');
    if (cut < 0) return {i:s, n:''};
    const i = s.slice(0, cut), n = s.slice(cut + 1);
    const old = oldBlues && i === 'BCBSTX';
    const multi = n.includes('|');
    const raw = {lookupName:n, lookupInsurer:i};
    if (old && okPlans.has(n))
      return {...raw, i:'BCBSOK', n:n + ' (September 2026 file)'};
    if (old || multi || (mixedExchange && s === 'Ambetter|Texas exchange plans') ||
        s === 'Molina|Marketplace (Texas)' || s === 'Molina|Network unverified') {
      return {...raw, i:old ? 'Blue Cross Blue Shield' : i, uncertain:true,
        n:'Network unverified' + (multi || old ? ' · group ' + (j + 1) : ''),
        names:multi ? n.split('|').map(x => x.trim()).filter(Boolean) : []};
    }
    return {i, n};
  });
})();"""
SCOPED = SCOPE + '\n  if (N.lookupName) N = {i:N.lookupInsurer, n:N.lookupName};'
NOTICE = ("""${N.uncertain ? ((byFac.length ? 'These rates may come from different plans. ' :
      'No rate is available here for this code. ') + 'Confirm coverage with your insurer.' +
      (N.names.length ? ' Names in the source group: ' + N.names.map(esc).join(' · ') + '.' : '')) : """ + MESSAGE[2:])
ALIAS = LINK + """
  if (qn && ni < 0) {
    const matches = NET.map((x,j) => x.i + '|' + x.n === qn ? j : -1).filter(j => j >= 0);
    if (matches.length === 1) ni = matches[0];
  }"""


# The October reporting plans do not support the historical selector.
# Match the dated source exactly. The short file token is reused across months.
AETNA_KEY = 'Aetna|Open Access Select'
AETNA_FILE = ('https://mrf.healthsparq.com/aetnacvs-egress.nophi.kyruushsq.com/prd/mrf/'
              'AETNACVS_I/ALICSI/2026-10-05/inNetworkRates/'
              '2026-10-05_pl-4xo-tr25_Aetna-Life-Insurance-Company.json.gz')
AETNA_DISPLAY = DISPLAY.replace(
    'if (old || multi ||',
    'if ((s === ' + json.dumps(AETNA_KEY) + ' && (D.urls || []).includes(' +
    json.dumps(AETNA_FILE) + ')) || old || multi ||')

def correct(html):
    """Leave serialized keys, index positions, prices and provider supplements intact."""
    tag = '<script type="application/json" id="data">'
    affected = False
    if tag in html:
        data = json.loads(html.split(tag, 1)[1].split('</script>', 1)[0])
        keys = data.get('nets', [])
        affected = AETNA_KEY in keys and AETNA_FILE in (data.get('urls') or [])
        if affected and DISPLAY in html:
            if html.count(DISPLAY) != 1 or AETNA_DISPLAY in html:
                raise ValueError('Ambiguous Price Finder network template')
            html = html.replace(DISPLAY, AETNA_DISPLAY)
        if not affected and OLD_DISPLAY in html and not any(k.count('|') > 1 for k in keys) and 'Ambetter|Texas exchange plans' not in keys:
            return html
        if not affected and not any(k.count('|') > 1 or k in (LEGACY, UNKNOWN) for k in keys):
            if not ('Ambetter|Texas exchange plans' in keys and
                    any('ambetter-al_' in str(u).lower() for u in data.get('urls', []))):
                if LEGACY not in html and UNKNOWN not in html:
                    return html
    elif LEGACY not in html and UNKNOWN not in html:
        return html
    edits = [(MAP, OLD_DISPLAY, AETNA_DISPLAY if affected else DISPLAY), (SCOPE, OLD_SCOPED, SCOPED),
             (MESSAGE, OLD_NOTICE, NOTICE)]
    if LINK in html:
        edits.append((LINK, OLD_ALIAS, ALIAS))
    for original, previous, new in edits:
        if html.count(new) == 1:
            continue
        old = previous if previous in html else original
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
