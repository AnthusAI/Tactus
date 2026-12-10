import subprocess
import sys
import textwrap
from pathlib import Path


def run_python(program: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(program)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_core_tactus_imports_never_load_the_aws_durable_sdk():
    completed = run_python("""
        import sys
        import tactus
        import tactus.adapters
        import tactus.core.runtime
        import tactus.core.execution_context
        loaded = [name for name in sys.modules if name.startswith("aws_durable_execution")]
        print(loaded)
        """)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"


def test_core_tactus_imports_succeed_when_the_sdk_is_not_installed():
    completed = run_python("""
        import sys
        sys.modules["aws_durable_execution_sdk_python"] = None
        import tactus
        import tactus.adapters
        import tactus.core.runtime
        print("imported")
        """)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "imported"


def test_adapter_import_explains_the_missing_extra():
    completed = run_python("""
        import sys
        sys.modules["aws_durable_execution_sdk_python"] = None
        try:
            import tactus.adapters.aws_durable
        except ImportError as error:
            print(error)
        """)
    assert "tactus[aws-durable]" in completed.stdout


def test_core_reactive_imports_never_load_the_aws_sdk_or_the_durable_reactive_modules():
    completed = run_python("""
        import sys
        import tactus.reactive
        import tactus.core.runtime
        loaded = [
            name
            for name in sys.modules
            if name.startswith(("aws_durable_execution", "boto3", "botocore"))
            or name.startswith("tactus.adapters.aws_durable")
        ]
        print(loaded)
        """)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"


def test_reactive_durable_modules_import_boto3_only_inside_the_entry_point_function():
    adapter_directory = Path(__file__).resolve().parents[3] / "tactus" / "adapters" / "aws_durable"
    top_level_boto_imports = [
        module_path.name
        for module_path in adapter_directory.glob("reactive_*.py")
        if any(
            line.startswith(("import boto3", "from boto3", "import botocore", "from botocore"))
            for line in module_path.read_text().splitlines()
        )
    ]
    assert top_level_boto_imports == []
