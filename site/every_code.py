"""Monthly site build (from the Oct 8, 2026 every-code build): build Price Finder files for EVERY CPT/HCPCS/MS-DRG code in the DFW insurer full tables.
Runs on a rented machine. Same row format and rules as 09r_build_site_v2.py (+ trim.py caps), but:
- reads data/full/rates/*.parquet (all codes) instead of the 89-code slices,
- CPT/HCPCS codes keep leading zeros (anesthesia 00811 etc.); DRGs are ltrimmed ('470'),
- works bucket by bucket (hash(code) % NB) so it never holds everything in memory,
- writes the insurer's own description per code (most common wording) for codes without a plain-English name.
Outputs to R2: TOUT/t/<code>.txt, TOUT/embed.json, TOUT/npis.json, OUTP/log.txt.
Monthly changes: input prefix RATES, provider list NPIS, stage A saved per insurer table (not per list position) in
ACACHE so unchanged tables are reused next month; several machines can run it at once (AORDER/BORDER=desc for
the second one); embed.json is written only when all NB buckets are done."""
import hashlib
import os, sys, csv, json, gzip, base64, time, duckdb, boto3, glob, shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re


def looks_placeholder(v, median):
    """Filler number, not a real price (same rule as site/procedure_pages.py): over 5x the code's median and shaped like filler
    (59,999.99 / 99,999 / 9,999.99 / round $100,000+ over 20x), or over 100x the median. Real high prices are never caught."""
    if not median or v <= 5 * median:
        return False
    t = f'{v:.2f}'.rstrip('0').rstrip('.')
    nines = '9999' in t or bool(re.fullmatch(r'\d*999(\.99?)?', t))
    return nines or (v >= 100000 and v % 10000 == 0 and v > 20 * median) or v > 100 * median

def review_config(env):
    pin = env.get('PRICE_REVIEW_SHA256', '')
    reserved = 'work/price-review/'
    if not pin:
        if env.get('SELECTION_RUN'):
            raise ValueError('Missing selection configuration')
        if any(reserved in env.get(k, '') for k in ('WK','TOUT','OUTP')) or env.get('PRICE_REVIEW_FILE'):
            raise ValueError('Missing price review pin')
        return None
    if not re.fullmatch('[0-9a-f]{64}',pin):
        raise ValueError('Invalid review pin')
    if not selection_config(env):
        raise ValueError('Review requires versioned selection')
    if any(env.get(k) for k in ('ONLY','ONLY_KEY','ALSO_WK','FP_WK','FILES_KEY','PHASE','NETWORK_TRACE')):
        raise ValueError('Full staged builds only')
    if env.get('NB','256') != '256' or env.get('SPLIT','1') != '1':
        raise ValueError('Unsupported partition layout')
    raw = Path(env['PRICE_REVIEW_FILE']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError('Review changed')
    plan = json.loads(raw)
    if (plan['version'] != 1 or not plan['buckets'] or plan['cut'] != env.get('FIELDRULES')
        or plan['rates'] != env.get('RATES') or not plan['rates']):
        raise ValueError('Wrong review scope')
    if not re.fullmatch('[0-9a-f]{16}', plan['fp']):
        raise ValueError('Invalid review fingerprint')
    seen = set()
    for bucket, spec in plan['buckets'].items():
        for code in spec['codes']:
            if not isinstance(code, str) or not code or code in seen:
                raise ValueError('Overlapping reviewed procedures')
            seen.add(code)
        if not re.fullmatch('0|[1-9][0-9]{0,2}',bucket) or int(bucket)>255 or not spec['rows'] or not spec['codes']:
            raise ValueError('Invalid review bucket')
    return plan

def apply_review(c, src, decisions, cutoff):
    """Match the entire reviewed set before filtering. No fallback to the previous price."""
    if not decisions:
        return src
    codes, decisions = decisions['codes'], decisions['rows']
    if any(len(row)!=3 or not all(re.fullmatch('[a-f0-9]{64}',v) for v in row[:2])
           or row[2] is not None and not re.fullmatch('[a-f0-9]{64}',row[2]) for row in decisions):
        raise ValueError('Malformed price review')
    ids, signatures, winners = zip(*decisions)
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate decision')
    c.execute("create temp table pr_plan as select unnest(?::varchar[]) gid, unnest(?::varchar[]) sig, unnest(?::varchar[]) winner",
              [list(ids),list(signatures),list(winners)])
    c.execute("create temp table pr_codes as select distinct unnest(?::varchar[]) code",[codes])
    c.execute(f"""create temp table pr_rows as select x.*,
      sha256(to_json([code,npi,ins,net,fee::varchar,t::varchar])) gid,
      sha256(to_json([v::varchar,tin,modi,st,nt,dt,url])) rid
      from {src} x semi join pr_codes using(code)""")
    # Compare the set, including alternatives, tax identity and terms, before choosing one row.
    errors = c.execute("""with observed as (
      select gid, sha256(string_agg(distinct rid, ',' order by rid)) sig,
             count(distinct case when rid=winner and t=0 and v>0 and v<99999 and
               try_cast(dt as date)<=cast(? as date) and url<>'' then rid end) chosen,
             max(try_cast(dt as date)) newest,
             max(case when rid=winner then try_cast(dt as date) end) picked,
             count(*) filter(where try_cast(dt as date) is null) bad_dates
      from pr_rows join (select gid,winner from pr_plan) using(gid) group by gid)
      select count(*) from pr_plan p left join observed o using(gid)
      where o.sig is distinct from p.sig or (p.winner is not null and
        (o.chosen<>1 or o.picked is distinct from o.newest or o.bad_dates>0))""",[cutoff]).fetchone()[0]
    if errors:
        raise ValueError('Review evidence drift or stale choice')
    c.execute("""create temp table pr_selected as
      select x.* exclude(gid,rid) from pr_rows x anti join pr_plan p using(gid)
      union all select distinct x.* exclude(gid,rid) from pr_rows x
      join pr_plan p using(gid) where x.rid=p.winner""")
    # Preserve distinct source records, including withheld groups, before filtering.
    # Kept only in the isolated private build, never in subscriber rows or logs.
    c.execute('''create temp table pr_history as
        select distinct x.*, p.winner, p.sig from pr_rows x join pr_plan p using(gid)''')
    c.execute('drop table pr_rows')
    c.execute(f"create temp view pr_result as select * from {src} anti join pr_codes using(code) union all select * from pr_selected")
    return 'pr_result'

def review_history(c, cutoff):
    rows = c.execute("""select gid,rid,winner,sig,code,npi,ins,net,fee,t,v,tin,modi,st,nt,dt,url
                        from pr_history order by gid,rid""").fetchall()
    if not rows or len(rows) != len({(r[0], r[1]) for r in rows}):
        raise ValueError('Invalid history cardinality')
    return gzip.compress(json.dumps(dict(version=1, cutoff=cutoff, rows=rows),
                                   separators=(',', ':'), allow_nan=False).encode(), mtime=0)


def verify_history(read, review, pin):
    """Recheck every private reviewed partition, including resumed work, before completion."""
    manifest = {}
    for bucket, spec in review['buckets'].items():
        meta = json.loads(read('selection/' + bucket + '.json'))
        body = read('history/' + bucket + '.json.gz')
        digest = hashlib.sha256(body).hexdigest()
        if meta['history'] != digest or meta['review'] != pin:
            raise ValueError('Review history changed')
        payload = json.loads(gzip.decompress(body))
        if payload['version'] != 1 or payload['cutoff'] != review['cut']:
            raise ValueError('Wrong history edition')
        groups = {}
        winners = {}
        for gid, rid, winner, sig, *fields in payload['rows']:
            if len(fields) != 13 or fields[0] not in spec['codes']:
                raise ValueError('History scope changed')
            if gid in winners and winners[gid] != winner:
                raise ValueError('Inconsistent decision')
            winners[gid] = winner
            ids = groups.setdefault(gid, set())
            if rid in ids:
                raise ValueError('Duplicate historical line')
            ids.add(rid)
        if len(groups) != len(spec['rows']):
            raise ValueError('Missing historical group')
        for gid, signature, choice in spec['rows']:
            ids = groups[gid]
            if (hashlib.sha256(','.join(sorted(ids)).encode()).hexdigest() != signature
                    or winners[gid] != choice or (choice is not None and choice not in ids)):
                raise ValueError('Historical sources differ from plan')
        manifest[bucket] = digest
    return manifest


def selection_config(env):
    """Only new, isolated full builds may opt in. No downgrade on a resumed build."""
    import datetime
    reserved = 'work/selection-v2/'
    mode = env.get('PRICE_SELECTION', '')
    keys = ('WK', 'TOUT', 'OUTP', 'ACACHE')
    if not mode:
        if any(reserved in env.get(k, '') for k in keys + ('FILES_KEY',)) or env.get('WORK','').startswith('/tmp/selection-v2-'):
            raise ValueError('Missing selection version')
        return False
    version = env.get('SELECTION_RUN', '')
    cutoff = env.get('FIELDRULES', '')
    if mode != 'v2' or not re.fullmatch('[a-f0-9]{32}', version):
        raise ValueError('Invalid selection version or run')
    if datetime.date.fromisoformat(cutoff).isoformat() != cutoff or not env.get('RATES'):
        raise ValueError('Pin the source and cutoff')
    if any(env.get(k) for k in ('FILES_KEY','PHASE','ONLY','ONLY_KEY','ONLYIDX','ALSO_WK','FP_WK')):
        raise ValueError('Selection requires a new full build')
    pin = env.get('PRICE_REVIEW_SHA256', '')
    if not re.fullmatch('[a-f0-9]{64}', pin) or not env.get('PRICE_REVIEW_FILE'):
        raise ValueError('Missing reviewed selection plan')
    prefix = reserved + cutoff + '/' + version + '/' + pin + '/'
    for key, part in zip(keys, ('build/', 'tables/', 'logs/', 'cache/')):
        if env.get(key) != prefix + part:
            raise ValueError('Unsafe selection path')
    if env.get('WORK') != '/tmp/selection-v2-' + cutoff + '-' + version + '-' + pin:
        raise ValueError('Unsafe scratch directory')
    return True


def select_current(c, src, cutoff, reviewed=False):
    """Keep every input in private stage A. Only exact reviewed winners may retain a labeled modifier."""
    import datetime
    if datetime.date.fromisoformat(cutoff).isoformat() != cutoff:
        raise ValueError('Invalid selection date')
    exception = ""
    if reviewed:
        # apply_review has already reduced each reviewed group to its single pinned row.
        exception = """when modi<>'' and sha256(to_json([code,npi,ins,net,fee::varchar,t::varchar]))
                       in (select gid from pr_plan where winner is not null) then 'reviewed_component'"""
    c.execute(f"""create temp view price_classified as
        select *, case
          when nt is null or nt='' or modi is null then 'missing_terms'
          when contains(nt,'|') and (
            not regexp_full_match(nt,'[^|]+[|]exp:[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}')
            or try_cast(split_part(nt,'|exp:',2) as date) is null) then 'bad_expiration'
          when try_cast(split_part(nt,'|exp:',2) as date) < date '{cutoff}' then 'expired'
          {exception}
          when modi<>'' then 'modified'
          else 'eligible' end as price_reason
        from {src}""")
    counts = c.execute("""select code,price_reason,count(*) from price_classified
                          group by all order by code,price_reason""").fetchall()
    if any(reason in ('bad_expiration','missing_terms') for _,reason,_ in counts):
        raise ValueError('Unverifiable price terms')
    c.execute("""create temp view current_prices as select * exclude(price_reason)
                 from price_classified where price_reason in ('eligible','reviewed_component')""")
    if reviewed:
        accepted = c.execute("""select count(*) from current_prices
             where sha256(to_json([code,npi,ins,net,fee::varchar,t::varchar]))
             in (select gid from pr_plan where winner is not null)""").fetchone()[0]
        if accepted != c.execute('select count(winner) from pr_plan').fetchone()[0]:
            raise ValueError('Ineligible reviewed selection')
    return 'current_prices', counts


def selection_label(text):
    if text and text not in lidx and (STRICT_SELECTION or 'partial service only' in text or 'comparison withheld' in text):
        raise ValueError('Missing required price label')
    return lidx.get(text, -1) if text else -1


E = os.environ
STRICT_SELECTION = selection_config(E)
# Pinned by the orchestrator only at full-build initialization. In-flight and
# reviewed builds keep their original lookup lists, rankings and fingerprints.
if E.get('COMPONENT_RULES', '') not in ('', '0', '1', '2', '3'):
    raise ValueError('Unknown component rule version')
COMPONENTS = 0 if STRICT_SELECTION else int(E.get('COMPONENT_RULES') or 0)
PRICE_REVIEW = review_config(E)
FR = E.get('FIELDRULES', '') not in ('', '0')   # Nov 4, 2026: price-field rules (see stage A r0 and hpick)
# the build's own date for "expired": set once by the orchestrator when the build starts (FIELDRULES=YYYY-MM-DD), so every
# machine uses the same cutoff and a table read this month and reused next month still drops rates that ended in between
CUT = E['FIELDRULES'] if re.fullmatch(r'\d{4}-\d{2}-\d{2}', E.get('FIELDRULES', '')) else time.strftime('%Y-%m-%d')
_g = lambda k: ''.join(E[k].split())   # GitHub secrets can carry stray spaces/line breaks
s3 = boto3.client('s3', endpoint_url=(os.environ.get("STORAGE_ENDPOINT") or f"https://{_g('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com"), aws_access_key_id=_g('R2_ACCESS_KEY_ID'),
                  aws_secret_access_key=_g('R2_SECRET_ACCESS_KEY'), region_name=(os.environ.get('STORAGE_REGION') or 'auto'))
B = _g('R2_BUCKET'); OUTP = E.get('OUTP', 'site/every/2026-10-08/'); D = Path(E.get('WORK', '/d')); NB = int(E.get('NB', '256')); SPLIT = int(E.get('SPLIT', '1')); TOUT = E.get('TOUT', 'site/every/2026-10-08/')
LOG = []; _LOGT = [0.0]
def log(*a):
    m = time.strftime('%H:%M:%S ') + ' '.join(str(x) for x in a); print(m, flush=True); LOG.append(m)
    # Oct 26, 2026 (R2 bill): was a write of the whole log every 3 lines on every machine; now at most once a minute
    if time.time() - _LOGT[0] > 60: _LOGT[0] = time.time(); s3.put_object(Bucket=B, Key=OUTP + 'log.txt', Body='\n'.join(LOG).encode())
def _memlog():
    """Nov 3, 2026 (Betsy OK'd, Washington test): with MEMLOG=1, log every minute what is holding the machine's memory
    (free memory, the 5 biggest processes, spill disk), so an out-of-memory kill shows its cause in log.txt."""
    import threading
    def snap():
        while True:
            try:
                mi = {l.split(':')[0]: int(l.split()[1]) // 1024 for l in open('/proc/meminfo') if l.split(':')[0] in ('MemTotal', 'MemAvailable', 'Cached', 'Dirty')}
                big = []
                for p in os.listdir('/proc'):
                    if not p.isdigit(): continue
                    try:
                        st = dict(l.split(':', 1) for l in open(f'/proc/{p}/status') if l.startswith(('Name', 'VmRSS')))
                        cmd = open(f'/proc/{p}/cmdline').read().replace('\0', ' ').strip()[-60:]
                        big.append((int(st.get('VmRSS', '0 kB').split()[0]) // 1024, p, cmd or st['Name'].strip()))
                    except Exception: pass
                big.sort(reverse=True)
                du = shutil.disk_usage(str(D)) if D.exists() else None
                log(f"MEM avail {mi.get('MemAvailable')}/{mi.get('MemTotal')} MB, cache {mi.get('Cached')} MB, dirty {mi.get('Dirty')} MB"
                    + (f", spill disk used {du.used // 2**30} GB" if du else '') + ' | top: '
                    + '; '.join(f"{m} MB pid {p} {c}" for m, p, c in big[:5]))
            except Exception as e: log('MEM log error', e)
            time.sleep(60)
    threading.Thread(target=snap, daemon=True).start()
if E.get('MEMLOG') == '1': _memlog()
def ls(pfx):
    out = []
    for pg in s3.get_paginator('list_objects_v2').paginate(Bucket=B, Prefix=pfx): out += [(o['Key'], o['Size']) for o in pg.get('Contents', [])]
    return out
# Oct 26, 2026 (R2 bill, $165 in two weeks, mostly reads): R2 charges per request, not per byte. Downloads used boto3's
# default 8 MB pieces, so a 20 GB insurer table cost 2,500 reads each time; 128 MB pieces cost 160 (same speed or faster).
from boto3.s3.transfer import TransferConfig
TC = TransferConfig(multipart_threshold=64 << 20, multipart_chunksize=128 << 20, max_concurrency=8)
def root_state(pfx):
    """One listing of only the top level of pfx (Delimiter='/', so the ~256 stage files per table under xpart/ aux/ ...
    are not walked): {tag: True} for '<tag>.done' and {tag: last-modified time} for '<tag>.claim'. Replaces a
    HEAD + GET per table piece on every restart and every minute of waiting."""
    done, claims = set(), {}
    for pg in s3.get_paginator('list_objects_v2').paginate(Bucket=B, Prefix=pfx, Delimiter='/'):
        for o in pg.get('Contents', []):
            n = o['Key'][len(pfx):]
            if n.endswith('.done'): done.add(n[:-5])
            elif n.endswith('.claim'): claims[n[:-6]] = o['LastModified'].timestamp()
    return done, claims
# a crashed earlier attempt on this machine leaves DuckDB spill files (and, with NOXPART, downloaded buckets) behind; clear them
shutil.rmtree(D / 'tmp', ignore_errors=True)
if E.get('NOXPART'): shutil.rmtree(D / 'xpart', ignore_errors=True)
for sub in ('xpart', 'stage', 'aux', 'flat', 'names', 'tmp', 'in'): (D / sub).mkdir(parents=True, exist_ok=True)
con = duckdb.connect()
con.execute(f"set enable_progress_bar=false; set memory_limit='{E.get('MEM','12GB')}'; set threads={E.get('THREADS','8')}; set preserve_insertion_order=false; set temp_directory='{D}/tmp'; set partitioned_write_max_open_files=8")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from zip_state import zip_state  # noqa: E402  (Oct 19, 2026: provider state from the practice ZIP)
import blues  # noqa: E402  (Oct 15, 2026: each Blue plan by name, not every Blue Cross price as BCBSTX)
SHORT = """case """ + blues.SQL_SHORT + """
 when reporting_entity_name ilike '%uhic%' or reporting_entity_name ilike '%united%' then 'UnitedHealthcare'
 when reporting_entity_name ilike '%aetna%' then 'Aetna' when reporting_entity_name ilike '%cigna%' then 'Cigna'
 when reporting_entity_name ilike '%curative%' then 'Curative' when reporting_entity_name ilike '%baylor%' then 'BSW Health Plan'
 when reporting_entity_name ilike '%centene%' then 'Ambetter' when reporting_entity_name ilike '%oscar%' then 'Oscar'
 when reporting_entity_name ilike '%molina%' then 'Molina' when reporting_entity_name ilike '%wellpoint%' or reporting_entity_name ilike '%elevance%' or reporting_entity_name ilike '%anthem%' or source_file ilike 'TX_JBLX%' then 'Wellpoint'
 else reporting_entity_name end"""
NET = """case when reporting_entity_name ilike '%aetna%' then replace(replace(file_label, 'Aetna ', ''), 'Health Inc. - Texas ', '')
 when reporting_entity_name ilike '%centene%' then replace(file_label, 'Ambetter ', '') when reporting_entity_name ilike '%molina%' then 'Network unverified'
 when reporting_entity_name ilike '%oscar%' then replace(network_name, 'Individual Texas ', 'Individual ')
 when network_name = 'IFP TEXAS CONNECT' then 'IFP Texas Connect (marketplace)'
 when network_name = 'NATIONAL OAP' then 'Open Access Plus' when network_name = 'PATHWELL OAP' then 'Pathwell OAP'
 when network_name = 'LOCALPLUS' then 'LocalPlus' when network_name ilike 'BCBSTX %' then substr(network_name, 8)
 when source_file ilike 'TX_JBLX%' then 'Texas Essential (marketplace)' else network_name end"""
KEY = """case when billing_code_type ilike '%drg%' then ltrim(trim(billing_code), '0') else upper(trim(billing_code)) end"""
TYPE = """case when billing_code_type ilike '%drg%' then 'MS-DRG' when billing_code_type ilike 'hcpcs%' then 'HCPCS' else 'CPT' end"""

# ---------- Stage A: one pass per insurer file ----------
files = sorted(ls(E.get('RATES', 'data/full/rates/')), key=lambda x: x[1])
if E.get('AORDER') == 'desc': files = files[::-1]
if E.get('ONLY'): files = [f for f in files if E['ONLY'] in f[0]]
# Oct 18, 2026: ONLY_KEY = an R2 JSON list of table names (file names without .parquet): an "add" build of just those
# tables, which merge_build.py then merges into the state's finished build instead of rebuilding every network
if E.get('ONLY_KEY'):
    only_ = set(json.loads(s3.get_object(Bucket=B, Key=E['ONLY_KEY'])['Body'].read()))
    files = [f for f in files if f[0].rsplit('/', 1)[1].rsplit('.', 1)[0] in only_]
if E.get('ASTART'): r_ = int(E['ASTART']) % max(1, len(files)); files = files[r_:] + files[:r_]   # machines start at different tables
# Oct 18, 2026: FILES_KEY = a finished build's build_env.json (written next to its embed.json): use exactly the insurer
# tables that build used, so a later run (a requested code, the background fill) fits that build's lookup lists even
# after next month's tables have replaced these in RATES; their stage-A work is still in ACACHE (kept, never deleted)
BENV = json.loads(s3.get_object(Bucket=B, Key=E['FILES_KEY'])['Body'].read()) if E.get('FILES_KEY') else None
if BENV and BENV.get('env', {}).get('PRICE_SELECTION'):
    raise ValueError('Cannot append to versioned selection builds')
if BENV: files = [tuple(x) for x in BENV['files']]
log('stage A', len(files), 'files', round(sum(s for _, s in files) / 1e9, 1), 'GB')
WK = E.get('WK', 'work/every/2026-10-08/')
AC = E.get('ACACHE', WK + 'A/')   # stage A results, shared across monthly builds
TRACE = (BENV.get('env', {}) if BENV is not None else E).get('NETWORK_TRACE') == '1'
if TRACE:
    import network_attribution
    AC = AC.rstrip('/') + '-reference-v1/'
    NET = 'network_name'
# Oct 18, 2026: tables named by their file label (one network per file): every table with NETS_FROM_LABEL=1, or the
# tables listed in LABEL_TABLES_KEY (an R2 JSON list of table names: the catalog networks, e.g. Anthem's and Blue Cross's
# employer networks, whose membership files list each provider's products and so split one network into many entries)
# Oct 18, 2026 (Betsy approved): "common codes first". PHASE=1 builds only the state's priority codes (PRIORITY_KEY, R2
# site/priority/<ST>.json, 2,000 codes) plus every MS-DRG, and writes the page with every other code listed as coming
# ("p": 1, n = its row count) so the page can say "We're pulling these prices now". PHASE=2 builds the rest (background
# fill on spare machine time); PHASE=codes builds just CODES (comma list: requested codes). Phases share stage A and the
# lookup lists, so their files fit the same embed.json. Unset = everything at once, as before.
PHASE = E.get('PHASE', '')
PRI = []
if PHASE:
    try: PRI = json.loads(s3.get_object(Bucket=B, Key=E['PRIORITY_KEY'])['Body'].read())['codes'] if PHASE in ('1', '2') else [c_.strip() for c_ in E.get('CODES', '').split(',') if c_.strip()]
    except Exception as e_: print('priority list not read:', e_, flush=True); raise
PRI_DRGS = PHASE in ('1', '2')   # MS-DRGs (codes of up to 3 digits) count as priority codes
LABEL_TABLES = set()
if E.get('LABEL_TABLES_KEY'):
    try: LABEL_TABLES = set(json.loads(s3.get_object(Bucket=B, Key=E['LABEL_TABLES_KEY'])['Body'].read()))
    except Exception as e_: print('label table list not read:', e_, flush=True)
def _has_membership(key):
    try: s3.head_object(Bucket=B, Key=key.replace('/rates/', '/membership/')); return True
    except Exception: return False
# only tables that HAVE a membership file are named differently, so the others keep their saved stage-A work
LABEL_KEYS = {k for k, _ in files if k.rsplit('/', 1)[1].rsplit('.', 1)[0] in LABEL_TABLES and _has_membership(k)} if LABEL_TABLES else set()
if BENV: LABEL_KEYS = set(BENV.get('label_keys', []))
def by_label(key): return bool(E.get('NETS_FROM_LABEL')) or key in LABEL_KEYS
# same table + size -> same results; label-named tables get their own cache entries
TAG = {key: 't' + hashlib.sha1((f'{key}|{size}' + ('|label' if by_label(key) else '')).encode()).hexdigest()[:12] for key, size in files}
TAGS = set(TAG.values())
doneA, CLAIMT = root_state(AC)   # Oct 26: was ls(AC), which also walked every table's ~256 stage files
def isdone(tag): 
    try: s3.head_object(Bucket=B, Key=AC + f'{tag}.done'); return True
    except Exception: return False
def mine(fn):  # a cached A file ('<tag>.parquet' or '<tag>_<piece>.parquet') belongs to this build's tables
    return fn.rsplit('.', 1)[0].split('_')[0] in TAGS   # Oct 12, 2026 fix: '.parquet' was left on unsplit tables, so they were never downloaded
import math
def save_a(i):
    outs = glob.glob(f'{D}/xpart/bucket=*/{i}.parquet') + [p for p in (f'{D}/flat/{i}.parquet', f'{D}/names/{i}.parquet', f'{D}/aux/{i}.parquet') if os.path.exists(p)]
    with ThreadPoolExecutor(16) as P_: list(P_.map(lambda p: s3.upload_file(p, B, AC + os.path.relpath(p, D)), outs))   # ~260 files per table
    s3.put_object(Bucket=B, Key=AC + f'{i}.done', Body=b'1')
_LA = None
def restore_a(i):
    global _LA
    if _LA is None: _LA = [x for sub in ('aux/', 'flat/', 'names/') for x in ls(AC + sub)] if E.get('NOXPART') else ls(AC)
    todo_ = []
    for k, sz_ in _LA:
        rel = k[len(AC):]
        fn = rel.rsplit('/', 1)[-1][:-8] if rel.endswith('.parquet') else None
        if E.get('NOXPART') and rel.startswith('xpart/'): continue
        if fn is not None and (fn == str(i) or ('_' not in str(i) and fn.startswith(f'{i}_'))):
            dest = D / rel; dest.parent.mkdir(parents=True, exist_ok=True)
            # Oct 18, 2026: skip a file already here at the same size (a restarted run), and download in parallel
            if not (dest.exists() and dest.stat().st_size == sz_): todo_.append((k, str(dest)))
    with ThreadPoolExecutor(8) as P_: list(P_.map(lambda kd: s3.download_file(B, kd[0], kd[1]), todo_))
NEWP = [0]
def LOGFLUSH(): s3.put_object(Bucket=B, Key=OUTP + 'log.txt', Body='\n'.join(LOG).encode())
PIECE_GB = float(E.get('PIECE_GB', '0.4'))
# ACLAIM=1: many machines share stage A. Each table is claimed (AC/<tag>.claim) before it is read, so machines take
# different tables; a claim older than CLAIM_H hours (machine died) can be taken over. After its own tables, a
# machine waits for the others' tables and then moves on to stage B with all of them.
ROLE = E.get('ROLE', 'local'); CLAIM_S = float(E.get('CLAIM_H', '2')) * 3600
MYCL = D / 'my_claims.txt'   # claims this machine made (kept across restarts), so the shortcut below never skips our own
# A replacement machine reuses its predecessor's name (ROLE) but starts on an empty disk, so on its first run it doesn't
# know which claims are "its own": that run checks every claim the old way; the restarts after it use the shortcut.
FIRSTRUN = not MYCL.exists(); MYCL.touch()
def mine_cl(i): return str(i) in MYCL.read_text().split()
def claim(i):
    # Oct 26: a claim the listing shows as fresh and not ours is skipped without a read (was a GET per piece, per restart, per minute)
    if not FIRSTRUN and str(i) in CLAIMT and time.time() - CLAIMT[str(i)] < CLAIM_S and not mine_cl(i): return False
    try:
        o = s3.get_object(Bucket=B, Key=AC + f'{i}.claim'); who = o['Body'].read().decode()
        if who != ROLE and time.time() - o['LastModified'].timestamp() < CLAIM_S: return False
    except Exception: pass
    s3.put_object(Bucket=B, Key=AC + f'{i}.claim', Body=ROLE.encode()); time.sleep(3)   # two machines can claim at once:
    try: ok = s3.get_object(Bucket=B, Key=AC + f'{i}.claim')['Body'].read().decode() == ROLE   # the last write wins
    except Exception: ok = True
    if ok:
        with open(MYCL, 'a') as f_: f_.write(f'{i}\n')
    return ok
waiting = []
for ii, (key, size) in enumerate(files):
    i = TAG[key]
    if E.get('ONLYIDX') and ii != int(E['ONLYIDX']): continue
    if str(i) in doneA or isdone(i):
        restore_a(i); log(f'A {ii+1}/{len(files)} restored from saved work', key.rsplit('/', 1)[1]); continue
    if PHASE == 'codes':   # a requested code never reads insurer files: the build's stage-A work must all be saved
        log('ERROR stage-A work missing for', key, '(requested codes need a finished build)'); LOGFLUSH(); sys.exit(6)
    K = max(1, math.ceil(size / (PIECE_GB * 1e9))) if size > float(E.get('MINSPLIT', '0.8e9')) else 1
    if K == 1 and E.get('ACLAIM') and not claim(i):   # big tables are shared piece by piece instead
        waiting.append((ii, key, i, K)); continue
    loc, locm = D / f'in/{i}.r.parquet', D / f'in/{i}.m.parquet'   # Oct 26: named per table so a restart reuses it
    got = False; others = False
    total = 0
    for p in range(K):
        tag = f'{i}' if K == 1 else f'{i}_{p}'
        if K > 1 and (tag in doneA or isdone(tag)):
            restore_a(tag); log(f'A {ii+1}/{len(files)} piece {p+1}/{K} restored'); continue
        if K > 1 and E.get('ACLAIM') and not claim(tag): others = True; continue
        if not got:   # download only once this machine has work in the table
            # Oct 26 (R2 bill): MAXPIECES restarts the script every few pieces; the table stayed on disk but was named
            # in/r.parquet and downloaded again in full each time. Now it's kept per table and reused if complete.
            for old in (D / 'in').glob('*.parquet'):
                if not old.name.startswith(f'{i}.'): old.unlink(missing_ok=True)   # only one table on disk at a time
            if not (loc.exists() and loc.stat().st_size == size):
                s3.download_file(B, key, str(loc) + '.part', Config=TC); os.replace(str(loc) + '.part', loc)
            mmark = D / f'in/{i}.m.none'
            if locm.exists(): mj = True
            elif mmark.exists(): mj = False
            else:
                try: s3.download_file(B, key.replace('/rates/', '/membership/'), str(locm) + '.part', Config=TC); os.replace(str(locm) + '.part', locm); mj = True
                except Exception as e_:
                    mj = False
                    if '404' in str(e_) or 'NoSuchKey' in str(e_) or 'Not Found' in str(e_): mmark.touch()   # remember only a real 'no membership file'
                    elif TRACE or STRICT_SELECTION: raise
            # Oct 18, 2026: NETS_FROM_LABEL=1 (update builds of catalog networks, e.g. Anthem's employer networks): one
            # network per file, named by its label. The membership file lists each provider's Anthem products ("Blue
            # Connection | Blue Preferred HMO | Pathway"), which split one employer network into ~200 picker entries.
            if by_label(key) and not TRACE: mj = False
            got = True
        pf = f"hash(npi) % {K} = {p}" if K > 1 else "true"
        mem = f"(select npi, tin, any_value(network_name) network_name from read_parquet('{locm}') where {pf} group by all)" if mj else "(select null::varchar npi, null::varchar tin, null::varchar network_name where false)"
        # Nov 4, 2026 (code review A2/A3/A4/A6, Betsy OK'd): fields that change what a number means. Betsy, Nov 4 (later):
        # "label, don't leave out" -- every row stays on the pages with a label; these rules only decide the headline.
        # - a rate past its expiration_date: contracts often renew with the old end date left in the file, so it stays,
        #   labeled "end date passed <date>; the insurer still lists it", and is the headline only when nothing else is listed
        # - capitation (a monthly amount per member) and bundle (one amount for a group of codes) aren't one code's price:
        #   kept, labeled, headline only when nothing else is listed
        # - additional_information "per 15 minutes" / "per diem" / "base ... additional $2,600 per day": the amount isn't a
        #   total, so it's marked in the type (nt) and only becomes a headline when nothing else is listed
        # - a doctor's rate whose place-of-service codes are all hospital/facility places (no office) is the facility-setting
        #   rate; an office-setting rate is preferred for the headline (st = 'facility setting')
        # Tables already read keep their saved stage-A work (ACACHE) until the insurer posts a new file; the headline and
        # label rules in stage B (hpick, label_str) apply to every table at the next build.
        # FIELDRULES=1 is set by the orchestrators for builds that START after this change (build_defaults.json
        # "fieldrules"), so a build already under way keeps one set of rules on all its machines and lookup lists.
        cols_ = {x_[0] for x_ in con.execute(f"describe select * from read_parquet('{loc}')").fetchall()}
        attribution = 'coalesce(m.network_name, r.file_label)'
        if TRACE:
            if mj:
                mem = network_attribution.membership(locm,pf)
            attribution = network_attribution.network(cols_)
        cq = lambda n_: f"coalesce(cast(r.{n_} as varchar), '')" if n_ in cols_ else "''"
        KEEP_ = ''   # Nov 4 (later): nothing left out any more (was: expired, capitation and bundle rows)
        AR_ = f"lower({cq('negotiation_arrangement')})"
        AI_ = f"lower({cq('additional_information')})"
        SC_ = f"string_split(replace({cq('service_code')}, ' ', ''), ',')"
        NT0_ = (f"case when {AR_} = 'capitation' then 'capitation' when {AR_} = 'bundle' then 'bundle'"
                f" when regexp_matches({AI_}, '(additional|add''l|each add|thereafter|after [0-9]+ days?)') and regexp_matches({AI_}, '\\b(per|a|each|/) ?(day|diem)\\b|per diem|/ ?day\\b') then 'base plus per day'"
                f" when regexp_matches({AI_}, '\\bper[ -]?(diem|day)\\b|/ ?day\\b|\\bdaily rate') then 'per day'"
                f" when regexp_matches({AI_}, '\\bper ?(each )?(15|30|60)? ?(min|minutes?|units?|hours?|hr|sessions?|miles?|doses?)\\b|/ ?(unit|min|hour)\\b') then 'per unit'"
                f" else lower(negotiated_type) end")
        # Nov 4 (review): the end date rides along in the type ('negotiated|exp:2026-06-30'), because stage-A work is reused
        # next month; whether it has passed is judged in stage B against the build's own date (CUT), the same on every machine
        EX_ = f"try_cast(left({cq('expiration_date')}, 10) as date)"
        NT_ = f"{NT0_} || case when {EX_} < date '2900-01-01' then '|exp:' || strftime({EX_}, '%Y-%m-%d') else '' end"
        if STRICT_SELECTION and 'expiration_date' in cols_:
            raw_end = cq('expiration_date')
            NT_ = f"case when trim({raw_end}) <> '' and {EX_} is null then 'invalid|exp:invalid' else {NT_} end"
        ST_ = (f"case when billing_class not ilike 'inst%' and {cq('service_code')} <> ''"
               f" and list_bool_and(list_transform({SC_}, x -> x in ('19','21','22','23','24','26','31','34','41','42','51','52','53','56','61')))"
               f" then 'facility setting' else coalesce(setting,'') end")
        if not FR: KEEP_, NT_, ST_ = '', 'lower(negotiated_type)', "coalesce(setting,'')"
        con.execute(f"""create or replace temp view r0 as
          select r.*, {NT_} nt_, {ST_} st_, {attribution} network_name from (select * from read_parquet('{loc}') where {pf}) r left join {mem} m using (npi, tin)
          where (billing_code_type ilike 'cpt%' or billing_code_type ilike 'hcpcs%' or billing_code_type ilike 'ms-drg%' or billing_code_type ilike 'drg%')
            and lower(negotiated_type) in ('negotiated','fee schedule','derived','percentage') and try_cast(negotiated_rate as double) >= 0{KEEP_}""")
        # Nov 9, 2026 (audit packet P003): UnitedHealthcare/UMR stamp each file with the NEXT month (the 2026-10-01 file says
        # last_updated_on 2026-11-01, the 2026-11-01 file says 2026-12-01). A file date later than the date in the file's own
        # address is not when it was posted: the address date is shown instead.
        UD_ = "try_cast(regexp_extract(source_url, '/(20[0-9]{2}-[0-9]{2}-[0-9]{2})[/_]', 1) as date)"
        DT_ = (f"case when {UD_} is not null and try_cast(left(last_updated_on, 10) as date) > {UD_} "
               f"then strftime({UD_}, '%Y-%m-%d') else last_updated_on end")
        con.execute(f"""create or replace temp view r1 as select {SHORT} ins, {NET} net, {KEY} code, {TYPE} ctype, name, npi, tin,
          case when billing_class ilike 'inst%' then 0 else 1 end fee, case when negotiated_type ilike 'percent%' then 1 else 0 end t,
          round(try_cast(negotiated_rate as double), 2) v, coalesce(billing_code_modifier,'') modi, st_ st,
          nt_ nt, {DT_} dt, source_url url from r0""")
        target = "candidate_rates" if TRACE else "r2"
        # The untraced cache uses a historical slot shared with existing files,
        # updates and requested codes. Its spelling is not product evidence.
        # Keep the slot stable on disk. network_labels handles the page display.
        projection = "*" if TRACE else """* replace (case when ins='Molina' and net='Network unverified'
            then 'Marketplace (Texas)' else net end as net)"""
        con.execute(f"""create or replace temp view {target} as select {projection} from r1
          where (ctype <> 'MS-DRG' and regexp_matches(code, '^[0-9A-Z][0-9]{{3}}[0-9A-Z]$')) or (ctype = 'MS-DRG' and regexp_matches(code, '^[0-9]{{1,3}}$'))""")
        if TRACE:
            held = network_attribution.hold_unverified(con)
            log('stage A', tag, 'held for unresolved network', held)
        sd = D / f'stage/src={tag}'
        shutil.rmtree(sd, ignore_errors=True)
        con.execute(f"copy (select ins, net, code, ctype, name, npi, tin, fee, t, v, modi, st, nt, dt, url, hash(code) % {NB} bucket from r2) to '{sd}' (format parquet, compression zstd, partition_by (bucket), overwrite_or_ignore)")
        if not glob.glob(f'{sd}/*/*.parquet'):
            if K > 1: s3.put_object(Bucket=B, Key=AC + f'{tag}.done', Body=b'1')
            continue
        src = f"read_parquet('{sd}/*/*.parquet')"
        con.execute(f"copy (select code, ctype, name, count(*) n from {src} where name is not null and name <> '' group by all) to '{D}/names/{tag}.parquet' (format parquet)")
        con.execute(f"copy (select npi, ins, net, v from {src} where fee=0 and t=0 and v>0 and modi='' group by all having count(distinct code) >= 5) to '{D}/flat/{tag}.parquet' (format parquet)")
        con.execute(f"copy (select distinct 'n' k, ins||'|'||net val from {src} union select distinct 'd', dt from {src} union select distinct 'u', url from {src} union select distinct 'p', npi from {src} union select distinct 'm', modi||'~'||st||'~'||nt from {src}) to '{D}/aux/{tag}.parquet' (format parquet)")
        for bdir in glob.glob(f'{sd}/bucket=*'):
            b = bdir.rsplit('=', 1)[1]; (D / f'xpart/bucket={b}').mkdir(parents=True, exist_ok=True)
            con.execute(f"copy (select ins, net, code, npi, tin, fee, t, v, modi, st, nt, dt, url from read_parquet('{bdir}/*.parquet')) to '{D}/xpart/bucket={b}/{tag}.parquet' (format parquet, compression zstd)")
        shutil.rmtree(sd)
        if K > 1:
            save_a(tag); log(f'A {ii+1}/{len(files)} piece {p+1}/{K} done')
            NEWP[0] += 1
            if E.get('MAXPIECES') and NEWP[0] >= int(E['MAXPIECES']): log('MAXPIECES reached, restarting fresh'); LOGFLUSH(); os._exit(3)
    for f_ in (D / 'in').glob(f'{i}.*'): f_.unlink(missing_ok=True)
    if K > 1 and others and not all(isdone(f'{i}_{p}') for p in range(K)):
        waiting.append((ii, key, i, K)); continue   # other machines still have pieces of this table
    gl = f'{D}/xpart/bucket=*/{i}.parquet' if K == 1 else f'{D}/xpart/bucket=*/{i}_*.parquet'
    n = con.execute(f"select sum(num_rows) from (select distinct file_name, row_group_id, row_group_num_rows num_rows from parquet_metadata('{gl}'))").fetchone()[0] if glob.glob(gl) else 0
    if K == 1: save_a(i)
    else: s3.put_object(Bucket=B, Key=AC + f'{i}.done', Body=b'1')
    log(f'A {ii+1}/{len(files)}', f'{(n or 0):,} rows' + (f' in {K} pieces' if K > 1 else ''), key.rsplit('/', 1)[1], f'disk {shutil.disk_usage(str(D)).used/1e9:.0f} GB')

if waiting:
    log('A waiting for', len(waiting), 'tables other machines are reading'); LOGFLUSH()
    while waiting:
        time.sleep(60)
        doneA, CLAIMT = root_state(AC)   # Oct 26: one listing per minute replaces a HEAD per piece and a GET per unfinished piece
        isdone_ = lambda t_: str(t_) in doneA
        for w in list(waiting):
            ii_, key_, i_, K_ = w
            if K_ > 1 and not isdone_(i_) and all(isdone_(f'{i_}_{p}') for p in range(K_)):
                s3.put_object(Bucket=B, Key=AC + f'{i_}.done', Body=b'1'); doneA.add(str(i_))   # last piece came in: mark the whole table
            if isdone_(i_):
                _LA = None; restore_a(i_); waiting.remove(w); log(f'A {ii_+1}/{len(files)} read by other machines', key_.rsplit('/', 1)[1])
            elif any(claim(t_) for t_ in ([i_] if K_ == 1 else [f'{i_}_{p}' for p in range(K_) if not isdone_(f'{i_}_{p}')])):
                log('A taking over', key_.rsplit('/', 1)[1]); LOGFLUSH(); os._exit(4)   # its machine stopped: restart and read it here
if E.get('ACLAIM'):
    # Oct 12, 2026 fix: the file listing used by restore_a was taken when the first table was restored, so tables other
    # machines finished later were missing their lookup files here and machines built different provider lists.
    # Restore every table's lookup files again from a fresh listing before building the lookups.
    _LA = None
    for sub in ('aux', 'flat', 'names'): shutil.rmtree(D / sub, ignore_errors=True); (D / sub).mkdir(parents=True, exist_ok=True)
    for t_ in sorted(TAGS): restore_a(t_)
    log('A all', len(TAGS), 'tables restored from a fresh listing')
if E.get('STOPA'): log('STOPA'); sys.exit(0)
# ---------- lookups ----------
s3.download_file(B, E.get('NPIS', 'reference/publisher/7a2ad8ad2fc6ba59e15d78f9e61db08797164a49453ceaf2ab5d8ab593b2446e/scope.parquet'), str(D / 'npis.parquet'), Config=TC)
s3.download_file(B, 'site/site_codes.csv', str(D / 'site_codes.csv'))
# Oct 19, 2026: zip5 too, for each provider's state (4th field of D.fac below)
NP = {r[0]: r[1:] for r in con.execute(f"select npi, entity_type, name, credential, taxonomy_1, city, zip5 from '{D}/npis.parquet'").fetchall()}
FEAT = {r['code']: r for r in csv.DictReader(open(D / 'site_codes.csv'))}
NAMES = {c: (t, nm) for c, t, nm in con.execute(f"""select code, arg_max(ctype, n), arg_max(name, n) from
  (select code, ctype, name, sum(n) n from read_parquet('{D}/names/*.parquet') group by all) group by code""").fetchall()}
log('lookups', len(NP), 'npis', len(NAMES), 'codes')

MOD = {'26': 'professional part only', 'TC': 'technical part only', '52': 'reduced service', '53': 'discontinued procedure',
       '54': 'surgery only', '55': 'after-surgery care only', '56': 'pre-surgery care only', '78': 'return to operating room',
       '50': 'both sides', '51': 'multiple procedures', '59': 'separate procedure', '80': 'assistant surgeon', '82': 'assistant surgeon',
       'AS': 'assistant at surgery', 'LT': 'left side', 'RT': 'right side', 'QK': 'anesthesia, supervised', 'QX': 'nurse anesthetist, supervised',
       'QY': 'nurse anesthetist, supervised', 'QZ': 'nurse anesthetist alone', 'AA': 'anesthesiologist personally', 'GT': 'telehealth', '95': 'telehealth', 'GP': 'physical therapy plan'}
# Nov 4, 2026 (code review A4/A6): which listed rate is the headline. Lowest rate within the best group:
# 0 full service, office setting / 1 full service, facility setting (doctor) / 2 with a modifier (part of a service) /
# 3 "derived" (an insurer's bookkeeping figure) / 4 not a total (per unit, per day, base plus per day) /
# 5 past its end date (often still paid: contracts renew with the old date left in) / 6 capitation or bundle (not a price
# for this one service) (Betsy, Nov 4: kept and labeled, ranked last). Was: lowest rate with no
# modifier, so a derived $14.65 or a "$30 per 15 minutes" could be the headline. Every rate stays listed with its label.
NOT_TOTAL = {'per unit': 'per unit, not a total', 'per day': 'per day, not a total', 'base plus per day': 'base rate, more per day after'}
NOT_ONE = {'capitation': 'monthly amount per member, not a price for this service', 'bundle': 'one amount for a group of services'}
def _ntx(nt):
    """(type, end date or '') from a stored type such as 'negotiated|exp:2026-06-30'"""
    b_, _, e_ = (nt or '').partition('|exp:'); return b_, e_
def ended(e_): return bool(e_) and e_ < CUT
NT_B = "split_part(nt, '|exp:', 1)"
HR_SQL = (f"case when {NT_B} in ('capitation', 'bundle') then 6 when split_part(nt, '|exp:', 2) <> '' and split_part(nt, '|exp:', 2) < '{CUT}' then 5 "
          f"when {NT_B} in ('per unit', 'per day', 'base plus per day') then 4 when {NT_B} = 'derived' then 3 "
          "when modi <> '' then 2 when st = 'facility setting' then 1 else 0 end")
def _hr(r):
    modi, st = r[2], r[3]; nt, e_ = _ntx(r[4])
    return (6 if nt in NOT_ONE else 5 if ended(e_) else 4 if nt in NOT_TOTAL else 3 if nt == 'derived' else 2 if modi
            else 1 if st == 'facility setting' else 0)
# medians (unusually-low / filler flags): current full-service totals only
MDX = (f" and {NT_B} not in ('derived', 'per unit', 'per day', 'base plus per day', 'capitation', 'bundle')"
       f" and coalesce(nullif(split_part(nt, '|exp:', 2), ''), '9999-12-31') >= '{CUT}'") if FR else ''
if not FR:   # builds started before Nov 4: the old rule (lowest rate with no modifier, else lowest)
    HR_SQL = "case when modi <> '' then 1 else 0 end"
    _hr = lambda r: 1 if r[2] else 0
# Keep component rows as labelled alternatives, even when derived. A component
# may be the only listed rate. Never use it as a full-service benchmark.
PART_CODES = ('26', 'TC', '52', '53', '54', '55', '56', '80', '81', '82', 'AS')
PART_PATTERN = r'(^|[|,; ])(' + '|'.join(PART_CODES) + r')($|[|,; ])'
PART_RE = re.compile(PART_PATTERN)
def component(modi):
    return bool(modi and PART_RE.search(modi.upper()))

if COMPONENTS == 1:
    # Preserve the relative order of per-unit, expired and non-price rows.
    _original_rank = _hr
    def _hr(r):
        rank = _original_rank(r)
        return rank + 1 if rank >= 4 else 4 if component(r[2]) else rank
    HR_SQL = (f"case when ({HR_SQL}) >= 4 then ({HR_SQL}) + 1 "
              f"when regexp_matches(upper(modi), '{PART_PATTERN}') then 4 else ({HR_SQL}) end")
def hpick(pos):   # pos is in rate order, so min() keeps the lowest rate within the best group
    return min(pos, key=_hr)
# V2 keeps modified observations visible. Substitution requires one distinct
# plain row across the entire group and the same source, entity and terms.
# The practice query groups by tin already, so it needs no extra tin column.
HELD = 'comparison withheld'
def basis_current(nt):
    from datetime import date
    base, sep, end = (nt or '').partition('|exp:')
    if base not in ('derived', 'negotiated', 'fee schedule'):
        return False
    if not sep:
        return True
    try:
        return date.fromisoformat(end).isoformat() == end and end >= CUT
    except ValueError:
        return False

def decide_fee(anchor, plain, conflict, kind):
    if not anchor[2]:
        # Keep the disclosed headline and alternatives, but a minimum across
        # different plain amounts is not a comparable price. In practice mode
        # bounds sort by amount first, even when the other terms also vary.
        if COMPONENTS >= 3 and kind == 0 and conflict:
            return anchor, 'competing amounts'
        return anchor, ''
    if kind != 0:
        return anchor, 'non-dollar'
    codes = set(re.split(r'[|,; ]+', anchor[2].upper())) - {''}
    if len(codes) != 1 or not codes.issubset((*PART_CODES, '73', '74')):
        return anchor, 'modified service'
    if conflict:
        return anchor, 'competing terms'
    if plain is None:
        return anchor, 'no unmodified fee'
    if not anchor[1] or not str(anchor[1]).strip() or any(
            x is None or x == '' for x in anchor[5:7]):
        return anchor, 'missing identity'
    if anchor[1] != plain[1] or anchor[3:7] != plain[3:7]:
        return anchor, 'different terms'
    if not basis_current(plain[4]) or not 0 < plain[0] < 99999:
        return anchor, 'ineligible terms'
    # Encoded paths use lookup positions, including zero as a valid position.
    if any(not str(x).strip() for x in anchor[5:7]) or (
            isinstance(anchor[5], int) and not dates[anchor[5]]) or (
            isinstance(anchor[6], int) and not urls[anchor[6]]):
        return anchor, 'missing identity'
    return plain, ''

def choose_fee(pos, kind):
    anchor = hpick(pos)
    if COMPONENTS < 2 or (COMPONENTS == 2 and not anchor[2]):
        return anchor, ''
    plain = None
    for r in pos:
        if r[2] != '':
            continue
        if not anchor[2]:
            if kind == 0 and r[0] != anchor[0]:
                return anchor, 'competing amounts'
            continue
        if plain is not None and plain[:7] != r[:7]:
            return anchor, 'competing terms'
        plain = r
    return decide_fee(anchor, plain, False, kind)

def hold_label(text):
    return (text + ', ' if text else '') + HELD

def practice_choice(h, tin, kind, lo, hi):
    def row(x):
        return (x['v'], tin, x['modi'], x['st'], x['nt'], x['di'], x['ui'])
    conflict = lo != hi
    if COMPONENTS >= 3 and not h['modi']:
        conflict = bool(lo and hi and lo['v'] != hi['v'])
    selected, reason = decide_fee(row(h), row(lo) if lo else None, conflict, kind)
    return (h if reason or not h['modi'] else lo), reason

def practice_bounds(version):
    if version < 2:
        return '', ''
    item = "struct_pack(v := v, modi := modi, st := st, nt := nt, di := di, ui := ui)"
    where = "filter (where v > 0 and modi = '')"
    return f", min({item}) {where} lo, max({item}) {where} hi", ", lo, hi"

def label_str(modi, st, nt, other):
    nt, e_ = _ntx(nt)
    p = [MOD.get(m, 'modifier ' + m) for m in modi.split('|') if m] if modi else []
    if st in ('inpatient', 'outpatient'): p.append(st)
    if st == 'facility setting': p.append('in a hospital or facility setting')
    if nt in ('fee schedule', 'derived'): p.append(nt)
    if nt in NOT_TOTAL: p.append(NOT_TOTAL[nt])
    if nt in NOT_ONE: p.append(NOT_ONE[nt])
    if ended(e_):
        y_, m_, d_ = e_.split('-'); p.append(f"end date passed {['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][int(m_) - 1]} {int(d_)}, {y_}; the insurer still lists it")
    if COMPONENTS >= 2 and modi:
        if component(modi) or re.search(r'(^|[|,; ])(73|74)($|[|,; ])', modi):
            p.append('partial service only')
        else:
            p.append('modified service')
    elif COMPONENTS and component(modi):
        p.append('partial service only')
    if other: p.append('billed under another tax ID')
    return ', '.join(p)
def provider(npi):
    """[name, city, kind, state]. Oct 19, 2026: state = the state of the provider's practice ZIP (site/zip_state.py), '' when not
    known. The registry's own state field can be wrong (NPI 1467486373: "Atlanta, AL 30329" sat on the Alabama pages), so
    procedure_pages.py leaves a provider whose ZIP is in another state out of an area's figures. Nothing is removed here."""
    et, name, cred, tax, city, z5 = NP.get(npi, ('2', None, None, '', '', '')); tax = tax or ''
    kind = 'P' if et == '1' else 'A' if tax.startswith('261QA') else 'H' if tax[:3] in ('282', '283', '284', '286', '273', '275', '276') else 'G'
    nm = (name or f'NPI {npi}').strip()
    if nm.isupper():
        nm = nm.title()
        for a, b in ((' Llc', ' LLC'), (' Pllc', ' PLLC'), (' Pa', ' PA'), (' Lp', ' LP'), (' Md', ' MD'), (' Dds', ' DDS')): nm = nm.replace(a, b)
    if cred and kind == 'P': nm = f"{nm}, {cred.replace('.', '')}"
    return [nm, (city or '').title(), kind, zip_state(z5)]
# ---------- global lookup tables (fixed before stage B so workers can run in parallel) ----------
AUX = {}
for k_, v_ in con.execute(f"select k, val from read_parquet('{D}/aux/*.parquet') group by all order by k, val").fetchall(): AUX.setdefault(k_, []).append(v_ if v_ is not None else '')
nets, dates, urls, npis = AUX.get('n', []), AUX.get('d', []), AUX.get('u', []), AUX.get('p', [])
ptab = [provider(n_) for n_ in npis]
labs = sorted({x for m in AUX.get('m', []) for o in (0, 1) for x in [label_str(*(m.split('~') + [''] * 3)[:3], o)] if x})
if COMPONENTS >= 2:
    labs = sorted(set(labs) | {hold_label(x) for x in labs + ['']})
log('index', len(nets), 'networks', len(dates), 'dates', len(urls), 'urls', len(ptab), 'providers', len(labs), 'labels')
# every machine of a build must use the same lookup lists, or their batches won't match embed.json: the first machine
# records a fingerprint, the others refuse to run stage B with a different one
FP = hashlib.sha1(json.dumps([nets, dates, urls, npis, labs]).encode()).hexdigest()[:16]
if PRICE_REVIEW and PRICE_REVIEW['fp'] != FP:
    raise ValueError('Review fingerprint mismatch')
try: FP0 = s3.get_object(Bucket=B, Key=WK + 'index.fp')['Body'].read().decode()
except Exception: FP0 = None; s3.put_object(Bucket=B, Key=WK + 'index.fp', Body=FP.encode())
if FP0 and FP0 != FP: log('ERROR lookup lists differ from the other machines', FP, FP0); LOGFLUSH(); sys.exit(5)
# Oct 18, 2026: a later phase (requested codes, the background fill) writes files into an earlier phase's build, so its
# lookup lists must be that build's exactly; FP_WK / ALSO_WK name the earlier phases' work folders
for wk_ in [w_ for w_ in [E.get('FP_WK', '')] + E.get('ALSO_WK', '').split(',') if w_]:
    try: FPx = s3.get_object(Bucket=B, Key=wk_ + 'index.fp')['Body'].read().decode()
    except Exception: log('ERROR no lookup fingerprint in', wk_); LOGFLUSH(); sys.exit(5)
    if FPx != FP: log('ERROR lookup lists differ from the build being added to', wk_, FP, FPx); LOGFLUSH(); sys.exit(5)
nidx = {k_: i_ for i_, k_ in enumerate(nets)}; didx = {k_: i_ for i_, k_ in enumerate(dates)}; uidx = {k_: i_ for i_, k_ in enumerate(urls)}
pidx = {k_: i_ for i_, k_ in enumerate(npis)}; lidx = {k_: i_ for i_, k_ in enumerate(labs)}; KIND = [p_[2] for p_ in ptab]
def lab(modi, st, nt, tin, tin0, hold=False):
    x = label_str(modi or '', st or '', nt or '', tin != tin0)
    return selection_label(hold_label(x) if hold else x)
Q = """with md as (select code, fee, median(v) m, count(*) n from x where t=0 and v>0 and modi='' group by code, fee),
  y as (select x.*, fl.v is not null and x.fee=0 and x.t=0 and x.modi='' isflat,
          coalesce(md.n >= 5 and x.t=0 and x.v>0 and x.v < 0.2*md.m, false) islow
        from x left join flat fl on fl.npi=x.npi and fl.ins=x.ins and fl.net=x.net and fl.v=x.v left join md on md.code=x.code and md.fee=x.fee),
  g as (select code, npi, ins, net, fee, t, count(*) filter (where v=0) zeros,
    arg_min([v::varchar, tin, modi, st, nt, dt, url, isflat::varchar, islow::varchar], (modi<>'')::int*1e12 + v) filter (where v>0) h,
    count(*) filter (where v>0) npos, any_value(dt) dt0, any_value(url) url0 from y group by all),
  o as (select code, npi, ins, net, fee, t, list([v::varchar, tin, modi, st, nt] order by v) ot from
    (select *, row_number() over (partition by code, npi, ins, net, fee, t order by v) rn from x where v>0) where rn<=9 group by all)
  select g.*, o.ot from g left join o using (code, npi, ins, net, fee, t) order by code"""
FLAT = None
# Stage B sorts on small integer ids instead of the long text columns (url, npi, insurer|network, date). Oct 12, 2026:
# (1) DuckDB 1.1.3 returned rows OUT OF ORDER when sorting on these 13 text-heavy columns (27,965 of 8.3M rows in an
#     El Paso test), so the "lowest rate" headline and the count of other rates could be wrong; the integer sort is exact;
# (2) the text sort spilled 50+ GB per Houston batch and filled the disk.
# npis/dates/urls are already sorted (AUX query), so a list position sorts like the text; networks get their (ins, net) rank.
NETS2 = sorted(tuple((k_.split('|', 1) + [''])[:2]) for k_ in nets)
SORTV = E.get('SORTV', '2')   # 2 = integer sort + Python walk (default); 3 = per-group SQL, opt-in only: on Oct 12, 2026 it ran
# fine on El Paso/San Antonio-size batches but Houston and Austin machines restarted for hours without finishing a batch
# (most likely memory: the window step can't stream like the plain sort). 1 = original text sort (out-of-order bug).
# Use the existing streaming provider path for v2 and later, including opt-in sort modes.
if COMPONENTS >= 2:
    SORTV = '2'
def unit_parts(u):
    """Oct 14: a unit of stage-B work is a whole bucket k (int) or, with SPLIT>1, piece s of bucket k ('k_s'): the rows of
    bucket k whose hash(code) % (NB*SPLIT) == k + NB*s. Every code of bucket k is in exactly one piece (hash % NB == k)."""
    if isinstance(u, str) and '_' in u: k_, s_ = u.split('_'); return int(k_), int(s_)
    return int(u), None
def bucket_done(k): return exists_key(f'{WK}B/{k}.json')
def exists_key(key):
    try: s3.head_object(Bucket=B, Key=key); return True
    except Exception: return False
# Oct 15: BCLAIM=1: claim a stage-B unit before working on it (WK/Bclaim/<u>), so machines don't all work the same
# unfinished pieces (at 3:40am CT 2-3 Georgia machines were on each of pieces 33_2, 33_3, 34_1, 34_2, 35_0). A claim older
# than BCLAIM_H hours (machine died) can be taken over; a skipped unit is picked up by whichever machine runs next.
BCLAIM_S = float(E.get('BCLAIM_H', '3')) * 3600
def bclaim(u):
    key = f'{WK}Bclaim/{u}'
    try:
        o = s3.get_object(Bucket=B, Key=key); who = o['Body'].read().decode()
        if who != ROLE and time.time() - o['LastModified'].timestamp() < BCLAIM_S: return False
    except Exception: pass
    s3.put_object(Bucket=B, Key=key, Body=ROLE.encode()); time.sleep(2)   # two machines can claim at once: last write wins
    try: return s3.get_object(Bucket=B, Key=key)['Body'].read().decode() == ROLE
    except Exception: return True
_S3PID = [os.getpid()]
def fresh_s3():
    """Oct 18, 2026: each forked stage-B worker gets its own storage client. Sharing the parent's (forked mid-connection)
    corrupted TLS ("decryption failed or bad record mac"), which crashed the script and restarted machines (Mississippi
    practice test: 5 restarts on 4 machines)."""
    global s3
    if os.getpid() != _S3PID[0]:
        s3 = boto3.client('s3', endpoint_url=(os.environ.get("STORAGE_ENDPOINT") or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"), aws_access_key_id=E['R2_ACCESS_KEY_ID'],
                          aws_secret_access_key=E['R2_SECRET_ACCESS_KEY'], region_name=(os.environ.get('STORAGE_REGION') or 'auto'))
        _S3PID[0] = os.getpid()
def work(u):
    """One bucket (or one piece of one). DuckDB only sorts (spills to disk, so memory stays bounded); Python walks the sorted rows and
    applies the same rules as 09r: headline = lowest positive rate with no modifier (else lowest positive), up to 8
    other rates, $0 count, flat-case-rate, unusually-low and unusually-high flags (median via approx_quantile;
    flag bits: 1 flat case rate, 2 under a fifth of the median, 4 $0 listed, 8 filler-looking: over 5x the median and shaped like filler, or over 100x)."""
    fresh_s3()
    k, sp = unit_parts(u)
    try:
        return tuple(json.loads(s3.get_object(Bucket=B, Key=f'{WK}B/{u}.json')['Body'].read()))
    except Exception: pass
    if sp is not None and bucket_done(k): return (u, 0, {}, {})   # an older machine finished the whole bucket meanwhile
    if PRACTICE and not E.get('BIG') and exists_key(f'{WK}Bbig/{u}'): return (u, 0, {}, {})   # left for the big-memory machine
    if E.get('BCLAIM') and not bclaim(u): return (u, 0, {}, {})   # another machine is on it (not written: it isn't done)
    global FLAT
    if E.get('NOXPART'):
        xd = D / f'xpart/bucket={k}'; xd.mkdir(parents=True, exist_ok=True)
        listed = ls(f'{AC}xpart/bucket={k}/')
        if listed and not any(mine(kk_.rsplit('/', 1)[1]) for kk_, _ in listed):
            raise RuntimeError(f'bucket {k}: {len(listed)} stage-A files but none match this build (insurer tables changed since stage A?)')
        todo_ = [kk_ for kk_, _ in listed if mine(kk_.rsplit('/', 1)[1]) and not (xd / kk_.rsplit('/', 1)[1]).exists()]
        with ThreadPoolExecutor(8) as P_: list(P_.map(lambda kk_: s3.download_file(B, kk_, str(xd / kk_.rsplit('/', 1)[1])), todo_))
    if PRICE_REVIEW and str(k) in PRICE_REVIEW['buckets'] and not glob.glob(f'{D}/xpart/bucket={k}/*.parquet'):
        raise RuntimeError('Missing reviewed partition')
    if not glob.glob(f'{D}/xpart/bucket={k}/*.parquet'):   # small areas (El Paso) can have empty buckets
        res = (u, 0, {}, {})
        s3.put_object(Bucket=B, Key=f'{WK}B/{u}.json', Body=json.dumps(res).encode())
        return res
    c = duckdb.connect()
    c.execute(f"set enable_progress_bar=false; set memory_limit='{E.get('WMEM','3GB')}'; set threads={E.get('WTHREADS','2')}; set preserve_insertion_order=false; set temp_directory='{D}/tmp/w{u}'")
    src = f"read_parquet('{D}/xpart/bucket={k}/*.parquet')"
    if sp is not None: src = f"(select * from {src} where hash(code) % {NB * SPLIT} = {k + NB * sp})"
    if PHASE:   # common codes first: keep this phase's codes; record the others (code -> rows) for the page and the fill
        c.execute("create temp table pri as select unnest(?::varchar[]) code", [PRI])
        isp = "(code in (select code from pri)" + (" or regexp_full_match(code, '[0-9]{1,3}'))" if PRI_DRGS else ")")
        if PHASE == '1':
            pend = dict(c.execute(f"select code, count(*) from {src} where not {isp} group by code").fetchall())
            s3.put_object(Bucket=B, Key=f'{WK}pending/{u}.json', Body=json.dumps(pend, separators=(',', ':')).encode())
        src = f"(select * from {src} where {'not ' if PHASE == '2' else ''}{isp})"
    if STRICT_SELECTION:
        decisions = PRICE_REVIEW['buckets'].get(str(k))
        review_input = c.execute(f"select count(*) from {src}").fetchone()[0] if decisions else None
        src = apply_review(c, src, decisions, CUT)
        src, price_counts = select_current(c, src, CUT, bool(decisions))
        history_digest = None
        if decisions:
            history = review_history(c, CUT)
            history_digest = hashlib.sha256(history).hexdigest()
            s3.put_object(Bucket=B, Key=f'{WK}history/{u}.json.gz', Body=history)
        s3.put_object(Bucket=B, Key=f'{WK}selection/{u}.json',
                      Body=json.dumps(dict(cutoff=CUT, counts=price_counts, history=history_digest, review=E["PRICE_REVIEW_SHA256"],
                          review_removed=review_input-sum(n for _,_,n in price_counts) if decisions else 0)).encode())
    # Nov 2, 2026: FLAT holds only this batch's flat-rate candidates (the rows the isflat checks look up: fee 0, t 0, no
    # modifier), not the whole state's flat list. Washington's flat list (2.1 GB of parquet) loaded as one Python set was
    # bigger than the machine: the kernel killed every worker while it loaded, and no batch ever finished (14 machines,
    # 3 days, 0 of 256). Same answers: every lookup is a tuple from this batch's own rows.
    # Nov 3, 2026: ...and not at all in the practice view (PRACTICE=1): flat-rate tuples aren't tied to a code, so a
    # batch's share was still nearly the whole list and Washington's workers still ran the machines out of memory
    # (free memory 0 on all 14, no batch in 45 min). The practice view checks it inside DuckDB (fl2, FLATO in _workP).
    if not PRACTICE:
        FLAT = set(c.execute(f"""select distinct f.npi, f.ins, f.net, f.v from read_parquet('{D}/flat/*.parquet') f
            join (select distinct npi, ins, net, v from {src} where fee = 0 and t = 0 and coalesce(modi, '') = '') s
              on f.npi = s.npi and f.ins = s.ins and f.net = s.net and f.v = s.v""").fetchall())
    if SORTV in ('2', '3'):
        c.execute("create temp table pn as select unnest(?::varchar[]) npi, unnest(range(?::bigint))::int pi", [npis, len(npis)])
        c.execute("create temp table dn as select unnest(?::varchar[]) dt, unnest(range(?::bigint))::int di", [dates, len(dates)])
        c.execute("create temp table un as select unnest(?::varchar[]) url, unnest(range(?::bigint))::int ui", [urls, len(urls)])
        c.execute("create temp table nn as select unnest(?::varchar[]) ins, unnest(?::varchar[]) net, unnest(range(?::bigint))::int ni",
                  [[a_ for a_, _ in NETS2], [b_ for _, b_ in NETS2], len(NETS2)])
    MD = {(cd, fe): (m, n) for cd, fe, m, n in c.execute(f"select code, fee, approx_quantile(v, 0.5), count(*) from {src} where t=0 and v>0 and modi=''{MDX} group by all").fetchall()}
    # Oct 18, 2026: keep each code's median (the basis of the 'unusually low' / 'filler-looking' flags) so merge_build.py
    # can judge networks added later against the same typical rate
    try:
        md_ = {}
        for (cd, fe), (m, n) in MD.items(): md_.setdefault(cd, {})[str(fe)] = [float(m), int(n)]
        if PHASE in ('2', 'codes'):   # the earlier phase's medians for this bucket's other codes stay
            try: md_ = {**json.loads(s3.get_object(Bucket=B, Key=f'{TOUT}md/{u}.json')['Body'].read()), **md_}
            except Exception: pass
        s3.put_object(Bucket=B, Key=f'{TOUT}md/{u}.json', Body=json.dumps(md_, separators=(',', ':')).encode())
    except Exception as e: log('median file not written:', repr(e)[:120])
    if PRACTICE:
        try: return workP(u, c, src, MD)
        except duckdb.OutOfMemoryException:
            # Oct 19, 2026: a batch too big even in slices (one huge code) is left for the big-memory machine (BIG=1):
            # mark it and move on instead of crashing, which restarted the machine into the same batch forever
            import traceback
            s3.put_object(Bucket=B, Key=f'{OUTP}errors/{u}.txt', Body=traceback.format_exc().encode())
            s3.put_object(Bucket=B, Key=f'{WK}Bbig/{u}', Body=ROLE.encode()); log(f'P {u}: too big for this machine; left for the big-memory machine')
            try: c.close()
            except Exception: pass
            finish_dirs(u); shutil.rmtree(D / f'tmp/w{u}', ignore_errors=True)
            return (u, 0, {}, {})
        except Exception:
            import traceback
            s3.put_object(Bucket=B, Key=f'{OUTP}errors/{u}.txt', Body=traceback.format_exc().encode()); raise
    if SORTV == '3':
        return work3(u, c, src, MD)
    if SORTV == '2':
        cur = c.execute(f"""select x.code, pn.pi, nn.ni, x.fee, x.t, x.v, x.tin, x.modi, x.st, x.nt, dn.di, un.ui from {src} x
                       left join pn on pn.npi = x.npi left join nn on nn.ins = x.ins and nn.net = x.net
                       left join dn on dn.dt = x.dt left join un on un.url = x.url
                       order by x.code, pn.pi, nn.ni, x.fee, x.t, x.v, x.modi, x.tin, x.st, x.nt, dn.di, un.ui""")
    else:
        cur = c.execute(f"""select code, npi, ins, net, fee, t, v, tin, modi, st, nt, dt, url from {src}
                       order by code, npi, ins, net, fee, t, v, modi, tin, st, nt, dt, url""")
    summ, scp = {}, {}; nx = 0
    pool = ThreadPoolExecutor(8); futs = []
    def put(code, f):
        for kk, rows in f.items():
            cap = 0 if KIND[int(kk)] == 'P' else 4
            for r in rows: r[8] = r[8][:cap]
        summ[code] = sum(len(v) for v in f.values())
        body = base64.b64encode(gzip.compress(json.dumps({'f': f}, separators=(',', ':')).encode(), 6))
        futs.append(pool.submit(s3.put_object, Bucket=B, Key=f'{TOUT}t/{code}.txt', Body=body, ContentType='text/plain'))
    D0 = didx.get('', 0); U0 = uidx.get('', 0)
    def emit(f, g, rows):
        code, npi, ins, net, fee, t = g
        nk = f'{ins}|{net}'; n = nidx[nk]; scp.setdefault(nk, set()).add(code)
        zeros = sum(1 for r in rows if r[0] == 0); pos = [r for r in rows if r[0] > 0]
        if pos:
            h, hold = choose_fee(pos, t)
            v, tin, modi, st, nt, dt, url = h
            isflat = fee == 0 and t == 0 and not modi and (npi, ins, net, v) in FLAT
            m = MD.get((code, fee)); islow = bool(m and m[1] >= 5 and t == 0 and v < 0.2 * m[0])
            ishigh = bool(m and m[1] >= 5 and t == 0 and looks_placeholder(v, m[0]))   # filler-looking rate (e.g. 59999.99)
            rest = [r for r in pos[:9] if r is not h]
            others = [[float(r[0]), lab(r[2], r[3], r[4], r[1], tin)] for r in rest[:8]]
            if SORTV == '2': di_, ui_ = (D0 if dt is None else dt), (U0 if url is None else url)
            else: di_, ui_ = didx.get(dt or '', 0), uidx.get(url or '', 0)
            row = [n, fee, t, float(v), (1 if isflat else 0) | (2 if islow else 0) | (8 if ishigh else 0), di_, ui_, len(pos) - 1, others, zeros, lab(modi, st, nt, tin, tin, hold)]
        else:
            r0 = rows[0]
            if SORTV == '2': di_, ui_ = (D0 if r0[5] is None else r0[5]), (U0 if r0[6] is None else r0[6])
            else: di_, ui_ = didx.get(r0[5] or '', 0), uidx.get(r0[6] or '', 0)
            row = [n, fee, t, 0, 4, di_, ui_, 0, [], zeros, -1]
        f.setdefault(str(pidx[npi]), []).append(row)
    curcode, f, g0, grp = None, {}, None, []; prev = None
    while True:
        batch = cur.fetchmany(200000)
        if not batch: break
        nx += len(batch)
        for rw in batch:
            if rw == prev: continue
            prev = rw
            if SORTV == '2':
                code, pi, ni, fee, t, v, tin, modi, st, nt, dt, url = rw
                npi = npis[pi]; ins, net = NETS2[ni]
            else: code, npi, ins, net, fee, t, v, tin, modi, st, nt, dt, url = rw
            g = (code, npi, ins, net, fee, t)
            if g != g0:
                if g0: emit(f, g0, grp)
                if code != curcode:
                    if curcode: put(curcode, f)
                    curcode, f = code, {}
                g0, grp = g, []
            grp.append((v, tin, modi or '', st or '', nt or '', dt, url))
    if g0: emit(f, g0, grp)
    if curcode: put(curcode, f)
    for fu in futs: fu.result()
    c.close(); finish_dirs(u); shutil.rmtree(D / f'tmp/w{u}', ignore_errors=True)
    res = (u, nx, summ, {kk: sorted(v) for kk, v in scp.items()})
    s3.put_object(Bucket=B, Key=f'{WK}B/{u}.json', Body=json.dumps(res).encode())
    return res
PRACTICE = E.get('PRACTICE') == '1'
import hmac as _hmac
_PID = {}
def pid_of(tin):
    """Oct 18, 2026 practice view: a practice is the tax ID (TIN) a group of doctors bills under. Pages never show the tax
    ID itself (a solo doctor's can be a personal number): only a keyed hash of it."""
    p = _PID.get(tin)
    if p is None:
        p = _PID[tin] = _hmac.new(E['R2_SECRET_ACCESS_KEY'].encode(), (tin or '').encode(), 'sha1').hexdigest()[:10]
    return p
def _workP(u, c, src, MD, part=''):
    """Stage B, PRACTICE=1 (Oct 18, 2026, Betsy OK'd the practice view): doctors (individual NPIs) are grouped by the tax-ID
    practice they bill under. Each practice row lists its distinct prices, each with the doctors who have it, so 14 doctors with
    one price become one entry instead of 14 rows. Prices per doctor follow the same rules as today, within one practice:
    headline = lowest positive rate with no modifier, else lowest positive; $0-only shows as $0. Hospitals, surgery centers
    and other organizations stay exactly as today (one row per provider). Page file: {'f': {provider: rows}, 'p': {practice:
    [[row, [doctor ids]], ...]}}; a row has the same 11 fields as today's provider rows."""
    c.execute("create or replace temp table pk as select unnest(range(?::bigint))::int pi, unnest(?::varchar[]) kind", [len(KIND), KIND])
    c.execute(f"""create or replace temp table x as select distinct q.*, pk.kind = 'P' doc from
      (select x.code, pn.pi, nn.ni, x.fee, x.t, x.v, x.tin, coalesce(x.modi, '') modi, coalesce(x.st, '') st, coalesce(x.nt, '') nt, dn.di, un.ui from {src} x
         left join pn on pn.npi = x.npi left join nn on nn.ins = x.ins and nn.net = x.net
         left join dn on dn.dt = x.dt left join un on un.url = x.url) q join pk using (pi)""")
    nx = c.execute("select count(*) from x").fetchone()[0]
    t0_ = time.time(); log(f'P {u}: {nx:,} rows', 'doctors', c.execute("select count(*) from x where doc").fetchone()[0])
    c.execute(f"""create or replace temp table fl2 as select distinct pn.pi, nn.ni, f.v from read_parquet('{D}/flat/*.parquet') f
                  join pn on pn.npi = f.npi join nn on nn.ins = f.ins and nn.net = f.net""")
    # Nov 3, 2026: organizations' flat-rate check from fl2, limited to this batch's organization rows (a small share)
    FLATO = set(c.execute("""select distinct fl2.pi, fl2.ni, fl2.v from fl2 join
        (select distinct pi, ni, v from x where not doc and fee = 0 and t = 0 and modi = '') s
          on fl2.pi = s.pi and fl2.ni = s.ni and fl2.v = s.v""").fetchall())
    summ, scp = {}, {}
    pool = ThreadPoolExecutor(8); futs = []
    D0 = didx.get('', 0); U0 = uidx.get('', 0)
    def flags(code, fee, t, v, isflat):
        m = MD.get((code, fee)); islow = bool(m and m[1] >= 5 and t == 0 and v < 0.2 * m[0])
        ishigh = bool(m and m[1] >= 5 and t == 0 and looks_placeholder(v, m[0]))
        return (1 if isflat else 0) | (2 if islow else 0) | (8 if ishigh else 0)
    # organizations (hospitals, surgery centers, labs, group NPIs): the same walk as SORTV=2, one row per provider
    def fac():
        cur = c.execute("""select code, pi, ni, fee, t, v, tin, modi, st, nt, di, ui from x where not doc
                           order by code, pi, ni, fee, t, v, modi, tin, st, nt, di, ui""")
        curcode, f, g0, grp = None, {}, None, []
        def emit(g, rows):
            code, pi, ni, fee, t = g
            ins, net = NETS2[ni]; nk = f'{ins}|{net}'; n = nidx[nk]; scp.setdefault(nk, set()).add(code)
            zeros = sum(1 for r in rows if r[0] == 0); pos = [r for r in rows if r[0] > 0]
            if pos:
                h, hold = choose_fee(pos, t); v, tin, modi, st, nt, dt, url = h
                isflat = fee == 0 and t == 0 and not modi and (pi, ni, v) in FLATO
                rest = [r for r in pos[:9] if r is not h]
                others = [[float(r[0]), lab(r[2], r[3], r[4], r[1], tin)] for r in rest[:8]]
                row = [n, fee, t, float(v), flags(code, fee, t, v, isflat), D0 if dt is None else dt, U0 if url is None else url, len(pos) - 1, others[:4], zeros, lab(modi, st, nt, tin, tin, hold)]
            else:
                r0 = rows[0]; row = [n, fee, t, 0, 4, D0 if r0[5] is None else r0[5], U0 if r0[6] is None else r0[6], 0, [], zeros, -1]
            f.setdefault(str(pi), []).append(row)
        while True:
            batch = cur.fetchmany(200000)
            if not batch: break
            for code, pi, ni, fee, t, v, tin, modi, st, nt, di, ui in batch:
                g = (code, pi, ni, fee, t)
                if g != g0:
                    if g0: emit(g0, grp)
                    if code != curcode:
                        if curcode: yield curcode, f
                        curcode, f = code, {}
                    g0, grp = g, []
                grp.append((v, tin, modi, st, nt, di, ui))
        if g0: emit(g0, grp)
        if curcode: yield curcode, f
    FACS = dict(fac()); log(f'P {u}: organizations done', round(time.time() - t0_), 's', sum(len(r) for f_ in FACS.values() for r in f_.values()), 'rows')   # organizations are a small share of rows, so they are held in memory while doctors stream
    # Keep just two bounds per practice group, never a list of candidate rows.
    bounds, include = practice_bounds(COMPONENTS)
    # doctors: one result per doctor per practice (same headline rule), then doctors with identical results are grouped
    cur = c.execute(f"""
      with d as (select code, tin, ni, fee, t, pi, count(*) filter (where v = 0) zeros, count(*) filter (where v > 0) npos,
                   arg_min(struct_pack(v := v, modi := modi, st := st, nt := nt, di := di, ui := ui),
                           struct_pack(c := case when v > 0 then {HR_SQL} else 9 end, v := v, modi := modi, st := st, nt := nt, di := di, ui := ui)) h {bounds}
                 from x where doc group by code, tin, ni, fee, t, pi),
           p as (select d.*, fl2.pi is not null and d.fee = 0 and d.t = 0 and d.h.modi = '' and d.npos > 0 isflat
                 from d left join fl2 on fl2.pi = d.pi and fl2.ni = d.ni and fl2.v = d.h.v)
      select code, tin, ni, fee, t, h, npos, zeros, isflat, list(pi order by pi) docs {include} from p
      group by code, tin, ni, fee, t, h, npos, zeros, isflat {include} order by code, tin, ni, fee, t, h.v""")
    def put(code, f, p):
        summ[code] = sum(len(v) for v in f.values()) + sum(len(v) for v in p.values())
        body = base64.b64encode(gzip.compress(json.dumps({'f': f, 'p': p}, separators=(',', ':')).encode(), 6))
        futs.append(pool.submit(s3.put_object, Bucket=B, Key=f'{TOUT}t/{code}.txt', Body=body, ContentType='text/plain'))
    curcode, p = None, {}
    while True:
        batch = cur.fetchmany(100000)
        if not batch: break
        for code, tin, ni, fee, t, h, npos, zeros, isflat, docs, *limits in batch:
            hold = False
            if npos and COMPONENTS >= 2:
                h, hold = practice_choice(h, tin, t, *limits)
            if code != curcode:
                if curcode: put(curcode, FACS.pop(curcode, {}), p)
                curcode, p = code, {}
            ins, net = NETS2[ni]; nk = f'{ins}|{net}'; n = nidx[nk]; scp.setdefault(nk, set()).add(code)
            di_, ui_ = (D0 if h['di'] is None else h['di']), (U0 if h['ui'] is None else h['ui'])
            if npos:
                row = [n, fee, t, float(h['v']), flags(code, fee, t, h['v'], isflat), di_, ui_, npos - 1, [], zeros, lab(h['modi'], h['st'], h['nt'], tin, tin, hold)]
            else:
                row = [n, fee, t, 0, 4, di_, ui_, 0, [], zeros, -1]
            p.setdefault(pid_of(tin), []).append([row, docs])
    if curcode: put(curcode, FACS.pop(curcode, {}), p)
    log(f'P {u}: doctors done', round(time.time() - t0_), 's')
    for code, f in FACS.items(): put(code, f, {})   # codes only organizations have
    # who is in each practice (doctors) and which organization NPIs bill under the same tax ID (used to name the practice)
    mem = {}
    for tin, docs, orgs in c.execute("""select tin, list(distinct pi) filter (where doc), list(distinct pi) filter (where pk.kind = 'G')
                                        from x join pk using (pi) group by tin""").fetchall():
        if docs: mem[pid_of(tin)] = [sorted(docs), sorted(orgs or []), tin]   # tax ID kept only in this private work file (for naming); never on a page
    futs.append(pool.submit(s3.put_object, Bucket=B, Key=f'{WK}P/{u}{part}.json', Body=json.dumps(mem, separators=(',', ':')).encode()))
    for fu in futs: fu.result()
    return nx, summ, scp
def workP(u, c, src, MD):
    # Oct 19, 2026: size the batch first and split a big one up front (SLICE_ROWS rows per slice, default 30M), so it doesn't
    # fail once before being split; the out-of-memory fallback below still catches anything that slips through
    rows_ = c.execute(f"select count(*) from {src}").fetchone()[0]
    k_n = max(1, -(-rows_ // int(E.get('SLICE_ROWS', '30000000'))))
    if k_n > 1:
        log(f'P {u}: {rows_:,} rows, building in {k_n} slices')
        nx, summ, scp = 0, {}, {}
        for k_ in range(k_n):
            n_, s_, sc_ = _workP(u, c, f"(select * from {src} where hash(code || '#slice') % {k_n} = {k_})", MD, f'.{k_}')
            nx += n_; summ.update(s_)
            for a_, b_ in sc_.items(): scp.setdefault(a_, set()).update(b_)
            c.execute('drop table if exists x; drop table if exists fl2')
        c.close(); finish_dirs(u); shutil.rmtree(D / f'tmp/w{u}', ignore_errors=True)
        res = (u, nx, summ, {kk: sorted(v) for kk, v in scp.items()})
        s3.put_object(Bucket=B, Key=f'{WK}B/{u}.json', Body=json.dumps(res).encode())
        return res
    try: nx, summ, scp = _workP(u, c, src, MD)
    except duckdb.OutOfMemoryException:
        # Oct 18, 2026: Colorado's biggest batches (90M+ rows, twice Mississippi's) ran out of memory building the doctor
        # table. Redo the batch in 4 slices of its codes, one at a time; every code still lands in exactly one slice.
        log(f'P {u}: out of memory, redoing in 4 slices'); c.execute('drop table if exists x; drop table if exists fl2')
        nx, summ, scp = 0, {}, {}
        for k_ in range(4):
            # a different hash than the batch's own (hash(code) % 4 is the same for every code of one batch)
            n_, s_, sc_ = _workP(u, c, f"(select * from {src} where hash(code || '#slice') % 4 = {k_})", MD, f'.{k_}')
            nx += n_; summ.update(s_)
            for a_, b_ in sc_.items(): scp.setdefault(a_, set()).update(b_)
            c.execute('drop table if exists x; drop table if exists fl2')
    c.close(); finish_dirs(u); shutil.rmtree(D / f'tmp/w{u}', ignore_errors=True)
    res = (u, nx, summ, {kk: sorted(v) for kk, v in scp.items()})
    s3.put_object(Bucket=B, Key=f'{WK}B/{u}.json', Body=json.dumps(res).encode())
    return res
def finish_dirs(u):
    k, sp = unit_parts(u)
    if sp is None: shutil.rmtree(D / f'xpart/bucket={k}', ignore_errors=True)   # pieces share bucket k's files: keep them
def work3(u, c, src, MD):
    """Stage B, SORTV=3: DuckDB does the per-row work (dedupe, order, $0 count, headline = lowest positive rate with no
    modifier else lowest positive, up to 8 other rates) and returns one row per provider/network/fee/type group; Python
    only formats them. Same output as SORTV=2 (tested Oct 12, 2026), about 5x fewer rows cross into Python."""
    c.execute("create temp table pk as select unnest(range(?::bigint))::int pi, unnest(?::varchar[]) kind", [len(KIND), KIND])
    nx = c.execute(f"select count(*) from {src}").fetchone()[0]
    cur = c.execute(f"""
      with d as (select distinct x.code, pn.pi, nn.ni, x.fee, x.t, x.v, x.tin, x.modi, x.st, x.nt, dn.di, un.ui from {src} x
                 left join pn on pn.npi = x.npi left join nn on nn.ins = x.ins and nn.net = x.net
                 left join dn on dn.dt = x.dt left join un on un.url = x.url),
      r as (select d.*, pk.kind <> 'P' keep,
                   row_number() over (partition by code, pi, ni, fee, t, v > 0 order by v, modi, tin, st, nt, di, ui) rp
            from d join pk using (pi))
      select code, pi, ni, fee, t, count(*) filter (where v = 0) zeros, count(*) filter (where v > 0) npos,
             arg_min(struct_pack(v := v, tin := tin, modi := modi, st := st, nt := nt, di := di, ui := ui, rp := rp),
                     case when v > 0 then ({HR_SQL}) * 1e8 + rp else 9e8 + rp end) h,
             list(struct_pack(v := v, tin := tin, modi := modi, st := st, nt := nt, rp := rp) order by rp) filter (where keep and v > 0 and rp <= 9) ot
      from r group by all order by code, pi, ni, fee, t""")
    summ, scp = {}, {}
    pool = ThreadPoolExecutor(8); futs = []
    D0 = didx.get('', 0); U0 = uidx.get('', 0); LC = {}
    def labc(modi, st, nt, other):
        key = (modi, st, nt, other)
        if key not in LC:
            x = label_str(modi or '', st or '', nt or '', other); LC[key] = selection_label(x)
        return LC[key]
    def put(code, f):
        for kk, rows in f.items():
            cap = 0 if KIND[int(kk)] == 'P' else 4
            for r in rows: r[8] = r[8][:cap]
        summ[code] = sum(len(v) for v in f.values())
        body = base64.b64encode(gzip.compress(json.dumps({'f': f}, separators=(',', ':')).encode(), 6))
        futs.append(pool.submit(s3.put_object, Bucket=B, Key=f'{TOUT}t/{code}.txt', Body=body, ContentType='text/plain'))
    curcode, f = None, {}
    while True:
        batch = cur.fetchmany(100000)
        if not batch: break
        for code, pi, ni, fee, t, zeros, npos, h, ot in batch:
            v, tin, modi, st, nt, di, ui, hrp = h['v'], h['tin'], h['modi'], h['st'], h['nt'], h['di'], h['ui'], h['rp']
            if code != curcode:
                if curcode: put(curcode, f)
                curcode, f = code, {}
            ins, net = NETS2[ni]; nk = f'{ins}|{net}'; n = nidx[nk]; scp.setdefault(nk, set()).add(code)
            di_, ui_ = (D0 if di is None else di), (U0 if ui is None else ui)
            if npos:
                isflat = fee == 0 and t == 0 and not modi and (npis[pi], ins, net, v) in FLAT
                m = MD.get((code, fee)); islow = bool(m and m[1] >= 5 and t == 0 and v < 0.2 * m[0])
                ishigh = bool(m and m[1] >= 5 and t == 0 and looks_placeholder(v, m[0]))   # filler-looking rate (e.g. 59999.99)
                others = [[float(o_['v']), labc(o_['modi'], o_['st'], o_['nt'], o_['tin'] != tin)] for o_ in [o_ for o_ in (ot or []) if o_['rp'] != hrp][:8]]
                row = [n, fee, t, float(v), (1 if isflat else 0) | (2 if islow else 0) | (8 if ishigh else 0), di_, ui_, npos - 1, others, zeros, labc(modi, st, nt, False)]
            else:
                row = [n, fee, t, 0, 4, di_, ui_, 0, [], zeros, -1]
            f.setdefault(str(pi), []).append(row)
    if curcode: put(curcode, f)
    for fu in futs: fu.result()
    c.close(); finish_dirs(u); shutil.rmtree(D / f'tmp/w{u}', ignore_errors=True)
    res = (u, nx, summ, {kk: sorted(v) for kk, v in scp.items()})
    s3.put_object(Bucket=B, Key=f'{WK}B/{u}.json', Body=json.dumps(res).encode())
    return res
# ---------- Stage B: buckets in parallel worker processes ----------
import multiprocessing as mp
summary, scope = {}, {}
buckets = sorted(int(p_.rsplit('=', 1)[1]) for p_ in glob.glob(f'{D}/xpart/bucket=*'))
if E.get('NOXPART'): buckets = list(range(NB))
done_units = set()
for k_, _ in ls(WK + 'B/'):
    kb, nx_, summ_, scp_ = json.loads(s3.get_object(Bucket=B, Key=k_)['Body'].read())
    done_units.add(str(kb))
    summary.update(summ_)
    for kk, v in scp_.items(): scope.setdefault(kk, set()).update(v)
def plan_units(buckets, done_units, split):
    """Whole buckets not yet done; with split>1, the pieces of each not-done bucket that aren't done yet."""
    out = []
    for b in buckets:
        if str(b) in done_units: continue
        if split > 1: out += [f'{b}_{s_}' for s_ in range(split) if f'{b}_{s_}' not in done_units]
        else: out.append(b)
    return out
def covered(done_units, nb, split):
    """Buckets fully done: whole, or all `split` pieces present."""
    return sum(1 for b in range(nb) if str(b) in done_units or (split > 1 and all(f'{b}_{s_}' in done_units for s_ in range(split))))
buckets = plan_units(buckets, done_units, SPLIT)
if E.get('BIG'):
    # Oct 19, 2026: BIG=1 (one worker, most of the machine's memory): only the batches other machines marked too big
    log('big-memory machine: waiting for batches marked too big')
    while True:
        marked = [k_.rsplit('/', 1)[1] for k_, _ in ls(WK + 'Bbig/')]
        for u_ in [x for x in marked if not exists_key(f'{WK}B/{x}.json')]:
            r_ = work(u_); log('big batch done', u_, f'{r_[1]:,} rows')
        doneu = {k_.rsplit('/', 1)[1][:-5] for k_, _ in ls(WK + 'B/') if k_.endswith('.json')}
        if not plan_units(list(range(NB)), doneu, SPLIT): break
        time.sleep(120)
    buckets = []
if E.get('BONLY'): buckets = [b for b in buckets if str(b) in E['BONLY'].split(',')]   # testing: just these buckets
if PHASE == 'codes':   # requested codes: only the buckets they fall in (same hash as stage A, same DuckDB version)
    mine_b = {r_[0] for r_ in con.execute(f"select distinct (hash(c) % {NB})::int from unnest(?::varchar[]) t(c)", [PRI]).fetchall()}
    buckets = [b for b in buckets if unit_parts(b)[0] in mine_b]
    log('requested codes', ','.join(PRI), 'in buckets', sorted(mine_b))
if E.get('BORDER') == 'desc': buckets = buckets[::-1]
h_ = len(buckets) // 2   # 3rd/4th machines start in the middle and work outward; done buckets are skipped in work()
if E.get('BORDER') == 'mid': buckets = buckets[h_:] + buckets[:h_]
if E.get('BORDER') == 'middesc': buckets = buckets[:h_][::-1] + buckets[h_:][::-1]
if E.get('BSTART'): s_ = int(E['BSTART']); buckets = [b for b in buckets if unit_parts(b)[0] >= s_] + [b for b in buckets if unit_parts(b)[0] < s_]   # extra machines: start at a chosen bucket
if not buckets: log('all buckets already done')
log('stage B', len(buckets), 'buckets to do', len(summary), 'codes already done')
con.close()
# Oct 12, 2026: when a worker is killed (e.g. for memory), the pool starts a new one but the lost part never returns,
# so the machine waits forever (three Austin machines sat silent for an hour with every part already done). Watchdog: if no
# part finishes for STALL_MIN minutes (default 60, and at least 3x the slowest part so far), exit with an error so the
# machine's retry loop restarts this script; it skips finished parts and writes embed.json when all are in.
import multiprocessing.context as mpc
STALL = float(E.get('STALL_MIN', '60')) * 60
with mp.get_context('fork').Pool(int(E.get('WORKERS', '2')), maxtasksperchild=int(E.get('MAXTASKS', '4'))) as P:
    it, done, last, slowest = P.imap_unordered(work, buckets), 0, time.time(), 0.0
    while done < len(buckets):
        try: k, nx, summ, scp = it.next(timeout=60)
        except mpc.TimeoutError:
            if time.time() - last > max(STALL, 3 * slowest):
                log(f'no part finished for {round((time.time() - last) / 60)} min; a worker likely died. Restarting.'); LOGFLUSH(); P.terminate(); sys.exit(5)
            continue
        done += 1; slowest = max(slowest, time.time() - last); last = time.time()
        summary.update(summ)
        for kk, v in scp.items(): scope.setdefault(kk, set()).update(v)
        log(f'B {done}/{len(buckets)}', f'bucket {k}', f'{nx:,} rows', len(summary), 'codes so far')
def _prac_raw(wks):
    """the practice work files (stage B, PRACTICE=1) of these work folders: {practice id: {'d': doctors, 'o': orgs, 't': tax ID}}"""
    from collections import Counter
    raw = {}
    def _rd(k_):
        for t_ in range(4):   # Nov 8, 2026: one dropped download ("Connection broken") killed NC's whole final step
            try: return json.loads(s3.get_object(Bucket=B, Key=k_)['Body'].read())
            except Exception:
                if t_ == 3: raise
                time.sleep(5 * (t_ + 1))
    keys = [k_ for wk_ in wks for k_, _ in ls(wk_ + 'P/')]
    # Nov 8, 2026: read in groups of 48. Executor.map starts every download at once and keeps each parsed file until the
    # merge reaches it; the merge is slower than 16 downloads, so parsed files piled up: North Carolina (6 pieces per batch,
    # 1,536 units) filled 64 GB and then 128 GB here. Groups keep at most 48 parsed files in memory at a time. Ids interned
    # (the same doctor and practice ids repeat in every file).
    _in = sys.intern
    with ThreadPoolExecutor(16) as P_:
        for g_ in range(0, len(keys), 48):
            for m_ in P_.map(_rd, keys[g_:g_ + 48]):
                for pid_, v_ in m_.items():
                    r_ = raw.setdefault(_in(str(pid_)), {'d': set(), 'o': Counter(), 't': None})
                    r_['d'].update(_in(x) if isinstance(x, str) else x for x in v_[0]); r_['o'].update(v_[1])
                    if len(v_) > 2 and v_[2]: r_['t'] = v_[2]
                del m_
            if g_ and g_ % 960 == 0: log(f'practice work files: {g_} of {len(keys)} read, {len(raw)} practices')
    return raw
# Oct 18, 2026: requested codes go straight into the build they were asked from: their t/<code>.txt is already in TOUT
# (served as soon as it's written), and embed.json moves them from "coming" (or "carried") to built codes. One run per
# build at a time (the request workflow's concurrency group), so nothing else is writing this embed.json meanwhile.
if PHASE == 'codes':
    ek = TOUT + 'embed.json'
    emb = json.loads(s3.get_object(Bucket=B, Key=ek)['Body'].read())
    got = {c_: n_ for c_, n_ in summary.items() if c_ in set(PRI)}
    when = time.strftime('%Y-%m-%d')
    for c_, n_ in got.items():
        t_, nm = NAMES.get(c_, ('CPT', ''))
        if c_ in FEAT: e_ = {'name': FEAT[c_]['plain_name'], 'cat': FEAT[c_]['category'], 'type': FEAT[c_]['code_type'], 'n': n_, 'f': None}
        else: e_ = {'name': (nm or f'{t_} {c_}').strip(), 'cat': 'description as written in the insurer file', 'type': t_, 'n': n_, 'f': None, 'd': 1}
        e_['req'] = when
        emb['codes'][c_] = e_; emb.get('coming', {}).pop(c_, None)
    for kk, v in scope.items():   # networks listed with only some codes get the new ones they have
        if kk in emb.get('scope', {}): emb['scope'][kk] = sorted(set(emb['scope'][kk]) | (set(v) & set(got)))
    if 'coming' in emb and not emb['coming']: emb.pop('coming')
    if PRACTICE and 'prac' in emb:   # Oct 22, 2026: practices in the requested codes join the build's practice table
        import practice_names
        c_ = duckdb.connect(); c_.execute(f"set memory_limit='{E.get('MEM','8GB')}'; set temp_directory='{D}/tmp'")
        new_ = practice_names.name_all(_prac_raw([WK]), ptab, npis, c_, s3, B, str(D))
        emb['prac'] = practice_names.merge_prac(emb['prac'], new_)
        log('practices in requested codes', len(new_), 'table now', len(emb['prac']))
    s3.put_object(Bucket=B, Key=ek, Body=json.dumps(emb, separators=(',', ':')).encode())
    log('DONE requested codes', {c_: got.get(c_, 0) for c_ in PRI}, len(emb.get('coming', {})), 'still coming')
    LOGFLUSH(); sys.exit(0)
# Oct 15 (BCLAIM): when this machine's list is done but units other machines claimed aren't finished yet, wait and take
# over any whose claim went stale (machine died) instead of exiting, so the last pieces are never left behind.
if E.get('BCLAIM'):
    base_ = list(range(NB)) if E.get('NOXPART') else sorted(int(p_.rsplit('=', 1)[1]) for p_ in glob.glob(f'{D}/xpart/bucket=*'))
    while True:
        left_ = plan_units(base_, {k_.rsplit('/', 1)[1][:-5] for k_, _ in ls(WK + 'B/') if k_.endswith('.json')}, SPLIT)
        if not left_: break
        if PRACTICE and set(str(x) for x in left_) <= {k_.rsplit('/', 1)[1] for k_, _ in ls(WK + 'Bbig/')}:
            log('only batches for the big-memory machine are left; it writes embed.json'); LOGFLUSH(); sys.exit(0)
        log(f'{len(left_)} units not finished yet (claimed by other machines); checking again in 5 min'); LOGFLUSH(); time.sleep(300)
        with mp.get_context('fork').Pool(int(E.get('WORKERS', '2')), maxtasksperchild=int(E.get('MAXTASKS', '4'))) as P2:
            for r_ in P2.imap_unordered(work, left_):
                if r_[1]: log('took over', r_[0], f'{r_[1]:,} rows')
# another machine may have finished buckets meanwhile: reload them all, and write embed only when every bucket is in
summary, scope, done_units = {}, {}, set()
for wk_ in [w_ for w_ in E.get('ALSO_WK', '').split(',') if w_]:   # common codes first: the earlier phase's finished codes
    for k_, _ in ls(wk_ + 'B/'):
        kb, nx_, summ_, scp_ = json.loads(s3.get_object(Bucket=B, Key=k_)['Body'].read())
        summary.update(summ_)
        for kk, v in scp_.items(): scope.setdefault(kk, set()).update(v)
for k_, _ in ls(WK + 'B/'):
    kb, nx_, summ_, scp_ = json.loads(s3.get_object(Bucket=B, Key=k_)['Body'].read()); done_units.add(str(kb))
    summary.update(summ_)
    for kk, v in scp_.items(): scope.setdefault(kk, set()).update(v)
nb = covered(done_units, NB, SPLIT)
log('final step: reloaded', len(done_units), 'finished units,', len(scope), 'scope entries')   # Nov 7, 2026: phase marks (North Carolina ran out of memory somewhere after stage B)
if nb < NB: log(f'{nb}/{NB} buckets in; another machine will write embed.json'); LOGFLUSH(); sys.exit(0)
if not summary: log('ERROR 0 codes across all buckets; not writing embed.json'); LOGFLUSH(); sys.exit(0)
codes = {}
for c_, n_ in summary.items():
    t_, nm = NAMES.get(c_, ('CPT', ''))
    if c_ in FEAT: codes[c_] = {'name': FEAT[c_]['plain_name'], 'cat': FEAT[c_]['category'], 'type': FEAT[c_]['code_type'], 'n': n_, 'f': None}
    else: codes[c_] = {'name': (nm or f'{t_} {c_}').strip(), 'cat': 'description as written in the insurer file', 'type': t_, 'n': n_, 'f': None, 'd': 1}
log('final step: codes table', len(codes), 'codes; reading the pending list')
PENDING = {}
for wk_ in [WK] + [w_ for w_ in E.get('ALSO_WK', '').split(',') if w_]:
    for k_, _ in ls(wk_ + 'pending/'):
        PENDING.update(json.loads(s3.get_object(Bucket=B, Key=k_)['Body'].read()))
# not built yet: listed apart (embed "coming", not "codes", so nothing that reads built codes trips on them) so the page can
# show "We're pulling these prices now" and ask for them; rows = how big the code is (the background fill goes smallest first)
COMING = {}
for c_, rows_ in PENDING.items():
    if c_ in codes: continue
    t_, nm = NAMES.get(c_, ('CPT', ''))
    COMING[c_] = {'name': FEAT[c_]['plain_name'] if c_ in FEAT else (nm or f'{t_} {c_}').strip(), 'type': t_, 'rows': rows_}
if COMING: log(len(COMING), 'codes listed as coming (built on request or by the background fill)')
embed = {'codes': codes, 'fac': ptab, 'nets': nets, 'dates': dates, 'urls': urls, 'labs': labs,
         'scope': {k_: sorted(v) for k_, v in scope.items() if len(v) < len(codes) - 20}}
if STRICT_SELECTION:
    pin = E['PRICE_REVIEW_SHA256']
    history = verify_history(lambda key: s3.get_object(Bucket=B, Key=WK + key)['Body'].read(), PRICE_REVIEW, pin)
    embed['price_selection'] = dict(version='v2', cutoff=CUT, review=pin, history=history)
if COMPONENTS: embed['component_rules'] = COMPONENTS
if COMING: embed['coming'] = COMING
# Oct 18, 2026: what a later run needs to add codes to this build (site/request_codes.py; the background fill): the exact
# insurer tables and settings, so its files fit this embed.json's lookup lists. Written before embed.json.
KEEP = ('COMPONENT_RULES', 'PRICE_SELECTION', 'SELECTION_RUN', 'NETWORK_TRACE', 'RATES', 'NPIS', 'ACACHE', 'NB', 'NOXPART', 'LABEL_TABLES_KEY', 'NETS_FROM_LABEL', 'SORTV', 'PRIORITY_KEY', 'PHASE', 'ALSO_WK',
        'PRACTICE', 'SLICE_ROWS', 'FIELDRULES')   # Oct 22: requested codes are built the same way (practice view); Nov 4: same price-field rules
s3.put_object(Bucket=B, Key=TOUT + 'build_env.json', Body=json.dumps(dict(
    **({'price_review': E['PRICE_REVIEW_SHA256']} if PRICE_REVIEW else {}),
    made=time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime()), wk=WK, fp=FP, files=[list(f_) for f_ in files],
    label_keys=sorted(LABEL_KEYS), env={k_: E[k_] for k_ in KEEP if E.get(k_)}), indent=1).encode())
if PRACTICE:
    # practice table: {practice id: [name, city, how named, doctor ids]}; names only from public records (practice_names.py:
    # 'i' IRS tax-exempt list, 'b' organization NPI + Medicare directory agree, 'm' Medicare directory majority, 's' solo, 'n' none)
    from collections import Counter
    import practice_names
    log('final step: reading practice work files'); LOGFLUSH()
    raw = _prac_raw([WK] + [w_ for w_ in E.get('ALSO_WK', '').split(',') if w_])   # Oct 22: an earlier phase's practices too
    log('final step: practice work read,', len(raw), 'practices; naming them'); LOGFLUSH()
    c_ = duckdb.connect(); c_.execute(f"set memory_limit='{E.get('MEM','12GB')}'; set temp_directory='{D}/tmp'")
    prac = practice_names.name_all(raw, ptab, npis, c_, s3, B, str(D))
    embed['prac'] = prac
    how = Counter(v_[2] for v_ in prac.values())
    log('practices', len(prac), 'named: IRS', how['i'], 'two sources agree', how['b'], 'Medicare majority', how['m'], 'solo', how['s'],
        'no public name', how['n'], 'doctors in a no-name group', sum(len(v_[3]) for v_ in prac.values() if v_[2] == 'n'))
log('final step: writing embed.json'); LOGFLUSH()
s3.put_object(Bucket=B, Key=TOUT + 'embed.json', Body=json.dumps(embed, separators=(',', ':')).encode())
s3.put_object(Bucket=B, Key=TOUT + 'npis.json', Body=json.dumps(npis).encode())
log('DONE', len(codes), 'codes', len(ptab), 'providers', len(nets), 'networks', sum(summary.values()), 'lines')
s3.put_object(Bucket=B, Key=OUTP + 'log.txt', Body='\n'.join(LOG).encode())
