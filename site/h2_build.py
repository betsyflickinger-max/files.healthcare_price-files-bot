"""Step H2: per-code hospital files for the every-code Price Finder.

Same rules as 09_build_pricefinder_hosp.py (nothing averaged; every line keeps its hospital file + line number;
identical duplicate lines collapsed), but over every code and built in DuckDB.
Output:
  OUT/h/<code>.txt  gzip+base64 JSON {c:[[s,st,cash,gross,row,fee,d]], r:[[s,ins,prod,p,fee,pct,val,row,st,flat]], d:[desc], p:[plan]}
  OUT/hosp_index.json  {src, ins, cover, plans:[], desc:[], codes:{}}  (replaces D.hosp in the page embed)
usage: h2_build.py ROWS_GLOB MAPPING_CSV PAGE_HTML OUT_DIR
"""
import base64, csv, glob, gzip, json, os, re, sys, time
from collections import defaultdict
import duckdb

rows_glob, map_path, page_path, out = sys.argv[1:5]
os.makedirs(f'{out}/h', exist_ok=True)
# Oct 24, 2026: each hospital file's DuckDB spills to {out}/duck/<tag>; DuckDB creates only the last folder, so without
# {out}/duck a big file (Arizona) failed with 'Failed to create directory' and the state went live without hospitals
os.makedirs(f'{out}/duck', exist_ok=True)

# ---- existing page: keep the 79 current hospital files at the same index (quality ratings are keyed by it)
s = open(page_path).read()
i = s.find('id="data"'); D = json.loads(s[s.find('>', i) + 1:s.find('</script>', i)])
codes_ok = set(D['codes'])
src = [list(x) for x in D['hosp']['src']]
src_idx = {x[5]: k for k, x in enumerate(src)}

DB = f'{out}/h2.duckdb'
if os.path.exists(DB): os.remove(DB)
con = duckdb.connect(DB)
NP = int(os.environ.get('NP', '2'))
con.execute(f"SET memory_limit='{os.environ.get('MEM','5GB')}'; SET temp_directory='{out}/duck'; SET preserve_insertion_order=false; SET threads={os.cpu_count()}")
con.execute(f"CREATE VIEW raw AS SELECT * FROM read_parquet('{rows_glob}', union_by_name=true)")

# ---- new hospital files: same name/city/unit logic as 09
def city_of(addr):
    m = re.search(r",\s*([A-Za-z .'-]+?),?\s+(TX|Texas)\b", addr)
    return m.group(1).strip().title() if m else ""
meta = con.execute("""SELECT left(sha256,16), any_value(hospital_name), any_value(location_name), any_value(hospital_address),
    any_value(last_updated_on), any_value(source_url), any_value(raw_key) FROM raw GROUP BY 1""").fetchall()
present = {m[0] for m in meta}
for sha, hn, ln, ad, lu, url, rk in meta:
    if sha in src_idx:
        continue
    # same hospital, new file this month: take over its old slot (quality ratings are keyed by slot)
    old = next((k for k, x in enumerate(src) if x[5] not in present and x[5] in src_idx and (x[4] == (url or '') or x[0].lower() == (hn or '').strip().lower())), None)
    locs = [x.strip() for x in (ln or '').split('|') if x.strip()]
    addrs = [x.strip() for x in (ad or '').split('|') if x.strip()]
    name = (hn or '').strip() or (locs[0] if locs else '')
    k = next((j for j, l in enumerate(locs) if l.lower() == name.lower()), 0)
    city = city_of(addrs[k] if k < len(addrs) else (addrs[0] if addrs else ''))
    others = [l for l in locs if l.lower() != name.lower()]
    k_ = (rk or '').lower()
    unit = 'entry' if '.json' in k_ else 'line' if ('.csv' in k_ or 'standardcharges.zip' in k_) else 'row'
    entry = [name, city, ' · '.join(others), lu or '', url or '', sha, unit]
    if old is not None:
        del src_idx[src[old][5]]; src[old] = entry; src_idx[sha] = old
    else:
        src_idx[sha] = len(src); src.append(entry)
print('hospital files', len(src), '(new:', len(src) - len(D['hosp']['src']), ')', flush=True)
con.execute("CREATE TABLE srcmap(sha16 VARCHAR, s INTEGER)")
con.executemany("INSERT INTO srcmap VALUES (?,?)", [[k, v] for k, v in src_idx.items()])

# ---- payer classification (09 rules) on distinct payer/plan pairs
PROD_CODE = {"Com": 0, "Ex": 1, "MA": 2, "Mcd": 3}
mapping, by_payer = {}, defaultdict(lambda: defaultdict(int))
for m in csv.DictReader(open(map_path, encoding='utf-8-sig')):
    ins = m["grid_column"] if m["grid_column"] != "(not in grid)" else ""
    mapping[(m["payer_name"], m["plan_name"])] = (ins, PROD_CODE.get(m["product_line"], 4))
    if ins:
        by_payer[m["payer_name"]][ins] += 1
NAME_RULES = [(("aetna",), "Aetna"), (("humana",), "Humana"), (("cigna",), "Cigna"),
              (("unitedhealth", "united health", "uhc", "optum"), "UnitedHealthcare"),
              (("blue cross", "bluecross", "bcbs", "blue shield"), "BCBSTX"), (("molina",), "Molina"),
              (("ambetter", "superior health", "wellcare", "centene"), "Superior/Ambetter/Wellcare (Centene)"),
              (("oscar",), "Oscar"), (("wellpoint", "amerigroup"), "Wellpoint/Amerigroup"),
              (("baylor scott", "bsw"), "BSW Health Plan"), (("curative",), "Curative"),
              (("anthem",), "BCBSTX")]   # Anthem: blues.hospital_label names the area's Anthem plan
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import blues  # noqa: E402
AREA = os.environ.get('AREA', 'dfw')   # Oct 15, 2026: the page's state or Texas metro, so a "BCBS" payer gets that state's Blue plan


def classify(payer, plan):
    ins, prod = _classify(payer, plan)
    if ins == "BCBSTX" and blues.home(AREA) != "BCBSTX":   # outside Texas, Blue Cross is that state's own Blue plan
        ins = blues.hospital_label(payer, AREA) or ins
    return ins, prod


def _classify(payer, plan):
    if (payer, plan) in mapping:
        return mapping[(payer, plan)]
    if payer in by_payer:
        return max(by_payer[payer], key=by_payer[payer].get), 4
    p = payer.lower()
    for words, ins in NAME_RULES:
        if any(w in p for w in words):
            return (blues.hospital_label(payer, AREA) or ins) if ins == "BCBSTX" else ins, 4
    return "", 4

NUM = lambda c: f"try_cast(replace(replace(trim({c}),'$',''),',','') AS DOUBLE)"
pairs = con.execute("SELECT DISTINCT coalesce(payer_name,''), coalesce(plan_name,'') FROM raw WHERE trim(coalesce(payer_name,''))<>''").fetchall()
# Oct 30, 2026 (Betsy, Oct 29: out-of-network amounts are kept, labelled out-of-network, never treated as in-network):
# a hospital row whose payer or plan is labelled out-of-network gets product type 5. Every reader of these files that
# looks for a plan type (Medicare Advantage = 2, the procedure pages' insurer rates) leaves type 5 out of in-network figures;
# the procedure pages list them on their own. Same rule as the research comparison of hospital and insurer files.
OON_RE = re.compile(r'\bOON\b|out[\s-]*of[\s-]*network|\bnon[\s-]*par(ticipating)?\b', re.I)
cls = []
for pa, pl in pairs:
    ins, prod = classify(pa, pl)
    if OON_RE.search(f' {pa} {pl} '):
        prod = 5
    if not ins:
        ins = pa.strip()
    cls.append([pa, pl, ins, prod, f'{pa.strip()} · {pl.strip()}'.strip(' ·')])
con.execute("CREATE TABLE cls(payer VARCHAR, plan VARCHAR, ins VARCHAR, prod INTEGER, plabel VARCHAR)")
con.executemany("INSERT INTO cls VALUES (?,?,?,?,?)", cls)
print('payer/plan pairs', len(cls), flush=True)
CAPR, CAPC = int(os.environ.get('CAPR', '500')), int(os.environ.get('CAPC', '100'))
# reference tables to disk so every worker process can read them
os.makedirs(f'{out}/ref', exist_ok=True); os.makedirs(f'{out}/part', exist_ok=True)
con.execute("CREATE TABLE okc(code VARCHAR)")
con.executemany("INSERT INTO okc VALUES (?)", [[c] for c in codes_ok])
for t in ('okc', 'cls', 'srcmap'): con.execute(f"COPY {t} TO '{out}/ref/{t}.parquet' (FORMAT parquet)")
files = sorted(glob.glob(rows_glob), key=os.path.getsize, reverse=True)
con.close()

def one_file(path):
    """everything that only depends on one hospital file: dedupe, flat-rate flag, per-file caps"""
    tag = os.path.basename(path)[:-8]
    if os.path.exists(f'{out}/part/c_{tag}.parquet'): return tag
    c = duckdb.connect()
    c.execute(f"SET memory_limit='{os.environ.get('FMEM', '1500MB')}'; SET threads=1; SET temp_directory='{out}/duck/{tag}'; SET preserve_insertion_order=false")
    for t in ('okc', 'cls', 'srcmap'): c.execute(f"CREATE VIEW {t} AS SELECT * FROM '{out}/ref/{t}.parquet'")
    c.execute(f"CREATE VIEW raw AS SELECT * FROM read_parquet('{path}')")
    base = f"""SELECT m.s, upper(trim(r.code)) code,
      CASE WHEN lower(trim(coalesce(r.billing_class,'')))='professional' THEN 1 ELSE 0 END fee,
      CASE lower(trim(coalesce(r.setting,''))) WHEN 'outpatient' THEN 'o' WHEN 'inpatient' THEN 'i' WHEN 'both' THEN 'b' ELSE '' END st,
      coalesce(try_cast(r.source_row AS BIGINT),0) rw, r.* EXCLUDE (code)
      FROM raw r JOIN srcmap m ON left(r.sha256,16)=m.sha16 JOIN okc ON okc.code=upper(trim(r.code))"""
    # Nov 4, 2026 (code review A1/A5, Betsy OK'd): a line with a modifier (26 = doctor part only, TC = equipment part only,
    # ...) is part of a price, not the price, so it does not show as the hospital's cash price.
    # Nov 28, 2026 (Betsy: "treated the same as capitation"): insurer lines the Nov 4 rule removed outright now STAY, with a
    # marker, so the pages can label them, rank them last and keep them out of figures. Before this, a hospital that prices
    # a service as a percent of charges lost every insurer line for it (DFW colonoscopy: 893 comparable lines in the
    # October build, 32 in November; Texas Health Arlington Memorial 53 to 0). The marker rides in the row's last field,
    # which used to be 0/1 for "flat": 1 flat (same $ on 5+ codes), 2 dollar amount the hospital says is a percent of
    # charges, 4 per-day rate, 8 the hospital's estimate from a formula ("other" + algorithm), 16 line has a modifier
    # (part of the service), 32 hospital-stay (DRG) amount under $100 (a weight or placeholder typed as dollars).
    # Anything other than 0 means "not a plain price for this service"; readers that test the field as true/false
    # (cash comparisons, hospital profiles) therefore leave all of these out, as they already do for flat amounts.
    cols = {x[0] for x in c.execute("DESCRIBE raw").fetchall()}
    col = lambda n_: f"r.{n_}" if n_ in cols else "''"
    MODI = f"(CASE WHEN lower(trim(coalesce({col('modifiers')},''))) IN ('', 'n/a', 'na', 'none', 'null', '-', '0') THEN '' ELSE trim({col('modifiers')}) END)"   # placeholders aren't modifiers
    METH = f"lower(trim(coalesce({col('methodology')},'')))"
    ALG = f"trim(coalesce({col('negotiated_algorithm')},''))"
    c.execute(f"""CREATE TABLE cash AS SELECT s, code, st, cash, coalesce(gross,0) gross, min(rw) rw, fee, arg_min(dsc, rw) dsc FROM (
      SELECT s, code, fee, st, rw, {NUM('discounted_cash')} cash, {NUM('gross_charge')} gross, left(trim(coalesce(description,'')),90) dsc FROM ({base}) r
      WHERE {MODI} = '')
      WHERE cash>0 GROUP BY s, code, fee, st, cash, gross""")
    c.execute(f"""CREATE TABLE rates AS SELECT s, code, ins, prod, plabel, fee, pct, val, min(rw) rw, st, nk FROM (
      SELECT b.s, b.code, cl.ins, cl.prod, cl.plabel, b.fee, b.st, b.rw,
        CASE WHEN dol>0 THEN 0 ELSE 1 END pct, round(CASE WHEN dol>0 THEN dol ELSE pc END, 2) val,
        (CASE WHEN dol>0 AND meth LIKE '%percent%' THEN 2 ELSE 0 END)
        + (CASE WHEN dol>0 AND meth LIKE '%per diem%' THEN 4 ELSE 0 END)
        + (CASE WHEN dol>0 AND meth = 'other' AND alg <> '' THEN 8 ELSE 0 END)
        + (CASE WHEN modi <> '' THEN 16 ELSE 0 END)
        + (CASE WHEN dol>0 AND isdrg AND dol < 100 THEN 32 ELSE 0 END) nk
      FROM (SELECT s, code, fee, st, rw, payer_name, plan_name, {NUM('negotiated_dollar')} dol, {NUM('negotiated_percentage')} pc,
                   {METH} meth, {ALG} alg, {MODI} modi, regexp_full_match(code, '[0-9]{{1,3}}') isdrg FROM ({base}) r
            WHERE trim(coalesce(payer_name,''))<>'') b
      JOIN cls cl ON cl.payer=coalesce(b.payer_name,'') AND cl.plan=coalesce(b.plan_name,'')
      WHERE dol>0 OR (coalesce(dol,0)<=0 AND pc>0))
      GROUP BY s, code, ins, prod, plabel, fee, st, pct, val, nk""")
    # flat case rate: identical dollar amount, same file + insurer + plan + fee type, on 5+ codes (plain lines only, as before)
    c.execute("""CREATE TABLE flat AS SELECT s, ins, plabel, fee, val FROM rates WHERE pct=0 AND nk=0
      GROUP BY s, ins, plabel, fee, val HAVING count(DISTINCT code)>=5""")
    # lines ranked within hospital file + code (plain lines first, lowest first) so a file listing thousands of lines for one code is capped
    c.execute(f"""COPY (SELECT r.code, r.s, r.ins, r.prod, r.plabel, r.fee, r.pct, r.val, r.rw, r.st,
      r.nk + CASE WHEN f.s IS NULL THEN 0 ELSE 1 END fl,
      row_number() OVER (PARTITION BY r.code ORDER BY (r.nk > 0), r.pct, r.val, r.rw) k,   -- marked lines last, so the cap never pushes out a plain price
      count(*) OVER (PARTITION BY r.code) n FROM rates r
      LEFT JOIN flat f ON f.s=r.s AND f.ins=r.ins AND f.plabel=r.plabel AND f.fee=r.fee AND f.val=r.val AND r.pct=0 AND r.nk=0)
      TO '{out}/part/r_{tag}.parquet' (FORMAT parquet)""")
    c.execute(f"""COPY (SELECT *, row_number() OVER (PARTITION BY code ORDER BY cash, rw) k, count(*) OVER (PARTITION BY code) n FROM cash)
      TO '{out}/part/c_{tag}.parquet' (FORMAT parquet)""")
    c.close()
    return tag

from multiprocessing import Pool
with Pool(NP, maxtasksperchild=4) as P:
    for k_, t_ in enumerate(P.imap_unordered(one_file, files), 1):
        print(f'file {k_}/{len(files)} {t_}', time.strftime('%H:%M:%S'), flush=True)
c0 = duckdb.connect()
c0.execute(f"CREATE VIEW rates AS SELECT * FROM read_parquet('{out}/part/r_*.parquet')")
ins_l = [x[0] for x in c0.execute("SELECT ins FROM rates GROUP BY ins ORDER BY count(*) DESC").fetchall()]
# Nov 28, 2026: INS_KEEP = an existing hosp_index.json. Its insurer list keeps its order and numbers and new names are added
# after it, so per-code files written by this run still read correctly against a page built with that index
# (site/dfw_hosp_only.py: DFW's hospital-only rebuild into the folder the live page already reads).
if os.environ.get('INS_KEEP'):
    _old = json.load(open(os.environ['INS_KEEP'])).get('ins') or []
    ins_l = _old + [x for x in ins_l if x not in set(_old)]
ins_i = {v: k for k, v in enumerate(ins_l)}
cover = {str(ins_i[a]): n for a, n in c0.execute("SELECT ins, count(DISTINCT s) FROM rates GROUP BY ins").fetchall()}
print('payer lines', c0.execute("SELECT count(*) FROM rates").fetchone()[0], '| cash lines',
      c0.execute(f"SELECT count(*) FROM read_parquet('{out}/part/c_*.parquet')").fetchone()[0], flush=True)
c0.close()
json.dump({'src': src, 'ins': ins_l, 'cover': cover, 'plans': [], 'desc': [], 'codes': {}},
          open(f'{out}/hosp_index.json', 'w'), separators=(',', ':'))

def part(k):
    import boto3
    from concurrent.futures import ThreadPoolExecutor
    c2 = duckdb.connect()
    c2.execute(f"SET threads=1; SET memory_limit='{os.environ.get('FMEM', '1500MB')}'; SET temp_directory='{out}/duck/p{k}'")
    c2.execute(f"CREATE VIEW rout AS SELECT * FROM read_parquet('{out}/part/r_*.parquet'); CREATE VIEW cout AS SELECT * FROM read_parquet('{out}/part/c_*.parquet')")
    E = os.environ
    s3 = boto3.client('s3', endpoint_url=(os.environ.get("STORAGE_ENDPOINT") or f"https://{E['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"), aws_access_key_id=E['R2_ACCESS_KEY_ID'],
                      aws_secret_access_key=E['R2_SECRET_ACCESS_KEY'], region_name=(os.environ.get('STORAGE_REGION') or 'auto')) if E.get('UPLOAD') else None
    pool = ThreadPoolExecutor(8)
    futs = []   # Nov 9, 2026: every upload is checked; failures used to vanish, leaving older per-code files in place
    cash_by, xc = defaultdict(list), defaultdict(dict)
    for row in c2.execute(f"SELECT code, s, st, cash, gross, rw, fee, dsc, k, n FROM cout WHERE hash(code)%{NP}={k} ORDER BY code, cash").fetchall():
        if row[8] <= CAPC: cash_by[row[0]].append(row[1:8])
        elif row[8] == CAPC + 1: xc[row[0]][str(row[1])] = row[9] - CAPC
    def write(code, c, r, xr):
        d, di, p, pi = [], {}, [], {}
        def ix(lst, dd, v):
            if v not in dd: dd[v] = len(lst); lst.append(v)
            return dd[v]
        C = [[s_, st, cash, gross, rw, fee, ix(d, di, dsc)] for s_, st, cash, gross, rw, fee, dsc in c]
        R = [[s_, ins_i[ins], prod, ix(p, pi, pl), fee, pct, (int(val) if val == int(val) else val), rw, st, fl]
             for s_, ins, prod, pl, fee, pct, val, rw, st, fl in r]
        o = {'c': C, 'r': R, 'd': d, 'p': p}
        if xr or xc.get(code): o['x'] = {'r': xr, 'c': xc.get(code, {})}
        b = base64.b64encode(gzip.compress(json.dumps(o, separators=(',', ':')).encode(), 9))
        open(f'{out}/h/{code}.txt', 'wb').write(b)
        if s3: futs.append(pool.submit(s3.put_object, Bucket=E.get('R2_BUCKET', '').strip() or 'upfrontdfwdata', Key=E['HKEY'] + code + '.txt', Body=b, ContentType='text/plain'))
    cur = c2.execute(f"""SELECT code, s, ins, prod, plabel, fee, pct, val, rw, st, fl, k, n FROM rout WHERE hash(code)%{NP}={k}
      AND k<={CAPR + 1} ORDER BY code, s, k""")
    n, prev, buf, xr = 0, None, [], {}
    while True:
        batch = cur.fetchmany(100000)
        for row in batch:
            if row[0] != prev and prev is not None:
                write(prev, cash_by.pop(prev, []), buf, xr); n += 1; buf, xr = [], {}
            prev = row[0]
            if row[11] <= CAPR: buf.append(row[1:11])
            else: xr[str(row[1])] = row[12] - CAPR
        if not batch:
            break
    if prev is not None:
        write(prev, cash_by.pop(prev, []), buf, xr); n += 1
    for code, c in list(cash_by.items()):
        write(code, c, [], {}); n += 1
    pool.shutdown(wait=True)
    bad = [f.exception() for f in futs if f.exception()]
    if bad:
        raise RuntimeError(f'{len(bad)} of {len(futs)} per-code uploads failed, first: {bad[0]!r}')
    return n

from multiprocessing import Pool
with Pool(NP) as P:
    ns = P.map(part, range(NP))
print('code files', sum(ns), 'insurer names', len(ins_l), flush=True)
