"""Dec 16, 2026: New York's quarterly provider-network zip is saved in storage as served, with a note listing the files
inside. An unchanged zip is not saved again, a changed one gets a new name (nothing in raw/ is written over), a short
download or an error page is never saved, and storage that does not answer stops the run."""
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
    os.environ.setdefault(k, "x")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "directory"))
sys.path.insert(0, str(ROOT / "bot"))
import ny_pnds as m  # noqa: E402

INFO = dict(name="Provider Network Data: 2025 Quarter 4", blobId="b-1", blobFilename="NYSDOH_PNDS_OpenData_Q4-2025.zip",
            rowsUpdatedAt=1789150813, publicationDate=1789152460, attribution="New York State Department of Health",
            metadata={"custom_fields": {"Disclaimers": {"Limitations": "practice names are not standardized"}}})


class S3:
    def __init__(self, fail=None):
        self.o, self.fail = {}, fail

    def get_object(self, Bucket, Key):
        if self.fail:
            raise ClientError({"Error": {"Code": self.fail}}, "GetObject")
        if Key not in self.o:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.o[Key])}

    def put_object(self, Bucket, Key, Body, **kw):
        self.o[Key] = Body if isinstance(Body, bytes) else Body.encode()

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        self.o[key] = Path(path).read_bytes()


def a_zip(tmp, name, files):
    p = tmp / name
    with zipfile.ZipFile(p, "w") as z:
        for f, text in files.items():
            z.writestr(f, text)
    import hashlib
    b = p.read_bytes()
    return p, len(b), hashlib.sha256(b).hexdigest()


def test_saves_the_zip_as_served_with_a_note_of_what_is_inside(tmp_path):
    p, n, sha = a_zip(tmp_path, "q4.zip", {"individual.csv": "npi,plan\n1,A\n", "institutional.csv": "npi,plan\n2,A\n"})
    pdf = tmp_path / "dict.pdf"
    pdf.write_bytes(b"%PDF dictionary")
    s3 = S3()
    r = m.save(s3, "b", "nug7-a3af", INFO, p, n, sha, m.check_zip(p, n, n), [("dict.pdf", pdf, "ab" * 32, 15)], "2026-12-16")
    assert r["changed"] and r["raw_key"] == f"raw/ny/pnds/nug7-a3af/2026-12-16_{sha[:12]}_NYSDOH_PNDS_OpenData_Q4-2025.zip"
    assert s3.o[r["raw_key"]] == p.read_bytes()
    assert s3.o["raw/ny/pnds/nug7-a3af/attachments/abababababab_dict.pdf"] == b"%PDF dictionary"
    note = json.loads(s3.o["data/directory/ny_pnds/nug7-a3af.json"])
    assert [f["name"] for f in note["files_inside"]] == ["individual.csv", "institutional.csv"]
    assert note["sha256"] == sha and note["bytes"] == n and note["source_page"] == "https://health.data.ny.gov/d/nug7-a3af"
    assert note["source_url"].endswith("/api/views/nug7-a3af/files/b-1?filename=NYSDOH_PNDS_OpenData_Q4-2025.zip")
    assert note["state_notes"]["Disclaimers"]["Limitations"]


def test_unchanged_zip_is_not_saved_again_and_a_changed_one_keeps_the_old_copy(tmp_path):
    p, n, sha = a_zip(tmp_path, "a.zip", {"x.csv": "1"})
    s3 = S3()
    first = m.save(s3, "b", "d", INFO, p, n, sha, [], [], "2026-12-16")
    again = m.save(s3, "b", "d", INFO, p, n, sha, [], [], "2027-01-06")
    assert not again["changed"] and len([k for k in s3.o if k.startswith("raw/")]) == 1
    p2, n2, sha2 = a_zip(tmp_path, "b.zip", {"x.csv": "2"})
    second = m.save(s3, "b", "d", INFO, p2, n2, sha2, [], [], "2027-02-06")
    assert second["changed"] and second["raw_key"] != first["raw_key"]
    assert s3.o[first["raw_key"]] == p.read_bytes(), "the older copy is kept"
    assert second["previous_sha256"] == sha and second["previous_raw_key"] == first["raw_key"]


def test_a_short_download_or_an_error_page_is_never_saved(tmp_path):
    p, n, _ = a_zip(tmp_path, "a.zip", {"x.csv": "1"})
    with pytest.raises(RuntimeError, match="lists"):
        m.check_zip(p, n, n + 1000)
    page = tmp_path / "error.zip"
    page.write_bytes(b"<html>Service unavailable</html>")
    with pytest.raises(RuntimeError, match="not a zip"):
        m.check_zip(page, 32, 32)


def test_storage_that_does_not_answer_stops_the_run_and_writes_nothing(tmp_path):
    p, n, sha = a_zip(tmp_path, "a.zip", {"x.csv": "1"})
    s3 = S3(fail="SlowDown")
    with pytest.raises(ClientError):
        m.save(s3, "b", "d", INFO, p, n, sha, [], [], "2026-12-16")
    assert s3.o == {}


def test_file_address_escapes_the_name():
    assert m.file_url("d", "b-1", "Q4 2025.zip") == "https://health.data.ny.gov/api/views/d/files/b-1?filename=Q4%202025.zip"
