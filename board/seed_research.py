"""Seed the private Control Center without replacing any existing research build."""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

KEY = 'control/data/research_index.json'
DIGEST = 'c484f7f2d899434dd05f30ab40fb15381a559aa67bd71a40921e5e4cae610754'


def required(key):
    value = os.environ[key].strip()
    if not value:
        raise ValueError('Missing storage configuration')
    return value


def destinations():
    site = 'https://' + required('R2_ACCOUNT_ID') + '.r2.cloudflarestorage.com'
    endpoint = os.environ.get('STORAGE_ENDPOINT', '').strip()
    targets = [('R2_', endpoint or site, os.environ.get('STORAGE_REGION') or 'auto')]
    if endpoint:
        targets.append(('SITE_R2_', site, 'auto'))
    return [(boto3.client('s3', endpoint_url=url, region_name=region,
                           aws_access_key_id=required(prefix + 'ACCESS_KEY_ID'),
                           aws_secret_access_key=required(prefix + 'SECRET_ACCESS_KEY')),
             required(prefix + 'BUCKET')) for prefix, url, region in targets]


def read(client, bucket):
    try:
        result = client.get_object(Bucket=bucket, Key=KEY)
    except ClientError as exc:
        if exc.response['Error']['Code'] in ('NoSuchKey', 'NotFound', '404'):
            return None
        raise
    with result['Body'] as stream:
        return stream.read(65537)


def seed(data, targets):
    if hashlib.sha256(data).hexdigest() != DIGEST or not json.loads(data).get('tiles'):
        raise ValueError('Unexpected research snapshot')
    missing = []
    for client, bucket in targets:
        previous = read(client, bucket)
        if previous is None:
            missing.append((client, bucket))
        elif previous != data:
            print('Different research index present. No changes made.')
            return
    for client, bucket in missing:
        options = {'IfNoneMatch': '*'}
        # Same single-writer B2 path as insurers/repair_dec_c2.py. Board runs
        # are serialized, and this is the sole producer of the initial snapshot.
        if client.meta.endpoint_url.rstrip('/').endswith('.backblazeb2.com'):
            time.sleep(3)
            if read(client, bucket) is not None:
                raise RuntimeError('Index appeared during delivery')
            options = {}
        client.put_object(Bucket=bucket, Key=KEY, Body=data, ContentType='application/json',
                          CacheControl='no-store', **options)
        if not options:
            time.sleep(3)
        if read(client, bucket) != data:
            raise RuntimeError('Research index readback failed')
        print('Verified new copy in', 'R2' if options else 'B2')
    print('Research index verified. New copies:', len(missing))


if __name__ == '__main__':
    try:
        seed(Path(sys.argv[1]).read_bytes(), destinations())
    except Exception as exc:
        print('::error::Research index delivery failed (' + type(exc).__name__ + ')')
        sys.exit(1)
