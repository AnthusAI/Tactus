import pytest

from tactus.core.run_budget import RunBudget, RunBudgetExceededError, run_budget_named_by_operator


@pytest.fixture(autouse=True)
def isolated_operator_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("TACTUS_MAX_RUN_TOKENS", raising=False)
    monkeypatch.delenv("TACTUS_MAX_RUN_COST_USD", raising=False)


def test_budget_without_limits_never_refuses():
    budget = RunBudget()
    budget.record_spend(10**9, 10**6)

    budget.refuse_next_model_call_when_exhausted()
    assert not budget.has_any_limit()


def test_token_limit_refuses_once_reached():
    budget = RunBudget(max_total_tokens=100)
    budget.record_spend(60, 0.0)
    budget.refuse_next_model_call_when_exhausted()
    budget.record_spend(40, 0.0)

    with pytest.raises(RunBudgetExceededError, match="token budget exhausted"):
        budget.refuse_next_model_call_when_exhausted()


def test_cost_limit_refuses_once_reached():
    budget = RunBudget(max_cost_usd=0.5)
    budget.record_spend(10, 0.5)

    with pytest.raises(RunBudgetExceededError, match="cost budget exhausted"):
        budget.refuse_next_model_call_when_exhausted()


def test_command_line_beats_environment(monkeypatch):
    monkeypatch.setenv("TACTUS_MAX_RUN_TOKENS", "500")
    monkeypatch.setenv("TACTUS_MAX_RUN_COST_USD", "2.5")

    budget = run_budget_named_by_operator(max_tokens_on_command_line=100)

    assert budget.max_total_tokens == 100
    assert budget.max_cost_usd == 2.5


def test_user_configuration_file_sets_limits(monkeypatch, tmp_path):
    configuration_directory = tmp_path / "home" / ".tactus"
    configuration_directory.mkdir(parents=True)
    (configuration_directory / "config.yml").write_text(
        "run_budget:\n  max_tokens: 1234\n  max_cost_usd: 0.75\n"
    )

    budget = run_budget_named_by_operator()

    assert budget.max_total_tokens == 1234
    assert budget.max_cost_usd == 0.75


@pytest.mark.parametrize("bad_value", ["0", "-5", "lots"])
def test_invalid_limits_are_rejected(monkeypatch, bad_value):
    monkeypatch.setenv("TACTUS_MAX_RUN_TOKENS", bad_value)

    with pytest.raises(ValueError):
        run_budget_named_by_operator()


def agent_that_reports(monkeypatch, total_tokens, total_cost):
    from tactus.dspy.agent import DSPyAgentHandle
    from tactus.protocols.cost import CostStats, UsageStats

    agent = DSPyAgentHandle.__new__(DSPyAgentHandle)
    agent.policy_decision_point = None
    agent.run_budget = None
    monkeypatch.setattr(
        agent,
        "_extract_last_call_stats",
        lambda: (UsageStats(total_tokens=total_tokens), CostStats(total_cost=total_cost)),
    )
    return agent


def test_agents_sharing_a_budget_stop_each_other(monkeypatch):
    shared_budget = RunBudget(max_total_tokens=100)
    first_agent = agent_that_reports(monkeypatch, 70, 0.0)
    second_agent = agent_that_reports(monkeypatch, 70, 0.0)
    first_agent.run_budget = shared_budget
    second_agent.run_budget = shared_budget
    calls_made = []

    first_agent._model_call_under_run_budget(lambda: calls_made.append("first"))
    second_agent._model_call_under_run_budget(lambda: calls_made.append("second"))
    with pytest.raises(RunBudgetExceededError):
        first_agent._model_call_under_run_budget(lambda: calls_made.append("third"))

    assert calls_made == ["first", "second"]


def test_failed_model_call_does_not_spend(monkeypatch):
    budget = RunBudget(max_total_tokens=100)
    agent = agent_that_reports(monkeypatch, 90, 0.0)
    agent.run_budget = budget

    def failing_call():
        raise ConnectionError("provider down")

    with pytest.raises(ConnectionError):
        agent._model_call_under_run_budget(failing_call)

    assert budget.tokens_spent == 0
