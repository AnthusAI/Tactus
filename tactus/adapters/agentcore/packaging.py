"""Builds the direct-code zip that AgentCore Runtime runs, for Arm64 or x86_64.

The zip holds Tactus, the AgentCore adapter and its dependencies as wheels for the
chosen architecture, the procedure files, and a main.py that starts the runtime app.
Only wheels are installed, so nothing is compiled on the machine that builds the zip,
and a dependency that has no wheel for the architecture fails the build instead of
shipping a zip that cannot start.
"""

import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

import tactus

SUPPORTED_ARCHITECTURES = {
    "arm64": {"platform_tag": "manylinux2014_aarch64", "binary_marker": "aarch64"},
    "x86_64": {"platform_tag": "manylinux2014_x86_64", "binary_marker": "x86_64"},
}
SUPPORTED_PYTHON_VERSIONS = ("3.10", "3.11", "3.12", "3.13")
PROCEDURES_DIRECTORY_NAME = "procs"
MAIN_FILE_NAME = "main.py"

MAIN_FILE_SOURCE = """import os
from pathlib import Path

package_directory = Path(__file__).resolve().parent
configured_procedure_path = os.environ.get("TACTUS_PROCEDURE_PATH", "")
if configured_procedure_path and not os.path.isabs(configured_procedure_path):
    os.environ["TACTUS_PROCEDURE_PATH"] = str(package_directory / configured_procedure_path)

from tactus.adapters.agentcore.runtime_app import build_runtime_app_from_environment

app = build_runtime_app_from_environment()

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


def procedure_path_inside_package(procedure_file_name: str) -> str:
    return f"{PROCEDURES_DIRECTORY_NAME}/{procedure_file_name}"


def compiled_binary_architectures(package_directory: Path) -> set:
    architectures = set()
    for candidate in package_directory.rglob("*.so"):
        matched = COMPILED_BINARY_PATTERN.search(candidate.name)
        if matched:
            architectures.add(matched.group(1))
    return architectures


def install_wheels_for(
    target_directory: Path,
    architecture: str,
    python_version: str,
    requirements: Sequence[str],
) -> None:
    platform_tag = SUPPORTED_ARCHITECTURES[architecture]["platform_tag"]
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--quiet",
        "--target",
        str(target_directory),
        "--platform",
        platform_tag,
        "--python-version",
        python_version,
        "--implementation",
        "cp",
        "--only-binary=:all:",
        *requirements,
    ]
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode != 0:
        raise PackagingError(
            f"pip could not install wheels for {architecture} ({platform_tag}) and Python "
            f"{python_version}. A dependency may have no wheel for this architecture.\n"
            f"{completed.stderr.strip()}"
        )


def default_tactus_requirement() -> str:
    return f"tactus[agentcore]=={tactus.__version__}"


def build_code_package(
    procedure_paths: Sequence[Path],
    output_path: Path,
    *,
    architecture: str = "arm64",
    python_version: str = "3.12",
    tactus_requirement: Optional[str] = None,
    extra_requirements: Sequence[str] = (),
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
    if not procedure_paths:
        raise PackagingError("at least one procedure file is required")

    requirements = [tactus_requirement or default_tactus_requirement(), *extra_requirements]
    with tempfile.TemporaryDirectory(prefix="tactus-agentcore-package-") as working_directory:
        package_directory = Path(working_directory) / "package"
        package_directory.mkdir()
        install_wheels_for(package_directory, architecture, python_version, requirements)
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
        (package_directory / MAIN_FILE_NAME).write_text(MAIN_FILE_SOURCE)
        return write_zip(
            package_directory,
            output_path,
            architecture,
            python_version,
            [Path(path).name for path in procedure_paths],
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
