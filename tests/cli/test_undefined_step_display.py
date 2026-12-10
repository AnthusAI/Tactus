from types import SimpleNamespace

from tactus.cli import app as cli_app
from tactus.testing.models import FeatureResult, ScenarioResult, StepResult


def test_an_undefined_step_is_named_in_the_test_output(monkeypatch):
    printed = []
    monkeypatch.setattr(
        cli_app.console, "print", lambda *a, **k: printed.append(" ".join(map(str, a)))
    )
    scenario = ScenarioResult(
        name="unknown step",
        status="undefined",
        duration=0.0,
        steps=[
            StepResult(
                keyword="Then", message="the frobnicator should be gleaming", status="undefined"
            )
        ],
    )
    feature = FeatureResult(name="x", status="failed", duration=0.0, scenarios=[scenario])
    result = SimpleNamespace(
        features=[feature],
        total_scenarios=1,
        passed_scenarios=0,
        failed_scenarios=1,
        total_cost=0,
        total_tokens=0,
        total_llm_calls=0,
        total_iterations=0,
        unique_tools_used=[],
    )
    cli_app._display_test_results(result)
    assert any("Undefined step" in line and "frobnicator" in line for line in printed)
