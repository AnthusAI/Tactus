"""
Fits an operator policy to one procedure.

An operator policy is written once and applied to many procedures, so it names
tools that a given procedure does not have. A rule whose scope names only such
tools can never match, so it is set aside for the run. Every other mention of a
missing tool is declared as an action that never occurs, so a temporal
condition about it reads as an event that never happened. Set-aside rules are
blanked rather than removed, so Dogwood's line numbers still point into the
operator's own file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from tactus.policy.vocabulary import (
    RESERVED_ACTION_GROUPS,
    PolicyToolDeclaration,
    built_in_action_declarations,
)

POLICY_ACTION_REFERENCE_PATTERN = re.compile(r'Tactus\s*::\s*Action\s*::\s*"((?:[^"\\]|\\.)*)"')
RULE_IDENTIFIER_PATTERN = re.compile(r'@id\s*\(\s*"((?:[^"\\]|\\.)*)"\s*\)')
RULE_EFFECT_PATTERN = re.compile(r"\b(permit|forbid)\s*\(")
SCOPE_ACTION_CONSTRAINT_PATTERN = re.compile(r"\baction\s*(==|\bin\b)")


@dataclass(frozen=True)
class PolicyStatement:
    start_offset: int
    end_offset: int
    text: str
    position: int

    @property
    def rule_identifier(self) -> str:
        identifier_match = RULE_IDENTIFIER_PATTERN.search(
            text_outside_strings_and_comments(self.text, keep_string_contents=True)
        )
        return identifier_match.group(1) if identifier_match else f"rule {self.position}"


@dataclass
class OperatorPolicyFittedToProcedure:
    policy_source: str
    absent_tool_action_declarations: list[PolicyToolDeclaration] = field(default_factory=list)
    set_aside_rule_identifiers: list[str] = field(default_factory=list)
    kept_rule_positions: list[int] = field(default_factory=list)
    absent_tool_names_mentioned: list[str] = field(default_factory=list)

    def warning_about_absent_tools(self) -> str:
        if not self.absent_tool_names_mentioned:
            return ""
        warning = (
            "Operator policy names tools this procedure does not have: "
            f"{', '.join(self.absent_tool_names_mentioned)}."
        )
        if self.set_aside_rule_identifiers:
            warning += f" Set aside for this run: {', '.join(self.set_aside_rule_identifiers)}."
        return warning


def blank_out_preserving_line_breaks(text: str) -> str:
    return "".join(character if character == "\n" else " " for character in text)


def text_outside_strings_and_comments(policy_text: str, *, keep_string_contents: bool) -> str:
    text_pieces: list[str] = []
    index = 0
    text_length = len(policy_text)
    while index < text_length:
        if policy_text[index] == '"':
            literal_end = index + 1
            while literal_end < text_length and policy_text[literal_end] != '"':
                literal_end += 2 if policy_text[literal_end] == "\\" else 1
            literal_end = min(literal_end + 1, text_length)
            string_literal = policy_text[index:literal_end]
            if keep_string_contents or len(string_literal) < 2:
                text_pieces.append(string_literal)
            else:
                text_pieces.append(
                    string_literal[0]
                    + blank_out_preserving_line_breaks(string_literal[1:-1])
                    + string_literal[-1]
                )
            index = literal_end
            continue
        if policy_text.startswith("//", index):
            comment_end = policy_text.find("\n", index)
            comment_end = text_length if comment_end == -1 else comment_end
            text_pieces.append(" " * (comment_end - index))
            index = comment_end
            continue
        text_pieces.append(policy_text[index])
        index += 1
    return "".join(text_pieces)


def split_policy_into_statements(policy_source: str) -> list[PolicyStatement]:
    structural_text = text_outside_strings_and_comments(policy_source, keep_string_contents=False)
    statements: list[PolicyStatement] = []
    nesting_depth = 0
    statement_start = 0
    for index, character in enumerate(structural_text):
        if character in "({[":
            nesting_depth += 1
        elif character in ")}]":
            nesting_depth = max(0, nesting_depth - 1)
        elif character == ";" and nesting_depth == 0:
            statements.append(
                PolicyStatement(
                    start_offset=statement_start,
                    end_offset=index + 1,
                    text=policy_source[statement_start : index + 1],
                    position=len(statements) + 1,
                )
            )
            statement_start = index + 1
    if structural_text[statement_start:].strip():
        statements.append(
            PolicyStatement(
                start_offset=statement_start,
                end_offset=len(policy_source),
                text=policy_source[statement_start:],
                position=len(statements) + 1,
            )
        )
    return statements


def scope_text_of_statement(statement: PolicyStatement) -> str:
    text_without_string_contents = text_outside_strings_and_comments(
        statement.text, keep_string_contents=False
    )
    text_with_string_contents = text_outside_strings_and_comments(
        statement.text, keep_string_contents=True
    )
    effect_match = RULE_EFFECT_PATTERN.search(text_without_string_contents)
    if effect_match is None:
        return ""
    scope_start = effect_match.end()
    nesting_depth = 1
    index = scope_start
    while index < len(text_without_string_contents) and nesting_depth:
        if text_without_string_contents[index] == "(":
            nesting_depth += 1
        elif text_without_string_contents[index] == ")":
            nesting_depth -= 1
        index += 1
    return text_with_string_contents[scope_start : index - 1]


def action_names_referenced_in(policy_text: str) -> list[str]:
    structural_text = text_outside_strings_and_comments(policy_text, keep_string_contents=True)
    return [
        reference_match.group(1)
        for reference_match in POLICY_ACTION_REFERENCE_PATTERN.finditer(structural_text)
    ]


def statement_scope_names_only_absent_tools(
    statement: PolicyStatement, known_action_names: set[str]
) -> bool:
    scope_text = scope_text_of_statement(statement)
    if not SCOPE_ACTION_CONSTRAINT_PATTERN.search(scope_text):
        return False
    scoped_action_names = action_names_referenced_in(scope_text)
    return bool(scoped_action_names) and all(
        action_name not in known_action_names for action_name in scoped_action_names
    )


def fit_operator_policy_to_procedure(
    operator_policy_source: str, procedure_tool_names: Iterable[str]
) -> OperatorPolicyFittedToProcedure:
    known_action_names = (
        set(procedure_tool_names)
        | set(RESERVED_ACTION_GROUPS)
        | {declaration.name for declaration in built_in_action_declarations()}
    )
    statements = split_policy_into_statements(operator_policy_source)
    fitted_source_parts: list[str] = []
    previous_end_offset = 0
    set_aside_rule_identifiers: list[str] = []
    kept_statements: list[PolicyStatement] = []
    for statement in statements:
        fitted_source_parts.append(
            operator_policy_source[previous_end_offset : statement.start_offset]
        )
        if statement_scope_names_only_absent_tools(statement, known_action_names):
            fitted_source_parts.append(blank_out_preserving_line_breaks(statement.text))
            set_aside_rule_identifiers.append(statement.rule_identifier)
        else:
            fitted_source_parts.append(statement.text)
            kept_statements.append(statement)
        previous_end_offset = statement.end_offset
    fitted_source_parts.append(operator_policy_source[previous_end_offset:])

    absent_tool_names_in_order: list[str] = []
    for statement in statements:
        for action_name in action_names_referenced_in(statement.text):
            if (
                action_name not in known_action_names
                and action_name not in absent_tool_names_in_order
            ):
                absent_tool_names_in_order.append(action_name)
    absent_tool_names_still_referenced = {
        action_name
        for statement in kept_statements
        for action_name in action_names_referenced_in(statement.text)
    }
    return OperatorPolicyFittedToProcedure(
        policy_source="".join(fitted_source_parts),
        absent_tool_action_declarations=[
            PolicyToolDeclaration(name=action_name, input_json_schema={})
            for action_name in absent_tool_names_in_order
            if action_name in absent_tool_names_still_referenced
        ],
        set_aside_rule_identifiers=set_aside_rule_identifiers,
        kept_rule_positions=[statement.position for statement in kept_statements],
        absent_tool_names_mentioned=absent_tool_names_in_order,
    )
