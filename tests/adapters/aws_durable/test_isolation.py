import subprocess
import sys
import textwrap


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
