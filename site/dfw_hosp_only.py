"""DFW hospital prices only: rebuild the DFW page's hospital per-code files without the monthly insurer build (Nov 28, 2026).

Why: DFW's hospital table (site/every/<build>/h/) is otherwise rebuilt only inside the monthly refresh (orchestrate.py
build2, a rented machine). After the Nov 28 rule change (hospital lines that are not a set price stay, labeled; h2_build.py)
DFW needed its hospital table redone without waiting for December. Runs on a free GitHub machine
(.github/workflows/dfw-hospital-only.yml).

  python site/dfw_hosp_only.py build     Step 1. Rebuilds from the same inputs the live build used (its hospital job list, the
                                         saved rows, page_before.html) into a NEW scratch folder,
                                         work/dfw-hosp-only/<time>/, and compares the result with the live build: same hospital
                                         files in the same order, the live insurer list kept in order, lines per marker for a
                                         few procedures. Writes nothing the site reads. Deploys nothing.

Step 2 (put the checked files where the page reads them and republish the page) is not written yet, on purpose: it has to
start from the live page, not page_before.html, so patches made to the live page since the monthly build are kept.
Nothing here deletes anything.
"""
import base64, gzip, json, os, subprocess, sys, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import boto3

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hosp_rows  # noqa: E402

E = {k: ''.join(os.environ.get(k, '').split()) for k in ('R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_BUCKET')}
s3 = boto3.client('s3', endpoint_url=(os.environ.get('STORAGE_ENDPOINT') or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"),
                  aws_access_key_id=E['R2_ACCESS_KEY_ID'], aws_secret_access_key=E['R2_SECRET_ACCESS_KEY'],
                  region_name=(os.environ.get('STORAGE_REGION') or 'auto'))
B = E['R2_BUCKET']
D = os.environ.get('WORK', '/d')
NAMES = {1: 'same $ on 5+ codes', 2: 'percent of charges', 4: 'per day', 8: 'formula', 16: 'modifier', 32: 'stay under $100'}
CHECK = ['45378', '43239', '70551', '74177', '80053', '27447', '29881', '66984', '470', '59400']


def get(k): return s3.get_object(Bucket=B, Key=k)['Body'].read()

def percode(key_or_path, local=False):
    t = open(key_or_path, 'rb').read() if local else get(key_or_path)
    try: return json.loads(t)
    except ValueError: return json.loads(gzip.decompress(base64.b64decode(t)))

def tally(f):
    c = Counter()
    for r in f.get('r', []):
        if r[5]: c['percent only'] += 1; continue
        fl = r[9] if len(r) > 9 else 0
        c['plain price' if not fl else ' + '.join(v for k, v in NAMES.items() if fl & k)] += 1
    return c


def build():
    bid = get('site/every/CURRENT').decode().strip()
    sp, tout = f'site/builds/{bid}/', f'site/every/{bid}/'
    ts = time.strftime('%Y%m%d-%H%M%S')
    scratch = f'work/dfw-hosp-only/{ts}/'
    print(f'live DFW build {bid}; scratch folder {scratch}', flush=True)
    os.makedirs(f'{D}/rows', exist_ok=True)
    jobs = json.loads(get(sp + 'hosp_jobs.json'))
    live = json.loads(get(sp + 'hosp_index.json'))
    open(f'{D}/live_index.json', 'w').write(json.dumps(live))
    s3.download_file(B, sp + 'page_before.html', f'{D}/page.html')
    prefixes = hosp_rows.read_prefixes()
    def fetch(j):
        for i, p in enumerate(prefixes):
            try: return s3.download_file(B, p + 'rows/' + j['id'] + '.parquet', f"{D}/rows/{j['id']}.parquet")
            except Exception:
                if i == len(prefixes) - 1: raise
    with ThreadPoolExecutor(8) as P: list(P.map(fetch, jobs))
    gb = sum(os.path.getsize(f'{D}/rows/{f}') for f in os.listdir(f'{D}/rows')) / 1e9
    print(f'{len(jobs)} hospital files, {gb:.1f} GB of saved rows', flush=True)
    env = dict(os.environ, **E, AREA='dfw', UPLOAD='1', HKEY=scratch + 'h/', INS_KEEP=f'{D}/live_index.json',
               NP=os.environ.get('NP', '4'), MEM=os.environ.get('MEM', '11GB'))
    r = subprocess.run([sys.executable, f'{HERE}/h2_build.py', f'{D}/rows/*.parquet', f'{HERE}/payer_name_mapping.csv', f'{D}/page.html', f'{D}/out'], env=env)
    if r.returncode: sys.exit('h2_build failed; nothing the site reads was touched')
    new = json.load(open(f'{D}/out/hosp_index.json'))
    s3.upload_file(f'{D}/out/hosp_index.json', B, scratch + 'hosp_index.json')
    # ---- compare with the live build
    ok = True
    same_src = [x[5] for x in new['src']] == [x[5] for x in live['src']]
    print(f"hospital files: live {len(live['src'])}, new {len(new['src'])}; same files in the same order: {same_src}")
    ok &= same_src
    keep = new['ins'][:len(live['ins'])] == live['ins']
    print(f"insurer names: live {len(live['ins'])}, new {len(new['ins'])}; live list kept in order: {keep}; added: {new['ins'][len(live['ins']):][:40]}")
    ok &= keep
    n_new = len(os.listdir(f'{D}/out/h'))
    n_live = s3.list_objects_v2(Bucket=B, Prefix=tout + 'h/', MaxKeys=1000).get('KeyCount', 0)
    print(f'per-code files written: {n_new:,} (live folder has at least {n_live:,})')
    print('\ncode | live build -> new build (insurer lines by marker)')
    for code in CHECK:
        try: a = tally(percode(tout + f'h/{code}.txt'))
        except Exception: a = Counter()
        try: b = tally(percode(f'{D}/out/h/{code}.txt', local=True))
        except Exception: b = Counter()
        print(f"{code}: {sum(a.values()):,} lines -> {sum(b.values()):,} lines")
        for k in sorted(set(a) | set(b), key=lambda k: -b[k]):
            print(f"      {a[k]:>6,} -> {b[k]:>6,}  {k}")
        if b['plain price'] != a['plain price'] or b['same $ on 5+ codes'] != a['same $ on 5+ codes']:
            print('      NOTE: plain or flat line counts differ from the live build'); 
    json.dump({'build': bid, 'scratch': scratch, 'same_src': same_src, 'ins_kept': keep, 'files': n_new, 'at': ts}, open(f'{D}/summary.json', 'w'))
    s3.upload_file(f'{D}/summary.json', B, scratch + 'summary.json')
    print('\nRESULT:', 'checks passed' if ok else 'CHECKS FAILED', '| scratch folder', scratch, '| nothing the site reads was changed')
    if not ok: sys.exit(1)


if __name__ == '__main__':
    if sys.argv[1:] != ['build']: sys.exit(__doc__)
    build()
