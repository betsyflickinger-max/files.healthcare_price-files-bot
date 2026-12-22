"""Private source allowlist for a reviewed nationwide checkpoint edition."""
import hashlib
import io
import json
import re
import threading

from procedure_batches import digest


class Missing(Exception):
    response = {'Error': {'Code': 'NoSuchKey'}}


class Snapshot:
    """Each entry is a SHA256, an explicit absence or a reviewed replacement."""
    def __init__(self, client, bucket, edition, expected, archive_etag, day):
        if not re.fullmatch('[A-Za-z0-9_-]{8,64}', edition) or not re.fullmatch('[0-9a-f]{64}', expected):
            raise ValueError('Invalid edition or manifest digest')
        obj = client.get_object(Bucket=bucket, Key=f'private/procedure-inputs/{edition}.json')
        if obj['ContentLength'] > 16_000_000:
            raise ValueError('Oversized manifest')
        raw = obj['Body'].read()
        if digest(raw) != expected:
            raise ValueError('Unexpected manifest')
        doc = json.loads(raw)
        if (doc['edition'], doc['archive'], doc['day']) != (edition, archive_etag, day.isoformat()):
            raise ValueError('Edition, release or reporting date changed')
        self.sources = doc['sources']
        if not isinstance(self.sources, dict) or not self.sources:
            raise ValueError('Empty inventory')
        self.client, self.bucket = client, bucket
        self.failed = threading.Event()

    def get_object(self, *, Bucket, Key):
        # Some legacy optional lookups catch all exceptions. Latch failures
        # so they cannot turn into durable empty results.
        try:
            if Bucket != self.bucket or Key not in self.sources:
                raise ValueError('Unreviewed source')
            entry = self.sources[Key]
            if entry is None:
                raise Missing()
            target = entry.get('key', Key)
            data = self.client.get_object(Bucket=Bucket, Key=target)['Body'].read()
            if hashlib.sha256(data).hexdigest() != entry['sha256']:
                raise ValueError('Source digest changed')
            return {'Body': io.BytesIO(data)}
        except Missing:
            raise
        except Exception:
            self.failed.set()
            raise

    def check(self):
        if self.failed.is_set():
            raise ValueError('Source read failed or drifted')
