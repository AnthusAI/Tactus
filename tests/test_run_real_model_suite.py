import importlib.util
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_real_model_suite.py"
script_specification = importlib.util.spec_from_file_location("run_real_model_suite", SCRIPT_PATH)
run_real_model_suite = importlib.util.module_from_spec(script_specification)
script_specification.loader.exec_module(run_real_model_suite)


def test_scenario_results_are_parsed_from_test_output():
    test_output = (
        "Scenario: Greeter returns greeting\n"
        "  Success Rate: 66.7% (2/3)\n"
        "  Duration: 0.99s\n"
        "\nScenario: Second one\n  Success Rate: 100.0% (3/3)\n"
    )
    assert run_real_model_suite.parse_scenario_results(test_output) == [
        ("Greeter returns greeting", 2, 3),
        ("Second one", 3, 3),
    ]


def test_example_using_only_the_suite_model_is_selected():
    assert run_real_model_suite.uses_only_suite_model('Agent { model = "gpt-6-luna" }')
    assert run_real_model_suite.uses_only_suite_model('Agent { model = "openai/gpt-6-luna" }')


def test_example_using_another_model_or_none_is_not_selected():
    assert not run_real_model_suite.uses_only_suite_model('Agent { model = "gpt-5-mini" }')
    assert not run_real_model_suite.uses_only_suite_model("Procedure {}")
    assert not run_real_model_suite.uses_only_suite_model(
        'Agent { model = "gpt-6-luna" } Agent { model = "gpt-4o" }'
    )


def test_pass_rate_is_zero_when_nothing_ran():
    assert run_real_model_suite.ExampleResult(example="x.tac").pass_rate == 0.0


def test_real_manifest_selects_at_least_one_example():
    selected = run_real_model_suite.select_examples(Path("examples/manifest.yml"), Path("examples"))
    assert selected
