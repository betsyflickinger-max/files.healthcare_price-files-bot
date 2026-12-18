"""Hospital price files for the Texas city and metro Price Finder pages (Oct 13, 2026). Until now only DFW had them.

  python site/hosp_area.py run        GitHub runner (.github/workflows/hosp-areas.yml), every run moves the build one step
  python site/hosp_area.py h2 AREA..  on a rented machine: per-code hospital files for those areas

Build id hosp-tx-YYYY-MM; state in R2 site/builds/<id>/state.json. Stages:
  plan     every Texas hospital with a saved price file (data/hospitals.csv: last_key, last_sha256) is placed in a page's area
           by its ZIP code (Medicare's Hospital General Information file, by CCN): DFW/Houston/San Antonio/Austin/El Paso by
           3-digit ZIP (as tx_split.py), every other ZIP by reference/geo/tx_zip_metro.csv, else small-towns. DFW is skipped
           (the monthly refresh builds its hospitals). Files not parsed before go on the parse list.
  parse    hosp_every.py on rented machines (shared cache data/hosp_every/rows/<sha16>.parquet, same as the DFW refresh).
  h2       h2_build.py per area on rented machines, using the area's newest insurer build for its code list. Output next to
           that build: site/every-tx/<area>/<build>/hosp/h/<code>.txt and hosp/hosp_index.json.
  publish  city_page.py <area> --deploy, which now picks up hosp/hosp_index.json and serves hosp/h/ (one area per call).
Nothing is averaged; every hospital line keeps its file and line number (h2_build.py rules).
HOSP_SCOPE=s7 (state pages, Oct 13, 2026): build id hosp-st-YYYY-MM, one area per state of the first national batch (by the
hospital's state in data/hospitals.csv), next to each state's insurer build under site/every-st/<state>/.
"""
import csv, io, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
HGI = ('https://data.cms.gov/provider-data/sites/default/files/resources/893c372430d9d71a1c52737d01239d47_1785189955/'
       'Hospital_General_Information.csv')   # Medicare Hospital General Information, July 22, 2026 (Facility ID, ZIP Code)
BIG = [('750', '753', 'dfw'), ('760', '762', 'dfw'), ('770', '775', 'houston'), ('780', '782', 'san-antonio'),
       ('786', '787', 'austin'), ('798', '799', 'el-paso')]
SOLO = {'houston', 'san-antonio', 'austin', 'georgia', 'missouri', 'tennessee', 'north-carolina', 'connecticut', 'illinois', 'new-york', 'california', 'florida', 'virginia', 'wisconsin'}   # big areas get a machine each; the rest share
SCOPE_STATES = {'s7': {'TN': 'tennessee', 'CO': 'colorado', 'OK': 'oklahoma', 'AL': 'alabama', 'MS': 'mississippi', 'MO': 'missouri', 'GA': 'georgia'},
                'nc': {'NC': 'north-carolina'},   # Oct 16, 2026: North Carolina has its own scope
                'ct': {'CT': 'connecticut'}}   # Oct 16, 2026: Connecticut has its own scope (data/ct/)

# Oct 18, 2026: states on the shared schedule (site/state_scopes.json) are added here, so a new state needs no code edits
try:
    import json as _j
    SCOPE_STATES.update({k: v for k, v in _j.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state_scopes.json'))).items() if not k.startswith('_')})
except Exception: pass
HSCOPE = os.environ.get('HOSP_SCOPE', '')
S7 = HSCOPE in SCOPE_STATES   # a state scope (s7 or nc), not the Texas areas
STATES = SCOPE_STATES.get(HSCOPE, SCOPE_STATES['s7'])
STATE_SLUGS = {v for d in SCOPE_STATES.values() for v in d.values()}
try:   # Oct 31, 2026: regional pages of a state too big for one page (site/regions.py) have state-style builds too
    sys.path.insert(0, HERE); import regions as _regions; STATE_SLUGS |= set(_regions.PARENT)
except Exception: _regions = None
SIZE_SPLIT = 's-8vcpu-32gb-amd'   # region_split.py reads one code's whole price file at a time; the biggest need several GB
STB = 'st' if HSCOPE in ('', 's7') else 'st' + HSCOPE   # build ids: st-YYYY-MM / hosp-st-YYYY-MM, stnc-YYYY-MM / hosp-stnc-YYYY-MM


def s3c():
    import boto3
    E = os.environ
    return boto3.client('s3', endpoint_url=(os.environ.get("STORAGE_ENDPOINT") or f"https://{''.join(E['R2_ACCOUNT_ID'].split())}.r2.cloudflarestorage.com"),
                        aws_access_key_id=''.join(E['R2_ACCESS_KEY_ID'].split()),
                        aws_secret_access_key=''.join(E['R2_SECRET_ACCESS_KEY'].split()), region_name=(os.environ.get('STORAGE_REGION') or 'auto'))


def newest_build(s3, B, area):
    """same rule as city_page.py: the newest site/every-tx/<area>/<build>/ whose embed.json exists"""
    root = 'site/every-st/' if area in STATE_SLUGS else 'site/every-tx/'
    dirs = [c['Prefix'] for pg in s3.get_paginator('list_objects_v2').paginate(Bucket=B, Prefix=f'{root}{area}/', Delimiter='/')
            for c in pg.get('CommonPrefixes', [])]
    best = None
    for d in dirs:
        try: t = s3.head_object(Bucket=B, Key=d + 'embed.json')['LastModified']
        except Exception: continue
        if best is None or t > best[0]: best = (t, d)
    return best[1] if best else None


# ---------------------------------------------------------------- rented machine
def h2(areas):
    s3, B = s3c(), os.environ['R2_BUCKET']
    SP = os.environ['SP']
    plan = json.loads(s3.get_object(Bucket=B, Key=SP + 'areas.json')['Body'].read())
    for area in areas:
        t0 = time.time()
        a = plan[area]
        d = f'/d/{area}'; os.makedirs(f'{d}/rows', exist_ok=True)
        have = 0
        sys.path.insert(0, HERE); import hosp_rows   # Nov 11, 2026: v2 rows first after the switch, else v1 (site/hosp_rows.json)
        for j in a['jobs']:
            for p in hosp_rows.read_prefixes():
                try: s3.download_file(B, p + 'rows/' + j['id'] + '.parquet', f"{d}/rows/{j['id']}.parquet"); have += 1; break
                except Exception: pass
            else: print(area, 'no parsed rows for', j['name'], flush=True)
        if not have:   # no hospital files left (Oct 15: e.g. its only file was another hospital's): drop the old index too
            try: s3.delete_object(Bucket=B, Key=a['prefix'] + 'hosp/hosp_index.json')
            except Exception: pass
            s3.put_object(Bucket=B, Key=SP + f'h2/{area}.done', Body=json.dumps({'files': 0}).encode()); continue
        s3.download_file(B, a['prefix'] + 'embed.json', f'{d}/embed.json')
        codes = json.load(open(f'{d}/embed.json'))['codes']
        open(f'{d}/page.html', 'w').write('<script type="application/json" id="data">' +
                                          json.dumps({'codes': codes, 'hosp': {'src': []}}) + '</script>')
        # Nov 9, 2026: every run writes its per-code files to a NEW folder, named in the index ('h'). Runs used to share
        # hosp/h/ and never cleared it, so a rebuild with fewer hospitals (a file taken off as another hospital's) left
        # thousands of older per-code files whose hospital numbers pointed at the wrong entries of the new index
        # (Odessa, Houston, Texarkana, Georgia; found by the Nov 9 round trip).
        hk = a['prefix'] + 'hosp/' + time.strftime('r%Y%m%d-%H%M%S') + '/h/'
        env = dict(os.environ, AREA=area, UPLOAD='1', HKEY=hk, NP=os.environ.get('NP', '8'), MEM=os.environ.get('MEM', '11GB'))
        r = subprocess.run([sys.executable, f'{HERE}/h2_build.py', f'{d}/rows/*.parquet', f'{HERE}/payer_name_mapping.csv',
                            f'{d}/page.html', f'{d}/out'], env=env)
        if r.returncode:
            print(area, 'h2_build failed', flush=True); continue
        H_ = json.load(open(f'{d}/out/hosp_index.json')); H_['h'] = hk
        json.dump(H_, open(f'{d}/out/hosp_index.json', 'w'), separators=(',', ':'))
        s3.upload_file(f'{d}/out/hosp_index.json', B, hk[:-2] + 'hosp_index.json')
        s3.upload_file(f'{d}/out/hosp_index.json', B, a['prefix'] + 'hosp/hosp_index.json')
        n = len(json.load(open(f'{d}/out/hosp_index.json'))['src'])
        s3.put_object(Bucket=B, Key=SP + f'h2/{area}.done', Body=json.dumps({'files': n, 'secs': round(time.time() - t0),
                      'jobs': sorted(j['id'] for j in a['jobs'])}).encode())   # Oct 31: which hospital files (regions check it)
        subprocess.run(['rm', '-rf', d])
        print(area, 'done', n, 'hospital files', round(time.time() - t0), 's', flush=True)


# ---------------------------------------------------------------- GitHub runner
def plan_areas(O):
    # Nov 29, 2026: Medicare took the July 22 file's link down (404), so every Texas plan since Nov 20 stopped here with
    # KeyError 'Facility ID' and hosp-tx-2026-11 was never built. The saved copy of the same release
    # (reference/geo/hgi.csv, kept by geo_build.py) is read first; the link is only a fallback, and a reply that is not the
    # hospital list stops the plan with a plain message.
    raw = b''
    try: raw = O.s3.get_object(Bucket=O.B, Key='reference/geo/hgi.csv')['Body'].read()
    except Exception: pass
    if b'Facility ID' not in raw[:2000]:
        import requests
        raw = requests.get(HGI, timeout=300).content
    if b'Facility ID' not in raw[:2000]:
        sys.exit("STOP: Medicare's hospital list is not in storage (reference/geo/hgi.csv) and its link no longer returns the file; nothing planned")
    zips = {r['Facility ID']: r['ZIP Code'].strip()[:5] for r in csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))}
    metro = {r['zip5']: r['slug'] for r in csv.DictReader(open(f'{HERE}/../reference/geo/tx_zip_metro.csv'))}
    def area(z):
        for lo, hi, a in BIG:
            if lo <= z[:3] <= hi: return a
        return metro.get(z, 'small-towns')
    # Oct 15, 2026: each hospital's file is the one the daily run has now (R2 bot/manifest/hospitals + files), else the
    # October file in data/hospitals.csv; a file ruled another hospital's (bot/identity.py) is left off.
    sys.path.insert(0, f'{HERE}/../bot')
    import identity
    wrong = identity.load(O.s3, O.B)
    cur, nfix, nnew = {}, 0, 0
    for st_ in (['TX'] if not S7 else list(STATES)):
        def rd(k):
            try: return list(csv.DictReader(io.StringIO(O.s3.get_object(Bucket=O.B, Key=k)['Body'].read().decode())))
            except Exception: return []
        files = {f['url']: f for f in rd(f'bot/manifest/files/{st_}.csv')}
        for m in rd(f'bot/manifest/hospitals/{st_}.csv'):
            f = files.get(m.get('mrf_url', ''))
            if f and f.get('sha256') and f.get('r2_key') and m.get('status') != identity.WRONG_STATUS:
                cur[m['ccn']] = (m['mrf_url'], f['r2_key'], f['sha256'])
    # Nov 29, 2026 (Betsy: "how do we solve for the 100 skipped files and future skipped files"): Medicare's Hospital
    # General Information list has no rehab or long-term hospitals, so 100 saved Texas files had no ZIP and were skipped
    # without a word. Now a hospital with no ZIP there is looked up by its Medicare number in the hand-found list
    # (data/hospital_zip_extra.csv), then in CMS's Provider of Services file (every Medicare provider; same source as
    # hosp_zip_lookup.py). Answers are kept in storage (reference/geo/pos_zip.json) so each hospital is asked once; a miss
    # is asked again after a week. Whatever is still without a ZIP is named in the log, never skipped silently.
    try: extra = {r['ccn']: r['zip'].strip()[:5] for r in csv.DictReader(open(f'{HERE}/../data/hospital_zip_extra.csv')) if r.get('zip')}
    except Exception: extra = {}
    pos = O.getj('reference/geo/pos_zip.json', {}) or {}
    pos_new, still = [0], []
    def pos_zip(ccn):
        c = pos.get(ccn)
        if c and (c.get('zip') or time.time() - c.get('at', 0) < 7 * 86400): return c.get('zip', '')
        import urllib.parse, urllib.request
        z_, nm = '', ''
        try:
            u = ('https://data.cms.gov/data-api/v1/dataset/8ba0f9b4-9493-4aa0-9f82-44ea9468d1b5/data?'
                 + urllib.parse.urlencode({'filter[PRVDR_NUM]': ccn, 'size': 5}))
            rows = [x for x in json.loads(urllib.request.urlopen(u, timeout=60).read())
                    if x.get('PRVDR_NUM') == ccn and (x.get('ZIP_CD') or '')[:5].isdigit()]
            if rows: z_, nm = rows[0]['ZIP_CD'][:5], f"{rows[0].get('FAC_NAME')}, {rows[0].get('CITY_NAME')}"
        except Exception as e:
            O.log('Provider of Services lookup failed for', ccn, type(e).__name__); return ''   # not saved: asked again next run
        pos[ccn] = {'zip': z_, 'name': nm, 'at': time.time(), 'source': 'CMS Provider of Services file'}; pos_new[0] += 1
        return z_
    areas, nozip = {}, 0
    for r in csv.DictReader(open(f'{HERE}/../data/hospitals.csv')):
        if (r['state'] == 'TX') == S7 or r['state'] != 'TX' and not (S7 and r['state'] in STATES): continue
        if r['ccn'] in cur:
            u_, k_, h_ = cur[r['ccn']]
            if h_[:16] != (r.get('last_sha256') or '')[:16]: nnew += 1
            r = dict(r, mrf_url=u_, last_key=k_, last_sha256=h_)
        if not r['last_key'] or not r['last_sha256']: continue
        if identity.is_wrong(wrong, r['ccn'], r['mrf_url']): nfix += 1; continue
        z = zips.get(r['ccn'], '')
        if not z and not S7: z = extra.get(r['ccn'], '') or pos_zip(r['ccn'])
        if not z and not S7: nozip += 1; still.append(f"{r['name'].title()} ({r['ccn']})"); continue
        a = STATES[r['state']] if S7 else area(z)
        if a == 'dfw': continue
        j = dict(id=r['last_sha256'][:16], key=r['last_key'], url=r['mrf_url'], name=r['name'].title(), ccn=r['ccn'], zip=z)
        if all(x['id'] != j['id'] for x in areas.setdefault(a, [])): areas[a].append(j)
    out = {}
    for a, jobs in sorted(areas.items()):
        p = newest_build(O.s3, O.B, a)
        if not p and S7: p = f"site/every-st/{a}/{O.BID.split('-', 2)[2]}/"   # the state's insurer build is still running; same folder
        if p: out[a] = dict(prefix=p, jobs=jobs)
        else: O.log('no insurer build for', a, '- skipped')
    if pos_new[0]:
        try: O.putj('reference/geo/pos_zip.json', pos)
        except Exception as e: O.log('could not save the ZIP answers:', e)
    if still: O.log('STILL NO ZIP, left off (add to data/hospital_zip_extra.csv):', '; '.join(still[:60]), '...' if len(still) > 60 else '')
    O.log(sum(len(v['jobs']) for v in out.values()), 'hospital files in', len(out), 'areas;', nozip, 'saved files with no Medicare ZIP;',
          nnew, 'newer than October;', nfix, "left off as another hospital's file")
    return out


def fix_names(O, prefix):
    """Hospital names as the page shows them. Some systems put only the system name in every file (six Austin files said just
    "Ascension Seton", no city). When a file's name is shared by another file in the area, or it has no city, use Medicare's
    name and city for that hospital (data/hospitals.csv, matched by the file's fingerprint). Safe to run again."""
    key = prefix + 'hosp/hosp_index.json'
    try: H = json.loads(O.s3.get_object(Bucket=O.B, Key=key)['Body'].read())
    except Exception: return
    # Oct 15, 2026: never name a file after a hospital it was ruled not to belong to (bot/identity.py); when several hospitals
    # share a file, the one the build planned it for (its job's CCN) wins
    sys.path.insert(0, f'{HERE}/../bot')
    import identity
    wrong = identity.load(O.s3, O.B)
    plan = {j['id']: j['ccn'] for a in O.getj(O.SP + 'areas.json', {}).values() for j in a['jobs']}
    cms = {}
    for r in csv.DictReader(open(f'{HERE}/../data/hospitals.csv')):
        k = r['last_sha256'][:16]
        if not k or identity.is_wrong(wrong, r['ccn'], r['mrf_url']): continue
        if k not in cms or plan.get(k) == r['ccn']: cms[k] = (r['name'], r['city'])
    from collections import Counter
    n = Counter((x[0] or '').strip().lower() for x in H['src'])
    fixed = 0
    for x in H['src']:
        if x[5] in cms and (not x[1] or n[(x[0] or '').strip().lower()] > 1):
            nm, ct = cms[x[5]]
            if nm:
                t = ' '.join(nm.split()).title().replace("'S ", "'s ")
                for w in (' Of ', ' At ', ' The ', ' And ', ' For '): t = t.replace(w, w.lower())
                x[0], x[1] = t.replace(' Tx', ' TX').replace('Llc', 'LLC'), ' '.join((ct or '').split()).title(); fixed += 1
    if fixed:
        O.s3.put_object(Bucket=O.B, Key=key, Body=json.dumps(H, separators=(',', ':')).encode())
        O.log('hospital names:', fixed, 'of', len(H['src']), 'files named from Medicare\'s list in', prefix)


def run():
    os.environ.setdefault('BUILD', (f'hosp-{STB}-' if S7 else 'hosp-tx-') + (os.environ.get('HOSP_MONTH') if S7 and os.environ.get('HOSP_MONTH') else time.strftime('%Y-%m')))   # Nov 1, 2026: HOSP_MONTH from pages_loop.py (build_month.py)
    sys.path.insert(0, HERE)
    import orchestrate as O
    SP = O.SP
    # Oct 13: the state pages' hospital files are parsed while the insurer builds still run (plan + parse need no insurer
    # build); h2 and publish wait for orchestrate_states.py to reach its 'hosp' stage
    ready = not S7 or O.getj(f"site/builds/{STB}-{O.BID.split('-', 2)[2]}/state.json", {}).get('stage') == 'hosp'
    st = O.getj(SP + 'state.json', {'stage': 'plan', 'launches': {}, 'problems': [], 'published': {}})
    O.log('hospital build', O.BID, 'stage', st['stage'], '' if ready else '(insurer builds still running: parse only)')
    if st['stage'] == 'plan':
        areas = plan_areas(O)
        O.putj(SP + 'areas.json', areas)
        cached = {k.rsplit('/', 1)[1][:-8] for p in O.HPFX_READ for k in O.ls(p + 'rows/')}
        todo, seen = [], set()
        for a in areas.values():
            for j in a['jobs']:
                if j['id'] not in cached and j['id'] not in seen: seen.add(j['id']); todo.append(j)
        todo.sort(key=lambda j: j['id'])
        O.putj(SP + 'todo.json', todo)
        O.bundle()
        st.update(stage='parse', shards=min(8, max(1, len(todo) // 20)), todo=len(todo), areas=sorted(areas))
        O.log(len(todo), 'hospital files to parse on', st['shards'], 'machines')
    if st['stage'] == 'parse':
        todo = O.getj(SP + 'todo.json', [])
        hdone = {k.rsplit('/', 1)[1][:-5] for k in O.ls(O.HPFX + 'done/')}
        busy = 0
        for sh in range(st['shards']):
            role = f'hosp{sh}'
            left = [j for j in todo[sh::st['shards']] if j['id'] not in hdone]
            finished = not left or (st['launches'].get(role) and not O.alive(role))   # a machine that ended leaves its failures
            O.ensure(st, role, O.SIZE_HOSP, O.RUN_HOSP, dict(JOBS_KEY=SP + 'todo.json', SHARD=str(sh), SHARDS=str(st['shards']),
                                                             HPFX=O.HPFX), finished)
            busy += not finished
        failed = [j['name'] for j in todo if j['id'] not in hdone]
        O.log('parse:', len(todo) - len(failed), 'of', len(todo), 'files parsed;', busy, 'shares of the work not finished (see the lines above for which machines launched)')   # Nov 30: said 'machines working' even when none could launch
        if not busy:
            st['parse_failed'] = failed; st['stage'] = 'h2'
    if S7 and st['stage'] in ('h2', 'publish', 'done'):   # 'done': still checks for a newer insurer build to republish
        return state_by_state(O, st)
    if st['stage'] == 'h2' and not ready:
        O.log('hospital files parsed; waiting for the state insurer builds before building each state\'s hospital pages')
    if st['stage'] == 'h2' and ready:
        areas = st['areas']
        small = [a for a in areas if a not in SOLO]
        groups = [[a] for a in areas if a in SOLO] + [small[i::4] for i in range(4) if small[i::4]]
        done = {k.rsplit('/', 1)[1][:-5] for k in O.ls(SP + 'h2/')}
        busy = 0
        for i, g in enumerate(groups):
            role = f'h2-{i}'
            if os.environ.get('H2_FREE') == '1':   # Nov 29, 2026: the areas are built on free GitHub machines (hosp-redo.yml); rent nothing here
                busy += not all(a in done for a in g); continue
            finished = all(a in done for a in g) or (st['launches'].get(role) and not O.alive(role))
            O.ensure(st, role, O.SIZE_H2, f"/root/v/bin/python /root/h/hosp_area.py h2 {' '.join(g)} >> /root/run.log 2>&1",
                     dict(SP=SP, NP='8', MEM='11GB'), finished)
            busy += not finished
        O.log('h2:', len([a for a in areas if a in done]), 'of', len(areas), 'areas built;', busy, 'groups not finished' + (' (no machines rented: h2_free)' if os.environ.get('H2_FREE') == '1' else ''))
        if not busy: st['stage'] = 'publish'
    if st['stage'] == 'done' and not st.get('names_fixed'): st['stage'] = 'publish'
    if st['stage'] == 'done' and any(str(v).startswith('failed') and st.get('publish_tries', {}).get(a, 1) < PUBLISH_TRIES
                                     for a, v in st.get('published', {}).items()):
        st['stage'] = 'publish'   # Dec 5, 2026: a failed Texas page left in 'done' gets its next try
    if st['stage'] == 'publish':
        if not st.get('names_fixed'):   # Oct 13: pages published before the name fix go out again
            st['published'], st['names_fixed'] = {}, True
        done = {k.rsplit('/', 1)[1][:-5]: k for k in O.ls(SP + 'h2/')}
        tries, errs = st.setdefault('publish_tries', {}), st.setdefault('publish_errors', {})
        t0 = time.time()
        for a in st['areas']:
            if a not in done: continue
            if a in st['published']:   # Dec 5, 2026: a failed publish is tried again, up to PUBLISH_TRIES in all (Wichita Falls was never retried)
                if not str(st['published'][a]).startswith('failed') or tries.get(a, 1) >= PUBLISH_TRIES: continue
                tries[a] = tries.get(a, 1) + 1; st['published'].pop(a, None)
                O.log(a, 'publish failed before: trying again (try', tries[a], 'of', PUBLISH_TRIES, ')')
            if time.time() - t0 > 3 * 3600: break   # the rest go on the next run
            fix_names(O, st['plan_prefix'][a] if 'plan_prefix' in st else O.getj(SP + 'areas.json', {})[a]['prefix'])
            r = subprocess.run([sys.executable, f'{HERE}/city_page.py', a, '--deploy', '--out', f'/tmp/city-{a}'],
                               capture_output=True, text=True, timeout=3600)
            print(r.stdout[-1200:], r.stderr[-1200:], flush=True)
            if r.returncode == 0:
                st['published'][a] = 'live with hospitals'; errs.pop(a, None)
            else:   # Dec 5, 2026: keep the end of the publish output in state.json, so the reason survives if the run log is lost
                st['published'][a] = f'failed: page not published (try {tries.get(a, 1)} of {PUBLISH_TRIES})'
                errs[a] = ((r.stdout or '')[-1500:] + '\n' + (r.stderr or '')[-1500:])
            O.putj(SP + 'state.json', st)
        pending = [a for a in st['areas'] if a in done and (a not in st['published'] or (
            str(st['published'][a]).startswith('failed') and tries.get(a, 1) < PUBLISH_TRIES))]
        if not pending:
            st['stage'] = 'done'
            O.log('published:', st['published'])
    O.putj(SP + 'state.json', st)


def replan():
    """Nov 29, 2026 (Betsy: weekly hospital catch-up). Remake a build's hospital list after it was planned, so files saved
    or changed since then get onto the pages without waiting for next month. Texas areas only for now (the state scopes
    split some states into regions and need their own version). Compares the new list with the build's areas.json; if no
    area changed it does nothing. Otherwise: keeps a copy of the old list (areas_before_<time>.json), saves the new one
    and the list of files not read yet, clears the changed areas' build and publish marks, and sets the build back to its
    reading step. The next runs of hosp-areas.yml read the new files, and the changed areas are rebuilt and republished;
    areas whose list did not change are left exactly as they are.
    Usage: BUILD=hosp-tx-2026-11 python site/hosp_area.py replan"""
    # Nov 30, 2026 (Betsy: "state"): the state scopes too. A state's own list is remade the same way. A state split into
    # regional pages keeps its regions' entries; their lists are worked out again from the state's new list by split_flow
    # on the next run (their 'hv' mark is cleared), which rebuilds and republishes only the regions whose files changed.
    # REPLAN_DRY=1 prints what would change and writes nothing.
    dry = os.environ.get('REPLAN_DRY') == '1'
    if S7 and not os.environ.get('BUILD'): sys.exit('replan for a state scope needs BUILD (e.g. hosp-st-2026-11); nothing changed')
    os.environ.setdefault('BUILD', 'hosp-tx-' + time.strftime('%Y-%m'))
    sys.path.insert(0, HERE)
    import orchestrate as O
    SP = O.SP
    st = O.getj(SP + 'state.json', None)
    if not st: O.log('no build', O.BID, 'yet: the normal run plans it'); return
    if st.get('stage') in ('plan', 'parse'): O.log('build', O.BID, 'is still at', st['stage'], '- nothing to replan'); return
    old, new = O.getj(SP + 'areas.json', {}), plan_areas(O)
    ids = lambda a, P: sorted(j['id'] for j in P.get(a, {}).get('jobs', []))
    if S7:   # regional entries (made by split_flow) are kept; only the states this scope plans are compared
        full = dict(old); full.update(new)
        changed = sorted(a for a in new if ids(a, old) != ids(a, new))
    else:
        full = new
        changed = sorted(a for a in set(old) | set(new) if ids(a, old) != ids(a, new))
    cached = {k.rsplit('/', 1)[1][:-8] for p in O.HPFX_READ for k in O.ls(p + 'rows/')}
    # Nov 30, 2026: files on the list that were never read (their machine died before reaching them) are read too, and
    # their areas rebuilt. A file that stopped the reader twice (hosp_every.py tried/<id>.json) is left out and named,
    # so it is not queued again every week.
    crashed = set()
    for k in O.ls(O.HPFX + 'tried/'):
        try:
            if json.loads(O.s3.get_object(Bucket=O.B, Key=k)['Body'].read()).get('n', 0) >= 2: crashed.add(k.rsplit('/', 1)[1][:-5])
        except Exception: pass
    todo, seen, unread_areas, skipped = [], set(), set(), set()
    for an, a in new.items():
        for j in a['jobs']:
            if j['id'] in cached: continue
            if j['id'] in crashed: skipped.add(j.get('name', j['id'])); continue
            unread_areas.add(an)
            if j['id'] not in seen: seen.add(j['id']); todo.append(j)
    todo.sort(key=lambda j: j['id'])
    if skipped: O.log('replan: not queued, stopped the reader twice:', '; '.join(sorted(skipped)))
    if not changed and not todo: O.log('replan: every area has the same hospital files as before and none is unread; nothing changed'); return
    for a in changed:
        O.log(f"replan {a}: {len(ids(a, old))} -> {len(ids(a, new))} hospital files (+{len(set(ids(a, new)) - set(ids(a, old)))} new, -{len(set(ids(a, old)) - set(ids(a, new)))} gone)")
    if unread_areas - set(changed): O.log('replan: same list but unread files in', ', '.join(sorted(unread_areas - set(changed))))
    changed = sorted(set(changed) | unread_areas)
    if dry:
        gb = sum(int(j.get('bytes') or 0) for j in todo) / 1e9
        O.log('replan DRY RUN:', len(changed), 'areas would change:', ', '.join(changed), ';', len(todo), 'hospital files to read',
              f'({gb:.1f} GB where the size is known)' if gb else '', '; nothing written'); return
    O.putj(SP + f"areas_before_{time.strftime('%Y%m%d-%H%M%S')}.json", old)
    if S7 and _regions:
        for a in changed:
            for r in _regions.REGIONS.get(a, []):
                if r in full: full[r] = dict(full[r], hv=None)   # split_flow works this region's list out again
    O.putj(SP + 'areas.json', full); O.putj(SP + 'todo.json', todo)
    O.bundle()
    for a in changed:
        try: O.s3.delete_object(Bucket=O.B, Key=SP + f'h2/{a}.done')   # a small marker, as redo() does; the built files stay
        except Exception: pass
        st.get('published', {}).pop(a, None); st.get('publish_tries', {}).pop(a, None)
    st['launches'] = {k: v for k, v in st.get('launches', {}).items() if S7 and not k.startswith('hosp') and k[3:] not in changed}
    st.update(stage='parse', shards=min(8, max(1, len(todo) // 20)), todo=len(todo), areas=sorted(new) if not S7 else st.get('areas', sorted(new)))
    O.putj(SP + 'state.json', st)
    O.log('replan:', len(changed), 'areas changed;', len(todo), 'hospital files to read; build set back to its reading step')


def redo(areas):
    """Oct 15, 2026: take files ruled another hospital's (bot/identity.py) off some areas' pages now, without waiting for the
    next monthly build. Drops those files from the build's areas.json and clears the areas' h2 and publish marks, so the
    next runs of hosp-areas.yml (same BUILD / HOSP_SCOPE) rebuild and republish just them. New files come with the next build.
    Usage: BUILD=hosp-tx-2026-10 python site/hosp_area.py redo houston odessa ...   (HOSP_SCOPE=s7 for state pages)"""
    os.environ.setdefault('BUILD', (f'hosp-{STB}-' if S7 else 'hosp-tx-') + (os.environ.get('HOSP_MONTH') if S7 and os.environ.get('HOSP_MONTH') else time.strftime('%Y-%m')))   # Nov 1, 2026: HOSP_MONTH from pages_loop.py (build_month.py)
    sys.path.insert(0, HERE); sys.path.insert(0, f'{HERE}/../bot')
    import orchestrate as O, identity
    wrong = identity.load(O.s3, O.B)
    plan, st = O.getj(O.SP + 'areas.json', {}), O.getj(O.SP + 'state.json', {})
    for a in areas:
        if a not in plan: O.log(a, 'is not in build', O.BID); continue
        before = len(plan[a]['jobs'])
        plan[a]['jobs'] = [j for j in plan[a]['jobs'] if not identity.is_wrong(wrong, j['ccn'], j['url'])]
        O.log(a, before - len(plan[a]['jobs']), "file(s) taken off as another hospital's;", len(plan[a]['jobs']), 'left')
        if not os.environ.get('KEEP_H2'):   # Nov 9, 2026: KEEP_H2=1 (hosp-redo.yml): the area was just rebuilt; only republish it
            try: O.s3.delete_object(Bucket=O.B, Key=O.SP + f'h2/{a}.done')
            except Exception: pass
        st.get('published', {}).pop(a, None)
        st.get('publish_tries', {}).pop(a, None)   # Nov 9, 2026: a fresh set of publish tries
        st.get('launches', {}).pop(f'h2-{a}', None)
    if not S7 and not os.environ.get('KEEP_H2'):   # Texas areas share machines in groups: let every group whose areas are all still built count as finished
        st['launches'] = {k: v for k, v in st.get('launches', {}).items() if not k.startswith('h2-')}
    st['stage'] = 'h2'
    O.putj(O.SP + 'areas.json', plan); O.putj(O.SP + 'state.json', st)
    O.log('next hosp-areas.yml runs with BUILD', O.BID, 'rebuild and republish', ', '.join(areas))


def split_flow(O, st, a, done):
    """Oct 31, 2026 (Betsy chose regional pages): a state too big for one page (California) is split into regional builds
    (site/region_split.py, on a rented machine), each region gets its own hospital files (h2, same as a state) and is
    published as its own page, and the state's address is published last as a page linking to the regions
    (city_page.py landing_page). Returns how many machines are still working. A new state build splits again."""
    SP, R = O.SP, list(_regions.REGIONS[a])
    if not _regions.LIVE: O.log(a, 'waiting: regional pages are being tested (regions.LIVE)'); return 0
    src = newest_build(O.s3, O.B, a); month = src.rstrip('/').rsplit('/', 1)[1]
    pre = {r: f'site/every-st/{r}/{month}/' for r in R}
    sj = {r: O.getj(pre[r] + 'split.json', {}) for r in R}
    split_ok = all(sj[r].get('src') == src and sj[r].get('v', 1) == _regions.SPLIT_V for r in R)
    ss = st.setdefault('split_src', {}); want = f'{src}#v{_regions.SPLIT_V}'
    if not split_ok:
        role = f'split-{a}'
        if ss.get(a) != want:   # a new state build: split again, and the regions start over
            O.log(a, 'too big for one page: splitting', src, 'into', ', '.join(R))
            ss[a] = want; st['launches'].pop(role, None)
            for r in R:
                st['published'].pop(r, None); st['launches'].pop(f'h2-{r}', None)
                try: O.s3.delete_object(Bucket=O.B, Key=SP + f'h2/{r}.done')
                except Exception: pass
            if a not in _regions.ALONGSIDE:   # the too-big statewide page (California); ALONGSIDE states keep theirs
                try: O.s3.delete_object(Bucket=O.B, Key=f'site/deploy/cities/{a}/price-finder.html')
                except Exception: pass
        if st['launches'].get(role, 0) >= 3 and not O.alive(role):
            O.log(a, 'REGIONAL SPLIT FAILED 3 times: see the split machine log (run.log); nothing published')
            alert_once(O, st, f'split-failed-{a}', f'{a}: regional split failed 3 times',
                       f'The machine that splits {a} into regional pages failed 3 times, so none of its regional pages are '
                       'published. See the split machine log (run.log).')
            return 0
        if not O.alive(role): O.bundle()   # the machine runs this repository's current code
        O.ensure(st, role, SIZE_SPLIT, f"/root/v/bin/python /root/h/hosp_area.py split {a} >> /root/run.log 2>&1", dict(SP=SP), False)
        O.log(a, 'regional split running (about an hour); the publish lock is freed meanwhile')
        return 0   # not 'busy': the split takes long, so the page job frees the site lock and the next run checks again
    plan = O.getj(SP + 'areas.json', {})
    changed = False
    if any(plan.get(r, {}).get('prefix') != pre[r] or plan.get(r, {}).get('v') != _regions.SPLIT_V or plan.get(r, {}).get('hv') != _regions.HOSP_V for r in R):
        # each region's hospitals: the state's hospital files whose hospital ZIP (Medicare's hospital list) is in the region.
        # Oct 31 (Betsy): a hospital with no ZIP there is placed by the city its own price file gives (the state's hospital
        # index), when every provider placed in that city is in one region (split.json city_region); else it is left off and named.
        cr = sj[R[0]].get('city_region', {})
        hcity = {}
        try:
            for x in O.getj(src + 'hosp/hosp_index.json', {}).get('src', []):
                if len(x) > 5 and x[5]: hcity[x[5]] = (x[1] or '').strip().lower()
        except Exception as e: O.log(a, 'state hospital index not read:', e)
        xz = _regions.hospital_zips(_regions.STATE_CODE[a])
        def where(j):
            return (_regions.region_of_zip(a, j.get('zip')) or _regions.region_of_zip(a, xz.get(j.get('ccn', '')))
                    or cr.get(hcity.get(j.get('id'), '')))
        for r in R:
            jobs = [j for j in plan[a]['jobs'] if where(j) == r]
            if plan.get(r, {}).get('prefix') == pre[r] and {j['id'] for j in plan[r].get('jobs', [])} != {j['id'] for j in jobs}:
                O.log(r, 'hospital files changed: building its hospital prices again')   # same split, more hospitals placed
                st['published'].pop(r, None); st['launches'].pop(f'h2-{r}', None)
                try: O.s3.delete_object(Bucket=O.B, Key=SP + f'h2/{r}.done')
                except Exception: pass
                done.discard(r)
            plan[r] = {'prefix': pre[r], 'v': _regions.SPLIT_V, 'hv': _regions.HOSP_V, 'jobs': jobs}
        O.putj(SP + 'areas.json', plan)
        nz = [j for j in plan[a]['jobs'] if not _regions.region_of_zip(a, j.get('zip'))]
        lost = [j for j in nz if not where(j)]
        O.log(a, 'hospital files by region:', ', '.join(f"{r} {len(plan[r]['jobs'])}" for r in R),
              f'| placed by city {len(nz) - len(lost)} of {len(nz)} without a ZIP | left off: ' + ('; '.join(j.get('name', j.get('id', '?')) for j in lost) or 'none'))
    tries, busy, bundled = st.setdefault('publish_tries', {}), 0, False
    for r in R:
        if r in done and r not in st['published']:   # a region's hospital build counts only for its current hospital list
            if O.getj(SP + f'h2/{r}.done', {}).get('jobs') != sorted(j['id'] for j in plan[r]['jobs']):
                O.log(r, 'hospital build was for an older hospital list: building again')
                try: O.s3.delete_object(Bucket=O.B, Key=SP + f'h2/{r}.done')
                except Exception: pass
                done.discard(r); st['launches'].pop(f'h2-{r}', None)
        if str(st['published'].get(r, '')).startswith('failed: page not published') and tries.get(r, 1) < PUBLISH_TRIES:
            tries[r] = tries.get(r, 1) + 1; st['published'].pop(r, None)
            O.log(r, 'publish failed before: trying again (try', tries[r], 'of', PUBLISH_TRIES, ')')
        if r in st['published']: continue
        role = f'h2-{r}'
        gave_up = st['launches'].get(role, 0) >= 2 and not O.alive(role)
        if not (r in done or gave_up or bundled or O.alive(role)): O.bundle(); bundled = True   # machines get today's code
        O.ensure(st, role, O.SIZE_H2, f"/root/v/bin/python /root/h/hosp_area.py h2 {r} >> /root/run.log 2>&1",
                 dict(SP=SP, NP='8', MEM='11GB'), r in done or gave_up)
        if r in done: publish_one(O, st, r, 'live with hospitals')
        elif gave_up: publish_one(O, st, r, 'live, insurer rates only: its hospital machine failed twice')
        else: busy += 1
    live = [r for r in R if str(st['published'].get(r, '')).startswith('live')]
    O.log(a, 'regional pages:', len(live), 'of', len(R), 'live')
    lr = st.setdefault('landing_regions', {})   # Nov 2, 2026: a changed region list (Michigan's Detroit area) republishes the state's address page
    if a not in _regions.ALONGSIDE and str(st['published'].get(a, '')).startswith('live') and lr.get(a) != R and len(live) == len(R) and not busy:
        O.log(a, 'region list changed since its address page was published: publishing it again'); st['published'].pop(a, None)
    if a not in _regions.ALONGSIDE and len(live) == len(R) and not busy and not str(st['published'].get(a, '')).startswith('live'):
        publish_one(O, st, a, 'live: page linking to its regional pages')
        if str(st['published'].get(a, '')).startswith('live'): lr[a] = R
    return busy


IDLE = '/tmp/hosp_idle'   # the workflow stops looping (and frees the site-build lock) when this exists
H2_RETRIES = 1             # Oct 24, 2026: a page live without hospitals (machine failed twice) gets this many more tries
MED_AREAS_V = 1   # Oct 30, 2026: Medicare doctor fees by each provider's own area (site/med_areas.py); raise to republish
PUBLISH_TRIES = 3          # Oct 21, 2026: how many times a state page's publish step is tried before it is left failed


# Nov 1, 2026 (Betsy: "so that we aren't continually trapped"): Michigan's page came out at 48.1 MiB, failed the host's
# 25 MiB limit three times in a row (the same build makes the same page, so retries can't help) and then sat unpublished
# with one line in a log. Now: every page's size is recorded (st['page_mib']); a page over the limit is marked "too big"
# at once (no retries) and Betsy gets a GitHub issue saying what to do; a page over SIZE_WARN_MIB gets a heads-up issue
# while there is still room, so the regions can be drawn before it breaks; and any page or split the bot gives up on
# opens an issue instead of only a log line. Each alert is sent once per build (st['alerts']).
SIZE_LIMIT_MIB = 24        # city_page.PAGE_MAX: the host takes 25 MiB, the builder stops at 24
SIZE_WARN_MIB = 19         # about 80% of the limit: time to draw regions (site/regions.py)
TOO_BIG = 'failed: too big for one page'
SIZE_RX = re.compile(r'(?:page is|page size:|\() ?([0-9.]+) MiB')


def alert_once(O, st, key, title, body):
    sent = st.setdefault('alerts', {})
    if key in sent: return
    sent[key] = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())
    try: O.issue(title, body + f'\n\n(Sent once by site/hosp_area.py for build {O.BID}.)')
    except Exception as e: O.log('alert not sent:', e)


def page_size(out):
    m = SIZE_RX.findall(out or '')
    return float(m[-1]) if m else None


def size_alerts(O, st, a, mib, built_from=''):
    """record a page's size; open an issue when it is too big or getting close"""
    if mib is None: return
    st.setdefault('page_mib', {})[a] = mib
    if mib > SIZE_LIMIT_MIB:
        alert_once(O, st, f'too-big-{a}', f'{a}: Price Finder page too big to publish ({mib:.1f} MiB; the host takes 25)',
                   f'The {a} page came out at {mib:.1f} MiB, over the website host\'s 25 MiB limit, so it was not published. '
                   'Retrying won\'t help: the same build makes the same page. Nothing is lost: the insurer build '
                   f'({built_from or "this month"}) is kept and is split into regional pages without being rebuilt.\n\n'
                   f'**To fix:** add {a} to `REGIONS`, `STATE_CODE`, `ON` and `NEIGHBORS` in `site/regions.py` (whole counties, '
                   'each region well under 19 MiB; see Michigan, Nov 1, 2026). The next hourly state-pages run splits it.')
    elif mib >= SIZE_WARN_MIB:
        alert_once(O, st, f'near-limit-{a}', f'{a}: Price Finder page is {mib:.1f} MiB, close to the 25 MiB limit',
                   f'The {a} page is {mib:.1f} MiB. It still publishes, but a few more networks or codes next month could push '
                   'it over the website host\'s 25 MiB limit. ' + ('It is already a regional page: split it into smaller regions (fewer '
                   'counties) in site/regions.py, or move prices to per-code files (healthcare-files-plan #11).'
                   if _regions and a in _regions.PARENT else 'Draw its regional pages now (site/regions.py) so it never gets stuck.'))


def publish_one(O, st, a, how):
    fix_names(O, O.getj(O.SP + 'areas.json', {})[a]['prefix'])
    r = subprocess.run([sys.executable, f'{HERE}/city_page.py', a, '--deploy', '--out', f'/tmp/city-{a}'],
                       capture_output=True, text=True, timeout=3600)
    print(r.stdout[-1200:], r.stderr[-1200:], flush=True)
    out = (r.stdout or '') + (r.stderr or '')
    mib = page_size(out)
    if r.returncode != 0 and 'website host takes files up to' in out:
        st['published'][a] = f'{TOO_BIG} ({mib:.1f} MiB; the host takes 25): needs regional pages (site/regions.py)' if mib else \
            f'{TOO_BIG}: needs regional pages (site/regions.py)'
        size_alerts(O, st, a, mib if mib else SIZE_LIMIT_MIB + 1, newest_build(O.s3, O.B, a))
    elif r.returncode != 0 and 'held by the audit gate' in out:   # Nov 9, 2026: the same build fails the same checks; no retries
        st['published'][a] = 'held by the audit gate: Critical findings (storage audit/gate/)'
        g = [l for l in out.splitlines() if l.startswith('audit gate ') or l.startswith('    ')][:40]
        alert_once(O, st, f'gate-{a}-{newest_build(O.s3, O.B, a)}', f'{a}: Price Finder page held by the audit gate',
                   f'The {a} page was built but not published: the data accuracy rule checks (site/audit_gate.py) found Critical '
                   'problems. The live page is unchanged. Fix the cause in the bot, then clear this area from `published` in its '
                   'state.json to try again.\n\n```\n' + '\n'.join(g)[-3500:] + '\n```')
    else:
        st['published'][a] = how if r.returncode == 0 else 'failed: page not published (see this run\'s log)'
        if r.returncode == 0: size_alerts(O, st, a, mib)
    st.setdefault('published_from', {})[a] = newest_build(O.s3, O.B, a)
    if r.returncode == 0: st.setdefault('med_areas', {})[a] = MED_AREAS_V
    O.log('published', a, '->', st['published'][a])
    O.putj(O.SP + 'state.json', st)


def early_size_ok(O, st, a):
    """Nov 1, 2026: as soon as a state's insurer build is done, and before a hospital machine is rented for it, build its page
    once in check mode (no deploy; a few minutes on GitHub's free machine) and look at the size. Over the limit: the page is
    marked too big and Betsy gets an issue right away, instead of after the hospital build and three failed publishes.
    Hospital files add a little, so the near-limit heads-up uses the same 80% mark. Once per insurer build; any error
    in the check lets the build go on as before."""
    src = newest_build(O.s3, O.B, a)
    chk = st.setdefault('size_checked', {})
    if chk.get(a, {}).get('src') == src:
        return chk[a].get('ok', True)
    try:
        r = subprocess.run([sys.executable, f'{HERE}/city_page.py', a, '--check', '--out', f'/tmp/check-{a}'],
                           capture_output=True, text=True, timeout=3600)
        mib = page_size((r.stdout or '') + (r.stderr or ''))
    except Exception as e:
        O.log(a, 'early size check skipped:', e); mib = None
    ok = mib is None or mib <= SIZE_LIMIT_MIB
    chk[a] = {'src': src, 'mib': mib, 'ok': ok}
    O.log(a, 'early size check:', f'{mib:.1f} MiB' if mib is not None else 'no size (check failed; going on)', '' if ok else '-> TOO BIG')
    if not ok:
        st['published'][a] = f'{TOO_BIG} ({mib:.1f} MiB before hospital prices; the host takes 25): needs regional pages (site/regions.py)'
    size_alerts(O, st, a, mib, src)
    O.putj(O.SP + 'state.json', st)
    return ok


def state_by_state(O, st):
    """Oct 15, 2026 (Betsy): each state's page goes live as soon as that state's insurer build is done, instead of all seven
    waiting for the slowest (Georgia). A state is ready when site/every-st/<state>/<YYYY-MM>/embed.json exists. Each ready
    state gets its own hospital machine (h2-<state>, 2 tries); when its hospital files are built it is published at once. If
    its hospital machine fails twice, the page still goes live with insurer rates only and the run says so."""
    SP, month = O.SP, O.BID.split('-', 2)[2]
    st['names_fixed'] = True   # state pages were never published before the name fix; fix_names runs before each publish
    areas = st['areas']
    # Oct 16, 2026: a state rebuilt after the month's build (orchestrate_states.py rebuild, e.g. new Anthem tables) has a newer
    # insurer build than the one its page was published from: rebuild its hospital files next to it and publish it again.
    # Pages published before this was added count as published from their newest build at the first check.
    frm = st.setdefault('published_from', {})
    for a in areas:
        if a not in st['published']: continue
        nb = newest_build(O.s3, O.B, a)
        if a not in frm: frm[a] = nb; continue
        if nb and nb != frm[a]:
            O.log(a, 'has a newer insurer build', nb, 'than its page (', frm[a], '): rebuilding its hospital files and publishing it again')
            st['published'].pop(a, None); st['launches'].pop(f'h2-{a}', None); st['stage'] = 'h2'
            try: O.s3.delete_object(Bucket=O.B, Key=SP + f'h2/{a}.done')
            except Exception: pass
    # Oct 21, 2026 (Betsy): a page whose publish step failed is tried again on the next runs, up to PUBLISH_TRIES times in
    # all. Before this, a failed publish was recorded once and never retried (Connecticut was built Oct 18 and sat unpublished
    # for three days after city_page.py was fixed). After the last try it stays "failed" and the run log says so.
    tries = st.setdefault('publish_tries', {})
    # Oct 30, 2026: when the page builder (city_page.py) changes, pages that failed to publish get their tries back. VA, DC, FL
    # and WI used up all 3 tries on "unknown city" (the n5 states were never added to city_page.py) and would have stayed failed.
    try:
        import hashlib
        cp_ver = hashlib.sha1(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'city_page.py'), 'rb').read()).hexdigest()[:12]
    except Exception: cp_ver = None
    if cp_ver and st.get('publish_code') != cp_ver:
        for a in areas:
            if str(st['published'].get(a, '')).startswith('failed: page not published') and tries.get(a, 1) >= PUBLISH_TRIES:
                O.log(a, 'page builder changed since its last publish try: its tries start over')
                tries[a] = 0
        st['publish_code'] = cp_ver
    for a in areas:
        if str(st['published'].get(a, '')).startswith('failed: page not published'):
            if tries.get(a, 1) < PUBLISH_TRIES:
                tries[a] = tries.get(a, 1) + 1
                O.log(a, 'publish failed before: trying again (try', tries[a], 'of', PUBLISH_TRIES, ')')
                st['published'].pop(a, None)
            else:
                O.log(a, 'STILL NOT PUBLISHED after', PUBLISH_TRIES, 'tries: see the publish step in earlier runs')
                alert_once(O, st, f'gave-up-{a}', f'{a}: Price Finder page not published after {PUBLISH_TRIES} tries',
                           f'The {a} page failed its publish step {PUBLISH_TRIES} times and the bot has stopped trying. The reason '
                           'is in the "pages" job log of the State Price Finder pages (shared) runs. Its tries start over '
                           'by themselves when site/city_page.py changes.')
    # Oct 30, 2026 (Betsy): a live page in a state with more than one Medicare doctor-fee area, published before each
    # provider was compared with their own area (site/med_areas.py), is published once more with the same build.
    try:
        import med_areas
        from city_page import STATE_OF
        ma = st.setdefault('med_areas', {})
        for a in areas:
            if STATE_OF.get(a) in med_areas.AREAS and str(st['published'].get(a, '')).startswith('live') and ma.get(a) != MED_AREAS_V:
                O.log(a, 'published before Medicare areas: publishing it again')
                ma[a] = MED_AREAS_V; st['published'].pop(a, None)
    except Exception as e: O.log('Medicare areas republish check skipped:', e)
    # Oct 24, 2026 (Betsy): Arizona went live with insurer rates only after its hospital machine hit the same bug twice
    # (h2_build.py temp folder). A page published that way is tried once more on a later run, with fresh machines.
    h2r = st.setdefault('h2_retries', {})
    for a in areas:
        if 'hospital machine failed twice' in str(st['published'].get(a, '')) and h2r.get(a, 0) < H2_RETRIES:
            h2r[a] = h2r.get(a, 0) + 1
            O.log(a, 'went live without hospitals: building its hospital files again (retry', h2r[a], 'of', H2_RETRIES, ')')
            st['published'].pop(a, None); st['launches'].pop(f'h2-{a}', None); st['stage'] = 'h2'
            O.bundle()   # the machines' code bundle was made when this build started: send them today's fixes
    ready = [a for a in areas if O.exists(f'site/every-st/{a}/{month}/embed.json')]
    done = {k.rsplit('/', 1)[1][:-5] for k in O.ls(SP + 'h2/')}
    busy = 0
    for a in ready:
        if _regions and a in _regions.REGIONS and a in _regions.ON:   # Oct 31, 2026: regional pages (split_flow), checked every run
            busy += split_flow(O, st, a, done)   # even once its page is live: a new split version or build redoes the regions
            if a not in _regions.ALONGSIDE: continue   # California: its address is the page linking to the regions
        if a in st['published']: continue
        if a not in done and not early_size_ok(O, st, a): continue   # Nov 1, 2026: too big: no hospital machine, an issue instead
        role = f'h2-{a}'
        gave_up = st['launches'].get(role, 0) >= 2 and not O.alive(role)
        O.ensure(st, role, O.SIZE_H2, f"/root/v/bin/python /root/h/hosp_area.py h2 {a} >> /root/run.log 2>&1",
                 dict(SP=SP, NP='8', MEM='11GB'), a in done or gave_up)
        if a in done: publish_one(O, st, a, 'live with hospitals')
        elif gave_up: publish_one(O, st, a, 'live, insurer rates only: its hospital machine failed twice')
        else: busy += 1
    waiting = [a for a in areas if a not in ready]
    live = sum(str(st['published'].get(a, '')).startswith('live') for a in areas)   # Nov 1: failed pages no longer count as published
    failed = [a for a in areas if str(st['published'].get(a, '')).startswith('failed')]
    O.log('state pages:', live, 'of', len(areas), 'live;', ('FAILED: ' + ', '.join(failed) + ';') if failed else '',
          busy, 'hospital machines working;', 'insurer build still running for ' + ', '.join(waiting) if waiting else 'every state built')
    # Nov 8, 2026: a state split into regional pages isn't finished until its regions are live (or have used up their tries).
    # Missouri/Colorado/Georgia went 'done' with no region published because 'failed: too big' counted as published.
    pending = [r for a in areas if _regions and a in _regions.REGIONS and a in _regions.ON for r in _regions.REGIONS[a]
               if not str(st['published'].get(r, '')).startswith('live') and f'split-failed-{a}' not in st.get('alerts', {})
               and st.get('publish_tries', {}).get(r, 0) < PUBLISH_TRIES]
    if all(a in st['published'] for a in areas) and not pending:
        st['stage'] = 'done'; O.log('published:', st['published'])
    elif pending and not busy:
        O.log('regional pages still to publish:', ', '.join(pending))
    elif not busy:
        open(IDLE, 'w').write('waiting for ' + ', '.join(waiting))   # nothing to do until another state's build finishes
    O.putj(SP + 'state.json', st)


if __name__ == '__main__':
    if sys.argv[1] == 'redo': redo(sys.argv[2:])
    elif sys.argv[1] == 'replan': replan()
    elif sys.argv[1] == 'h2': h2(sys.argv[2:])
    elif sys.argv[1] == 'split': import region_split; region_split.main(sys.argv[2])   # Oct 31, 2026: on a rented machine
    else: run()
