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

  python site/dfw_hosp_only.py check SCRATCH     Step 2, dry run (Nov 29, 2026; Betsy: "step 2 go"). Starts from the LIVE DFW
                                         page (site/deploy/current.tgz), not page_before.html, so patches made to the page
                                         since the monthly build are kept. Changes two things in the page's hospital part: the
                                         insurer name list (the live names in the same order, new names added at the end) and
                                         the per-code line counts. Then runs the usual checks (check_build.py and the audit
                                         gate against the scratch files). Saves the new page next to the scratch files.
                                         Changes nothing the site reads. Deploys nothing.
  python site/dfw_hosp_only.py publish SCRATCH   Step 2, live. The same, then: saves a copy of the live per-code files and
                                         index (SCRATCH/before/), deploys the page, and only after the deploy copies the
                                         checked files into site/every/<build>/h/ and saves the new index. Page first, files
                                         second: the new page reads the old files correctly (extra names unused); the old
                                         page would not know the added names.
Nothing here deletes anything. To undo: copy SCRATCH/before/ back and redeploy the saved page (SCRATCH/before/page.html).
"""
import base64, gzip, json, os, shutil, subprocess, sys, tarfile, time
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


def keys(prefix):
    return [o['Key'] for pg in s3.get_paginator('list_objects_v2').paginate(Bucket=B, Prefix=prefix) for o in pg.get('Contents', [])]

def copy_all(src, dst):
    """server-side copy of every file under src to dst (same bucket); returns how many. Overwrites same names, deletes nothing."""
    ks = keys(src)
    def one(k): s3.copy_object(Bucket=B, Key=dst + k[len(src):], CopySource={'Bucket': B, 'Key': k})
    with ThreadPoolExecutor(32) as P: list(P.map(one, ks))
    return len(ks)


def step2(scratch, live):
    import page_slim, deploy_lock, pages_spill
    scratch = scratch.rstrip('/') + '/'
    bid = get('site/every/CURRENT').decode().strip()
    sp, tout = f'site/builds/{bid}/', f'site/every/{bid}/'
    summ = json.loads(get(scratch + 'summary.json'))
    if summ.get('build') != bid or not (summ.get('same_src') and summ.get('ins_kept')):
        sys.exit(f'STOP: {scratch} was built for {summ.get("build")} (live is {bid}) or did not pass step 1; nothing changed')
    new = json.loads(get(scratch + 'hosp_index.json'))
    old_idx = json.loads(get(sp + 'hosp_index.json'))
    W = os.environ.get('PUB', '/tmp/dfw2'); shutil.rmtree(W, ignore_errors=True); os.makedirs(W)
    d = f'{W}/deploy'
    if live: deploy_lock.acquire(s3, B, 'DFW hospital prices only')   # one site deploy at a time
    s3.download_file(B, 'site/deploy/current.tgz', f'{W}/site.tgz')
    with tarfile.open(f'{W}/site.tgz') as t: t.extractall(d)
    page = f'{d}/site/price-finder/index.html'
    if not os.path.isfile(page) or not os.path.isdir(f'{d}/functions'): sys.exit('STOP: current.tgz does not look like the site; nothing changed')
    shutil.copy(page, f'{W}/old.html')
    html = open(page, encoding='utf-8').read()
    for a in ('price-finder', 'abilene/price-finder'):   # what the live site reads hospital lines from, for the record
        fn = f'{d}/functions/{a}/pf/h/[code].js'
        js = open(fn, encoding='utf-8').read() if os.path.isfile(fn) else ''
        print(f'live route {a}/pf/h:', ' | '.join(l.strip() for l in js.splitlines() if 'PREFIX' in l or 'CURRENT' in l or 'env.PF.get' in l)[:400] or 'none')
        pg = f'{d}/site/{a}/index.html'
        if os.path.isfile(pg):
            t_ = open(pg, encoding='utf-8').read()
            print(f'  page {a}: label code present: {"const HN" in t_}; sorts labeled lines last: {"const hlast" in t_}')
    pre, D, post = page_slim.split(html)
    H = D['hosp']
    if [x[5] for x in H['src']] != [x[5] for x in new['src']]: sys.exit('STOP: the live page lists different hospital files than the scratch build; nothing changed')
    if H['ins'] == new['ins']: print('the live page already has the new insurer list')
    elif new['ins'][:len(H['ins'])] != H['ins']: sys.exit('STOP: the live page\'s insurer names are not the start of the new list; nothing changed')
    if H.get('cover') not in (old_idx.get('cover'), new.get('cover')): sys.exit('STOP: the live page\'s line counts differ from the live index; nothing changed')
    other = sorted(k for k in set(H) | set(new) if k not in ('ins', 'cover') and H.get(k) != new.get(k))
    print(f"insurer names {len(H['ins'])} -> {len(new['ins'])}; other hospital parts that differ between live page and new index (left as the page has them): {other or 'none'}")
    H['ins'], H['cover'] = new['ins'], new['cover']
    open(f'{W}/new.html', 'w', encoding='utf-8').write(page_slim.join(pre, D, post))
    chk = subprocess.run([sys.executable, f'{HERE}/check_build.py', f'{W}/old.html', f'{W}/new.html'], capture_output=True, text=True)
    print(chk.stdout)
    if chk.returncode: sys.exit('STOP: check_build failed; nothing changed')
    import audit_gate
    gok, gmsg, gsnap = audit_gate.check(f'{W}/new.html', 'dfw', '/price-finder/', {'t': tout + 't/', 'h': scratch + 'h/'}, s3, B)
    print(gmsg[-6000:])
    s3.upload_file(f'{W}/new.html', B, scratch + 'page_new.html')
    if not gok: sys.exit('STOP: the audit gate found Critical problems; nothing changed')
    n_live, n_new = len(keys(tout + 'h/')), len(keys(scratch + 'h/'))
    only_live = sorted(set(k.rsplit('/', 1)[1] for k in keys(tout + 'h/')) - set(k.rsplit('/', 1)[1] for k in keys(scratch + 'h/')))
    print(f'per-code files: live folder {n_live:,}, scratch {n_new:,}; in the live folder only (left as they are): {len(only_live)} {only_live[:15]}')
    if not live:
        print(f'\nRESULT: dry run passed | new page saved at {scratch}page_new.html | nothing the site reads was changed, nothing deployed'); return
    if not ''.join(os.environ.get('CLOUDFLARE_API_TOKEN', '').split()): sys.exit('STOP: CLOUDFLARE_API_TOKEN is not set; nothing changed')
    # ---- live: keep a copy of what is there now, deploy the page, then the files
    s3.upload_file(f'{W}/old.html', B, scratch + 'before/page.html')
    s3.copy_object(Bucket=B, Key=scratch + 'before/hosp_index.json', CopySource={'Bucket': B, 'Key': sp + 'hosp_index.json'})
    print('saved a copy of the live per-code files:', copy_all(tout + 'h/', scratch + 'before/h/'), 'files in', scratch + 'before/h/', flush=True)
    shutil.copy(f'{W}/new.html', page)
    env = dict(os.environ, **E, CLOUDFLARE_ACCOUNT_ID=E['R2_ACCOUNT_ID'])
    subprocess.run([sys.executable, f'{HERE}/sitewide.py', d], check=True, env=env)
    with pages_spill.offload(d):
        r = subprocess.run(['npx', '--yes', 'wrangler@3.114.0', 'pages', 'deploy', 'site', '--project-name', 'upfront-dfw-preview', '--branch', 'main',
                            '--commit-dirty=true'], cwd=d, env=env, capture_output=True, text=True)
    print(r.stdout[-2000:], r.stderr[-2000:])
    if r.returncode: sys.exit('deploy failed; the site and its files are unchanged')
    with tarfile.open(f'{W}/site.tgz', 'w:gz') as t: t.add(d, arcname='.')
    s3.upload_file(f'{W}/site.tgz', B, 'site/deploy/current.tgz')
    deploy_lock.release()
    print('page deployed; copying the checked per-code files into', tout + 'h/', flush=True)
    n = copy_all(scratch + 'h/', tout + 'h/')
    s3.copy_object(Bucket=B, Key=sp + 'hosp_index.json', CopySource={'Bucket': B, 'Key': scratch + 'hosp_index.json'})
    if gsnap: audit_gate.save_snapshot(s3, B, 'dfw', gsnap)
    s3.put_object(Bucket=B, Key=scratch + 'published.json', Body=json.dumps({'build': bid, 'files': n, 'at': time.strftime('%Y%m%d-%H%M%S')}).encode())
    m = subprocess.run([sys.executable, f'{HERE}/../bot/site_r2.py', 'mirror'], env=env, capture_output=True, text=True)   # the website reads R2: copy now, not at the next half hour
    print(m.stdout[-1500:], m.stderr[-1500:])
    print(f'\nRESULT: live | {n:,} per-code files copied | before-copy kept in {scratch}before/ | https://files.healthcare/price-finder/'
          + ('' if m.returncode == 0 else ' | the copy to the website storage did not finish here; the half-hourly copy will finish it'))


if __name__ == '__main__':
    a = sys.argv[1:]
    if a == ['build']: build()
    elif len(a) == 2 and a[0] in ('check', 'publish'): step2(a[1], a[0] == 'publish')
    else: sys.exit(__doc__)
