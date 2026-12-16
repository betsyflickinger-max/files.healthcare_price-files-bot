"""Dec 16, 2026 (Betsy: "yes split aetna"): files on the 32 GB tier are read one area per machine. Shared reads of
Aetna's national files across 4 or 5 areas took days and ran out of memory (Dec 9-11); one area alone took hours."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "insurers"))
sys.path.insert(0, str(ROOT / "bot"))
for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "test")
import worker  # noqa: E402


def test_a_32gb_file_is_not_shared():
    assert not worker.may_share(dict(kind="insurer", mem=32), 32)
    assert not worker.may_share(dict(kind="insurer", mem="32"), 64)


def test_smaller_files_still_share_one_read():
    assert worker.may_share(dict(kind="insurer", mem=16), 32)
    assert worker.may_share(dict(kind="insurer", mem=8), 16)
    assert worker.may_share(dict(kind="insurer"), 16)          # no tier written: the 8 GB default


def test_the_old_limits_still_hold():
    assert not worker.may_share(dict(kind="insurer", mem=8), 8)                    # machine too small to share
    assert not worker.may_share(dict(kind="insurer", mem=8), 16, gha=True)         # free GitHub machines never share
    assert not worker.may_share(dict(kind="insurer", mem=8, fields_only="1"), 16)
    assert not worker.may_share(dict(kind="hospital", mem=8), 16)
