import pytest

from tactus.decisions.decision_declaration import decision_declaration_from_configuration
from tactus.decisions.question_definitions import (
    DecisionDeclarationError,
    decision_questions_from_definitions,
    question_definition_from_builder_options,
)
from tests.decisions.recorded_provider_responses import triage_configuration, triage_declaration


def question(question_type, options):
    return question_definition_from_builder_options(question_type, options)


def test_instruction_is_the_first_value_or_a_bare_string_or_a_named_field():
    assert question("yes_no", ["Is it urgent?"])["instructions"] == "Is it urgent?"
    assert question("yes_no", "Is it urgent?")["instructions"] == "Is it urgent?"
    assert question("yes_no", {"instructions": "Is it urgent?"})["instructions"] == "Is it urgent?"


@pytest.mark.parametrize(
    "question_type, options, expected_message",
    [
        ("yes_no", [], "needs exactly one instruction"),
        ("yes_no", ["one", "two"], "needs exactly one instruction"),
        ("yes_no", [""], "non-empty string"),
        ("yes_no", {1: "x", "instructions": "y"}, "not both"),
        ("yes_no", {1: "x", "options": ["a", "b"]}, "does not take 'options'"),
        ("box", {1: "x", "levels": ["a", "b"]}, "does not take 'levels'"),
        ("choice", 7, "expects a table"),
    ],
)
def test_builder_rejects_malformed_questions(question_type, options, expected_message):
    with pytest.raises(DecisionDeclarationError, match=expected_message):
        question(question_type, options)


def test_questions_are_ordered_by_name_and_options_alphabetically():
    declaration = triage_declaration()
    assert declaration.question_names == ("queue", "urgency", "wants_refund")
    queue_question = declaration.questions[0]
    assert queue_question.option_names == ("billing", "sales", "technical")
    assert queue_question.options[1].description is None
    assert declaration.questions[1].level_names == ("low", "medium", "high")


def test_options_given_as_a_list_keep_their_order():
    (only_question,) = decision_questions_from_definitions(
        "d", {"q": question("choice", {1: "Which?", "options": ["zeta", {"alpha": "first"}]})}
    )
    assert only_question.option_names == ("zeta", "alpha")
    assert only_question.options[1].description == "first"


@pytest.mark.parametrize(
    "definition, expected_message",
    [
        (question("yes_no", {1: "x", "yes_above": 1.7}), "'yes_above' must be from 0 to 1"),
        (question("yes_no", {1: "x", "yes_above": "high"}), "must be a number"),
        (
            question("yes_no", {1: "x", "yes_above": 0.2, "no_below": 0.6}),
            "must not be greater than",
        ),
        (question("yes_no", {1: "x", "yes": ""}), "'yes' must be a non-empty string"),
        (question("choice", {1: "x"}), "'options' is required"),
        (question("choice", {1: "x", "options": ["only"]}), "at least 2 options"),
        (question("choice", {1: "x", "options": ["a", "a"]}), "more than once"),
        (question("choice", {1: "x", "options": ["a", 3]}), "each entry of 'options'"),
        (question("choice", {1: "x", "options": {"a": 3, "b": "ok"}}), "description of 'a'"),
        (question("choice", {1: "x", "options": ["a", ""]}), "non-empty name"),
        (
            question("choice", {1: "x", "options": [f"option_{n}" for n in range(256)]}),
            "at most 255",
        ),
        (question("score", {1: "x", "levels": ["only"]}), "2 to 10 levels"),
        (question("score", {1: "x", "levels": {"low": "a", "high": "b"}}), "ordered list"),
        ({"type": "yes_no"}, "build a question with"),
    ],
)
def test_declaration_rejects_impossible_questions(definition, expected_message):
    with pytest.raises(DecisionDeclarationError, match=expected_message):
        decision_questions_from_definitions("d", {"q": definition})


def test_questions_must_be_a_table_of_named_questions():
    with pytest.raises(DecisionDeclarationError, match="table of named questions"):
        decision_questions_from_definitions("d", [])
    with pytest.raises(DecisionDeclarationError, match="needs a name"):
        decision_questions_from_definitions("d", {1: question("yes_no", ["x"])})


def test_declaration_requires_a_known_provider_and_a_model():
    configuration = triage_configuration("typesafe", "jev-1.14.0")
    with pytest.raises(DecisionDeclarationError, match="needs a provider and a model"):
        decision_declaration_from_configuration("d", {"questions": configuration["questions"]})
    with pytest.raises(DecisionDeclarationError, match="is not a decision provider"):
        decision_declaration_from_configuration("d", {**configuration, "provider": "acme"})
    with pytest.raises(DecisionDeclarationError, match="does not take 'flavour'"):
        decision_declaration_from_configuration("d", {**configuration, "flavour": "x"})
    with pytest.raises(DecisionDeclarationError, match="requires a configuration table"):
        decision_declaration_from_configuration("d", "nope")
    with pytest.raises(DecisionDeclarationError, match="'provider_options' must be a table"):
        decision_declaration_from_configuration("d", {**configuration, "provider_options": 3})
    with pytest.raises(DecisionDeclarationError, match="positive number"):
        decision_declaration_from_configuration("d", {**configuration, "timeout_seconds": 0})


def test_project_defaults_supply_the_provider_and_model():
    configuration = triage_configuration("typesafe", "jev-1.14.0")
    declaration = decision_declaration_from_configuration(
        "d",
        {"questions": configuration["questions"]},
        default_provider="openai",
        default_model="gpt-6-luna",
    )
    assert (declaration.provider, declaration.model) == ("openai", "gpt-6-luna")


def test_a_box_question_fails_when_the_file_loads():
    with pytest.raises(DecisionDeclarationError, match="images in evidence are not available"):
        decision_declaration_from_configuration(
            "d",
            {
                "provider": "typesafe",
                "model": "jev-1.14.0",
                "questions": {"where": question("box", ["The signature"])},
            },
        )


def test_an_option_another_provider_uses_is_a_warning_not_an_error():
    declaration = decision_declaration_from_configuration(
        "d",
        {
            **triage_configuration("typesafe", "jev-1.14.0"),
            "provider_options": {"prompt_cache_key": "k", "long_context": True},
        },
    )
    assert declaration.warnings == (
        "Decision 'd': provider option 'prompt_cache_key' is not used by provider "
        "'typesafe' and is ignored",
    )
