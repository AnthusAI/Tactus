"""
Reads the plain Cedar statements that Dogwood lowers a policy into.

Dogwood lowers each rule into exactly one Cedar statement, in source order,
keeping its annotations. Tactus reads those statements to find each rule's
@description and the actions its scope can match, without parsing Dogwood
syntax itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping, Optional

ANNOTATION_PATTERN = re.compile(r'@(\w+)\("((?:[^"\\]|\\.)*)"\)')
QUOTED_ACTION_PATTERN = re.compile(r'Action::"((?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class LoweredPolicyRule:
    effect: str
    action_scope_operator: Optional[str]
    action_scope_names: tuple[str, ...]
    annotations: Mapping[str, str] = field(default_factory=dict)

    @property
    def description(self) -> str:
        return self.annotations.get("description", "")

    def scope_can_match_action(self, action_name: str, action_groups: tuple[str, ...]) -> bool:
        if self.action_scope_operator is None:
            return True
        if self.action_scope_operator == "==":
            return action_name in self.action_scope_names
        return any(
            scope_name == action_name or scope_name in action_groups
            for scope_name in self.action_scope_names
        )


def unescape_cedar_string(escaped_text: str) -> str:
    return re.sub(r"\\(.)", r"\1", escaped_text)


def split_cedar_statements(cedar_text: str) -> list[str]:
    statements = []
    statement_characters: list[str] = []
    inside_string = False
    escaping = False
    for character in cedar_text:
        statement_characters.append(character)
        if escaping:
            escaping = False
        elif inside_string and character == "\\":
            escaping = True
        elif character == '"':
            inside_string = not inside_string
        elif character == ";" and not inside_string:
            statements.append("".join(statement_characters).strip())
            statement_characters = []
    return statements


def scope_text_of(statement_body: str) -> str:
    opening_parenthesis = statement_body.index("(")
    depth = 0
    inside_string = False
    escaping = False
    for position in range(opening_parenthesis, len(statement_body)):
        character = statement_body[position]
        if escaping:
            escaping = False
        elif inside_string and character == "\\":
            escaping = True
        elif character == '"':
            inside_string = not inside_string
        elif not inside_string and character in "([":
            depth += 1
        elif not inside_string and character in ")]":
            depth -= 1
            if depth == 0:
                return statement_body[opening_parenthesis + 1 : position]
    return statement_body[opening_parenthesis + 1 :]


def action_scope_of(scope_text: str) -> tuple[Optional[str], tuple[str, ...]]:
    action_scope_match = re.search(
        r"\baction\s*(==|in)\s*(.*?)\s*,\s*resource\b", scope_text, re.DOTALL
    )
    if action_scope_match is None:
        return None, ()
    scope_names = tuple(
        unescape_cedar_string(quoted_name)
        for quoted_name in QUOTED_ACTION_PATTERN.findall(action_scope_match.group(2))
    )
    return action_scope_match.group(1), scope_names


def lowered_policy_rules(cedar_policies_text: str) -> list[LoweredPolicyRule]:
    rules = []
    for statement in split_cedar_statements(cedar_policies_text):
        annotations = {}
        statement_body = statement
        while True:
            annotation_match = ANNOTATION_PATTERN.match(statement_body)
            if annotation_match is None:
                break
            annotations[annotation_match.group(1)] = unescape_cedar_string(
                annotation_match.group(2)
            )
            statement_body = statement_body[annotation_match.end() :].lstrip()
        effect = "forbid" if statement_body.startswith("forbid") else "permit"
        action_scope_operator, action_scope_names = action_scope_of(scope_text_of(statement_body))
        rules.append(
            LoweredPolicyRule(effect, action_scope_operator, action_scope_names, annotations)
        )
    return rules
