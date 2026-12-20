"""Oct 30, 2026 (Betsy): ONE job publishes every state's page, one scope after another, instead of one waiting job per scope.

Why: publishing deploys the site, so it holds the website build's shared lock (site-build-v2). GitHub keeps only ONE job
waiting on a lock: each newly waiting job cancels the one that was waiting before. With a waiting `pages` job per scope
(state-builds.yml's 10-scope matrix, state-pages.yml for the seven states, ct-pages.yml, nc-pages.yml), the jobs kept
cancelling each other, and on Oct 30 no state page except Ohio/Indiana/Kentucky got a turn for hours. Now every waiting
job does the same thing (all scopes), so when a newer one replaces an older one nothing is lost.

Each pass runs `hosp_area.py run` once per scope (round robin, so a scope whose hospital machines are still working
doesn't hold up the others), skipping scopes that are finished or have nothing to do yet. It stops, freeing the lock, when
no scope has work in progress; the next run (hourly, or started by a build) picks the rest up. Out of time: it starts a
fresh run of state-builds.yml.
Usage: python site/pages_loop.py
"""
import json, os, subprocess, sys, time
import boto3
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_month import month_for

HERE = os.path.dirname(os.path.abspath(__file__))
IDLE = '/tmp/hosp_idle'                        # hosp_area.py writes this when its scope has nothing to do for now
OWN = ['s7', 'nc', 'ct']                       # scopes from before state_scopes.json (no insurer-build pre-check, as before)
SHARED = [k for k in json.load(open(f'{HERE}/state_scopes.json')) if not k.startswith('_')]
# Nov 30, 2026: November's Texas hospital build (hosp-tx-2026-11: 379 hospital files, rebuilt Nov 30) is the one to move
# along now. This loop holds the 'site-build-v2' line for up to 320 minutes at a time, so a hand-started republish
# (hosp-areas.yml) waits behind it and is replaced by the next hourly run; the loop has to do the republish itself.
# Every area of that build is already built, so this rents nothing: it only publishes the pages, one at a time.
TX_BUILDS = ['hosp-tx-2026-11']               # Texas metros' hospital builds this loop also moves along
MAX_SECONDS = 320 * 60                         # the job's timeout is 350 minutes
E = {k: ''.join(os.environ.get(k, '').split()) for k in ('R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_BUCKET')}
s3 = boto3.client('s3', endpoint_url=(os.environ.get('STORAGE_ENDPOINT') or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"),
                  aws_access_key_id=E['R2_ACCESS_KEY_ID'], aws_secret_access_key=E['R2_SECRET_ACCESS_KEY'],
                  region_name=(os.environ.get('STORAGE_REGION') or 'auto'))


def stage(key):
    try: return json.loads(s3.get_object(Bucket=E['R2_BUCKET'], Key=key)['Body'].read()).get('stage', '')
    except Exception: return ''


def stb(scope): return 'st' if scope == 's7' else 'st' + scope


def main():
    t0 = time.time()
    # Nov 7, 2026 (Betsy): the DFW and Texas monthly builds (site-build.yml's two steps) run here too, once per run.
    # site-build.yml waits on this same lock, and each newer waiting pages job cancelled it, so DFW's build never got a turn
    # (live DFW page still from Oct 12). Both scripts only move their build one step along and return.
    # Nov 8, 2026: and again every 20 minutes while this job runs (it can hold the lock ~6 hours, and DFW's build only
    # moved one step per job: a machine that stopped waited hours to be relaunched)
    last_orch = [0.0]
    def orch():
        if time.time() - last_orch[0] < 1200: return
        last_orch[0] = time.time()
        # pick up fixes pushed while this job runs (a running job otherwise keeps the code it started with for ~6 hours)
        subprocess.run(['git', '-C', os.path.join(HERE, '..'), 'pull', '-q', '--ff-only', 'origin', 'main'])
        # Nov 8, 2026: side by side, not one after the other: DFW's publish step (map + deploy, 45+ minutes) held up
        # Houston's relaunch for that long
        ps = [(script, subprocess.Popen([sys.executable, f'{HERE}/{script}'])) for script in ('orchestrate.py', 'orchestrate_tx.py')]
        for script, p in ps:
            if p.wait(): print(f'{script} stopped with code {p.returncode}', flush=True)
    orch()
    while True:
        orch()
        working = []
        for scope in OWN + SHARED:
            month = month_for(stb(scope), s3, E['R2_BUCKET'])   # Nov 1, 2026: last month's build first while it's under way
            if scope in SHARED and stage(f'site/builds/{stb(scope)}-{month}/state.json') not in ('build', 'hosp'):
                continue   # no insurer build for this state yet (same check the per-scope jobs made)
            if os.path.exists(IDLE): os.remove(IDLE)
            print(f'--- {scope}', flush=True)
            r = subprocess.run([sys.executable, f'{HERE}/hosp_area.py', 'run'], env={**os.environ, 'HOSP_SCOPE': scope, 'HOSP_MONTH': month})
            if r.returncode: print(f'{scope}: hosp_area.py stopped with code {r.returncode}', flush=True)
            elif stage(f'site/builds/hosp-{stb(scope)}-{month}/state.json') not in ('done', 'publication_failed') and not os.path.exists(IDLE):
                working.append(scope)   # hospital machines still working: come back to it next pass
        # Nov 7, 2026 (audit rebuild, Betsy OK'd): Texas metros' hospital build, when set back to h2/publish (hosp_redo_now.py),
        # moves along here too, so it isn't a second job waiting on this lock (a newer waiting job cancels the older one)
        for tb in TX_BUILDS:
            if stage(f'site/builds/{tb}/state.json') in ('h2', 'publish'):
                if os.path.exists(IDLE): os.remove(IDLE)
                print(f'--- {tb}', flush=True)
                env = {k: v for k, v in os.environ.items() if k != 'HOSP_SCOPE'}
                r = subprocess.run([sys.executable, f'{HERE}/hosp_area.py', 'run'], env={**env, 'BUILD': tb})
                if r.returncode: print(f'{tb}: hosp_area.py stopped with code {r.returncode}', flush=True)
                elif stage(f'site/builds/{tb}/state.json') not in ('done', 'publication_failed'): working.append(tb)
        if not working:
            print('every scope finished or waiting on its insurer build: freeing the lock', flush=True); return
        if time.time() - t0 > MAX_SECONDS:
            print('out of time with work left for', ', '.join(working), ': starting a fresh run', flush=True)
            subprocess.run(['gh', 'workflow', 'run', 'state-builds.yml', '--ref', 'main']); return
        print('still working:', ', '.join(working), '- next pass in 3 minutes', flush=True)
        time.sleep(180)


if __name__ == '__main__':
    main()
