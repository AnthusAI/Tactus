import json
import subprocess
import sys
from pathlib import Path

LOCAL_HOST_PATH = Path(__file__).resolve().parents[2] / "examples" / "short-run" / "local_host.py"


def run_local_host(storage_directory, *arguments, standard_input=None):
    completed = subprocess.run(
        [
            sys.executable,
            str(LOCAL_HOST_PATH),
            *arguments,
            "--storage",
            str(storage_directory),
            "--mock",
        ],
        input=standard_input,
        capture_output=True,
        text=True,
        check=True,
    )
    return [json.loads(line) for line in completed.stdout.splitlines() if line.startswith("{")]


def test_send_and_tick_share_one_session_across_separate_processes(tmp_path):
    email = json.dumps(
        {
            "kind": "email",
            "id": "m-1",
            "from": "ada@example.org",
            "subject": "Refund",
            "body": "hi",
            "now_epoch": 1700000000,
        }
    )
    sent = run_local_host(tmp_path, "send", email)
    assert sent[0]["result"]["action"] == "replied"
    redelivered = run_local_host(tmp_path, "send", email)
    assert redelivered[0]["result"]["action"] == "duplicate"


def test_watch_handles_each_line_in_order_until_input_ends(tmp_path):
    lines = "\n".join(
        json.dumps(
            {"kind": "email", "id": f"m-{number}", "from": "a@x.org", "subject": "s", "body": "b"}
        )
        for number in (1, 2, 3)
    )
    outcomes = run_local_host(tmp_path, "watch", "--interval", "30", standard_input=lines + "\n")
    assert [outcome["result"]["action"] for outcome in outcomes] == ["replied"] * 3
