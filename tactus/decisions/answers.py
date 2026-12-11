"""
The answers a decision returns, in the one shape procedure code reads.

Provider adapters translate their responses into these tables. Thresholds a
question declares are applied here, so a mocked answer and a real answer reach
the same verdict the same way.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional

from tactus.decisions.question_definitions import (
    BOX_QUESTION_TYPE,
    CHOICE_QUESTION_TYPE,
    SCORE_QUESTION_TYPE,
    YES_NO_QUESTION_TYPE,
    DecisionQuestion,
)

YES_VERDICT = "yes"
NO_VERDICT = "no"
UNSURE_VERDICT = "unsure"


class DecisionAnswerError(ValueError):
    pass


def yes_no_answer(probability_of_yes: float) -> dict[str, Any]:
    return {"type": YES_NO_QUESTION_TYPE, "probability": float(probability_of_yes)}


def choice_answer(
    question: DecisionQuestion,
    probability_for_each_option: Mapping[str, float],
    confidence: Optional[float],
    chosen_option: Optional[str] = None,
) -> dict[str, Any]:
    probabilities = {
        option_name: float(probability_for_each_option.get(option_name, 0.0))
        for option_name in question.option_names
    }
    if chosen_option is None:
        chosen_option = max(probabilities, key=lambda option_name: probabilities[option_name])
    return {
        "type": CHOICE_QUESTION_TYPE,
        "choice": chosen_option,
        "confidence": float(confidence) if confidence is not None else None,
        "probabilities": probabilities,
    }


def score_answer(
    question: DecisionQuestion,
    score: float,
    probability_for_each_level_position: Mapping[int, float],
    confidence: Optional[float],
) -> dict[str, Any]:
    return {
        "type": SCORE_QUESTION_TYPE,
        "score": float(score),
        "level": name_of_the_level_nearest_to(question, score),
        "confidence": float(confidence) if confidence is not None else None,
        "probabilities": {
            level_name: float(probability_for_each_level_position.get(level_position, 0.0))
            for level_position, level_name in enumerate(question.level_names)
        },
    }


def box_answer(
    top: float, bottom: float, left: float, right: float, confidence: Optional[float]
) -> dict[str, Any]:
    return {
        "type": BOX_QUESTION_TYPE,
        "top": float(top),
        "bottom": float(bottom),
        "left": float(left),
        "right": float(right),
        "confidence": float(confidence) if confidence is not None else None,
    }


def refused_answer(question: DecisionQuestion) -> dict[str, Any]:
    return {"type": question.question_type, "refused": True}


def name_of_the_level_nearest_to(question: DecisionQuestion, score: float) -> str:
    highest_level_position = len(question.levels) - 1
    nearest_level_position = int(math.floor(float(score) + 0.5))
    nearest_level_position = max(0, min(highest_level_position, nearest_level_position))
    return question.levels[nearest_level_position].name


def answer_with_declared_verdict(
    question: DecisionQuestion, answer: Mapping[str, Any]
) -> dict[str, Any]:
    answer_with_verdict = dict(answer)
    answer_with_verdict.setdefault("refused", False)
    if not question.declares_thresholds:
        return answer_with_verdict
    if answer_with_verdict.get("refused"):
        answer_with_verdict["verdict"] = UNSURE_VERDICT
        return answer_with_verdict

    if question.question_type == YES_NO_QUESTION_TYPE:
        probability_of_yes = answer_with_verdict["probability"]
        if question.yes_above is not None and probability_of_yes >= question.yes_above:
            answer_with_verdict["verdict"] = YES_VERDICT
        elif question.no_below is not None and probability_of_yes <= question.no_below:
            answer_with_verdict["verdict"] = NO_VERDICT
        else:
            answer_with_verdict["verdict"] = UNSURE_VERDICT
        return answer_with_verdict

    confidence = answer_with_verdict.get("confidence")
    if confidence is None or confidence < question.unsure_below:
        answer_with_verdict["verdict"] = UNSURE_VERDICT
    elif question.question_type == CHOICE_QUESTION_TYPE:
        answer_with_verdict["verdict"] = answer_with_verdict["choice"]
    else:
        answer_with_verdict["verdict"] = answer_with_verdict["level"]
    return answer_with_verdict


def complete_answer_from_mocked_value(
    decision_name: str, question: DecisionQuestion, mocked_value: Any
) -> dict[str, Any]:
    where = f"Mock for decision '{decision_name}', question '{question.name}'"

    if isinstance(mocked_value, Mapping):
        if mocked_value.get("refused"):
            return refused_answer(question)
        return _complete_answer_from_mocked_fields(where, question, mocked_value)

    if question.question_type == YES_NO_QUESTION_TYPE:
        return yes_no_answer(_probability_from(where, mocked_value))

    if question.question_type == CHOICE_QUESTION_TYPE:
        _require_declared_name(where, "option", mocked_value, question.option_names)
        return choice_answer(question, {mocked_value: 1.0}, confidence=1.0)

    if question.question_type == SCORE_QUESTION_TYPE:
        if isinstance(mocked_value, str):
            _require_declared_name(where, "level", mocked_value, question.level_names)
            level_position = question.level_names.index(mocked_value)
            return score_answer(
                question, float(level_position), {level_position: 1.0}, confidence=1.0
            )
        score = _score_from(where, question, mocked_value)
        return score_answer(
            question,
            score,
            _probabilities_split_between_the_neighbouring_levels(score),
            confidence=1.0,
        )

    raise DecisionAnswerError(f"{where}: a box answer is a table with top, bottom, left and right")


def _complete_answer_from_mocked_fields(
    where: str, question: DecisionQuestion, mocked_fields: Mapping[str, Any]
) -> dict[str, Any]:
    confidence = mocked_fields.get("confidence", 1.0)

    if question.question_type == YES_NO_QUESTION_TYPE:
        if "probability" not in mocked_fields:
            raise DecisionAnswerError(f"{where}: a yes_no answer needs 'probability'")
        return yes_no_answer(_probability_from(where, mocked_fields["probability"]))

    if question.question_type == CHOICE_QUESTION_TYPE:
        mocked_probabilities = mocked_fields.get("probabilities")
        chosen_option = mocked_fields.get("choice")
        if chosen_option is None and not mocked_probabilities:
            raise DecisionAnswerError(f"{where}: a choice answer needs 'choice'")
        if chosen_option is not None:
            _require_declared_name(where, "option", chosen_option, question.option_names)
        for option_name in mocked_probabilities or {}:
            _require_declared_name(where, "option", option_name, question.option_names)
        return choice_answer(
            question,
            mocked_probabilities or {chosen_option: 1.0},
            confidence=confidence,
            chosen_option=chosen_option,
        )

    if question.question_type == SCORE_QUESTION_TYPE:
        mocked_level = mocked_fields.get("level")
        if "score" in mocked_fields:
            score = _score_from(where, question, mocked_fields["score"])
        elif mocked_level is not None:
            _require_declared_name(where, "level", mocked_level, question.level_names)
            score = float(question.level_names.index(mocked_level))
        else:
            raise DecisionAnswerError(f"{where}: a score answer needs 'score' or 'level'")
        return score_answer(
            question,
            score,
            _probabilities_split_between_the_neighbouring_levels(score),
            confidence=confidence,
        )

    missing_edges = [
        edge_name
        for edge_name in ("top", "bottom", "left", "right")
        if edge_name not in mocked_fields
    ]
    if missing_edges:
        raise DecisionAnswerError(f"{where}: a box answer needs '{missing_edges[0]}'")
    return box_answer(
        mocked_fields["top"],
        mocked_fields["bottom"],
        mocked_fields["left"],
        mocked_fields["right"],
        confidence=confidence,
    )


def _probability_from(where: str, mocked_value: Any) -> float:
    if isinstance(mocked_value, bool):
        return 1.0 if mocked_value else 0.0
    if not isinstance(mocked_value, (int, float)) or not 0 <= mocked_value <= 1:
        raise DecisionAnswerError(
            f"{where}: a yes_no answer is a probability from 0 to 1, got {mocked_value!r}"
        )
    return float(mocked_value)


def _score_from(where: str, question: DecisionQuestion, mocked_value: Any) -> float:
    highest_level_position = len(question.levels) - 1
    if (
        isinstance(mocked_value, bool)
        or not isinstance(mocked_value, (int, float))
        or not 0 <= mocked_value <= highest_level_position
    ):
        raise DecisionAnswerError(
            f"{where}: a score answer is a level name or a number from 0 to "
            f"{highest_level_position}, got {mocked_value!r}"
        )
    return float(mocked_value)


def _require_declared_name(
    where: str, kind_of_name: str, mocked_name: Any, declared_names: tuple[str, ...]
) -> None:
    if mocked_name not in declared_names:
        raise DecisionAnswerError(
            f"{where}: '{mocked_name}' is not a declared {kind_of_name}; "
            f"the question has {', '.join(declared_names)}"
        )


def _probabilities_split_between_the_neighbouring_levels(score: float) -> dict[int, float]:
    lower_level_position = int(math.floor(score))
    share_of_the_upper_level = score - lower_level_position
    if share_of_the_upper_level == 0:
        return {lower_level_position: 1.0}
    return {
        lower_level_position: 1.0 - share_of_the_upper_level,
        lower_level_position + 1: share_of_the_upper_level,
    }
