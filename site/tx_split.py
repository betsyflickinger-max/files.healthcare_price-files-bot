"""Texas step 1: split each Texas insurer table by metro area, so each metro can be built like DFW.

Metro = the provider's practice ZIP (NPPES, data/scope/tx_npis_all.parquet) by 3-digit ZIP area:
  houston 770-775 · san-antonio 780-782 · austin 786-787 · el-paso 798-799. Every other Texas ZIP (Oct 12, 2026; was one
  "rest" metro) goes to its metro-area page by reference/geo/tx_zip_metro.csv (Census ZIP -> county -> metro area: mcallen,
  lubbock, ...), and a ZIP in no listed metro area to small-towns.
DFW (750-753, 760-762) is skipped: the DFW site is built from the DFW files.
Rows are copied unchanged (no averaging, nothing dropped inside a metro); same code/rate filters as every_code.py.
Output R2 data/tx/metro/<metro>/rates/<table>.parquet (+ membership/), and data/tx/metro/_done/<table>.json.
SRC=rest: re-split the tables already split into the old "rest" metro (data/tx/metro/rest/, October 2026) into the metro-area
pages the same way; done markers data/tx/metro/_done_rest/<table>.json. The rest/ copies are left in place.
SCOPE=s7 (Oct 13, 2026): split the first national batch (data/s7/) by the provider's practice state instead, into
data/s7/state/<state slug>/rates|membership/<table>.parquet, done markers data/s7/state/_done/<table>.json. Same filters.
Env: R2_*; TABLES (comma list of table names without .parquet) or ALL=1; [SRC=rest]; [SCOPE=s7|nc]; MEM; THREADS; WORK."""
import json, os, sys, time, glob, shutil, duckdb, boto3
import split_receipts as receipts
from botocore.exceptions import ClientError
E = os.environ
B = E.get('R2_BUCKET', 'upfrontdfwdata')
s3 = boto3.client('s3', endpoint_url=(os.environ.get("STORAGE_ENDPOINT") or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"), aws_access_key_id=E['R2_ACCESS_KEY_ID'],
                  aws_secret_access_key=E['R2_SECRET_ACCESS_KEY'], region_name=(os.environ.get('STORAGE_REGION') or 'auto'))
W = E.get('WORK', '/d'); os.makedirs(f'{W}/tmp', exist_ok=True)
HERE = os.path.dirname(os.path.abspath(__file__))
GEO = next((p for p in (f'{HERE}/tx_zip_metro.csv', f'{HERE}/../reference/geo/tx_zip_metro.csv') if os.path.exists(p)), None)   # bundled next to this file on machines
if not GEO: raise SystemExit('STOP: tx_zip_metro.csv not found')
def ls(p): return [(o['Key'], o['Size']) for pg in s3.get_paginator('list_objects_v2').paginate(Bucket=B, Prefix=p) for o in pg.get('Contents', [])]
REST = E.get('SRC') == 'rest'
SCOPE_STATES = {'s7': {'TN': 'tennessee', 'CO': 'colorado', 'OK': 'oklahoma', 'AL': 'alabama', 'MS': 'mississippi', 'MO': 'missouri', 'GA': 'georgia'},
                'nc': {'NC': 'north-carolina'},   # Oct 16, 2026: North Carolina has its own scope
                'ct': {'CT': 'connecticut'}}   # Oct 16, 2026: Connecticut has its own scope (data/ct/)

# Oct 18, 2026: states on the shared schedule (site/state_scopes.json) are added here, so a new state needs no code edits
try:
    import json as _j
    SCOPE_STATES.update({k: v for k, v in _j.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state_scopes.json'))).items() if not k.startswith('_')})
except Exception: pass
SC = E.get('SCOPE', '')
ST = SC in SCOPE_STATES
if SC and not ST and SC not in ('tx', 'dfw') and not REST:   # Oct 22, 2026: never fall back to Texas tables for another area
    sys.exit(f'STOP: area {SC!r} is not in state_scopes.json here (was the file bundled?); nothing split')
STATES = SCOPE_STATES.get(SC, {})
RIN, MIN, DONE = (('data/tx/metro/rest/rates/', 'data/tx/metro/rest/membership/', 'data/tx/metro/_done_rest/') if REST else
                  (f'data/{SC}/rates/', f'data/{SC}/membership/', f'data/{SC}/state/_done/') if ST else
                  ('data/tx/rates/', 'data/tx/membership/', 'data/tx/metro/_done/'))
OUTD = f'data/{SC}/state/' if ST else 'data/tx/metro/'
# z = 3-digit ZIP area, g.slug = metro area page of the 5-digit ZIP. A rest/ table holds only rest-of-Texas providers, so SRC=rest
# uses the metro-area table alone (a provider can't land in a city folder and overwrite that city's split of the same table).
AREA = "coalesce(g.slug, 'small-towns')"
METRO = AREA if REST else f"""case when z between '770' and '775' then 'houston' when z between '780' and '782' then 'san-antonio'
  when z between '786' and '787' then 'austin' when z between '798' and '799' then 'el-paso'
  when (z between '750' and '753') or (z between '760' and '762') then 'dfw' else {AREA} end"""
if ST: METRO = 'case st ' + ' '.join(f"when '{k}' then '{v}'" for k, v in STATES.items()) + " else 'dfw' end"   # 'dfw' = dropped
scope_key = f'data/scope/{SC}_npis_all.parquet' if ST else 'data/scope/tx_npis_all.parquet'
scope_id = receipts.head(s3, B, scope_key)
s3.download_file(B, scope_key, f'{W}/npis.parquet')


def sources(table):
    return [receipts.head(s3, B, prefix + table + '.parquet') for prefix in (RIN, MIN)] + [receipts.head(s3, B, scope_key)]


def check_inputs(table, expected):
    if sources(table) != expected:
        raise RuntimeError('Split inputs changed: ' + table)


allt = [k.rsplit('/', 1)[1][:-8] for k, _ in sorted(ls(RIN), key=lambda x: -x[1]) if k.endswith('.parquet')]
if 'SCOPE_BATCH' in E:
    import scope_versions
    if any(E.get(k) for k in ('TABLES','SCOPE_PINS','ALL')):
        raise RuntimeError('Conflicting assignments')
    tables, pins = scope_versions.unpack(E['SCOPE_BATCH'])
else:
    tables = allt if E.get('ALL') else [t for t in E['TABLES'].split(',') if t]
    pins=None
    if 'SCOPE_PINS' in E:
        values=json.loads(E['SCOPE_PINS'])
        if len(values)!=len(tables): raise RuntimeError('Missing provider assignment')
        pins=dict(zip(tables,values))
loaded=scope_key
for t in tables:
    try:
        if pins is not None:
            import scope_versions
            parts=[receipts.head(s3,B,prefix+t+'.parquet') for prefix in (RIN,MIN)]
            scope_key,digest=scope_versions.resolve(s3,B,SC,parts,True)
            scope_id=receipts.head(s3,B,scope_key)
            if receipts.fingerprint(parts+[scope_id])!=pins[t]:
                raise RuntimeError('Changed generation')
            if scope_key!=loaded:
                s3.download_file(B,scope_key,f'{W}/npis.parquet')
                if digest:
                    scope_versions.verify(f'{W}/npis.parquet',digest)
                loaded=scope_key
        inputs = sources(t)
        if pins is not None and receipts.fingerprint(inputs)!=pins[t]:
            raise RuntimeError('Changed generation')
    except ClientError as exc:
        if exc.response['Error']['Code'] not in ('NoSuchKey', '404', 'NotFound'):
            raise
        print('missing split input, no receipt written:', t, flush=True)
        continue
    if inputs[-1] != scope_id:
        raise RuntimeError('Provider list changed during split')
    status = receipts.read_marker(s3, B, f'{DONE}{t}.json', t, inputs)
    if status in ('current', 'legacy'):
        print('skip', status, t, flush=True)
        continue
    # A reviewed replay is bound to one exact input set. Schedulers do not set this.
    repair = E.get('SPLIT_REPAIR')
    if repair and (len(tables) != 1 or repair != receipts.fingerprint(inputs)):
        raise RuntimeError('Repair approval does not match this input set')
    if status == 'invalid' or (status != 'missing' and not repair):
        raise RuntimeError(f'Split requires review: {t} ({status})')
    t0 = time.time(); src = f'{W}/in.parquet'
    # Oct 24, 2026: the job list is fixed when a build starts; a table replaced since then (newer file, new name) used to
    # crash the machine on its first missing table, 3 times, so n5 (NY CA VA DC FL WI) split nothing and its build failed
    try: s3.download_file(B, f'{RIN}{t}.parquet', src)
    except Exception as e:
        if '404' in str(e) or 'Not Found' in str(e): print('gone (replaced since the job list was made):', t, flush=True); continue
        raise
    c = duckdb.connect()
    c.execute(f"set memory_limit='{E.get('MEM', '12GB')}'; set threads={E.get('THREADS', '8')}; set preserve_insertion_order=false; set temp_directory='{W}/tmp'; set enable_progress_bar=false")
    c.execute(f"create table g as select zip5, slug from read_csv('{GEO}', all_varchar=true)")
    if c.execute("select count(*) - count(distinct zip5) from g").fetchone()[0]: raise SystemExit('STOP: a ZIP is listed twice in tx_zip_metro.csv')
    c.execute(f"""create table m as select distinct n.npi, {METRO} metro
      from (select npi, left(zip5, 3) z, left(zip5, 5) z5{', upper(state) st' if ST else ''} from read_parquet('{W}/npis.parquet')) n left join g on g.zip5 = n.z5""")
    out = f'{W}/out'; shutil.rmtree(out, ignore_errors=True)
    c.execute(f"""copy (select r.*, m.metro from read_parquet('{src}') r join m using (npi)
      where m.metro <> 'dfw'
        and (billing_code_type ilike 'cpt%' or billing_code_type ilike 'hcpcs%' or billing_code_type ilike 'ms-drg%' or billing_code_type ilike 'drg%')
        and lower(negotiated_type) in ('negotiated','fee schedule','derived','percentage') and try_cast(negotiated_rate as double) >= 0)
      to '{out}' (format parquet, compression zstd, partition_by (metro), overwrite_or_ignore)""")
    n_in = c.execute(f"select sum(row_group_num_rows) from (select distinct row_group_id, row_group_num_rows from parquet_metadata('{src}'))").fetchone()[0]
    os.remove(src)
    s3.download_file(B, f'{MIN}{t}.parquet', f'{W}/mem.parquet')
    check_inputs(t, inputs)
    stats = dict(table=t, rows_in=n_in or 0, metros={}, receipt_version=2, inputs=inputs)
    for d in sorted(glob.glob(f'{out}/metro=*')):
        mt = d.rsplit('=', 1)[1]
        c.execute(f"copy (select * exclude (metro) from read_parquet('{d}/*.parquet')) to '{W}/one.parquet' (format parquet, compression zstd)")
        n = c.execute(f"select count(*) from read_parquet('{W}/one.parquet')").fetchone()[0]
        s3.upload_file(f'{W}/one.parquet', B, f'{OUTD}{mt}/rates/{t}.parquet')
        c.execute(f"copy (select x.* from read_parquet('{W}/mem.parquet') x join m using (npi) where m.metro = '{mt}') to '{W}/onem.parquet' (format parquet, compression zstd)")
        s3.upload_file(f'{W}/onem.parquet', B, f'{OUTD}{mt}/membership/{t}.parquet')
        stats['metros'][mt] = n
    c.close(); shutil.rmtree(out, ignore_errors=True)
    for f in ('one', 'onem', 'mem'):
        if os.path.exists(f'{W}/{f}.parquet'): os.remove(f'{W}/{f}.parquet')
    stats['minutes'] = round((time.time() - t0) / 60, 1)
    if REST and sum(stats['metros'].values()) != n_in: stats['note'] = 'rows out differ from rows in (a provider with ZIPs in two areas is in both)'
    check_inputs(t, inputs)
    s3.put_object(Bucket=B, Key=f'{DONE}{t}.json', Body=json.dumps(stats).encode())
    print(json.dumps(stats), flush=True)
print('ALL DONE', flush=True)
