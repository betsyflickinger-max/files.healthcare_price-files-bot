"""Rebuild the verified historical Price Finder fallback from private storage at publish time."""
import gzip
import hashlib
import json
from pathlib import Path
import sys

import page_slim
import merge_build

DIGEST = 'f4f637b04c84c6f3c790491a5fa21f2ba929563e8f11262aa4ec4e305247c470'
KEY = 'reference/publisher/' + DIGEST + '.json.gz'
AREAS = {'wisconsin': ('WI', 3), 'hawaii': ('HI', 1), 'tennessee': ('TN', 3)}
TAG = '<script type="application/json" id="supplement">'


def require(ok, message):
    if not ok:
        raise ValueError('Provider recovery: ' + message)


def reference(s3, bucket, slug):
    body = s3.get_object(Bucket=bucket, Key=KEY)['Body'].read()
    require(hashlib.sha256(body).hexdigest() == DIGEST, 'reference changed')
    data = json.loads(gzip.decompress(body))[slug]
    require((data['state'], len(set(data['npis']))) == AREAS[slug], 'unexpected cohort')
    return data


def check_scope(path, ref):
    # Use only the small state provider list already downloaded for the map.
    import duckdb
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'insurers'))
    from npi_status import from_record
    with duckdb.connect(config={'threads': 1}) as con:
        rows = con.execute('select * from read_parquet(?) where npi in (select unnest(?))',
                           [str(path), ref['npis']])
        cols = [x[0] for x in rows.description]
        records = [dict(zip(cols, r)) for r in rows.fetchall()]
    require(len(records) == len(ref['npis']) and {x['npi'] for x in records} == set(ref['npis']),
            'missing or ambiguous registry match')
    for row in records:
        require(row['state'] == ref['state'] and row['entity_type'] == '2' and from_record(row) == 'active',
                'registry status or location needs review')


def prepare(page, slug, prefix, s3, bucket, inputs=None):
    if slug not in AREAS or s3 is None:
        return []
    require(prefix.startswith('site/every-st/' + slug + '/') and prefix.endswith('/t/'), 'wrong market')
    ref = reference(s3, bucket, slug)
    inputs = inputs or page.parent
    check_scope(inputs / 'npis.parquet', ref)
    ids = json.loads(s3.get_object(Bucket=bucket, Key=prefix[:-2]+'npis.json')['Body'].read())
    require(ids == json.loads((inputs / 'npis.json').read_bytes()), 'provider order changed')
    html = page.read_text(encoding='utf-8')
    result, added = render(html, list(map(str, ids)), ref)
    require(len(result.encode()) < 24 * 1024**2, 'page too large')
    page.write_text(result, encoding='utf-8')
    return added


def index_hash(ids):
    return hashlib.sha256(json.dumps(list(map(str, ids)), separators=(',', ':')).encode()).hexdigest()


def render(html, ids, ref):
    _, d, _ = page_slim.split(html)
    require(len(ids) == len(d['fac']) and len(set(ids)) == len(ids), 'unaligned provider index')
    require(TAG not in html, 'expected a fresh build')
    plan = merge_build.plan(d, ids, ref, ref['npis'])
    size = len(ids)
    def slot(i):
        n = plan['pmap'][int(i)]
        return str(n if n < size else size - n - 1)
    only = {c: v for c, v in ref['codes'].items() if c not in d['codes']}
    rates = {}
    sets = page_slim.scope_sets(d)
    original = {k: len(v) for k, v in sets.items()}
    for c, groups in ref['rates'].items():
        rates[c] = {}
        for i, rows in groups.items():
            dest = slot(i)
            require(dest not in rates[c], 'duplicate provider')
            mapped = [merge_build.remap_row(r, plan) for r in rows]
            rates[c][dest] = mapped
            for r in mapped:
                sets.setdefault(plan['nets'][r[0]], set()).add(c)
    order = sorted(set(d['codes']) | set(only))
    scope = {k: [page_slim.scope_len(d['scope'].get(k)) + len(v) - original.get(k, 0),
                 page_slim.bits(order, v)] for k, v in sets.items()}
    delta = {k: plan[k][len(d[k]):] for k in ('nets','dates','urls','labs')}
    extra = dict(append=delta, fac=plan['fac'][size:], only=only, scope=scope, rates=rates,
                 version=2, indexHash=index_hash(ids))
    return inject(html, extra), plan['npis'][size:]


def inject(html, extra):
    def change(old, new):
        nonlocal html
        require(html.count(old) == 1, 'unexpected Price Finder template')
        html = html.replace(old, new)
    payload = json.dumps(extra, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    change(page_slim.TAG, TAG + payload + '</script>\n' + page_slim.TAG)
    marker = "const D = JSON.parse(document.getElementById('data').textContent);"
    change(marker, marker + """
const recovered = JSON.parse(document.getElementById('supplement').textContent);
for (const [k, values] of Object.entries(recovered.append)) D[k].push(...values);
// Negative keys keep the geographic and quality arrays aligned.
recovered.fac.forEach((f,i) => { D.fac[-1-i] = f; });
Object.assign(D.codes, recovered.only);
D.scope = recovered.scope;
const historicalRows = new WeakSet();
function withHistory(code, native) {
  for (const [fi, old] of Object.entries(recovered.rates[code] || {})) {
    const now = native[fi] || [];
    const missing = old.filter(r => !now.some(n => n[0] === r[0] && n[1] === r[1]));
    if (missing.length) {
      missing.forEach(r => historicalRows.add(r));
      native[fi] = now.concat(missing);
      D.codes[code].historical = true;
    }
  }
  return native;
}""")
    change('  try {\n    // gzip,', '''  if (Object.hasOwn(recovered.only, code)) D.codes[code].f = withHistory(code, {});
  else try {
    // gzip,''')
    change('D.codes[code].f = J_.f;', 'D.codes[code].f = withHistory(code, J_.f);')
    change("  $('#screenNote').hidden", """  if (C.historical) $('#codeLine').textContent += ' · Includes historical insurer rates. Confirm current rates and coverage with your plan.';
  $('#screenNote').hidden""")
    change('const src = r => ', '''const src = r => historicalRows.has(r) ? `<a class="src" href="${esc(D.urls[r[6]])}" target="_blank" rel="noopener">Historical · ${esc(D.dates[r[5]] || 'Date unavailable')} ↗</a>` : ''')
    return html


def materialize(page, d):
    """Expose the same supplemental rows to the audit without modifying the stored provider order."""
    text = Path(page).read_text(encoding='utf-8')
    if TAG not in text:
        return None
    data = json.loads(text.split(TAG, 1)[1].split('</script>', 1)[0])
    for k, values in data['append'].items():
        d[k].extend(values)
    data['size'] = len(d['fac'])
    d['fac'].extend(data['fac'])
    d['codes'].update(data['only'])
    d['scope'] = data['scope']
    return data


def with_history(data, code, native):
    if not data or code not in data['rates']:
        return native
    result = dict(native)
    for fi, old in data['rates'][code].items():
        key = str(data['size'] - 1 - int(fi)) if int(fi) < 0 else fi
        now = native.get(key, [])
        result[key] = now + [r for r in old if not any(n[:2] == r[:2] for n in now)]
    return result
