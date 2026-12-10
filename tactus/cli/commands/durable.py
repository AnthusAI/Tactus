"""
CLI commands for procedures running as durable Lambda functions.

- runs, stop-runs: executions still in flight, and the function version each is pinned to.
  A paused execution resumes on the version it started on, with that version's policy, so
  after tightening a policy you stop (or let finish) the runs on older versions.
- status, stop, clear-stop, outbox: a reactive procedure's inbox and outbound archive.

They read and write the inbox's DynamoDB table directly, as the event forwarder does, so they
need the same table permissions, plus lambda:SendDurableExecutionCallbackSuccess for stop.
"""

import json
from typing import Any, Callable, Optional

import typer
from rich.console import Console

app = typer.Typer(help="Inspect and stop procedures running on durable Lambda")
console = Console()

TABLE_HELP = "The inbox's DynamoDB table (TACTUS_REACTIVE_TABLE_NAME of the function)"
INBOX_HELP = "The inbox id (TACTUS_REACTIVE_INBOX_ID; by default the procedure file name)"
REGION_HELP = "AWS region; defaults to AWS_REGION, then the profile's region"


def _region_or_default(region: Optional[str]) -> Optional[str]:
    import os

    return region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")


def open_store(table: str, inbox_id: str, region: Optional[str]) -> Any:
    try:
        import boto3

        from tactus.adapters.aws_durable.reactive_dynamodb_store import DynamoDbReactiveStore
    except ImportError as import_error:
        console.print(f"[red]Error:[/red] {import_error}. Install tactus[aws-durable].")
        raise typer.Exit(1)
    dynamodb = boto3.resource("dynamodb", region_name=_region_or_default(region))
    return DynamoDbReactiveStore(dynamodb.Table(table), inbox_id)


def lambda_client(region: Optional[str]) -> Any:
    import boto3

    return boto3.client("lambda", region_name=_region_or_default(region))


def reactive_status(store: Any) -> dict[str, Any]:
    wake = store.read_wake_callback()
    archived = store.archived_outbound()
    return {
        "stop_requested": store.is_stop_requested(),
        "idle_waiting_for_events": wake is not None,
        "pending_events": store.pending_event_count(),
        "queued_outbound_messages": store.queued_outbound_count(),
        "sent_messages_in_archive": sum(1 for entry in archived if entry.get("status") != "denied"),
        "denied_messages_in_archive": sum(
            1 for entry in archived if entry.get("status") == "denied"
        ),
    }


def stop_reactive_execution(store: Any, client_factory: Callable[[], Any]) -> dict[str, Any]:
    from tactus.adapters.aws_durable.reactive_forwarder import (
        InboxForwarder,
        lambda_callback_completer,
    )

    result = InboxForwarder(store, lambda_callback_completer(client_factory())).request_stop()
    return {
        "stop_requested": True,
        "woke_execution": result.completed_callback_id is not None,
        "callback_already_gone": result.callback_already_gone,
    }


@app.command("status")
def status_command(
    table: str = typer.Option(..., "--table", help=TABLE_HELP),
    inbox_id: str = typer.Option(..., "--inbox-id", help=INBOX_HELP),
    region: Optional[str] = typer.Option(None, "--region", help=REGION_HELP),
):
    """Show whether the execution is idle, what is queued, and whether a stop is pending."""
    console.print_json(json.dumps(reactive_status(open_store(table, inbox_id, region))))


@app.command("stop")
def stop_command(
    table: str = typer.Option(..., "--table", help=TABLE_HELP),
    inbox_id: str = typer.Option(..., "--inbox-id", help=INBOX_HELP),
    region: Optional[str] = typer.Option(None, "--region", help=REGION_HELP),
):
    """Ask the execution to stop and wake it if it is idle. It finishes the handler in flight."""
    store = open_store(table, inbox_id, region)
    outcome = stop_reactive_execution(store, lambda: lambda_client(region))
    console.print_json(json.dumps(outcome))
    console.print(
        "The stop flag stays in the table; run 'tactus durable clear-stop' before starting a "
        "new execution on this inbox."
    )


@app.command("clear-stop")
def clear_stop_command(
    table: str = typer.Option(..., "--table", help=TABLE_HELP),
    inbox_id: str = typer.Option(..., "--inbox-id", help=INBOX_HELP),
    region: Optional[str] = typer.Option(None, "--region", help=REGION_HELP),
):
    """Forget a stop request so that a new execution can run on this inbox."""
    open_store(table, inbox_id, region).clear_stop_request()
    console.print("Stop request cleared.")


@app.command("outbox")
def outbox_command(
    table: str = typer.Option(..., "--table", help=TABLE_HELP),
    inbox_id: str = typer.Option(..., "--inbox-id", help=INBOX_HELP),
    region: Optional[str] = typer.Option(None, "--region", help=REGION_HELP),
    denied_only: bool = typer.Option(False, "--denied", help="Only messages a policy denied"),
):
    """List settled outbound messages: sent ones, and denied ones with the rule that denied them."""
    entries = open_store(table, inbox_id, region).archived_outbound()
    if denied_only:
        entries = [entry for entry in entries if entry.get("status") == "denied"]
    console.print_json(json.dumps(entries, default=str))


IN_FLIGHT_STATUSES = ["RUNNING", "PAUSING", "PAUSED"]
FUNCTION_HELP = "The durable function's name or ARN, without a version or alias"
ALIAS_HELP = "The alias new runs are started on; runs on any other version are 'older'"


def version_of_execution(durable_execution_arn: str) -> str:
    """arn:aws:lambda:<region>:<account>:function:<name>:<version>/durable-execution/... -> version"""
    function_part = durable_execution_arn.split("/durable-execution/", 1)[0]
    return function_part.rsplit(":", 1)[-1]


def in_flight_runs(client: Any, function_name: str) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    # The API filters by one status per call.
    for status in IN_FLIGHT_STATUSES:
        request: dict[str, Any] = {"FunctionName": function_name, "Statuses": [status]}
        while True:
            page = client.list_durable_executions_by_function(**request)
            for execution in page.get("DurableExecutions", []):
                runs.append(
                    {
                        "name": execution.get("DurableExecutionName"),
                        "arn": execution["DurableExecutionArn"],
                        "status": execution.get("Status"),
                        "version": version_of_execution(execution["DurableExecutionArn"]),
                        "started": str(execution.get("StartTimestamp")),
                    }
                )
            marker = page.get("NextMarker")
            if not marker:
                break
            request["Marker"] = marker
    return runs


def runs_with_current_version(client: Any, function_name: str, alias: str) -> tuple[str, list]:
    current_version = client.get_alias(FunctionName=function_name, Name=alias)["FunctionVersion"]
    runs = in_flight_runs(client, function_name)
    for run in runs:
        run["on_current_version"] = run["version"] == current_version
    return current_version, runs


@app.command("runs")
def runs_command(
    function_name: str = typer.Option(..., "--function", help=FUNCTION_HELP),
    alias: str = typer.Option("live", "--alias", help=ALIAS_HELP),
    region: Optional[str] = typer.Option(None, "--region", help=REGION_HELP),
):
    """List executions still in flight, with the version (code and policy) each will resume on."""
    current_version, runs = runs_with_current_version(lambda_client(region), function_name, alias)
    console.print_json(
        json.dumps({"alias": alias, "current_version": current_version, "runs": runs})
    )
    older = [run for run in runs if not run["on_current_version"]]
    if older:
        console.print(
            f"[yellow]{len(older)} run(s) will resume on an older version, under that version's "
            "policy, not the current one.[/yellow] Stop them with "
            f"'tactus durable stop-runs --function {function_name} --older-than-alias'."
        )


@app.command("stop-runs")
def stop_runs_command(
    function_name: str = typer.Option(..., "--function", help=FUNCTION_HELP),
    alias: str = typer.Option("live", "--alias", help=ALIAS_HELP),
    older_than_alias: bool = typer.Option(
        False, "--older-than-alias", help="Stop every in-flight run not on the alias's version"
    ),
    execution_names: list[str] = typer.Option(
        [], "--execution", help="Stop this execution (by name); repeatable"
    ),
    yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation"),
    region: Optional[str] = typer.Option(None, "--region", help=REGION_HELP),
):
    """Stop in-flight executions. A stopped execution does not resume and cannot be restarted;
    start a new one (on the current version) if the work still has to be done."""
    if not older_than_alias and not execution_names:
        console.print("[red]Error:[/red] pass --older-than-alias or --execution <name>.")
        raise typer.Exit(2)
    client = lambda_client(region)
    current_version, runs = runs_with_current_version(client, function_name, alias)
    chosen = [
        run
        for run in runs
        if (older_than_alias and not run["on_current_version"]) or run["name"] in execution_names
    ]
    if not chosen:
        console.print(f"Nothing to stop (alias {alias} is on version {current_version}).")
        return
    for run in chosen:
        console.print(f"  {run['name']}  version {run['version']}  {run['status']}")
    if not yes and not typer.confirm(f"Stop these {len(chosen)} execution(s)?"):
        raise typer.Exit(1)
    for run in chosen:
        client.stop_durable_execution(
            DurableExecutionArn=run["arn"],
            Error={
                "ErrorType": "StoppedByOperator",
                "ErrorMessage": f"Stopped so that no run continues on version {run['version']} "
                f"after {alias} moved to version {current_version}",
            },
        )
        console.print(f"Stopped {run['name']}.")
