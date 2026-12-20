"""Shared receipt policy for state, Texas and rest-of-Texas splits."""
import hashlib
import json

from botocore.exceptions import ClientError


def identity(key, obj):
    """Comparable across S3 ListObjectsV2, GetObject and HeadObject responses."""
    tag = obj.get('ETag')
    size = obj.get('Size', obj.get('ContentLength'))
    if not tag or type(size) is not int or size <= 0:
        raise ValueError(f'Cannot identify split object: {key}')
    # HEAD/GET dates have second precision, while LIST may include fractions.
    return [key, size, tag.strip('"'), int(obj['LastModified'].timestamp())]


def head(client, bucket, key):
    return identity(key, client.head_object(Bucket=bucket, Key=key))


def fingerprint(parts):
    return hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()


def classify(table, inputs, marker, body):
    """Legacy timestamps are a migration fallback only. Ties are ambiguous."""
    if not isinstance(body, dict) or body.get('table') != table:
        return 'invalid'
    counts = body.get('metros')
    if (type(body.get('rows_in')) is not int or body['rows_in'] < 0
            or not isinstance(counts, dict)
            or any(type(v) is not int or v < 0 for v in counts.values())):
        return 'invalid'
    if 'inputs' in body or 'receipt_version' in body:
        if body.get('receipt_version') != 2:
            return 'invalid'
        return 'current' if body.get('inputs') == inputs else 'changed'
    return 'legacy' if marker[-1] > max(x[-1] for x in inputs) else 'stale'


def read_marker(client, bucket, key, table, inputs, listed=None):
    try:
        result = client.get_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if listed is None and exc.response['Error']['Code'] in ('NoSuchKey', '404', 'NotFound'):
            return 'missing'
        raise
    marker = identity(key, result)
    if listed is not None and marker != listed:
        raise RuntimeError('Receipt changed during inspection: ' + key)
    try:
        body = json.loads(result['Body'].read())
    except (ValueError, UnicodeError):
        return 'invalid'
    return classify(table, inputs, marker, body)


def inventory(client, bucket, prefix, suffix):
    out = {}
    for page in client.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get('Contents', []):
            key = obj['Key']
            name = key[len(prefix):]
            if '/' not in name and name.endswith(suffix):
                out[name[:-len(suffix)]] = identity(key, obj)
    return out


def inspect(client, bucket, state, root, markers, scope, selected):
    """Return completed names and review reasons. Never turn a stale marker into a rental."""
    rates = inventory(client, bucket, root + 'rates/', '.parquet')
    rosters = inventory(client, bucket, root + 'membership/', '.parquet')
    receipts = inventory(client, bucket, markers, '.json')
    providers = head(client, bucket, scope)
    scopes = {scope: providers}
    pins = state.get("scope_pins", {})
    verified = state.setdefault('receipt_checks', {}).setdefault(markers, {})
    done, review, pending = set(), {}, []
    seen = state.setdefault('known_receipts', {}).setdefault(markers, [])
    known = set(seen) | receipts.keys()
    state['known_receipts'][markers] = sorted(known)
    if not rates and not root.endswith('/metro/rest/'):
        raise RuntimeError('No regional tables listed for ' + root)
    for table, rate in rates.items():
        if not selected(table):
            continue
        if table not in rosters:
            review[table] = 'missing membership'
            continue
        marker = receipts.get(table)
        if state.get("versioned_area"):
            import scope_versions
            try:
                parts = [rate,rosters[table]]
                # Reuse assignments only for identical listed generations within this build.
                cache=state.setdefault("scope_bindings",{})
                generation=fingerprint(parts)
                previous=cache.get(table)
                if marker and previous and previous[0]==generation:
                    sk=previous[1]
                else:
                    sk,_ = scope_versions.resolve(client,bucket,state["versioned_area"],parts,marker is not None)
                    cache[table]=[generation,sk]
                if sk not in scopes:
                    scopes[sk]=head(client,bucket,sk)
                providers=scopes[sk]
                pin=fingerprint(parts+[providers])
                if table in pins and pins[table]!=pin:
                    raise ValueError("Input changed after assignment")
                pins[table]=pin
                state["scope_pins"]=pins
            except (ClientError,ValueError) as exc:
                review[table]=str(exc) if isinstance(exc,ValueError) else "Missing provider version"
                continue
        if marker is None:
            if table in known:
                review[table] = 'receipt disappeared'
            continue
        inputs = [rate, rosters[table], providers]
        token = fingerprint([inputs, marker])
        if verified.get(table) == token:
            done.add(table)
            continue
        # Avoid a GET per old object when the listing already proves it obsolete.
        if marker[-1] < max(x[-1] for x in inputs):
            review[table] = 'older than input'
            continue
        pending.append((table, inputs, marker, token))
    # A known blocker already stops the whole selected scope. Avoid downloading
    # thousands of unrelated historical receipts while it awaits review.
    if review:
        return {t: v[1] for t, v in rates.items()}, done, review
    for table, inputs, marker, token in pending:
        reason = read_marker(client, bucket, marker[0], table, inputs, marker)
        if reason == 'legacy' and table in verified:
            # The legacy receipt has no input fingerprint. Once we have seen
            # a different signature, timestamps alone cannot clear the change.
            reason = 'legacy signature changed'
        if reason in ('current', 'legacy'):
            verified[table] = token
            done.add(table)
        else:
            review[table] = reason
    return {t: v[1] for t, v in rates.items()}, done, review


def hold(state, review, log):
    if not review:
        state.pop('split_review', None)
        return False
    state['split_review'] = review
    log('Split held before new launches or build advancement. Review input generations:',
        len(review), 'table(s). See split_review in state.json.')
    return True
