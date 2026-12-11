"""
Decision models: typed questions asked about a piece of evidence.

A `Decision` block declares named questions. Calling it sends the evidence and
every question to a decision model in one request and returns one typed answer
per question, with the same fields whichever provider produced them.
See docs/DECISIONS.md.
"""

from tactus.decisions.question_definitions import (
    BOX_QUESTION_TYPE,
    CHOICE_QUESTION_TYPE,
    SCORE_QUESTION_TYPE,
    YES_NO_QUESTION_TYPE,
    DecisionDeclarationError,
    DecisionQuestion,
    NamedOutcome,
    QuestionDefinition,
)

__all__ = [
    "BOX_QUESTION_TYPE",
    "CHOICE_QUESTION_TYPE",
    "SCORE_QUESTION_TYPE",
    "YES_NO_QUESTION_TYPE",
    "DecisionDeclarationError",
    "DecisionQuestion",
    "NamedOutcome",
    "QuestionDefinition",
]
