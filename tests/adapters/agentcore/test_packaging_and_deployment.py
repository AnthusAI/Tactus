import io
import json
import zipfile

import pytest

from tactus.adapters.agentcore import packaging
from tactus.adapters.agentcore.deployment import (
    AgentCoreDeployer,
    DeploymentError,
    DeploymentRecord,
    unique_name,
)


def fake_install_that_writes(binary_name: str):
    def install(target_directory, architecture, python_version, requirements):
        (target_directory / "tactus").mkdir()
        (target_directory / "tactus" / "__init__.py").write_text("")
        (target_directory / "native").mkdir()
        (target_directory / "native" / binary_name).write_bytes(b"\x7fELF")
        (target_directory / "tactus" / "__pycache__").mkdir()
        (target_directory / "tactus" / "__pycache__" / "x.pyc").write_bytes(b"")

    return install


@pytest.fixture
def procedure_file(tmp_path):
    procedure_path = tmp_path / "hello.tac"
    procedure_path.write_text("Procedure { function(input) return {} end }")
    return procedure_path


def test_package_contains_main_procedures_and_matching_binaries(
    tmp_path, procedure_file, monkeypatch
):
    monkeypatch.setattr(
        packaging,
        "install_wheels_for",
        fake_install_that_writes("x.cpython-312-aarch64-linux-gnu.so"),
    )
    result = packaging.build_code_package(
        [procedure_file], tmp_path / "out" / "code.zip", architecture="arm64"
    )
    names = zipfile.ZipFile(result.path).namelist()
    assert "main.py" in names and "procs/hello.tac" in names
    assert not any("__pycache__" in name for name in names)
    assert result.procedure_paths == ["procs/hello.tac"]


def test_package_refuses_binaries_for_the_other_architecture(tmp_path, procedure_file, monkeypatch):
    monkeypatch.setattr(
        packaging,
        "install_wheels_for",
        fake_install_that_writes("x.cpython-312-x86_64-linux-gnu.so"),
    )
    with pytest.raises(packaging.PackagingError, match="x86_64"):
        packaging.build_code_package([procedure_file], tmp_path / "code.zip", architecture="arm64")


def test_package_installs_wheels_for_the_requested_platform(tmp_path, procedure_file, monkeypatch):
    recorded = {}

    def install(target_directory, architecture, python_version, requirements):
        recorded.update(architecture=architecture, python=python_version, requirements=requirements)

    monkeypatch.setattr(packaging, "install_wheels_for", install)
    packaging.build_code_package(
        [procedure_file], tmp_path / "code.zip", architecture="x86_64", python_version="3.13"
    )
    assert recorded["architecture"] == "x86_64"
    assert recorded["python"] == "3.13"
    assert recorded["requirements"][0].startswith("tactus[agentcore]==")


def test_package_rejects_bad_arguments(tmp_path, procedure_file):
    with pytest.raises(packaging.PackagingError):
        packaging.build_code_package([procedure_file], tmp_path / "c.zip", architecture="mips")
    with pytest.raises(packaging.PackagingError):
        packaging.build_code_package([tmp_path / "missing.tac"], tmp_path / "c.zip")
    with pytest.raises(packaging.PackagingError):
        packaging.build_code_package([], tmp_path / "c.zip")


class FakeControl:
    def __init__(self):
        self.calls = []
        self.fail_on_update = False

    def create_memory(self, **request):
        self.calls.append(("create_memory", request))
        return {"memory": {"id": "memory-1"}}

    def get_memory(self, **request):
        return {"memory": {"status": "ACTIVE"}}

    def create_agent_runtime(self, **request):
        self.calls.append(("create_agent_runtime", request))
        return {"agentRuntimeId": "runtime-1", "agentRuntimeArn": "arn:runtime-1"}

    def get_agent_runtime(self, **request):
        return {"status": "READY"}

    def update_agent_runtime(self, **request):
        self.calls.append(("update_agent_runtime", request))
        if self.fail_on_update:
            raise RuntimeError("update refused")

    def delete_agent_runtime(self, **request):
        self.calls.append(("delete_agent_runtime", request))

    def delete_memory(self, **request):
        self.calls.append(("delete_memory", request))


class FakeStorage:
    def __init__(self, bucket_exists=False):
        self.calls = []
        self.bucket_exists = bucket_exists

    def head_bucket(self, **request):
        if not self.bucket_exists:
            raise RuntimeError("no such bucket")

    def create_bucket(self, **request):
        self.calls.append(("create_bucket", request))

    def put_bucket_tagging(self, **request):
        self.calls.append(("put_bucket_tagging", request))

    def upload_file(self, *arguments):
        self.calls.append(("upload_file", arguments))

    def delete_object(self, **request):
        self.calls.append(("delete_object", request))
        self.object_count = 0

    object_count = 0
    tagged_for_tactus = True

    def list_objects_v2(self, **request):
        return {"KeyCount": self.object_count}

    def get_bucket_tagging(self, **request):
        tags = [{"Key": "purpose", "Value": "tactus-agentcore"}] if self.tagged_for_tactus else []
        return {"TagSet": tags}

    def delete_bucket(self, **request):
        self.calls.append(("delete_bucket", request))


class FakeData:
    def invoke_agent_runtime(self, **request):
        self.request = request
        return {"response": io.BytesIO(json.dumps({"status": "COMPLETED"}).encode())}


def make_deployer(control, storage, data=None):
    return AgentCoreDeployer(
        "us-east-2",
        control_client=control,
        data_client=data or FakeData(),
        storage_client=storage,
        sleep=lambda seconds: None,
    )


def test_deploy_creates_tagged_resources_for_the_architecture(tmp_path):
    control, storage = FakeControl(), FakeStorage()
    record = make_deployer(control, storage).deploy(
        tmp_path / "code.zip",
        "procs/hello.tac",
        architecture="x86_64",
        runtime_role_arn="arn:role",
        bucket="tactus-agentcore-code-1",
        label="hello",
        scheduler_role_arn="arn:scheduler",
    )
    created = dict(control.calls)["create_agent_runtime"]
    assert created["agentRuntimeName"].startswith("tactus_agentcore_hello_")
    assert created["tags"] == {"purpose": "tactus-agentcore"}
    assert created["cpuConfigurations"] == [{"architecture": "X86_64"}]
    assert created["environmentVariables"]["TACTUS_AGENTCORE_MEMORY_ID"] == "memory-1"
    updated = dict(control.calls)["update_agent_runtime"]
    assert updated["environmentVariables"]["TACTUS_AGENTCORE_RUNTIME_ARN"] == "arn:runtime-1"
    assert updated["environmentVariables"]["TACTUS_AGENTCORE_SCHEDULER_ROLE_ARN"] == "arn:scheduler"
    assert dict(control.calls)["create_memory"]["name"].startswith("tactus_agentcore_mem_")
    assert record.runtime_arn == "arn:runtime-1" and record.bucket_created


def test_a_failed_deploy_cleans_up_what_it_created(tmp_path):
    control, storage = FakeControl(), FakeStorage()
    control.fail_on_update = True
    with pytest.raises(RuntimeError, match="update refused"):
        make_deployer(control, storage).deploy(
            tmp_path / "code.zip",
            "procs/hello.tac",
            architecture="arm64",
            runtime_role_arn="arn:role",
            bucket="tactus-agentcore-code-1",
        )
    names = [name for name, _ in control.calls]
    assert "delete_agent_runtime" in names and "delete_memory" in names
    assert "delete_bucket" in [name for name, _ in storage.calls]


def test_an_existing_bucket_is_used_and_kept(tmp_path):
    control, storage = FakeControl(), FakeStorage(bucket_exists=True)
    storage.tagged_for_tactus = False
    record = make_deployer(control, storage).deploy(
        tmp_path / "code.zip",
        "procs/hello.tac",
        architecture="arm64",
        runtime_role_arn="arn:role",
        bucket="existing",
    )
    make_deployer(control, storage).destroy(record)
    assert "create_bucket" not in [name for name, _ in storage.calls]
    assert "delete_object" in [name for name, _ in storage.calls]
    assert "delete_bucket" not in [name for name, _ in storage.calls]


def test_destroy_removes_an_empty_tagged_bucket_but_not_one_in_use_or_untagged():
    record = DeploymentRecord(
        region="us-east-2", name="n", architecture="arm64", bucket="b", code_key="k"
    )
    emptied = FakeStorage(bucket_exists=True)
    make_deployer(FakeControl(), emptied).destroy(record)
    assert "delete_bucket" in [name for name, _ in emptied.calls]

    in_use = FakeStorage(bucket_exists=True)
    in_use.delete_object = lambda **request: setattr(in_use, "object_count", 1)
    make_deployer(FakeControl(), in_use).destroy(record)
    assert "delete_bucket" not in [name for name, _ in in_use.calls]

    untagged = FakeStorage(bucket_exists=True)
    untagged.tagged_for_tactus = False
    make_deployer(FakeControl(), untagged).destroy(record)
    assert "delete_bucket" not in [name for name, _ in untagged.calls]


def test_invoke_sends_json_and_returns_the_outcome():
    data = FakeData()
    outcome = make_deployer(FakeControl(), FakeStorage(), data).invoke(
        "arn:runtime-1", "s" * 33, {"input": {}}
    )
    assert outcome == {"status": "COMPLETED"}
    assert data.request["runtimeSessionId"] == "s" * 33
    assert json.loads(data.request["payload"]) == {"input": {}}


def test_unique_names_follow_the_deployer_policy_prefix():
    name = unique_name("my procedure!")
    assert name.startswith("tactus_agentcore_my_procedure")
    assert len(name) <= 48
    assert unique_name("a") != unique_name("a")


def test_record_round_trips(tmp_path):
    record = DeploymentRecord(region="us-east-2", name="n", architecture="arm64", memory_id="m")
    record.save(tmp_path / "r.json")
    assert DeploymentRecord.load(tmp_path / "r.json") == record


def test_destroy_reports_what_failed():
    class Failing(FakeControl):
        def delete_agent_runtime(self, **request):
            raise RuntimeError("denied")

    record = DeploymentRecord(
        region="us-east-2", name="n", architecture="arm64", runtime_id="r", memory_id="m"
    )
    with pytest.raises(DeploymentError, match="delete runtime: denied"):
        make_deployer(Failing(), FakeStorage()).destroy(record)


class CodedError(Exception):
    def __init__(self, code, message="failed"):
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


def test_destroy_treats_gone_deleting_and_shared_resources_as_deleted():
    class Gone(FakeControl):
        def delete_agent_runtime(self, **request):
            raise CodedError("ResourceNotFoundException")

        def delete_memory(self, **request):
            raise RuntimeError("Memory is in transitional state DELETING. Cannot delete memory.")

    class SharedBucket(FakeStorage):
        def delete_bucket(self, **request):
            raise CodedError("BucketNotEmpty")

        def delete_object(self, **request):
            self.object_count = 0

    record = DeploymentRecord(
        region="us-east-2",
        name="n",
        architecture="arm64",
        runtime_id="r",
        memory_id="m",
        bucket="b",
        code_key="k",
        bucket_created=True,
    )
    make_deployer(Gone(), SharedBucket()).destroy(record)
    make_deployer(Gone(), SharedBucket()).destroy(record)
