"""Copy dashboard data files to the configured primary storage for Betsy's private control center (files.healthcare/control).

Usage: python board/to_r2_control.py <folder> <glob> [<glob> ...]
The site reads R2. When primary storage is Backblaze, copy the frequent feeds directly to R2 as well. Never stops the workflow: errors are printed and the script exits 0.
"""
import glob
import os
import sys

import boto3


def env(name):
    """A secret, minus any spaces or line breaks that came along when it was pasted in (as bot/store.py does)."""
    return "".join(os.environ.get(name, "").split())


def main():
    folder, pats = sys.argv[1], sys.argv[2:]
    s3 = boto3.client("s3", endpoint_url=(os.environ.get("STORAGE_ENDPOINT") or f"https://{env('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com"),
                      aws_access_key_id=env("R2_ACCESS_KEY_ID"), aws_secret_access_key=env("R2_SECRET_ACCESS_KEY"),
                      region_name=(os.environ.get("STORAGE_REGION") or "auto"))
    target = None
    if env("STORAGE_ENDPOINT") and any(p.startswith(("ops_", "visitors_", "status.json", "month_behind.json")) for p in pats):
        required = ("R2_ACCOUNT_ID", "SITE_R2_ACCESS_KEY_ID", "SITE_R2_SECRET_ACCESS_KEY", "SITE_R2_BUCKET")
        if not all(env(k) for k in required):
            print("::warning::Direct control feed copy disabled. Missing website storage configuration.")
        else:
            target = boto3.client("s3", endpoint_url=f"https://{env('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com",
                                  aws_access_key_id=env("SITE_R2_ACCESS_KEY_ID"),
                                  aws_secret_access_key=env("SITE_R2_SECRET_ACCESS_KEY"), region_name="auto")
    mirrored = 0
    n = 0
    for pat in pats:
        for f in sorted(glob.glob(os.path.join(folder, pat))):
            s3.upload_file(f, env("R2_BUCKET"), "control/data/" + os.path.basename(f),
                           ExtraArgs={"ContentType": "application/json", "CacheControl": "no-cache"})
            name = os.path.basename(f)
            if target and name.endswith(".json") and (name.startswith(("ops_", "visitors_")) or name in ("status.json","month_behind.json")):
                try:
                    target.upload_file(f, env("SITE_R2_BUCKET"), "control/data/" + name,
                                       ExtraArgs={"ContentType":"application/json","CacheControl":"no-cache"})
                    mirrored += 1
                except Exception:
                    print("::warning::Direct website copy failed. Check the scheduled site mirror.")
            n += 1
    print(f"control center: copied {n} files to primary storage, {mirrored} directly to website storage")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # the control center is a convenience; never fail the bot over it
        print(f"::warning::control center copy failed: {e}")
