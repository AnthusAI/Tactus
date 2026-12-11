"""Builds the direct-code zip that AgentCore Runtime runs, for Arm64 or x86_64.

The zip holds Tactus, the AgentCore adapter and its dependencies as wheels for the
chosen architecture, the procedure files, and a main.py that starts the runtime app.
Only wheels are installed, so nothing is compiled on the machine that builds the zip,
and a dependency that has no wheel for the architecture fails the build instead of
shipping a zip that cannot start.
"""

import json
import re
import shutil
import importlib.util
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

import tactus

SUPPORTED_ARCHITECTURES = {
    "arm64": {
        "platform_tag": "manylinux2014_aarch64",
        "uv_platform": "aarch64-manylinux_2_17",
        "binary_marker": "aarch64",
        "machine": "aarch64",
    },
    "x86_64": {
        "platform_tag": "manylinux2014_x86_64",
        "uv_platform": "x86_64-manylinux_2_17",
        "binary_marker": "x86_64",
        "machine": "x86_64",
    },
}
DEFAULT_MANYLINUX_VERSION = "2_17"
SUPPORTED_MANYLINUX_VERSIONS = ("2_17", "2_28")
MAXIMUM_ZIP_BYTES = 250 * 1024 * 1024
MAXIMUM_UNPACKED_BYTES = 750 * 1024 * 1024
ENTRY_POINT_PATTERN = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
ADAPTER_DIRECTORY_IN_PACKAGE = Path("tactus") / "adapters" / "agentcore"
SUPPORTED_PYTHON_VERSIONS = ("3.10", "3.11", "3.12", "3.13")
PROCEDURES_DIRECTORY_NAME = "procs"
POLICY_DIRECTORY_NAME = "policy"
MAIN_FILE_NAME = "main.py"

MAIN_FILE_SOURCE = """import os
from pathlib import Path

package_directory = Path(__file__).resolve().parent
configured_procedure_path = os.environ.get("TACTUS_PROCEDURE_PATH", "")
if configured_procedure_path and not os.path.isabs(configured_procedure_path):
    os.environ["TACTUS_PROCEDURE_PATH"] = str(package_directory / configured_procedure_path)
{operator_policy_line}configured_policy_path = os.environ.get("TACTUS_OPERATOR_POLICY_PATH", "")
if configured_policy_path and not os.path.isabs(configured_policy_path):
    os.environ["TACTUS_OPERATOR_POLICY_PATH"] = str(package_directory / configured_policy_path)

from tactus.adapters.agentcore.runtime_app import build_runtime_app_from_environment

app = build_runtime_app_from_environment()

if __name__ == "__main__":
    app.run()
"""

HOST_ENTRY_MAIN_FILE_SOURCE = """import os
from pathlib import Path

package_directory = Path(__file__).resolve().parent
{operator_policy_line}configured_policy_path = os.environ.get("TACTUS_OPERATOR_POLICY_PATH", "")
if configured_policy_path and not os.path.isabs(configured_policy_path):
    os.environ["TACTUS_OPERATOR_POLICY_PATH"] = str(package_directory / configured_policy_path)

from {entry_module} import {entry_attribute} as app

if __name__ == "__main__":
    app.run()
"""

COMPILED_BINARY_PATTERN = re.compile(r"-(aarch64|x86_64)-linux-gnu\.so$")


class PackagingError(RuntimeError):
    pass


@dataclass(frozen=True)
class PackageResult:
    path: Path
    architecture: str
    python_version: str
    size_bytes: int
    file_count: int
    procedure_paths: List[str]
    operator_policy_path: Optional[str] = None
    unpacked_size_bytes: int = 0
    entry_point: Optional[str] = None


def procedure_path_inside_package(procedure_file_name: str) -> str:
    return f"{PROCEDURES_DIRECTORY_NAME}/{procedure_file_name}"


def compiled_binary_architectures(package_directory: Path) -> set:
    architectures = set()
    for candidate in package_directory.rglob("*.so"):
        matched = COMPILED_BINARY_PATTERN.search(candidate.name)
        if matched:
            architectures.add(matched.group(1))
    return architectures


def pip_is_available() -> bool:
    return importlib.util.find_spec("pip") is not None


def pip_platform_tags(architecture: str, manylinux_version: str) -> List[str]:
    """Every platform tag a runtime with this glibc accepts, newest first."""
    machine = SUPPORTED_ARCHITECTURES[architecture]["machine"]
    tags = [SUPPORTED_ARCHITECTURES[architecture]["platform_tag"], f"manylinux_2_17_{machine}"]
    if manylinux_version == "2_28":
        tags.insert(0, f"manylinux_2_28_{machine}")
    return tags


def wheel_install_command(
    target_directory: Path,
    architecture: str,
    python_version: str,
    requirements: Sequence[str],
    manylinux_version: str = DEFAULT_MANYLINUX_VERSION,
) -> List[str]:
    """pip when this Python has it, otherwise uv (a uv-made virtual environment has no pip)."""
    if pip_is_available():
        platform_arguments: List[str] = []
        if manylinux_version == DEFAULT_MANYLINUX_VERSION:
            platform_arguments = [
                "--platform",
                SUPPORTED_ARCHITECTURES[architecture]["platform_tag"],
            ]
        else:
            for platform_tag in pip_platform_tags(architecture, manylinux_version):
                platform_arguments += ["--platform", platform_tag]
        return [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--quiet",
            "--target",
            str(target_directory),
            *platform_arguments,
            "--python-version",
            python_version,
            "--implementation",
            "cp",
            "--only-binary=:all:",
            *requirements,
        ]
    uv_executable = shutil.which("uv")
    if uv_executable is None:
        raise PackagingError(
            "packaging needs pip or uv to download wheels, and this Python has neither. "
            f"Install pip into it ({sys.executable} -m ensurepip) or install uv."
        )
    return [
        uv_executable,
        "pip",
        "install",
        "--quiet",
        "--python",
        sys.executable,
        "--target",
        str(target_directory),
        "--python-platform",
        f"{SUPPORTED_ARCHITECTURES[architecture]['machine']}-manylinux_{manylinux_version}",
        "--python-version",
        python_version,
        "--only-binary",
        ":all:",
        *requirements,
    ]


def install_wheels_for(
    target_directory: Path,
    architecture: str,
    python_version: str,
    requirements: Sequence[str],
    manylinux_version: str = DEFAULT_MANYLINUX_VERSION,
) -> None:
    platform_tag = SUPPORTED_ARCHITECTURES[architecture]["platform_tag"]
    command = wheel_install_command(
        target_directory, architecture, python_version, requirements, manylinux_version
    )
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode != 0:
        raise PackagingError(
            f"could not install wheels for {architecture} ({platform_tag}) and Python "
            f"{python_version} with {Path(command[0]).name}. A dependency may have no wheel for "
            f"this architecture; the installer said:\n{completed.stderr.strip()}"
        )


def source_checkout_root() -> Optional[Path]:
    """The checkout Tactus is imported from, when it runs from source rather than a release."""
    candidate = Path(tactus.__file__).resolve().parent.parent
    if (candidate / "pyproject.toml").is_file() and (candidate / "tactus").is_dir():
        return candidate
    return None


def wheel_from_checkout(checkout_root: Path, wheel_directory: Path) -> Path:
    if pip_is_available():
        command = [sys.executable, "-m", "pip", "wheel", "--quiet", "--no-deps", str(checkout_root)]
        command += ["-w", str(wheel_directory)]
    elif shutil.which("uv"):
        command = [shutil.which("uv"), "build", "--wheel", "--quiet", "-o", str(wheel_directory)]
        command.append(str(checkout_root))
    else:
        raise PackagingError("building a wheel from the Tactus checkout needs pip or uv")
    completed = subprocess.run(command, capture_output=True, text=True)
    wheels = sorted(wheel_directory.glob("tactus-*.whl"))
    if completed.returncode != 0 or not wheels:
        raise PackagingError(
            f"could not build a wheel from the Tactus checkout {checkout_root}:\n"
            f"{completed.stderr.strip()}"
        )
    return wheels[-1]


def check_adapter_is_packaged(package_directory: Path, tactus_requirement: str) -> None:
    if not (package_directory / ADAPTER_DIRECTORY_IN_PACKAGE).is_dir():
        raise PackagingError(
            f"the Tactus installed from {tactus_requirement!r} has no AgentCore adapter "
            "(tactus/adapters/agentcore), so the runtime could not start. Pass --tactus with a "
            "release or wheel that includes it."
        )


def check_operator_policy(procedure_paths: Sequence[Path], operator_policy_file: Path) -> None:
    """Fail now, not on the runtime, when the operator policy does not parse or fit a procedure."""
    import asyncio

    from tactus.policy.policy_inspection import inspect_procedure_policy

    if not operator_policy_file.is_file():
        raise PackagingError(f"operator policy file not found: {operator_policy_file}")
    for procedure_path in procedure_paths:
        inspected = asyncio.run(
            inspect_procedure_policy(
                Path(procedure_path), operator_policy_file=operator_policy_file
            )
        )
        if inspected.error is not None:
            raise PackagingError(str(inspected.error))


def reactive_procedure_problems(procedure_paths: Sequence[Path]) -> List[str]:
    from tactus.adapters.agentcore.procedure_mode import reactive_procedure_refusal

    problems = []
    for procedure_path in procedure_paths:
        refusal = reactive_procedure_refusal(
            Path(procedure_path).read_text(encoding="utf-8"), Path(procedure_path).name
        )
        if refusal:
            problems.append(refusal)
    return problems


def installed_distribution_direct_url_document() -> Optional[dict]:
    from importlib import metadata

    try:
        raw_document = metadata.distribution("tactus").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    if not raw_document:
        return None
    try:
        return json.loads(raw_document)
    except ValueError:
        return None


def default_tactus_requirement() -> str:
    direct_url_document = installed_distribution_direct_url_document() or {}
    version_control_information = direct_url_document.get("vcs_info")
    if version_control_information and direct_url_document.get("url"):
        system = version_control_information.get("vcs", "git")
        revision = version_control_information.get("commit_id") or version_control_information.get(
            "requested_revision"
        )
        revision_suffix = f"@{revision}" if revision else ""
        return f"tactus[agentcore] @ {system}+{direct_url_document['url']}{revision_suffix}"
    return f"tactus[agentcore]=={tactus.__version__}"


def build_code_package(
    procedure_paths: Sequence[Path],
    output_path: Path,
    *,
    architecture: str = "arm64",
    python_version: str = "3.12",
    tactus_requirement: Optional[str] = None,
    extra_requirements: Sequence[str] = (),
    operator_policy_file: Optional[Path] = None,
    entry_point: Optional[str] = None,
    manylinux_version: str = DEFAULT_MANYLINUX_VERSION,
) -> PackageResult:
    if architecture not in SUPPORTED_ARCHITECTURES:
        raise PackagingError(
            f"architecture must be one of {sorted(SUPPORTED_ARCHITECTURES)}, got {architecture!r}"
        )
    if python_version not in SUPPORTED_PYTHON_VERSIONS:
        raise PackagingError(
            f"python version must be one of {list(SUPPORTED_PYTHON_VERSIONS)}, got {python_version!r}"
        )
    missing = [str(path) for path in procedure_paths if not Path(path).is_file()]
    if missing:
        raise PackagingError(f"procedure files not found: {missing}")
    if manylinux_version not in SUPPORTED_MANYLINUX_VERSIONS:
        raise PackagingError(
            f"manylinux version must be one of {list(SUPPORTED_MANYLINUX_VERSIONS)}, "
            f"got {manylinux_version!r}"
        )
    if entry_point is not None and not ENTRY_POINT_PATTERN.match(entry_point):
        raise PackagingError(
            f"entry point must be module:attribute, such as my_host.runtime:app, got {entry_point!r}"
        )
    if not procedure_paths and entry_point is None:
        raise PackagingError("at least one procedure file is required")
    reactive_problems = reactive_procedure_problems(procedure_paths)
    if reactive_problems:
        raise PackagingError("\n".join(reactive_problems))
    if operator_policy_file is not None:
        check_operator_policy(procedure_paths, Path(operator_policy_file))

    with tempfile.TemporaryDirectory(prefix="tactus-agentcore-package-") as working_directory:
        if tactus_requirement is None:
            checkout_root = source_checkout_root()
            if checkout_root is not None:
                wheel_directory = Path(working_directory) / "wheel"
                wheel_directory.mkdir()
                built_wheel = wheel_from_checkout(checkout_root, wheel_directory)
                tactus_requirement = f"tactus[agentcore] @ {built_wheel.as_uri()}"
            else:
                tactus_requirement = default_tactus_requirement()
        requirements = [tactus_requirement, *extra_requirements]
        package_directory = Path(working_directory) / "package"
        package_directory.mkdir()
        install_wheels_for(
            package_directory, architecture, python_version, requirements, manylinux_version
        )
        check_adapter_is_packaged(package_directory, tactus_requirement)
        found = compiled_binary_architectures(package_directory)
        wrong = found - {SUPPORTED_ARCHITECTURES[architecture]["binary_marker"]}
        if wrong:
            raise PackagingError(
                f"the package for {architecture} contains compiled code for {sorted(wrong)}"
            )
        for pycache in list(package_directory.rglob("__pycache__")):
            shutil.rmtree(pycache, ignore_errors=True)
        procedures_directory = package_directory / PROCEDURES_DIRECTORY_NAME
        procedures_directory.mkdir()
        for procedure_path in procedure_paths:
            shutil.copy(procedure_path, procedures_directory / Path(procedure_path).name)
        operator_policy_line = ""
        packaged_policy_path = None
        if operator_policy_file is not None:
            policy_directory = package_directory / POLICY_DIRECTORY_NAME
            policy_directory.mkdir()
            shutil.copy(operator_policy_file, policy_directory / Path(operator_policy_file).name)
            packaged_policy_path = f"{POLICY_DIRECTORY_NAME}/{Path(operator_policy_file).name}"
            operator_policy_line = (
                f'os.environ.setdefault("TACTUS_OPERATOR_POLICY_PATH", "{packaged_policy_path}")\n'
            )
        main_file_source = MAIN_FILE_SOURCE
        if entry_point is not None:
            entry_module, entry_attribute = entry_point.split(":")
            main_file_source = HOST_ENTRY_MAIN_FILE_SOURCE.replace(
                "{entry_module}", entry_module
            ).replace("{entry_attribute}", entry_attribute)
        (package_directory / MAIN_FILE_NAME).write_text(
            main_file_source.replace("{operator_policy_line}", operator_policy_line)
        )
        unpacked_size_bytes = sum(
            file_path.stat().st_size
            for file_path in package_directory.rglob("*")
            if file_path.is_file()
        )
        if unpacked_size_bytes > MAXIMUM_UNPACKED_BYTES:
            raise PackagingError(
                f"the package is {unpacked_size_bytes / 1_048_576:.0f} MB unpacked, over AgentCore's "
                f"{MAXIMUM_UNPACKED_BYTES // 1_048_576} MB limit for a direct-code deployment. "
                "Remove dependencies or deploy a container."
            )
        result = write_zip(
            package_directory,
            output_path,
            architecture,
            python_version,
            [Path(path).name for path in procedure_paths],
        )
        if result.size_bytes > MAXIMUM_ZIP_BYTES:
            Path(result.path).unlink()
            raise PackagingError(
                f"the zip is {result.size_bytes / 1_048_576:.0f} MB, over AgentCore's "
                f"{MAXIMUM_ZIP_BYTES // 1_048_576} MB limit for a direct-code deployment. "
                "Remove dependencies or deploy a container."
            )
        return PackageResult(
            **{
                **result.__dict__,
                "operator_policy_path": packaged_policy_path,
                "unpacked_size_bytes": unpacked_size_bytes,
                "entry_point": entry_point,
            }
        )


def write_zip(
    package_directory: Path,
    output_path: Path,
    architecture: str,
    python_version: str,
    procedure_file_names: List[str],
) -> PackageResult:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    file_count = 0
    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_path in sorted(package_directory.rglob("*")):
            if file_path.is_file():
                archive.write(file_path, file_path.relative_to(package_directory).as_posix())
                file_count += 1
    return PackageResult(
        path=output_path,
        architecture=architecture,
        python_version=python_version,
        size_bytes=output_path.stat().st_size,
        file_count=file_count,
        procedure_paths=[procedure_path_inside_package(name) for name in procedure_file_names],
    )
