"""Feeds newline-delimited JSON events from a text stream into a reactive procedure."""

import json
from dataclasses import dataclass
from typing import Any, Callable, Iterable

EventDeliverer = Callable[[dict[str, Any]], bool]
ProblemReporter = Callable[[str], None]


@dataclass
class JsonLinesDeliveryReport:
    accepted_count: int = 0
    duplicate_count: int = 0
    rejected_count: int = 0


def deliver_json_lines(
    lines: Iterable[str],
    deliver_event: EventDeliverer,
    report_problem: ProblemReporter = lambda problem_text: None,
) -> JsonLinesDeliveryReport:
    """Deliver each non-blank line as one event; a bad line is reported and skipped."""
    delivery_report = JsonLinesDeliveryReport()
    for line_number, raw_line in enumerate(lines, 1):
        line_text = raw_line.strip()
        if not line_text:
            continue
        try:
            event = json.loads(line_text)
            if not isinstance(event, dict):
                raise ValueError("an event must be a JSON object")
            was_accepted = deliver_event(event)
        except (ValueError, TypeError) as rejected_line_error:
            delivery_report.rejected_count += 1
            report_problem(f"line {line_number}: {rejected_line_error}")
            continue
        if was_accepted:
            delivery_report.accepted_count += 1
        else:
            delivery_report.duplicate_count += 1
    return delivery_report
