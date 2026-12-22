"""Hospital comparisons are enabled only in a reviewed release archive."""
import json
import re
from pathlib import Path


def markets(root):
    pin = Path(root) / 'procedure-release.json'
    if not pin.is_file():
        return frozenset()
    selected = json.loads(pin.read_bytes()).get('hospital_display', [])
    if (not isinstance(selected, list) or
            not all(isinstance(x, str) and re.fullmatch('[a-z0-9]+(-[a-z0-9]+)*', x)
                    for x in selected) or len(set(selected)) != len(selected)):
        raise ValueError('Invalid hospital display market list')
    return frozenset(selected)


def refresh(root):
    """Reapply after template replacement, before the offload writes anything."""
    site = Path(root) / 'site'
    for slug in sorted(markets(root)):
        path = site / ('' if slug == 'dfw' else slug) / 'price-finder' / 'index.html'
        original = path.read_text(encoding='utf-8')
        updated = transform(original)
        if len(updated.encode()) > 25 * 1024 * 1024:
            raise ValueError('Price Finder exceeds the page size limit')
        if updated != original:
            path.write_text(updated, encoding='utf-8')


GUARD = r"""function guardHospital(h) {
  const missing = {c: [], r: [], err: 1, stopR: true, stopC: true, notice: 'Hospital price data is unavailable for this procedure. We cannot verify hospital prices.'};
  if (!h || !Array.isArray(h.c) || !Array.isArray(h.r)) return missing;
  if (!Object.hasOwn(h,'x')) return h;
  const dict = v => v && typeof v === 'object' && !Array.isArray(v);
  if (!dict(h.x) || Object.keys(h.x).sort().join() !== 'c,r') return missing;
  const parts = [], result = {...h};
  for (const k of ['r','c']) {
    if (!dict(h.x[k])) return missing;
    let n = 0;
    for (const [slot,value] of Object.entries(h.x[k])) {
      if (!/^(0|[1-9][0-9]*)$/.test(slot) || +slot >= H.src.length || !Number.isSafeInteger(value) || value <= 0) return missing;
      n += value;
    }
    if (!Number.isSafeInteger(n)) return missing;
    if (!n) continue;
    result[k] = [];
    result[k === 'r' ? 'stopR' : 'stopC'] = true;
    parts.push(n.toLocaleString('en-US') + (k === 'r' ? ' insurer rate' : ' cash price') + (n === 1 ? ' group' : ' groups'));
  }
  if (!parts.length) return missing;
  const categories = result.stopR && result.stopC ? 'insurer rates and cash prices' : result.stopR ? 'insurer rates' : 'cash prices';
  result.notice = 'Display limits omitted ' + parts.join(' and ') + '. Comparisons exclude ' + categories + ' from hospital files for this procedure.';
  return result;
}
"""


def transform(s):
    """Change known templates only. Reject partial or unrecognized edits."""
    if 'id="hospitalNotice"' in s:
        required = ('id="hospitalNotice"', GUARD, '})(guardHospital(h), D.codes[code]);',
                    'const drawMap = window.renderMap;', 'alertBox.textContent = (H.codes',
                    'hc && hc.stopR', 'hc && hc.stopC', 'hc.err || (hc.stopR',
                    'H.codes[code] = guardHospital(null);')
        if any(s.count(part) != 1 for part in required):
            raise ValueError("Partial Price Finder hospital guard")
        return s
    if 'function guardHospital(' in s:
        raise ValueError("Missing hospital notice")
    def replace(a,b):
        nonlocal s
        if s.count(a) != 1:
            raise ValueError('Unexpected Price Finder template near ' + repr(a[:40]))
        s=s.replace(a,b)
    replace('<div id="screenNote"', '<div id="hospitalNotice" class="note" role="status" hidden></div>\n<div id="screenNote"')
    replace('async function loadCode(code) {',GUARD+'\nasync function loadCode(code) {')
    replace('})(h || {c: [], r: []}, D.codes[code]);','})(guardHospital(h), D.codes[code]);')
    replace('if (D.cash && D.cash.length) { const n = cashFor(code).length;', 'if (D.cash && D.cash.length && (!H.codes[code]?.stopC || cashFor(code).length)) { const n = cashFor(code).length;')
    replace('if (hc) { const files =','if (hc && !hc.err && !hc.notice) { const files =')
    replace('  if (!C.f) {\n    const msg',"""  const alertBox = $('#hospitalNotice');
  alertBox.textContent = (H.codes[S.code] || {}).notice || '';
  alertBox.hidden = !alertBox.textContent;
  if (!C.f || loading[S.code]) {
    const msg""")
    if 'Loading every published rate for' in s:
        replace('Loading every published rate for','Loading prices for')
    replace('  if (!rs.length) return `<h2>${heading}',"""  if (hc && hc.stopR) return `<h2>${heading}</h2><p class="empty">${esc(hc.notice)}</p>`;
  if (!rs.length) return `<h2>${heading}""")
    replace('  if (!list.length) return `<h2>Hospital cash prices',"""  if (hc && hc.stopC) return `<h2>Hospital cash prices</h2><p class="empty">${esc(hc.notice)}</p>`;
  if (!list.length) return `<h2>Hospital cash prices""")
    replace("if (S.pay.startsWith('h:')) {\n    const name", """if (S.pay.startsWith('h:')) {
    if (H.codes[code]?.stopR) {
      $('#patient').innerHTML = hospRateBlock(code, S.pay.slice(2), 'Hospital insurer rates') + cashBlock(code, 'Or pay cash');
      return;
    }
    const name""")
    replace('  const byS = {};\n  hc.r.filter',"""  if (hc.err || (hc.stopR && S.boardIns !== 'All')) return `<h2>Hospital price files</h2><p class="sub">${esc(hc.notice)}</p>`;
  const byS = {};
  hc.r.filter""")
    def line_containing(needle):
        matches = [line for line in s.splitlines() if needle in line]
        if len(matches) != 1:
            raise ValueError('Unexpected hospital board structure')
        return matches[0]
    replace(line_containing('return `<h2>Every rate in hospitals'),"""  return `<h2>Hospital price files</h2><p class="sub">${hc.notice ? esc(hc.notice) : 'Prices reported by hospitals for this selection.'}${hc.notice && !list.length ? '' : ' ' + list.length + (list.length === 1 ? ' hospital file' : ' hospital files') + ' available for this selection.'}</p>""")
    replace(line_containing('hc.x ? `<p class="doc">'),'    `;')
    replace('No hospital price file lists this code for this insurer.', 'No hospital rows to show for this selection.')
    replace('/^Every rate in hospitals/', '/^Hospital price files/')
    replace('H.codes[code] = {c: [], r: [], err: 1};','H.codes[code] = guardHospital(null);')
    replace('setView(S.view);\n</script>',"""if (window.renderMap) {
  const drawMap = window.renderMap;
  window.renderMap = function () {
    const h = H.codes[S.code];
    if (h && ((S.pay === 'cash' && h.stopC && !cashFor(S.code).length) || (S.pay.startsWith('h:') && h.stopR))) {
      $('#mapv').innerHTML = `<p class="empty">${esc(h.notice)}</p>`;
      return;
    }
    return drawMap();
  };
}
setView(S.view);
</script>""")
    replace("textContent = 'Every rate'","textContent = 'Rates'")
    return s
