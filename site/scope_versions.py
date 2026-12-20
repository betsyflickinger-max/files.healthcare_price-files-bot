"""Read-only resolution of input generations. No automatic repair or fallback."""
import hashlib
import re
import split_receipts as receipts

def key(area,digest):
    if not re.fullmatch('[a-z0-9]+',area) or not re.fullmatch('[0-9a-f]{64}',digest):
        raise ValueError('Invalid pinned provider list')
    return f'data/scope/versions/{area}/{digest}.parquet'

def verify(path,digest):
    h=hashlib.sha256()
    with open(path,'rb') as source:
        for chunk in iter(lambda:source.read(1<<20),b''):
            h.update(chunk)
    if h.hexdigest()!=digest:
        raise ValueError('Provider list checksum mismatch')

def resolve(client,bucket,area,parts,legacy_ok):
    bindings=[]
    for part in parts:
        obj=client.head_object(Bucket=bucket,Key=part[0])
        if receipts.identity(part[0],obj)!=part:
            raise ValueError('Table changed during assignment')
        meta=obj.get('Metadata',{})
        bindings.append((meta.get('scope-sha256'),meta.get('collection-id')))
    if bindings[0]!=bindings[1]:
        raise ValueError('Rate and roster generations differ')
    digest,collection=bindings[0]
    if digest is None and collection is None and legacy_ok:
        return f'data/scope/{area}_npis_all.parquet',None
    if not digest or not collection:
        raise ValueError('No assignment for pending table')
    return key(area,digest),digest


def pack(tables, pins):
    """Preserve table order and full 32-byte digests inside a shell-safe value."""
    import base64, json, zlib
    if len(set(tables)) != len(tables):
        raise ValueError("Duplicate assignment")
    names = zlib.compress(json.dumps(tables, separators=(',', ':')).encode())
    values = bytearray()
    for table in tables:
        if not table or not re.fullmatch('[0-9a-f]{64}', pins[table]):
            raise ValueError("Invalid assignment")
        values.extend(bytes.fromhex(pins[table]))
    return base64.b64encode(names).decode() + '.' + base64.b64encode(values).decode()


def unpack(encoded):
    import base64, json, zlib
    names, values = encoded.split('.')
    tables = json.loads(zlib.decompress(base64.b64decode(names, validate=True)))
    raw = base64.b64decode(values, validate=True)
    if not isinstance(tables, list) or any(not isinstance(t,str) or not t for t in tables):
        raise ValueError("Invalid table list")
    if len(raw) != 32 * len(tables) or len(set(tables)) != len(tables):
        raise ValueError("Invalid assignment count")
    return tables, {t: raw[i*32:i*32+32].hex() for i,t in enumerate(tables)}
