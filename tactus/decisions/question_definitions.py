"""
The questions a `Decision` block declares, as the DSL builders produce them and
as the rest of the runtime reads them.

A question is validated when the procedure file loads, so a misspelled option
or an impossible threshold is reported before any provider is contacted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

YES_NO_QUESTION_TYPE = "yes_no"
CHOICE_QUESTION_TYPE = "choice"
SCORE_QUESTION_TYPE = "score"
BOX_QUESTION_TYPE = "box"
EVERY_QUESTION_TYPE = (
    YES_NO_QUESTION_TYPE,
    CHOICE_QUESTION_TYPE,
    SCORE_QUESTION_TYPE,
    BOX_QUESTION_TYPE,
)

MINIMUM_SCORE_LEVELS = 2
MAXIMUM_SCORE_LEVELS = 10
MAXIMUM_CHOICE_OPTIONS = 255

QUESTION_TYPE_FIELD = "question_type"
INSTRUCTIONS_FIELD = "instructions"

FIELDS_ALLOWED_FOR_QUESTION_TYPE = {
    YES_NO_QUESTION_TYPE: {"yes", "no", "yes_above", "no_below"},
    CHOICE_QUESTION_TYPE: {"options", "unsure_below"},
    SCORE_QUESTION_TYPE: {"levels", "unsure_below"},
    BOX_QUESTION_TYPE: set(),
}


class DecisionDeclarationError(ValueError):
    pass


class QuestionDefinition(dict):
    """Marks a table as the product of a `question.*` builder."""


@dataclass(frozen=True)
class NamedOutcome:
    name: str
    description: Optional[str] = None


@dataclass(frozen=True)
class DecisionQuestion:
    name: str
    question_type: str
    instructions: str
    yes_description: Optional[str] = None
    no_description: Optional[str] = None
    options: tuple[NamedOutcome, ...] = ()
    levels: tuple[NamedOutcome, ...] = ()
    yes_above: Optional[float] = None
    no_below: Optional[float] = None
    unsure_below: Optional[float] = None

    @property
    def option_names(self) -> tuple[str, ...]:
        return tuple(option.name for option in self.options)

    @property
    def level_names(self) -> tuple[str, ...]:
        return tuple(level.name for level in self.levels)

    @property
    def declares_thresholds(self) -> bool:
        return (
            self.yes_above is not None
            or self.no_below is not None
            or self.unsure_below is not None
        )


def question_definition_from_builder_options(
    question_type: str, builder_options: Any
) -> QuestionDefinition:
    if isinstance(builder_options, str):
        builder_options = [builder_options]
    if isinstance(builder_options, (list, tuple)):
        positional_values = list(builder_options)
        named_values: dict[str, Any] = {}
    elif isinstance(builder_options, Mapping):
        positional_values = [
            builder_options[position]
            for position in sorted(key for key in builder_options if isinstance(key, int))
        ]
        named_values = {
            key: value for key, value in builder_options.items() if isinstance(key, str)
        }
    else:
        raise DecisionDeclarationError(
            f"question.{question_type} expects a table whose first value is the instruction"
        )

    if INSTRUCTIONS_FIELD in named_values:
        if positional_values:
            raise DecisionDeclarationError(
                f"question.{question_type}: give the instruction either as the first value "
                f"or as '{INSTRUCTIONS_FIELD}', not both"
            )
        instructions = named_values.pop(INSTRUCTIONS_FIELD)
    elif len(positional_values) == 1:
        instructions = positional_values[0]
    else:
        raise DecisionDeclarationError(
            f"question.{question_type} needs exactly one instruction as its first value, "
            f"got {len(positional_values)}"
        )

    if not isinstance(instructions, str) or not instructions.strip():
        raise DecisionDeclarationError(
            f"question.{question_type}: the instruction must be a non-empty string"
        )

    undeclared_field_names = sorted(
        set(named_values) - FIELDS_ALLOWED_FOR_QUESTION_TYPE[question_type]
    )
    if undeclared_field_names:
        allowed_field_names = ", ".join(sorted(FIELDS_ALLOWED_FOR_QUESTION_TYPE[question_type]))
        raise DecisionDeclarationError(
            f"question.{question_type} does not take '{undeclared_field_names[0]}'"
            + (f"; it takes {allowed_field_names}" if allowed_field_names else "")
        )

    question_definition = QuestionDefinition(named_values)
    question_definition[QUESTION_TYPE_FIELD] = question_type
    question_definition[INSTRUCTIONS_FIELD] = instructions
    return question_definition


def decision_questions_from_definitions(
    decision_name: str, question_definitions: Any
) -> tuple[DecisionQuestion, ...]:
    if not isinstance(question_definitions, Mapping) or not question_definitions:
        raise DecisionDeclarationError(
            f"Decision '{decision_name}': 'questions' must be a table of named questions, "
            "such as questions = { is_urgent = question.yes_no { \"...\" } }"
        )
    return tuple(
        decision_question_from_definition(decision_name, question_name, question_definition)
        for question_name, question_definition in sorted(
            question_definitions.items(), key=lambda named_definition: str(named_definition[0])
        )
    )


def decision_question_from_definition(
    decision_name: str, question_name: Any, question_definition: Any
) -> DecisionQuestion:
    if not isinstance(question_name, str) or not question_name:
        raise DecisionDeclarationError(
            f"Decision '{decision_name}': every question needs a name, "
            "such as is_urgent = question.yes_no { \"...\" }"
        )
    where = f"Decision '{decision_name}', question '{question_name}'"
    if (
        not isinstance(question_definition, Mapping)
        or question_definition.get(QUESTION_TYPE_FIELD) not in EVERY_QUESTION_TYPE
    ):
        raise DecisionDeclarationError(
            f"{where}: build a question with question.yes_no, question.choice, "
            "question.score or question.box"
        )
    question_type = question_definition[QUESTION_TYPE_FIELD]
    instructions = question_definition[INSTRUCTIONS_FIELD]

    if question_type == YES_NO_QUESTION_TYPE:
        yes_above = _threshold_between_zero_and_one(question_definition, "yes_above", where)
        no_below = _threshold_between_zero_and_one(question_definition, "no_below", where)
        if yes_above is not None and no_below is not None and no_below > yes_above:
            raise DecisionDeclarationError(
                f"{where}: no_below ({no_below}) must not be greater than yes_above ({yes_above})"
            )
        return DecisionQuestion(
            name=question_name,
            question_type=question_type,
            instructions=instructions,
            yes_description=_optional_description(question_definition, "yes", where),
            no_description=_optional_description(question_definition, "no", where),
            yes_above=yes_above,
            no_below=no_below,
        )

    if question_type == CHOICE_QUESTION_TYPE:
        options = _named_outcomes(
            question_definition.get("options"),
            where,
            outcome_field_name="options",
            sort_named_table=True,
        )
        if len(options) < 2:
            raise DecisionDeclarationError(f"{where}: a choice needs at least 2 options")
        if len(options) > MAXIMUM_CHOICE_OPTIONS:
            raise DecisionDeclarationError(
                f"{where}: a choice takes at most {MAXIMUM_CHOICE_OPTIONS} options, "
                f"got {len(options)}"
            )
        return DecisionQuestion(
            name=question_name,
            question_type=question_type,
            instructions=instructions,
            options=options,
            unsure_below=_threshold_between_zero_and_one(
                question_definition, "unsure_below", where
            ),
        )

    if question_type == SCORE_QUESTION_TYPE:
        levels = _named_outcomes(
            question_definition.get("levels"),
            where,
            outcome_field_name="levels",
            sort_named_table=False,
        )
        if not MINIMUM_SCORE_LEVELS <= len(levels) <= MAXIMUM_SCORE_LEVELS:
            raise DecisionDeclarationError(
                f"{where}: a score takes {MINIMUM_SCORE_LEVELS} to {MAXIMUM_SCORE_LEVELS} "
                f"levels, got {len(levels)}"
            )
        return DecisionQuestion(
            name=question_name,
            question_type=question_type,
            instructions=instructions,
            levels=levels,
            unsure_below=_threshold_between_zero_and_one(
                question_definition, "unsure_below", where
            ),
        )

    return DecisionQuestion(
        name=question_name, question_type=question_type, instructions=instructions
    )


def _optional_description(
    question_definition: Mapping[str, Any], field_name: str, where: str
) -> Optional[str]:
    description = question_definition.get(field_name)
    if description is None:
        return None
    if not isinstance(description, str) or not description.strip():
        raise DecisionDeclarationError(f"{where}: '{field_name}' must be a non-empty string")
    return description


def _threshold_between_zero_and_one(
    question_definition: Mapping[str, Any], field_name: str, where: str
) -> Optional[float]:
    threshold = question_definition.get(field_name)
    if threshold is None:
        return None
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise DecisionDeclarationError(f"{where}: '{field_name}' must be a number from 0 to 1")
    if not 0 <= threshold <= 1:
        raise DecisionDeclarationError(
            f"{where}: '{field_name}' must be from 0 to 1, got {threshold}"
        )
    return float(threshold)


def _named_outcomes(
    declared_outcomes: Any,
    where: str,
    *,
    outcome_field_name: str,
    sort_named_table: bool,
) -> tuple[NamedOutcome, ...]:
    if isinstance(declared_outcomes, Mapping) and all(
        isinstance(key, str) for key in declared_outcomes
    ):
        if not sort_named_table:
            raise DecisionDeclarationError(
                f"{where}: '{outcome_field_name}' must be an ordered list from lowest to "
                'highest, such as { "low", "medium", { high = "..." } }, because a table '
                "of names has no order"
            )
        named_outcomes = [
            _named_outcome(outcome_name, outcome_description, where, outcome_field_name)
            for outcome_name, outcome_description in sorted(declared_outcomes.items())
        ]
    elif isinstance(declared_outcomes, (list, tuple)):
        named_outcomes = []
        for declared_outcome in declared_outcomes:
            if isinstance(declared_outcome, str):
                named_outcomes.append(
                    _named_outcome(declared_outcome, None, where, outcome_field_name)
                )
            elif isinstance(declared_outcome, Mapping) and len(declared_outcome) == 1:
                ((outcome_name, outcome_description),) = declared_outcome.items()
                named_outcomes.append(
                    _named_outcome(outcome_name, outcome_description, where, outcome_field_name)
                )
            else:
                raise DecisionDeclarationError(
                    f"{where}: each entry of '{outcome_field_name}' is a name, "
                    'or one name with its description, such as { high = "..." }'
                )
    else:
        raise DecisionDeclarationError(f"{where}: '{outcome_field_name}' is required")

    every_name = [named_outcome.name for named_outcome in named_outcomes]
    repeated_names = sorted({name for name in every_name if every_name.count(name) > 1})
    if repeated_names:
        raise DecisionDeclarationError(
            f"{where}: '{outcome_field_name}' names '{repeated_names[0]}' more than once"
        )
    return tuple(named_outcomes)


def _named_outcome(
    outcome_name: Any, outcome_description: Any, where: str, outcome_field_name: str
) -> NamedOutcome:
    if not isinstance(outcome_name, str) or not outcome_name.strip():
        raise DecisionDeclarationError(
            f"{where}: every entry of '{outcome_field_name}' needs a non-empty name"
        )
    if outcome_description is None or outcome_description is True:
        return NamedOutcome(name=outcome_name)
    if not isinstance(outcome_description, str) or not outcome_description.strip():
        raise DecisionDeclarationError(
            f"{where}: the description of '{outcome_name}' must be a non-empty string"
        )
    return NamedOutcome(name=outcome_name, description=outcome_description)
