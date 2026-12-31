"""
Runs the specifications of the manifest examples against a real model and reports pass rates.

Only examples whose agents all use the gpt-6-luna model are run, so the suite costs little and
the model is the same one the documentation teaches. Each scenario runs several times, and
the report gives the pass rate per example and overall. The exit status is nonzero when the
overall pass rate falls below the threshold or an example produces no result at all.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

MANIFEST_PATH = Path("examples/manifest.yml")
SUITE_MODEL_NAME = "gpt-6-luna"
MODEL_ASSIGNMENT_PATTERN = re.compile(r'\bmodel\s*=\s*"([^"]+)"')
SCENARIO_RESULT_PATTERN = re.compile(
    r"Scenario: (?P<name>[^\n]+)\n\s+Success Rate: (?P<percent>[\d.]+)% \((?P<passed>\d+)/(?P<total>\d+)\)"
)
ACCEPTED_MODEL_NAMES = {SUITE_MODEL_NAME, f"openai/{SUITE_MODEL_NAME}"}


@dataclass
class ExampleResult:
    example: str
    passed_runs: int = 0
    total_runs: int = 0
    scenarios: dict = field(default_factory=dict)
    crashed: bool = False

    @property
    def pass_rate(self) -> float:
        return self.passed_runs / self.total_runs if self.total_runs else 0.0


def parse_scenario_results(test_output: str) -> list[tuple[str, int, int]]:
    return [
        (match.group("name").strip(), int(match.group("passed")), int(match.group("total")))
        for match in SCENARIO_RESULT_PATTERN.finditer(test_output)
    ]


def uses_only_suite_model(example_source: str) -> bool:
    model_names = MODEL_ASSIGNMENT_PATTERN.findall(example_source)
    return bool(model_names) and all(name in ACCEPTED_MODEL_NAMES for name in model_names)


def has_specifications(example_source: str) -> bool:
    return "Specification(" in example_source or "Specifications(" in example_source


def select_examples(manifest_path: Path, examples_directory: Path) -> list[Path]:
    manifest = yaml.safe_load(manifest_path.read_text())
    entries = list(manifest.get("examples", [])) + list(manifest.get("real_model_only", []))
    selected = []
    for entry in entries:
        relative_path = entry if isinstance(entry, str) else entry["file"]
        example_path = examples_directory / relative_path
        example_source = example_path.read_text()
        if has_specifications(example_source) and uses_only_suite_model(example_source):
            selected.append(example_path)
    return selected


def run_example(example_path: Path, runs_per_scenario: int, timeout_seconds: int) -> ExampleResult:
    result = ExampleResult(example=example_path.name)
    try:
        completed = subprocess.run(
            ["tactus", "test", str(example_path), "--runs", str(runs_per_scenario)],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        test_output = completed.stdout + completed.stderr
    except subprocess.TimeoutExpired:
        result.crashed = True
        return result

    for scenario_name, passed, total in parse_scenario_results(test_output):
        result.scenarios[scenario_name] = {"passed": passed, "total": total}
        result.passed_runs += passed
        result.total_runs += total
    result.crashed = result.total_runs == 0
    return result


def render_markdown_report(
    results: list[ExampleResult], overall_rate: float, threshold: float
) -> str:
    lines = [
        f"## Real-model suite ({SUITE_MODEL_NAME})",
        "",
        f"Overall pass rate: **{overall_rate:.1%}** (threshold {threshold:.0%})",
        "",
        "| Example | Pass rate | Runs passed |",
        "| --- | --- | --- |",
    ]
    for result in sorted(results, key=lambda each: each.pass_rate):
        status = "no result" if result.crashed else f"{result.pass_rate:.0%}"
        lines.append(f"| {result.example} | {status} | {result.passed_runs}/{result.total_runs} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    argument_parser = argparse.ArgumentParser(description=__doc__)
    argument_parser.add_argument("--runs-per-scenario", type=int, default=3)
    argument_parser.add_argument("--threshold", type=float, default=0.8)
    argument_parser.add_argument("--timeout-seconds", type=int, default=600)
    argument_parser.add_argument("--report-path", default="real-model-report.json")
    parsed_arguments = argument_parser.parse_args()

    if not os.environ.get("OPENAI_API_KEY"):
        print("OPENAI_API_KEY is not set; the real-model suite cannot run.")
        return 2

    examples = select_examples(MANIFEST_PATH, MANIFEST_PATH.parent)
    results = [
        run_example(example, parsed_arguments.runs_per_scenario, parsed_arguments.timeout_seconds)
        for example in examples
    ]

    total_runs = sum(result.total_runs for result in results)
    overall_rate = sum(result.passed_runs for result in results) / total_runs if total_runs else 0.0
    markdown_report = render_markdown_report(results, overall_rate, parsed_arguments.threshold)
    print(markdown_report)

    Path(parsed_arguments.report_path).write_text(
        json.dumps(
            {"overall_pass_rate": overall_rate, "examples": [asdict(r) for r in results]}, indent=2
        )
    )
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a") as summary_file:
            summary_file.write(markdown_report)

    any_example_without_result = any(result.crashed for result in results)
    return 1 if overall_rate < parsed_arguments.threshold or any_example_without_result else 0


if __name__ == "__main__":
    sys.exit(main())
