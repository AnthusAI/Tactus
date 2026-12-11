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
    def install(
        target_directory, architecture, python_version, requirements, manylinux_version="2_17"
    ):
        (target_directory / "tactus" / "adapters" / "agentcore").mkdir(parents=True)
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

    def install(
        target_directory, architecture, python_version, requirements, manylinux_version="2_17"
    ):
        recorded.update(architecture=architecture, python=python_version, requirements=requirements)
        (target_directory / "tactus" / "adapters" / "agentcore").mkdir(parents=True)

    monkeypatch.setattr(packaging, "install_wheels_for", install)
    monkeypatch.setattr(packaging, "source_checkout_root", lambda: None)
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


class FakeScheduler:
    def __init__(self, schedules=None):
        self.schedules = dict(schedules or {})
        self.deleted = []

    def list_schedules(self, **request):
        return {"Schedules": [{"Name": name, "GroupName": "default"} for name in self.schedules]}

    def get_schedule(self, Name, GroupName):
        return {"Target": {"Input": self.schedules[Name]}}

    def delete_schedule(self, Name, GroupName):
        self.deleted.append(Name)
        del self.schedules[Name]


def make_deployer(control, storage, data=None, scheduler=None):
    return AgentCoreDeployer(
        "us-east-2",
        control_client=control,
        data_client=data or FakeData(),
        storage_client=storage,
        scheduler_client=scheduler or FakeScheduler(),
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
        region="us-east-2",
        name="n",
        architecture="arm64",
        bucket="b",
        code_key="k",
        bucket_created=True,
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


def test_package_from_a_checkout_builds_and_installs_a_wheel_of_it(
    tmp_path, procedure_file, monkeypatch
):
    recorded = {}

    def build_wheel(checkout_root, wheel_directory):
        wheel = wheel_directory / "tactus-9.9.9-py3-none-any.whl"
        wheel.write_bytes(b"")
        return wheel

    def install(
        target_directory, architecture, python_version, requirements, manylinux_version="2_17"
    ):
        recorded["requirements"] = requirements
        (target_directory / "tactus" / "adapters" / "agentcore").mkdir(parents=True)

    monkeypatch.setattr(packaging, "source_checkout_root", lambda: tmp_path)
    monkeypatch.setattr(packaging, "wheel_from_checkout", build_wheel)
    monkeypatch.setattr(packaging, "install_wheels_for", install)
    packaging.build_code_package([procedure_file], tmp_path / "code.zip")
    assert recorded["requirements"][0].startswith("tactus[agentcore] @ file://")
    assert recorded["requirements"][0].endswith("tactus-9.9.9-py3-none-any.whl")


def test_package_refuses_a_tactus_without_the_agentcore_adapter(
    tmp_path, procedure_file, monkeypatch
):
    def install_old_release(
        target_directory, architecture, python_version, requirements, manylinux_version="2_17"
    ):
        (target_directory / "tactus").mkdir()

    monkeypatch.setattr(packaging, "install_wheels_for", install_old_release)
    with pytest.raises(packaging.PackagingError, match="no AgentCore adapter"):
        packaging.build_code_package(
            [procedure_file], tmp_path / "code.zip", tactus_requirement="tactus==0.1"
        )


def test_package_refuses_a_reactive_procedure(tmp_path):
    reactive_file = tmp_path / "desk.tac"
    reactive_file.write_text(
        'Procedure { mode = "reactive" }\n'
        'Inbox { sources = {"orders"} }\n'
        'On.event "any" { source = "orders", handle = function(event) end }\n'
    )
    with pytest.raises(packaging.PackagingError, match="short-run-session"):
        packaging.build_code_package([reactive_file], tmp_path / "code.zip")


def test_wheels_install_with_uv_when_this_python_has_no_pip(tmp_path, monkeypatch):
    monkeypatch.setattr(packaging, "pip_is_available", lambda: False)
    monkeypatch.setattr(packaging.shutil, "which", lambda name: "/bin/uv")
    command = packaging.wheel_install_command(tmp_path, "arm64", "3.12", ["tactus"])
    assert command[:3] == ["/bin/uv", "pip", "install"]
    assert command[command.index("--python-platform") + 1] == "aarch64-manylinux_2_17"
    assert command[command.index("--only-binary") + 1] == ":all:"


def test_destroy_skips_a_bucket_that_has_no_tags():
    class UntaggedBucket(FakeStorage):
        def get_bucket_tagging(self, **request):
            raise CodedError("NoSuchTagSet")

    storage = UntaggedBucket(bucket_exists=True)
    record = DeploymentRecord(
        region="us-east-2", name="n", architecture="arm64", bucket="b", code_key="k"
    )
    make_deployer(FakeControl(), storage).destroy(record)
    assert "delete_bucket" not in [name for name, _ in storage.calls]


def test_destroy_forgets_what_it_deleted_so_a_second_run_skips_it():
    class MemoryRefuses(FakeControl):
        def delete_memory(self, **request):
            raise RuntimeError("throttled")

    record = DeploymentRecord(
        region="us-east-2", name="n", architecture="arm64", runtime_id="r", memory_id="m"
    )
    with pytest.raises(DeploymentError, match="delete memory"):
        make_deployer(MemoryRefuses(), FakeStorage()).destroy(record)
    assert record.runtime_id is None and record.memory_id == "m"

    control = FakeControl()
    make_deployer(control, FakeStorage()).destroy(record)
    assert [name for name, _ in control.calls] == ["delete_memory"]


def test_update_code_uploads_a_new_zip_and_keeps_role_and_environment(tmp_path):
    class Running(FakeControl):
        def get_agent_runtime(self, **request):
            return {
                "status": "READY",
                "roleArn": "arn:role",
                "environmentVariables": {"TACTUS_PROCEDURE_PATH": "procs/a.tac", "X": "1"},
            }

    control, storage = Running(), FakeStorage(bucket_exists=True)
    record = DeploymentRecord(
        region="us-east-2",
        name="tactus_agentcore_a_1",
        architecture="arm64",
        bucket="b",
        code_key="runtime/old.zip",
        runtime_id="r",
    )
    package = tmp_path / "code.zip"
    package.write_bytes(b"zip")
    make_deployer(control, storage).update_code(record, package, "procs/b.tac")
    update = dict(control.calls)["update_agent_runtime"]
    assert update["roleArn"] == "arn:role"
    assert update["environmentVariables"] == {"TACTUS_PROCEDURE_PATH": "procs/b.tac", "X": "1"}
    assert record.code_key != "runtime/old.zip"
    assert update["agentRuntimeArtifact"]["codeConfiguration"]["code"]["s3"]["prefix"] == (
        record.code_key
    )
    assert ("delete_object", {"Bucket": "b", "Key": "runtime/old.zip"}) in storage.calls


def test_package_includes_an_operator_policy_and_points_the_runtime_at_it(
    tmp_path, procedure_file, monkeypatch
):
    monkeypatch.setattr(
        packaging,
        "install_wheels_for",
        fake_install_that_writes("x.cpython-312-aarch64-linux-gnu.so"),
    )
    policy_file = tmp_path / "operator.dw"
    policy_file.write_text("permit (principal, action, resource);")
    result = packaging.build_code_package(
        [procedure_file],
        tmp_path / "code.zip",
        tactus_requirement="tactus",
        operator_policy_file=policy_file,
    )
    archive = zipfile.ZipFile(result.path)
    assert "policy/operator.dw" in archive.namelist()
    main_source = archive.read("main.py").decode()
    assert 'setdefault("TACTUS_OPERATOR_POLICY_PATH", "policy/operator.dw")' in main_source
    assert result.operator_policy_path == "policy/operator.dw"


def test_package_refuses_an_operator_policy_that_does_not_parse(tmp_path, procedure_file):
    policy_file = tmp_path / "operator.dw"
    policy_file.write_text("permit (principal, action")
    with pytest.raises(packaging.PackagingError):
        packaging.build_code_package(
            [procedure_file], tmp_path / "code.zip", operator_policy_file=policy_file
        )


def test_destroy_keeps_a_bucket_this_deployment_did_not_create():
    storage = FakeStorage(bucket_exists=True)
    record = DeploymentRecord(
        region="us-east-2", name="n", architecture="arm64", bucket="b", code_key="k"
    )
    make_deployer(FakeControl(), storage).destroy(record)
    assert "delete_bucket" not in [name for name, _ in storage.calls]


def test_policy_history_lines_name_the_action_the_verdicts_and_the_arguments():
    from tactus.cli.commands.agentcore import describe_policy_event, runtime_log_group_name

    line = describe_policy_event(
        {
            "timestamp": 10,
            "kind": "request",
            "action_group": "tool",
            "action_name": "refund",
            "agent_name": "desk",
            "input": {"amount": 400},
            "verdicts_by_layer": {"operator": "allow", "author": "deny"},
        }
    )
    assert "deny" in line and "tool.refund by desk" in line and '"amount": 400' in line
    assert "author: deny" in line
    assert runtime_log_group_name("rt-1") == "/aws/bedrock-agentcore/runtimes/rt-1-DEFAULT"


def test_policy_history_prints_fingerprint_records_and_readable_times():
    from tactus.cli.commands.agentcore import describe_policy_event

    fingerprints = describe_policy_event(
        {
            "record_type": "policy_fingerprints",
            "timestamp": 0,
            "fingerprints_by_layer": {"author": "a", "operator": "b"},
        }
    )
    assert fingerprints == "1970-01-01 00:00:00Z  policy in force: author, operator"
    outcome = describe_policy_event(
        {"kind": None, "timestamp": None, "action_group": "tool", "action_name": "x"}
    )
    assert "event" in outcome and "tool.x" in outcome


def test_destroy_deletes_only_the_resume_schedules_that_target_the_destroyed_runtime(tmp_path):
    control, storage = FakeControl(), FakeStorage()
    scheduler = FakeScheduler(
        {
            "tactus-resume-a": '{"AgentRuntimeArn": "arn:runtime/mine"}',
            "tactus-resume-b": '{"AgentRuntimeArn": "arn:runtime/other"}',
        }
    )
    deployer = make_deployer(control, storage, scheduler=scheduler)
    record = deployer.deploy(
        tmp_path / "code.zip",
        "procs/hello.tac",
        architecture="arm64",
        runtime_role_arn="arn:role",
        bucket="tactus-agentcore-code-1",
        label="hello",
        scheduler_role_arn="arn:scheduler",
    )
    record.runtime_arn = "arn:runtime/mine"
    deployer.destroy(record)
    assert scheduler.deleted == ["tactus-resume-a"]


def test_policy_history_names_the_rule_that_decided():
    from tactus.cli.commands.agentcore import describe_policy_event

    line = describe_policy_event(
        {
            "kind": "request",
            "timestamp": 0,
            "action_group": "tool",
            "action_name": "refund",
            "agent_name": "desk",
            "input": {"amount": 250},
            "verdicts_by_layer": {"operator": "deny", "author": "allow"},
            "deciding_rules_by_layer": {"operator": ["refund_cap"]},
        }
    )
    assert "operator: deny by refund_cap" in line and "author: allow" in line


def test_update_stops_the_sessions_it_is_given(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from tactus.cli.commands import agentcore

    stopped = []
    monkeypatch.setattr(agentcore, "adapter_or_exit", lambda: None)
    monkeypatch.setattr(
        agentcore, "stop_runtime_session", lambda record, session: stopped.append(session)
    )

    class FakeRecord:
        name = "tactus_agentcore_x"
        region = "us-east-2"

        def save(self, path):
            pass

    class FakeDeployer:
        def __init__(self, region, report):
            pass

        def update_code(self, record, package, procedure):
            pass

    import tactus.adapters.agentcore.deployment as deployment

    monkeypatch.setattr(
        deployment.DeploymentRecord, "load", staticmethod(lambda path: FakeRecord())
    )
    monkeypatch.setattr(deployment, "AgentCoreDeployer", FakeDeployer)
    package = tmp_path / "p.zip"
    package.write_bytes(b"")
    result = CliRunner().invoke(
        agentcore.app, ["update", str(package), "--stop-session", "s-1", "--stop-session", "s-2"]
    )
    assert result.exit_code == 0, result.output
    assert stopped == ["s-1", "s-2"]


def test_the_runtime_reads_the_model_key_from_a_secret(monkeypatch, tmp_path):
    import tactus.adapters.model_key_secret as model_key_secret
    from tactus.adapters.agentcore import runtime_app

    monkeypatch.setattr(
        model_key_secret, "read_secret_string", lambda secret_id: "sk-from-" + secret_id
    )
    monkeypatch.setattr(
        model_key_secret.load_model_key_from_secret_when_configured,
        "__defaults__",
        (model_key_secret.read_secret_string,),
    )
    monkeypatch.setattr(runtime_app, "build_runtime_app", lambda *a, **k: "app")
    procedure = tmp_path / "p.tac"
    procedure.write_text("Procedure { function(input) return {} end }")
    environment = {
        "TACTUS_MODEL_KEY_SECRET_ID": "desk-key",
        "TACTUS_PROCEDURE_PATH": str(procedure),
    }
    assert runtime_app.build_runtime_app_from_environment(environment) == "app"
    assert environment["OPENAI_API_KEY"] == "sk-from-desk-key"


def test_package_adds_host_requirements_and_starts_the_host_entry_point(tmp_path, monkeypatch):
    recorded = {}

    def install(
        target_directory, architecture, python_version, requirements, manylinux_version="2_17"
    ):
        recorded.update(requirements=list(requirements), manylinux_version=manylinux_version)
        (target_directory / "tactus" / "adapters" / "agentcore").mkdir(parents=True)

    monkeypatch.setattr(packaging, "install_wheels_for", install)
    monkeypatch.setattr(packaging, "source_checkout_root", lambda: None)
    result = packaging.build_code_package(
        [],
        tmp_path / "code.zip",
        extra_requirements=["my-host[tools]==1.2.3"],
        entry_point="my_host.runtime:app",
        manylinux_version="2_28",
    )
    assert recorded["requirements"][1:] == ["my-host[tools]==1.2.3"]
    assert recorded["manylinux_version"] == "2_28"
    main_source = zipfile.ZipFile(result.path).read("main.py").decode()
    assert "from my_host.runtime import app as app" in main_source
    assert "TACTUS_PROCEDURE_PATH" not in main_source
    assert result.entry_point == "my_host.runtime:app"
    assert result.procedure_paths == []
    assert result.unpacked_size_bytes > 0


def test_package_refuses_a_malformed_entry_point_and_an_unknown_manylinux(tmp_path, procedure_file):
    with pytest.raises(packaging.PackagingError, match="module:attribute"):
        packaging.build_code_package(
            [procedure_file], tmp_path / "code.zip", entry_point="my_host.runtime"
        )
    with pytest.raises(packaging.PackagingError, match="manylinux"):
        packaging.build_code_package(
            [procedure_file], tmp_path / "code.zip", manylinux_version="2_99"
        )
    with pytest.raises(packaging.PackagingError, match="at least one procedure"):
        packaging.build_code_package([], tmp_path / "code.zip")


def test_package_refuses_a_zip_over_the_direct_code_limit(tmp_path, procedure_file, monkeypatch):
    monkeypatch.setattr(
        packaging,
        "install_wheels_for",
        fake_install_that_writes("x.cpython-312-aarch64-linux-gnu.so"),
    )
    monkeypatch.setattr(packaging, "MAXIMUM_ZIP_BYTES", 10)
    with pytest.raises(packaging.PackagingError, match="deploy a container"):
        packaging.build_code_package([procedure_file], tmp_path / "code.zip")
    assert not (tmp_path / "code.zip").exists()
    monkeypatch.setattr(packaging, "MAXIMUM_UNPACKED_BYTES", 1)
    with pytest.raises(packaging.PackagingError, match="unpacked"):
        packaging.build_code_package([procedure_file], tmp_path / "code.zip")


def test_newer_manylinux_accepts_older_wheels_too():
    command = packaging.wheel_install_command(
        packaging.Path("/tmp/target"), "arm64", "3.13", ["tactus"], "2_28"
    )
    if packaging.pip_is_available():
        platform_tags = [
            command[index + 1] for index, word in enumerate(command) if word == "--platform"
        ]
        assert platform_tags == [
            "manylinux_2_28_aarch64",
            "manylinux2014_aarch64",
            "manylinux_2_17_aarch64",
        ]
    else:
        assert "aarch64-manylinux_2_28" in command
