"""Private, observational publishing evidence. No price decisions or job dispatch."""
import datetime
import hashlib
import json
import uuid
from pathlib import Path

DIGEST = '5c3ce02c990d832f47734f1caf4fd4ef06d66b1a5938d10c69360354b338a38b'
KEY = 'reference/publisher/' + DIGEST + '/watch.json'


def stage(client, bucket, slug, source, folder, index, critical):
    payload = client.get_object(Bucket=bucket, Key=KEY)['Body'].read()
    if hashlib.sha256(payload).hexdigest() != DIGEST:
        raise ValueError('Watch list digest mismatch')
    watched = json.loads(payload).get(slug, {})
    if not watched:
        return
    ids = set(map(str, index))
    aligned = bool(ids) and len(ids) == len(index) and all(
        len(n) == 10 and n.isdecimal() for n in ids)
    rows = []
    for npi, (state, baseline, reason) in watched.items():
        observation = ('unknown' if not aligned else
                       'indexed' if npi in ids else 'absent from index')
        rows.append([state, npi, baseline, reason, observation])
    event = dict(version=1, area=slug, source=source, reference=DIGEST,
                 critical=critical, evidence='provider index only', rows=rows)
    path = Path(folder)
    path.mkdir(parents=True, exist_ok=True)
    (path / 'ledger.pending').write_text(json.dumps(event), encoding='utf-8')


def published(client, bucket, folder, slug):
    path = Path(folder) / 'ledger.pending'
    if not path.exists():
        return
    event = json.loads(path.read_text(encoding='utf-8'))
    now = datetime.datetime.now(datetime.timezone.utc)
    event['recorded'] = now.isoformat()
    key = f'audit/publication-ledger/v1/{slug}/{now:%Y%m%dT%H%M%S}-{uuid.uuid4().hex}.json'
    client.put_object(Bucket=bucket, Key=key, Body=json.dumps(event).encode(),
                      ContentType='application/json')
