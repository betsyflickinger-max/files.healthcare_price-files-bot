"""Dec 11, 2026: Backblaze refused downloads (daily cap). The bot's read_csv and the website builds' getj turned every
storage error into "nothing saved", so every file of every area was saved as new and 13 state builds were saved as a
blank 'wait'. Only "file not found" may mean "nothing saved"; a refusal must stop the run."""

import ast
import json
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bot"))
import store


def err(code, status):
    return ClientError(
        {
            "Error": {"Code": code, "Message": "x"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "GetObject",
    )


class S3:
    def __init__(self, body=None, raises=None):
        self.body, self.raises = body, raises

    def get_object(self, **kw):
        if self.raises:
            raise self.raises
        import io

        return {"Body": io.BytesIO(self.body)}


def getj_with(s3):
    """getj out of site/orchestrate.py without importing it (the module needs storage keys at import)."""
    src = (ROOT / "site" / "orchestrate.py").read_text()
    node = next(
        n
        for n in ast.parse(src).body
        if isinstance(n, ast.FunctionDef) and n.name == "getj"
    )
    ns = {"s3": s3, "B": "bucket", "json": json}
    exec(compile(ast.Module([node], []), "orchestrate.py", "exec"), ns)  # noqa: S102  (same way as test_dfw_reserve.py)
    return ns["getj"]


def test_records_file_not_found_means_no_records_yet():
    assert store.read_csv(S3(raises=err("NoSuchKey", 404)), "b", "k") == []


def test_records_refused_download_stops_the_run():
    with pytest.raises(ClientError):
        store.read_csv(
            S3(raises=err("AccessDenied", 403)), "b", "k"
        )  # the Dec 11 daily cap answer


def test_records_slowdown_stops_the_run():
    with pytest.raises(ClientError):
        store.read_csv(S3(raises=err("SlowDown", 503)), "b", "k")


def test_records_are_read_when_storage_answers():
    assert store.read_csv(S3(body=b"slot,status\na,processed\n"), "b", "k") == [
        {"slot": "a", "status": "processed"}
    ]


BLANK = {"stage": "wait", "launches": {}, "problems": []}


def test_build_state_not_found_gives_the_starting_state():
    assert getj_with(S3(raises=err("NoSuchKey", 404)))("k", BLANK) == BLANK


def test_build_state_refused_download_stops_the_run():
    with pytest.raises(ClientError):
        getj_with(S3(raises=err("AccessDenied", 403)))("k", BLANK)


def test_build_state_dropped_connection_stops_the_run():
    with pytest.raises(ConnectionError):
        getj_with(S3(raises=ConnectionError("reset")))("k", BLANK)


def test_build_state_is_read_when_storage_answers():
    assert getj_with(S3(body=b'{"stage": "build"}'))("k", BLANK) == {"stage": "build"}
