"""Real-AWS acceptance suite for the AgentCore host.

It deploys, runs and always deletes real resources, so it only runs when asked for:

    TACTUS_AGENTCORE_ACCEPTANCE=1 \\
    TACTUS_AGENTCORE_REGION=us-east-2 \\
    TACTUS_AGENTCORE_RUNTIME_ROLE=arn:aws:iam::123456789012:role/tactus-agentcore-runtime-execution \\
    TACTUS_AGENTCORE_SCHEDULER_ROLE=arn:aws:iam::123456789012:role/tactus-agentcore-scheduler \\
    TACTUS_AGENTCORE_BUCKET=my-tactus-agentcore-code \\
    pytest tests/acceptance/agentcore -m real_aws

AWS credentials come from the environment, normally the temporary credentials of the
deployer role in docs/agentcore-iam. TACTUS_AGENTCORE_ARCHITECTURES limits the run, for
example to arm64. TACTUS_AGENTCORE_TACTUS_REQUIREMENT names the Tactus to package.
"""

import os
import uuid
from pathlib import Path

import pytest

from tactus.adapters.agentcore.deployment import AgentCoreDeployer
from tactus.adapters.agentcore.packaging import build_code_package

PROCEDURES_DIRECTORY = Path(__file__).parent / "procedures"
REQUIRED_VARIABLES = (
    "TACTUS_AGENTCORE_REGION",
    "TACTUS_AGENTCORE_RUNTIME_ROLE",
    "TACTUS_AGENTCORE_SCHEDULER_ROLE",
    "TACTUS_AGENTCORE_BUCKET",
)


def pytest_collection_modifyitems(config, items):
    if os.environ.get("TACTUS_AGENTCORE_ACCEPTANCE") == "1":
        missing = [name for name in REQUIRED_VARIABLES if name not in os.environ]
        if missing:
            raise pytest.UsageError(f"set {missing} to run the AgentCore acceptance suite")
        return
    skip = pytest.mark.skip(reason="set TACTUS_AGENTCORE_ACCEPTANCE=1 to deploy to real AWS")
    for item in items:
        if "real_aws" in item.keywords:
            item.add_marker(skip)


def selected_architectures():
    configured = os.environ.get("TACTUS_AGENTCORE_ARCHITECTURES", "arm64,x86_64")
    return [name.strip() for name in configured.split(",") if name.strip()]


def new_session_id(label: str) -> str:
    return f"acceptance-{label}-{uuid.uuid4().hex}"


class DeployedProcedure:
    def __init__(self, deployer, record, memory_id):
        self.deployer = deployer
        self.record = record
        self.memory_id = memory_id

    def invoke(self, session_id, payload):
        return self.deployer.invoke(self.record.runtime_arn, session_id, payload)


def deploy_procedure(tmp_path_factory, architecture, procedure_file_name, label):
    procedure_path = PROCEDURES_DIRECTORY / procedure_file_name
    package_directory = tmp_path_factory.mktemp(f"package-{label}-{architecture}")
    requirement = os.environ.get("TACTUS_AGENTCORE_TACTUS_REQUIREMENT")
    package = build_code_package(
        [procedure_path],
        package_directory / "code.zip",
        architecture=architecture,
        tactus_requirement=requirement,
    )
    deployer = AgentCoreDeployer(os.environ["TACTUS_AGENTCORE_REGION"])
    record = deployer.deploy(
        package.path,
        package.procedure_paths[0],
        architecture=architecture,
        runtime_role_arn=os.environ["TACTUS_AGENTCORE_RUNTIME_ROLE"],
        scheduler_role_arn=os.environ["TACTUS_AGENTCORE_SCHEDULER_ROLE"],
        bucket=os.environ["TACTUS_AGENTCORE_BUCKET"],
        label=label,
    )
    return DeployedProcedure(deployer, record, record.memory_id)


@pytest.fixture(scope="session", params=selected_architectures())
def architecture(request):
    return request.param


@pytest.fixture(scope="session")
def conformance_runtime(architecture, tmp_path_factory):
    deployed = deploy_procedure(tmp_path_factory, architecture, "conformance.tac", "conformance")
    yield deployed
    deployed.deployer.destroy(deployed.record)


@pytest.fixture(scope="session")
def policy_runtime(architecture, tmp_path_factory):
    deployed = deploy_procedure(tmp_path_factory, architecture, "policy_denial.tac", "policy")
    yield deployed
    deployed.deployer.destroy(deployed.record)
