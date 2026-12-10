"""
CLI commands for a reactive procedure running as a durable Lambda function: status, stop,
clear-stop and the outbound archive (sent and denied messages).

They read and write the inbox's DynamoDB table directly, as the event forwarder does, so they
need the same table permissions, plus lambda:SendDurableExecutionCallbackSuccess for stop.
"""

import json
from typing import Any, Callable, Optional

import typer
from rich.console import Console

app = typer.Typer(help="Inspect and stop a reactive procedure running on durable Lambda")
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
