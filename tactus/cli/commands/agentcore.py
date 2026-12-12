"""
CLI commands that package, deploy, invoke and delete a procedure on Amazon Bedrock AgentCore.
"""

import json
import os
import uuid
from pathlib import Path
from typing import Any, List, Optional

import typer
from rich.console import Console

app = typer.Typer(help="Package, deploy, invoke and delete a procedure on AgentCore Runtime")
console = Console()

DEFAULT_DEPLOYMENT_RECORD = Path("agentcore-deployment.json")
ARCHITECTURE_HELP = "CPU architecture of the runtime: arm64 (default, cheaper) or x86_64"


def exit_with_error(message: str) -> None:
    console.print(f"[red]Error:[/red] {message}")
    raise typer.Exit(1)


def adapter_or_exit():
    try:
        import tactus.adapters.agentcore  # noqa: F401
    except ImportError as import_error:
        exit_with_error(str(import_error))


@app.command("package")
def package_command(
    procedure_files: Optional[List[Path]] = typer.Argument(
        None, help="Procedure files to include. Optional with --entry-point."
    ),
    output: Path = typer.Option(Path("tactus-agentcore.zip"), "--output", "-o"),
    architecture: str = typer.Option("arm64", "--arch", help=ARCHITECTURE_HELP),
    python_version: str = typer.Option("3.12", "--python"),
    tactus_requirement: Optional[str] = typer.Option(
        None,
        "--tactus",
        help="pip requirement for Tactus, such as a wheel path. Default: a wheel built from the checkout Tactus runs from, the git URL and commit Tactus was installed from, or the installed release.",
    ),
    operator_policy: Optional[Path] = typer.Option(
        None,
        "--operator-policy",
        help="Dogwood operator policy file to package. Every run on the runtime is checked "
        "against it as well as the procedure's own Policy block.",
    ),
    extra_requirements: List[str] = typer.Option(
        [],
        "--requirement",
        "-r",
        help="A further pip requirement to package, such as the host application and its "
        "tools. Repeat it for several.",
    ),
    entry_point: Optional[str] = typer.Option(
        None,
        "--entry-point",
        help="module:attribute of a BedrockAgentCoreApp that a packaged requirement provides. "
        "main.py then starts that application in place of the Tactus runtime app.",
    ),
    manylinux_version: str = typer.Option(
        "2_17",
        "--manylinux",
        help="Newest manylinux (glibc) version whose wheels are accepted: 2_17 or 2_28. "
        "Use 2_28 when a dependency publishes no older wheel.",
    ),
):
    """Build the direct-code zip for AgentCore Runtime."""
    adapter_or_exit()
    from tactus.adapters.agentcore.packaging import PackagingError, build_code_package

    try:
        result = build_code_package(
            procedure_files or [],
            output,
            architecture=architecture,
            python_version=python_version,
            tactus_requirement=tactus_requirement,
            operator_policy_file=operator_policy,
            extra_requirements=extra_requirements,
            entry_point=entry_point,
            manylinux_version=manylinux_version,
        )
    except PackagingError as error:
        exit_with_error(str(error))
    console.print(
        f"Built {result.path} for {result.architecture}: "
        f"{result.size_bytes / 1_000_000:.1f} MB, {result.file_count} files"
    )
    console.print(
        f"  zip {result.size_bytes / 1_048_576:.0f} of 250 MB allowed, "
        f"unpacked {result.unpacked_size_bytes / 1_048_576:.0f} of 750 MB allowed"
    )
    if result.entry_point:
        console.print(f"  entry point: {result.entry_point}")
    for procedure_path in result.procedure_paths:
        console.print(f"  procedure: {procedure_path}")
    if result.operator_policy_path:
        console.print(f"  operator policy: {result.operator_policy_path}")


@app.command("deploy")
def deploy_command(
    package: Path = typer.Argument(..., help="Zip built by `tactus agentcore package`"),
    procedure: str = typer.Option(
        ..., "--procedure", help="Path inside the zip, such as procs/a.tac"
    ),
    runtime_role: str = typer.Option(..., "--runtime-role", help="ARN of the execution role"),
    bucket: str = typer.Option(..., "--bucket", help="S3 bucket for the code zip"),
    region: str = typer.Option(..., "--region"),
    architecture: str = typer.Option("arm64", "--arch", help=ARCHITECTURE_HELP),
    scheduler_role: Optional[str] = typer.Option(None, "--scheduler-role"),
    environment_names: List[str] = typer.Option(
        [],
        "--env",
        help="Name of an environment variable to copy into the runtime, such as OPENAI_API_KEY. "
        "The value is read from this process and is never printed or saved in the record.",
    ),
    short_run_session: bool = typer.Option(
        False,
        "--short-run-session",
        help="Treat each invocation of a runtime session as one short run of a reactive agent. "
        "The session keeps its State, conversation history and policy history between "
        "invocations. See docs/REACTIVE_AGENTS.md.",
    ),
    tick_every_minutes: Optional[int] = typer.Option(
        None,
        "--tick-every-minutes",
        help="Create a recurring EventBridge Scheduler schedule that invokes --tick-session-id "
        'with {"input": {"kind": "tick"}} every N minutes. Needs --scheduler-role.',
    ),
    tick_session_id: Optional[str] = typer.Option(
        None,
        "--tick-session-id",
        help="The runtime session the tick schedule invokes: the agent's identity, at least "
        "33 characters.",
    ),
    name: Optional[str] = typer.Option(
        None,
        "--name",
        help="Label for the runtime and memory names (default: the procedure's file name). "
        "Names always start with tactus_agentcore_, which the deployer IAM policy relies on.",
    ),
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
):
    """Create the memory and runtime for a package and wait until it is ready (5 to 9 minutes)."""
    adapter_or_exit()
    from tactus.adapters.agentcore.deployment import AgentCoreDeployer

    missing = [variable for variable in environment_names if variable not in os.environ]
    if missing:
        exit_with_error(f"environment variables not set: {missing}")
    if record_path.exists():
        exit_with_error(
            f"{record_path} already exists and lists a deployment. Destroy it, use "
            "`tactus agentcore update` to replace its code, or pass another --record."
        )
    from tactus.adapters.agentcore.deployment import DeploymentError

    try:
        record = AgentCoreDeployer(region, report=console.print).deploy(
            package,
            procedure,
            architecture=architecture,
            runtime_role_arn=runtime_role,
            bucket=bucket,
            label=name or Path(procedure).stem,
            scheduler_role_arn=scheduler_role,
            tick_every_minutes=tick_every_minutes,
            tick_session_id=tick_session_id,
            extra_environment={
                **{variable: os.environ[variable] for variable in environment_names},
                **({"TACTUS_SHORT_RUN_SESSION": "true"} if short_run_session else {}),
            },
        )
    except DeploymentError as error:
        exit_with_error(f"deploy failed and what it had created was deleted: {error}")
    record.save(record_path)
    console.print(f"Deployed {record.name} ({record.architecture}). Record saved to {record_path}")
    console.print(f"  runtime: {record.runtime_arn}")
    for schedule_name in record.created_schedule_names:
        console.print(f"  tick schedule: {schedule_name}")


@app.command("update")
def update_command(
    package: Path = typer.Argument(..., help="Zip built by `tactus agentcore package`"),
    procedure: Optional[str] = typer.Option(
        None, "--procedure", help="Path inside the zip to run instead (default: unchanged)"
    ),
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
    stop_sessions: List[str] = typer.Option(
        [],
        "--stop-session",
        help="A session to stop once the update is done, so its next invocation runs the new "
        "code and policy (repeatable). Warm sessions otherwise keep the old code.",
    ),
):
    """Replace a deployed runtime's code, keeping its memory, role and environment."""
    adapter_or_exit()
    from tactus.adapters.agentcore.deployment import (
        AgentCoreDeployer,
        DeploymentError,
        DeploymentRecord,
    )

    record = DeploymentRecord.load(record_path)
    try:
        AgentCoreDeployer(record.region, report=console.print).update_code(
            record, package, procedure
        )
    except DeploymentError as error:
        exit_with_error(str(error))
    finally:
        record.save(record_path)
    console.print(f"Updated {record.name}. New sessions run the new code.")
    for session in stop_sessions:
        stop_runtime_session(record, session)
    if not stop_sessions:
        console.print(
            "A session that is still warm keeps the old code (and the old policy) until it "
            "ends: run 'tactus agentcore stop-session --session <id>' for each active session, "
            "or pass --stop-session <id> to update."
        )


@app.command("invoke")
def invoke_command(
    payload: str = typer.Argument("{}", help="JSON invocation payload"),
    session: Optional[str] = typer.Option(None, "--session", help="Session id (default: new)"),
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
):
    """Invoke the deployed runtime and print the outcome."""
    adapter_or_exit()
    from tactus.adapters.agentcore.deployment import AgentCoreDeployer, DeploymentRecord

    record = DeploymentRecord.load(record_path)
    session_id = session or str(uuid.uuid4())
    outcome = AgentCoreDeployer(record.region).invoke(
        record.runtime_arn, session_id, json.loads(payload)
    )
    console.print(f"session: {session_id}")
    console.print_json(json.dumps(outcome))


@app.command("destroy")
def destroy_command(
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
):
    """Delete the runtime, memory, code, schedules and log groups that a deployment created."""
    adapter_or_exit()
    from tactus.adapters.agentcore.deployment import AgentCoreDeployer, DeploymentRecord

    from tactus.adapters.agentcore.deployment import DeploymentError

    if not record_path.exists():
        console.print(f"Nothing to delete: {record_path} does not exist (already destroyed?).")
        return
    record = DeploymentRecord.load(record_path)
    try:
        AgentCoreDeployer(record.region).destroy(record)
    except DeploymentError as error:
        record.save(record_path)
        exit_with_error(
            f"some resources were not deleted: {error}. {record_path} now lists only what is "
            "left; run destroy again once the cause is fixed."
        )
    record_path.unlink()
    console.print(f"Deleted {record.name}")


@app.command("tick-schedule")
def tick_schedule_command(
    pause: bool = typer.Option(
        False, "--pause", help="Stop the ticks without deleting the schedule"
    ),
    resume: bool = typer.Option(False, "--resume", help="Start the ticks again"),
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
):
    """Pause or resume the recurring tick schedule that `deploy --tick-every-minutes` created."""
    adapter_or_exit()
    from tactus.adapters.agentcore.deployment import AgentCoreDeployer, DeploymentRecord
    from tactus.adapters.agentcore.tick_scheduler import DISABLED_STATE, ENABLED_STATE

    if pause == resume:
        exit_with_error("pass exactly one of --pause and --resume")
    record = DeploymentRecord.load(record_path)
    changed = AgentCoreDeployer(record.region).set_tick_schedules_state(
        record, DISABLED_STATE if pause else ENABLED_STATE
    )
    if not changed:
        exit_with_error(f"{record_path} lists no tick schedule")
    verb = "Paused" if pause else "Resumed"
    for schedule_name in changed:
        console.print(f"{verb} {schedule_name}")


def runtime_log_group_name(runtime_id: str) -> str:
    return f"/aws/bedrock-agentcore/runtimes/{runtime_id}-DEFAULT"


def readable_timestamp(timestamp) -> str:
    from datetime import datetime, timezone

    try:
        return datetime.fromtimestamp(int(timestamp), tz=timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%SZ"
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return str(timestamp)


def describe_policy_event(policy_event: dict) -> str:
    if policy_event.get("record_type") == "policy_fingerprints":
        layers = ", ".join(sorted((policy_event.get("fingerprints_by_layer") or {}).keys()))
        return f"{readable_timestamp(policy_event.get('timestamp'))}  policy in force: {layers}"
    verdicts = policy_event.get("verdicts_by_layer") or {}
    combined = "deny" if "deny" in verdicts.values() else "allow"
    deciding_rules = policy_event.get("deciding_rules_by_layer") or {}
    layers = ", ".join(
        f"{layer}: {verdict}"
        + (f" by {', '.join(deciding_rules[layer])}" if deciding_rules.get(layer) else "")
        for layer, verdict in verdicts.items()
    )
    kind = str(policy_event.get("kind") or "event")
    when = readable_timestamp(policy_event.get("timestamp"))
    action = f"{policy_event.get('action_group')}.{policy_event.get('action_name')}"
    who = policy_event.get("agent_name") or "procedure code"
    arguments = json.dumps(policy_event.get("input") or {}, default=str)
    if kind == "request":
        return f"{when}  {combined:5}  {action} by {who} {arguments} ({layers})"
    return f"{when}  {kind:5}  {action} by {who}"


@app.command("policy-history")
def policy_history_command(
    session: str = typer.Option(..., "--session", help="The runtimeSessionId you invoked with"),
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
    procedure: Optional[str] = typer.Option(
        None, "--procedure", help="Procedure file in the zip, if not the deployed default"
    ),
    denied_only: bool = typer.Option(False, "--denied", help="Only actions a policy denied"),
):
    """Print a session's policy history from AgentCore Memory: every decision and outcome."""
    adapter_or_exit()
    from tactus.adapters.agentcore.deployment import DeploymentRecord
    from tactus.adapters.agentcore.invocation_handler import procedure_identifier_for_session
    from tactus.adapters.agentcore.memory_storage import AgentCoreMemoryStorage

    record = DeploymentRecord.load(record_path)
    if not record.memory_id:
        exit_with_error(f"{record_path} names no memory")
    procedure_name = Path(procedure or record.procedure_path or "").stem
    storage = AgentCoreMemoryStorage(record.memory_id, region_name=record.region)
    events = storage.load_policy_events(procedure_identifier_for_session(procedure_name, session))
    if denied_only:
        events = [
            event
            for event in events
            if event.get("kind") == "request"
            and "deny" in (event.get("verdicts_by_layer") or {}).values()
        ]
    if not events:
        console.print("No policy events for this session.")
        return
    for policy_event in events:
        console.print(describe_policy_event(policy_event), markup=False)


@app.command("logs")
def logs_command(
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
    since_minutes: int = typer.Option(60, "--since", help="How many minutes back to read"),
    policy_only: bool = typer.Option(False, "--policy", help="Only [POLICY] lines"),
    session: Optional[str] = typer.Option(None, "--session", help="Only this session's lines"),
):
    """Print the runtime's CloudWatch log lines, optionally only policy decisions."""
    adapter_or_exit()
    import time

    import boto3

    from tactus.adapters.agentcore.deployment import DeploymentRecord

    record = DeploymentRecord.load(record_path)
    if not record.runtime_id:
        exit_with_error(f"{record_path} names no runtime")
    logs = boto3.client("logs", region_name=record.region)
    request = {
        "logGroupName": runtime_log_group_name(record.runtime_id),
        "startTime": int((time.time() - since_minutes * 60) * 1000),
    }
    if policy_only:
        request["filterPattern"] = '"[POLICY]"'
    paginator = logs.get_paginator("filter_log_events")
    printed = 0
    try:
        for page in paginator.paginate(**request):
            for log_event in page.get("events", []):
                message = log_event.get("message", "").rstrip()
                if (
                    session
                    and session not in message
                    and session not in log_event.get("logStreamName", "")
                ):
                    continue
                console.print(message, markup=False, highlight=False)
                printed += 1
    except logs.exceptions.ResourceNotFoundException:
        exit_with_error(f"log group {request['logGroupName']} does not exist yet")
    if not printed:
        console.print("No matching log lines.")


@app.command("stop-session")
def stop_session_command(
    session: str = typer.Option(..., "--session", help="The runtimeSessionId to stop"),
    record_path: Path = typer.Option(DEFAULT_DEPLOYMENT_RECORD, "--record"),
):
    """End a runtime session so its next invocation starts on the current code.

    After `update`, a session that is still warm keeps running the old code. Stopping it
    loses nothing: the session's state, conversation and policy history are in Memory.
    """
    adapter_or_exit()
    from tactus.adapters.agentcore.deployment import DeploymentRecord

    stop_runtime_session(DeploymentRecord.load(record_path), session)


def stop_runtime_session(record: Any, session: str) -> None:
    import boto3

    client = boto3.client("bedrock-agentcore", region_name=record.region)
    try:
        client.stop_runtime_session(agentRuntimeArn=record.runtime_arn, runtimeSessionId=session)
    except client.exceptions.ResourceNotFoundException:
        console.print(
            f"Session {session} is not running; its next invocation uses the current code."
        )
        return
    console.print(f"Stopped session {session}. Its next invocation starts on the current code.")
