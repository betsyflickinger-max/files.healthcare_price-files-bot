from pathlib import Path
import gzip,ast,sys,json,re,hashlib,tempfile,duckdb,unittest
here=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(here/'site'))
import merge_build as merge
tree=ast.parse((here/'site/every_code.py').read_text())
exec(compile(ast.Module(body=[f for f in tree.body if isinstance(f,ast.FunctionDef)],type_ignores=[]),'isolated','exec'))
STRICT_SELECTION=True
lidx={'known':0}
class Checks(unittest.TestCase):
 def setUp(self):
  self.c=duckdb.connect(config={'threads':1,'memory_limit':'200MB'})
  self.c.execute("create table rates(code varchar,nt varchar,modi varchar,v double)")
 def tearDown(self):self.c.close()
 def filtered(self,*rates):
  self.c.executemany("insert into rates values ('test',?,?,?)",rates)
  src,stats=select_current(self.c,'rates','2026-12-07')
  return self.c.execute('select v from '+src+' order by v').fetchall()
 def test_dates(self):
  self.assertEqual(self.filtered(('fee schedule|exp:2026-12-06','',1),('negotiated|exp:2026-12-07','',2),('negotiated|exp:2026-12-08','',3),('negotiated','',4)),[(2.,),(3.,),(4.,)])
 def test_modified_only(self):self.assertEqual(self.filtered(('negotiated','26',5),('fee schedule','TC',20)),[])
 def test_expired_only(self):self.assertEqual(self.filtered(('negotiated|exp:2026-01-01','',10),('fee schedule|exp:2026-01-01','53',2)),[])
 def test_current_full(self):self.assertEqual(self.filtered(('negotiated','',50),('negotiated','53',1)),[(50.,)])
 def test_bad_date(self):self.assertRaises(ValueError,self.filtered,('negotiated|exp:2026-02-30','',50))
 def test_malformed(self):self.assertRaises(ValueError,self.filtered,('negotiated|exp:invalid','',50))
 def test_blank_mode(self):self.assertFalse(selection_config({}))
 def test_no_downgrade(self):self.assertRaises(ValueError,selection_config,{'WK':'work/selection-v2/test/'})
 def test_missing_pin(self):self.assertRaises(ValueError,selection_config,dict(PRICE_SELECTION='v2',SELECTION_RUN='2'*32,FIELDRULES='2026-12-07',RATES='x'))
 def test_unknown_label(self):
  self.assertRaises(ValueError,selection_label,'missing')
  self.assertEqual(selection_label('known'),0)
  self.assertEqual(selection_label(''),-1)
 def test_history(self):
  self.assertRaises(ValueError,merge.encode,{'history':{}})
  self.assertRaises(ValueError,merge.merge_doc,{},dict(history={}),{})
 def test_reviewed_expired(self):
  c=self.c
  c.execute("""create table trial as select '1' code,'n' npi,'i' ins,'net' net,0 fee,0 t,1.5 v,'t' tin,'26' modi,'' st,'negotiated|exp:2026-12-06' nt,'2026-12-01' dt,'url' url""")
  gid,rid=c.execute("""select sha256(to_json([code,npi,ins,net,fee::varchar,t::varchar])),sha256(to_json([v::varchar,tin,modi,st,nt,dt,url])) from trial""").fetchone()
  view=apply_review(c,'trial',dict(codes=['1'],rows=[[gid,hashlib.sha256(rid.encode()).hexdigest(),rid]]),'2026-12-07')
  self.assertRaises(ValueError,select_current,c,view,'2026-12-07',True)
class Selection(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory()
  self.c=c=duckdb.connect(config={'temp_directory':self.tmp.name,'threads':1})
  c.execute("""create table rates as select 'C' code,'N' npi,'I' ins,'L' net,0 fee,0 t,v,'T' tin,'' modi,'office' st,'negotiated' nt,dt,'source'||dt url
    from (values (11,'2026-10-01'),(12,'2026-12-01')) r(v,dt)""")
  self.gid,self.old,self.new=c.execute("""select sha256(to_json([code,npi,ins,net,fee::varchar,t::varchar])),
   min(sha256(to_json([v::varchar,tin,modi,st,nt,dt,url]))) filter(where v=11),
   min(sha256(to_json([v::varchar,tin,modi,st,nt,dt,url]))) filter(where v=12) from rates group by 1""").fetchone()
  self.sig=hashlib.sha256(','.join(sorted([self.old,self.new])).encode()).hexdigest()
 def tearDown(self):
  self.c.close();self.tmp.cleanup()
 def result(self,winner):
  view=apply_review(self.c,'rates',dict(codes=['C'],rows=[[self.gid,self.sig,winner]]),'2026-12-07')
  return self.c.execute(f'select v from {view} order by v').fetchall()
 def test_scope(self):
  self.c.execute("insert into rates select * replace ('X' as code) from rates")
  self.c.execute("insert into rates select * replace ('Y' as npi) from rates where code='C'")
  self.assertEqual(self.result(self.new),[(11,),(11,),(12,),(12,),(12,)])
 def test_disabled(self):
  self.assertIsNone(review_config({}));self.assertEqual(apply_review(self.c,'rates',None,''),'rates')
 def test_withheld(self):self.assertEqual(self.result(None),[])
 def test_no_stale(self):self.assertRaises(ValueError,self.result,self.old)
 def test_changed_terms(self):
  self.c.execute("update rates set st='inpatient' where v=12")
  self.assertRaises(ValueError,self.result,self.new)
 def test_missing(self):
  self.c.execute("delete from rates where v=12")
  self.assertRaises(ValueError,self.result,self.new)
 def test_no_live(self):
  self.assertRaises(ValueError,review_config,{'PRICE_REVIEW_SHA256':'a'*64,'TOUT':'site/live/'})
 def test_history_resume(self):
  self.result(None)
  data=review_history(self.c,'2026-12-07')
  plan={'cut':'2026-12-07','buckets':{'0':dict(codes=['C'],rows=[[self.gid,self.sig,None]])}}
  files={'selection/0.json':json.dumps(dict(history=hashlib.sha256(data).hexdigest(),review='pin')),
         'history/0.json.gz':data}
  self.assertEqual(set(verify_history(files.__getitem__,plan,'pin')),{'0'})
  self.assertRaises(ValueError,verify_history,files.__getitem__,plan,'different')
  files['history/0.json.gz']=data[:-1]
  self.assertRaises(ValueError,verify_history,files.__getitem__,plan,'pin')
  del files['history/0.json.gz']
  self.assertRaises(KeyError,verify_history,files.__getitem__,plan,'pin')

class Release(unittest.TestCase):
 def test_review_sections(self):
  import city_page as city
  html=(city.TAG+'{}</script>const reviewedFiles = {}const store = {'
        'function historicalRates(foo) { return 1 }function hospBoard()')
  self.assertEqual(city.pricing_digest(html),city.pricing_digest('branding'+html))
  self.assertNotEqual(city.pricing_digest(html),city.pricing_digest(html.replace('return 1','return 0')))
  self.assertRaises(SystemExit,city.pricing_digest,html+html)
  self.assertRaises(SystemExit,city.pricing_digest,html.replace('reviewedFiles','other'))
 def test_missing_and_changed_history(self):
  import city_page as city
  with tempfile.TemporaryDirectory() as tmp:
   review={'files':{'prices':hashlib.sha256(b'good').hexdigest()}}
   for value in (None,b'bad'):
    if value:Path(tmp,'prices').write_bytes(value)
    with self.assertRaisesRegex(SystemExit,'held by the audit gate'):
     city.reviewed_page(review,tmp,'example')
 def test_source_change(self):
  import city_page as city
  with self.assertRaisesRegex(SystemExit,'source edition changed'):
   city.check_review_input(dict(prefix='before',hospital='h'),'new','h','unused')

if __name__=='__main__':unittest.main()
