"""Opt-in, bounded procedure checkpoints. Never publish a partial pass."""
import gzip
import hashlib
import json
import os
import re
import time
import tempfile
from pathlib import Path


class Pending(Exception):
    """The runner should exit cleanly without any publication steps."""


def missing(err):
    return getattr(err, 'response', {}).get('Error', {}).get('Code') in ('404','NoSuchKey','NotFound')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(obj):
    return json.dumps(obj, separators=(',', ':'), allow_nan=False).encode()


class Batch:
    """One immutable input edition per operator-selected namespace."""
    def __init__(self, client, bucket, edition, identity, clock=time.monotonic):
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,64}', edition):
            raise ValueError('Invalid checkpoint edition')
        self.client, self.bucket = client, bucket
        self.root = 'private/procedure-batches/' + edition + '/'
        self.identity = digest(encode(identity))
        self.clock, self.deadline = clock, clock() + 185*60
        self.count = self.total = 0
        self.max_areas = 24
        self.max_bytes = 1_000_000_000
        self.paths = {}
        self.spool = tempfile.TemporaryDirectory(prefix='procedure-csv-')
        self.bound = False
        self.mode = 'legacy'
        self.snapshot = None

    def configure(self, mode, snapshot):
        if mode not in ('stage', 'render') or self.bound:
            raise ValueError('Invalid batch mode')
        self.mode, self.snapshot = mode, snapshot

    def already_saved(self, slug):
        return slug in self.existing

    def _present(self, slug):
        # Workers only need the inventory. The separate renderer downloads
        # and validates every checkpoint before any release is possible.
        if self.mode != 'stage':
            return False
        if not self.bound or slug not in self.plan:
            raise ValueError('Unplanned area')
        try:
            info = self.client.head_object(Bucket=self.bucket, Key=self.root+slug+'.json.gz')
        except Exception as err:
            if missing(err):
                return False
            raise
        if not re.fullmatch('[0-9a-f]{64}', info['Metadata']['sha256']):
            raise ValueError('Invalid checkpoint metadata')
        self._account(info['ContentLength'])
        return True

    def _get(self, key):
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self.root+key)
        except Exception as err:
            if missing(err):
                return None
            raise

    def _put(self, key, raw):
        self.client.put_object(Bucket=self.bucket,Key=self.root+key,Body=raw,
                               Metadata={'sha256':digest(raw)})

    def bind(self, plan):
        if (not plan or len(set(plan))!=len(plan)
                or any(not re.fullmatch('[a-z0-9-]+', slug) for slug in plan)):
            raise ValueError('Empty or duplicate area plan')
        signature = encode([self.identity,plan])
        old = self._get('plan.json')
        if old is None:
            self._put('plan.json',signature)
        elif old['Body'].read()!=signature:
            raise ValueError('Checkpoint inputs changed. Review before starting another edition.')
        self.plan = set(plan)
        self.bound = True
        self.existing = {slug for slug in plan if self._present(slug)} if self.mode == 'stage' else set()

    def _account(self, size):
        self.total += size
        if self.total > self.max_bytes or size > 128_000_000:
            raise ValueError('Checkpoint storage limit exceeded')

    def restore(self, slug, codes):
        if not self.bound or slug not in self.plan or not re.fullmatch('[a-z0-9-]+',slug):
            raise ValueError('Unexpected area')
        if self.clock() >= self.deadline or self.count >= self.max_areas:
            raise Pending()
        if self.mode == 'stage':
            return None
        key = slug+'.json.gz'
        obj = self._get(key)
        if obj is None:
            if self.mode == 'render':
                raise ValueError('Missing checkpoint. Resume staging first.')
            return None
        self._account(obj['ContentLength'])
        raw = obj['Body'].read()
        if len(raw)!=obj['ContentLength'] or digest(raw)!=obj['Metadata']['sha256']:
            raise ValueError('Damaged checkpoint')
        version,area,items = json.loads(gzip.decompress(raw))
        self.validate(slug,codes,items)
        if (version,area)!=(self.identity,slug):
            raise ValueError('Foreign checkpoint')
        self.paths[slug] = digest(raw)
        return items

    @staticmethod
    def validate(slug,codes,items):
        if set(items)!=set(codes) or any(not isinstance(v,dict) or v.get('code')!=k
                                        or 'csv' not in v for k,v in items.items()):
            raise ValueError('Incomplete area '+slug)

    def save(self,slug,codes,items):
        if not self.bound or slug not in self.plan or slug in self.paths or slug in self.existing:
            raise ValueError('Unexpected checkpoint write')
        if self.snapshot:
            self.snapshot.check()
        if self.mode == 'render':
            raise ValueError('Renderer cannot write checkpoints')
        self.validate(slug,codes,items)
        raw = gzip.compress(encode([self.identity,slug,items]), compresslevel=2,mtime=0)
        self._account(len(raw))
        self._put(slug+'.json.gz',raw)
        self.paths[slug] = digest(raw)
        self.count += 1

    def park(self,slug,items):
        # CSV rows dominate decoded memory. Keep only one area's exports live.
        exports = {code:summary.pop('csv') for code,summary in items.items()}
        path = Path(self.spool.name)/(slug+'.gz')
        path.write_bytes(gzip.compress(encode(exports),compresslevel=1,mtime=0))

    def exports(self,slug):
        path = Path(self.spool.name)/(slug+'.gz')
        return json.loads(gzip.decompress(path.read_bytes()))

    def complete(self):
        # Always use a fresh runner for final rendering, even after the last batch.
        if self.count or self.mode == 'stage':
            raise Pending()
        if not self.bound or set(self.paths)!=self.plan:
            raise ValueError('Incomplete release')


def identity(here,etag,day):
    # An edition must also pin the upstream immutable partition set. Never key
    # it on a changing reports-only git commit or an individual runner ID.
    files = ('procedure_pages.py','procedure_batches.py','procedure_exports.py',
             'procedure_snapshot.py','procedure_disk.py','home_bits.py','regions.py','dfw_metro.json','procedure_release.py','hospital_display.py',
             'state_scopes.json','proof.py','visuals.py','codes89.csv','procedure_slugs.csv','more_pages.py')
    return [etag,day.isoformat(),os.environ.get('PROCEDURE_SOURCE_SHA',''),os.environ.get('PROCEDURE_EXPORT_GUARD','0'),
            [digest((Path(here)/name).read_bytes()) for name in files]]
