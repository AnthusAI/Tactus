import os
import stat

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.adapters.storage_identifiers import (
    identifier_from_file_stem,
    validate_storage_identifier,
)
from tactus.session.dynamodb_storage import DynamoDbSessionStorage


@pytest.mark.parametrize(
    "identifier", ["cli-example", "run_1.2", "a" * 200, "9lives", "name.with.dots"]
)
def test_accepts_plain_identifiers(identifier):
    assert validate_storage_identifier(identifier) == identifier


@pytest.mark.parametrize(
    "identifier",
    [
        "",
        "../x",
        "/etc/passwd",
        "a/b",
        "a\\b",
        ".hidden",
        "-flag",
        "a" * 201,
        "a b",
        "a\x00b",
        "..",
    ],
)
def test_rejects_identifiers_that_are_not_plain_names(identifier):
    with pytest.raises(ValueError):
        validate_storage_identifier(identifier)


def test_file_stem_conversion_produces_valid_identifier():
    converted = identifier_from_file_stem("my procedure (v2)")
    assert validate_storage_identifier("cli-" + converted)


def test_file_storage_rejects_escaping_ids(tmp_path):
    storage = FileStorage(str(tmp_path / "store"))
    for bad_identifier in ["../escape", str(tmp_path / "absolute")]:
        with pytest.raises(ValueError):
            storage.load_procedure_metadata(bad_identifier)
        with pytest.raises(ValueError):
            storage.append_policy_event(bad_identifier, {"a": 1})
        with pytest.raises(ValueError):
            storage.load_breakpoints(bad_identifier)
    assert not (tmp_path / "escape.json").exists()


def test_file_storage_writes_private_files_and_directory(tmp_path):
    storage_directory = tmp_path / "store"
    storage = FileStorage(str(storage_directory))
    storage.state_set("proc-1", "key", "value")
    storage.append_policy_event("proc-1", {"a": 1})
    assert stat.S_IMODE(os.stat(storage_directory).st_mode) == 0o700
    for file_name in ["proc-1.json", "proc-1.policy-events.jsonl"]:
        assert stat.S_IMODE(os.stat(storage_directory / file_name).st_mode) == 0o600


def test_file_storage_tightens_existing_file_mode(tmp_path):
    storage = FileStorage(str(tmp_path / "store"))
    storage.state_set("proc-2", "key", "value")
    path = tmp_path / "store" / "proc-2.json"
    os.chmod(path, 0o644)
    storage.state_set("proc-2", "key", "other")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_dynamodb_key_rejects_invalid_session_id():
    class Table:
        pass

    storage = DynamoDbSessionStorage(Table())
    with pytest.raises(ValueError):
        storage._key("../x", "metadata")
    assert storage._key("session-1", "metadata")["inbox_id"] == "session#session-1"
