"""Keep full details on disk, load one market for rendering, stream final state."""
import json,gzip,io,time
from pathlib import Path
import shutil
import procedure_batches as pb

INDEX='lo hi lines providers kind drg code common name type high_counts high_ex'.split()

class DiskBatch(pb.Batch):
    limit=6_000_000_000
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.files={}
        self.used=0

    def restore(self,slug,codes):
        if not self.bound or slug not in self.plan or not pb.re.fullmatch('[a-z0-9-]+',slug):
            raise ValueError('Unexpected area')
        if self.clock()>=self.deadline or self.count>=self.max_areas:
            raise pb.Pending()
        obj=self._get(slug+'.json.gz')
        if obj is None:
            raise ValueError('Incomplete checkpoints. Resume staging first.')
        size=obj['ContentLength']
        self._account(size)
        raw=obj['Body'].read(size+1)
        if len(raw)!=size or pb.digest(raw)!=obj['Metadata']['sha256']:
            raise ValueError('Damaged checkpoint')
        self.write_raw(slug+'.input',raw)
        self.paths[slug]=pb.digest(raw)
        # Only the existence of (market, code) is used until rendering.
        return dict.fromkeys(codes)

    def write_raw(self,key,raw):
        if self.used+len(raw)>self.limit:
            raise ValueError('local spool budget')
        path=Path(self.spool.name)/key
        with path.open('xb') as f:
            f.write(raw)
        self.files[key]=pb.digest(raw)
        self.used+=len(raw)

    def read(self,key):
        raw=(Path(self.spool.name)/key).read_bytes()
        if pb.digest(raw)!=self.files[key]:
            raise ValueError('local spool changed')
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            decoded=stream.read(256_000_001)
        if len(decoded)>256_000_000:
            raise ValueError('decoded area limit')
        return json.loads(decoded)

    def park(self,slug,items):
        if slug+'.input' not in self.files:
            raise ValueError('missing local input')

    def load_area(self,slug,summaries):
        identity,area,full=self.read(slug+'.input')
        if identity!=self.identity or slug!=area:
            raise ValueError('foreign checkpoint')
        self.validate(slug,[c for a,c in summaries if a==slug],full)
        for c,v in full.items():
            summaries[slug,c]=v

    def finish_area(self,slug,summaries,codes):
        full={}
        for c in codes:
            v=summaries[slug,c]
            v.pop('csv',None)
            full[c]=v
            summaries[slug,c]={k:v[k] for k in INDEX if k in v}
        self.write_raw(slug+'.state',gzip.compress(pb.encode(full),compresslevel=1,mtime=0))

    def stream(self,path,info,areas):
        self.complete()
        self.snapshot.check()
        if set(areas)!=self.plan or len(areas)!=len(self.plan):
            raise ValueError('incomplete state')
        target=Path(path)
        tmp=Path(self.spool.name)/'pending.json'
        with tmp.open('xb') as f:
            def emit(raw):
                if self.used+2*(f.tell()+len(raw))>self.limit:
                    raise ValueError('local state budget')
                f.write(raw)
            emit(pb.encode(info)[:-1]+b',"summaries":{')
            sep=b''
            for slug in areas:
                for c,v in self.read(slug+'.state').items():
                    emit(sep+pb.encode(slug+'|'+c)+b':'+pb.encode(v))
                    sep=b','
            emit(b'}}')
        if tmp.stat().st_size+self.used>self.limit:
            raise ValueError('local state budget')
        with tmp.open('rb') as src,target.open('xb') as dst:
            shutil.copyfileobj(src,dst,1024*1024)
