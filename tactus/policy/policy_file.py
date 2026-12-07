"""
Loading and validating policy files.

A policy file is YAML. It selects an engine, holds the built-in engine's ordered
permit and forbid rules, points the Cedar engine at its policies, and declares
the history facts that history-aware rules may refer to. Every problem is
reported with the file and line it was found at, and a policy that fails
validation is never partially applied.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from tactus.policy.engine import PolicyConfigurationError
from tactus.policy.vocabulary import (
    RESOURCE_ATTRIBUTE_NAMES_FOR_ACTION_KIND,
    VALID_POLICY_ACTION_NAMES,
    PolicyActionKind,
)

SUPPORTED_POLICY_FILE_VERSIONS = (1,)
BUILTIN_ENGINE_NAME = "builtin"
WILDCARD_ACTION_NAME = "*"
VALID_RULE_EFFECTS = ("permit", "forbid")
VALID_DEFAULT_EFFECTS = ("permit", "deny")


class _MappingWithSourceLine(dict):
    source_line_number: Optional[int] = None


class _LineTrackingSafeLoader(yaml.SafeLoader):
    pass


def _construct_mapping_with_source_line(loader: yaml.SafeLoader, node: yaml.MappingNode):
    mapping_with_source_line = _MappingWithSourceLine(loader.construct_mapping(node, deep=True))
    mapping_with_source_line.source_line_number = node.start_mark.line + 1
    return mapping_with_source_line


_LineTrackingSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_with_source_line
)


@dataclass(frozen=True)
class ResourceMatcherDeclaration:
    action_names: tuple[str, ...]
    resource_attribute_patterns: Mapping[str, str]


@dataclass(frozen=True)
class BuiltinPolicyRule:
    rule_identifier: str
    effect: str
    description: str
    matcher: ResourceMatcherDeclaration
    source_location: str = ""


@dataclass(frozen=True)
class HistoryCountDeclaration:
    fact_name: str
    matcher: ResourceMatcherDeclaration
    window_seconds: Optional[float]


@dataclass(frozen=True)
class HistoryOnceDeclaration:
    fact_name: str
    matcher: ResourceMatcherDeclaration


@dataclass(frozen=True)
class HistoryQueryDeclarations:
    counts: tuple[HistoryCountDeclaration, ...] = ()
    once: tuple[HistoryOnceDeclaration, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.counts and not self.once


@dataclass(frozen=True)
class PolicyFileDocument:
    engine_name: str = BUILTIN_ENGINE_NAME
    default_effect: str = "permit"
    builtin_rules: tuple[BuiltinPolicyRule, ...] = ()
    engine_settings: Mapping[str, Any] = field(default_factory=dict)
    history_queries: HistoryQueryDeclarations = field(default_factory=HistoryQueryDeclarations)
    source_path: Optional[Path] = None


def _location_of(source_name: str, mapping: Any, field_path: str) -> str:
    source_line_number = getattr(mapping, "source_line_number", None)
    line_suffix = f":{source_line_number}" if source_line_number else ""
    return f"{source_name}{line_suffix} ({field_path})"


def _parse_matcher(
    raw_entry: Mapping[str, Any], *, source_name: str, field_path: str
) -> ResourceMatcherDeclaration:
    raw_action = raw_entry.get("action", WILDCARD_ACTION_NAME)
    raw_action_names = raw_action if isinstance(raw_action, list) else [raw_action]
    action_names: list[str] = []
    for raw_action_name in raw_action_names:
        if not isinstance(raw_action_name, str):
            raise PolicyConfigurationError(
                "action must be a string or a list of strings",
                location=_location_of(source_name, raw_entry, f"{field_path}.action"),
            )
        if raw_action_name != WILDCARD_ACTION_NAME and (
            raw_action_name not in VALID_POLICY_ACTION_NAMES
        ):
            raise PolicyConfigurationError(
                f"unknown action {raw_action_name!r}. "
                f"Valid actions: {', '.join(VALID_POLICY_ACTION_NAMES)}",
                location=_location_of(source_name, raw_entry, f"{field_path}.action"),
            )
        action_names.append(raw_action_name)

    raw_resource = raw_entry.get("resource") or {}
    if not isinstance(raw_resource, Mapping):
        raise PolicyConfigurationError(
            "resource must be a mapping of attribute names to patterns",
            location=_location_of(source_name, raw_entry, f"{field_path}.resource"),
        )
    concrete_action_kinds = [
        PolicyActionKind(action_name)
        for action_name in action_names
        if action_name != WILDCARD_ACTION_NAME
    ]
    if concrete_action_kinds:
        permitted_attribute_names = set().union(
            *(RESOURCE_ATTRIBUTE_NAMES_FOR_ACTION_KIND[kind] for kind in concrete_action_kinds)
        )
    else:
        permitted_attribute_names = set().union(*RESOURCE_ATTRIBUTE_NAMES_FOR_ACTION_KIND.values())
    resource_attribute_patterns: dict[str, str] = {}
    for attribute_name, attribute_pattern in raw_resource.items():
        if attribute_name not in permitted_attribute_names:
            raise PolicyConfigurationError(
                f"unknown resource attribute {attribute_name!r} for "
                f"{', '.join(action_names)}. "
                f"Valid attributes: {', '.join(sorted(permitted_attribute_names))}",
                location=_location_of(source_name, raw_resource, f"{field_path}.resource"),
            )
        if not isinstance(attribute_pattern, str):
            raise PolicyConfigurationError(
                f"resource attribute {attribute_name!r} must be a string pattern",
                location=_location_of(source_name, raw_resource, f"{field_path}.resource"),
            )
        resource_attribute_patterns[attribute_name] = attribute_pattern
    return ResourceMatcherDeclaration(
        action_names=tuple(action_names),
        resource_attribute_patterns=resource_attribute_patterns,
    )


def _parse_builtin_rules(raw_rules: Any, *, source_name: str) -> tuple[BuiltinPolicyRule, ...]:
    if raw_rules is None:
        return ()
    if not isinstance(raw_rules, list):
        raise PolicyConfigurationError("rules must be a list", location=f"{source_name} (rules)")
    parsed_rules: list[BuiltinPolicyRule] = []
    seen_rule_identifiers: set[str] = set()
    for rule_index, raw_rule in enumerate(raw_rules):
        field_path = f"rules[{rule_index}]"
        if not isinstance(raw_rule, Mapping):
            raise PolicyConfigurationError(
                "each rule must be a mapping", location=f"{source_name} ({field_path})"
            )
        rule_location = _location_of(source_name, raw_rule, field_path)
        unknown_rule_keys = set(raw_rule) - {"id", "effect", "description", "action", "resource"}
        if unknown_rule_keys:
            raise PolicyConfigurationError(
                f"unknown rule fields: {', '.join(sorted(unknown_rule_keys))}",
                location=rule_location,
            )
        rule_identifier = raw_rule.get("id")
        if not isinstance(rule_identifier, str) or not rule_identifier:
            raise PolicyConfigurationError("rule needs a non-empty id", location=rule_location)
        if rule_identifier in seen_rule_identifiers:
            raise PolicyConfigurationError(
                f"duplicate rule id {rule_identifier!r}", location=rule_location
            )
        seen_rule_identifiers.add(rule_identifier)
        effect = raw_rule.get("effect")
        if effect not in VALID_RULE_EFFECTS:
            raise PolicyConfigurationError(
                f"effect must be one of {', '.join(VALID_RULE_EFFECTS)}", location=rule_location
            )
        description = raw_rule.get("description") or ""
        if not isinstance(description, str):
            raise PolicyConfigurationError("description must be a string", location=rule_location)
        parsed_rules.append(
            BuiltinPolicyRule(
                rule_identifier=rule_identifier,
                effect=effect,
                description=description,
                matcher=_parse_matcher(raw_rule, source_name=source_name, field_path=field_path),
                source_location=rule_location,
            )
        )
    return tuple(parsed_rules)


def _parse_history_queries(raw_history: Any, *, source_name: str) -> HistoryQueryDeclarations:
    if raw_history is None:
        return HistoryQueryDeclarations()
    if not isinstance(raw_history, Mapping):
        raise PolicyConfigurationError(
            "history must be a mapping", location=f"{source_name} (history)"
        )
    unknown_history_keys = set(raw_history) - {"counts", "once"}
    if unknown_history_keys:
        raise PolicyConfigurationError(
            f"unknown history sections: {', '.join(sorted(unknown_history_keys))}",
            location=_location_of(source_name, raw_history, "history"),
        )
    seen_fact_names: set[str] = set()

    def checked_fact_entries(section_name: str):
        raw_section = raw_history.get(section_name) or {}
        if not isinstance(raw_section, Mapping):
            raise PolicyConfigurationError(
                f"history.{section_name} must be a mapping of fact names to declarations",
                location=_location_of(source_name, raw_history, f"history.{section_name}"),
            )
        for fact_name, raw_declaration in raw_section.items():
            field_path = f"history.{section_name}.{fact_name}"
            if not isinstance(fact_name, str) or not fact_name.isidentifier():
                raise PolicyConfigurationError(
                    "history fact names must be identifiers (letters, digits, underscores)",
                    location=_location_of(source_name, raw_section, field_path),
                )
            if fact_name in seen_fact_names:
                raise PolicyConfigurationError(
                    f"duplicate history fact name {fact_name!r}",
                    location=_location_of(source_name, raw_section, field_path),
                )
            seen_fact_names.add(fact_name)
            if not isinstance(raw_declaration, Mapping):
                raise PolicyConfigurationError(
                    "history fact declaration must be a mapping",
                    location=_location_of(source_name, raw_section, field_path),
                )
            yield fact_name, raw_declaration, field_path

    count_declarations: list[HistoryCountDeclaration] = []
    for fact_name, raw_declaration, field_path in checked_fact_entries("counts"):
        raw_window_seconds = raw_declaration.get("window_seconds")
        if raw_window_seconds is not None and (
            isinstance(raw_window_seconds, bool)
            or not isinstance(raw_window_seconds, (int, float))
            or raw_window_seconds <= 0
        ):
            raise PolicyConfigurationError(
                "window_seconds must be a positive number",
                location=_location_of(source_name, raw_declaration, field_path),
            )
        count_declarations.append(
            HistoryCountDeclaration(
                fact_name=fact_name,
                matcher=_parse_matcher(
                    raw_declaration, source_name=source_name, field_path=field_path
                ),
                window_seconds=float(raw_window_seconds) if raw_window_seconds else None,
            )
        )
    once_declarations: list[HistoryOnceDeclaration] = []
    for fact_name, raw_declaration, field_path in checked_fact_entries("once"):
        once_declarations.append(
            HistoryOnceDeclaration(
                fact_name=fact_name,
                matcher=_parse_matcher(
                    raw_declaration, source_name=source_name, field_path=field_path
                ),
            )
        )
    return HistoryQueryDeclarations(counts=tuple(count_declarations), once=tuple(once_declarations))


def parse_policy_document(
    policy_text: str, *, source_name: str = "<policy>", source_path: Optional[Path] = None
) -> PolicyFileDocument:
    try:
        raw_document = yaml.load(policy_text, Loader=_LineTrackingSafeLoader)
    except yaml.MarkedYAMLError as yaml_error:
        problem_mark = yaml_error.problem_mark or yaml_error.context_mark
        location = (
            f"{source_name}:{problem_mark.line + 1}:{problem_mark.column + 1}"
            if problem_mark
            else source_name
        )
        raise PolicyConfigurationError(
            f"policy file could not be parsed: {yaml_error.problem or yaml_error}",
            location=location,
        ) from yaml_error
    except yaml.YAMLError as yaml_error:
        raise PolicyConfigurationError(
            f"policy file could not be parsed: {yaml_error}", location=source_name
        ) from yaml_error

    if raw_document is None:
        raw_document = _MappingWithSourceLine()
    if not isinstance(raw_document, Mapping):
        raise PolicyConfigurationError("policy file must be a mapping", location=source_name)

    unknown_top_level_keys = set(raw_document) - {
        "version",
        "engine",
        "default",
        "rules",
        "cedar",
        "history",
    }
    if unknown_top_level_keys:
        raise PolicyConfigurationError(
            f"unknown policy fields: {', '.join(sorted(unknown_top_level_keys))}",
            location=source_name,
        )
    policy_file_version = raw_document.get("version", 1)
    if policy_file_version not in SUPPORTED_POLICY_FILE_VERSIONS:
        raise PolicyConfigurationError(
            f"unsupported policy version {policy_file_version!r}",
            location=_location_of(source_name, raw_document, "version"),
        )
    engine_name = raw_document.get("engine", BUILTIN_ENGINE_NAME)
    if not isinstance(engine_name, str) or not engine_name:
        raise PolicyConfigurationError(
            "engine must be a non-empty string",
            location=_location_of(source_name, raw_document, "engine"),
        )
    default_effect = raw_document.get("default", "permit")
    if default_effect not in VALID_DEFAULT_EFFECTS:
        raise PolicyConfigurationError(
            f"default must be one of {', '.join(VALID_DEFAULT_EFFECTS)}",
            location=_location_of(source_name, raw_document, "default"),
        )
    builtin_rules = _parse_builtin_rules(raw_document.get("rules"), source_name=source_name)
    if engine_name != BUILTIN_ENGINE_NAME and builtin_rules:
        raise PolicyConfigurationError(
            f"rules apply only to the builtin engine; the {engine_name} engine reads its own "
            f"policies from the {engine_name} section",
            location=_location_of(source_name, raw_document, "rules"),
        )
    engine_settings = raw_document.get(engine_name) if engine_name != BUILTIN_ENGINE_NAME else {}
    if engine_settings is None:
        engine_settings = {}
    if not isinstance(engine_settings, Mapping):
        raise PolicyConfigurationError(
            f"{engine_name} settings must be a mapping",
            location=_location_of(source_name, raw_document, engine_name),
        )
    return PolicyFileDocument(
        engine_name=engine_name,
        default_effect=default_effect,
        builtin_rules=builtin_rules,
        engine_settings=dict(engine_settings),
        history_queries=_parse_history_queries(
            raw_document.get("history"), source_name=source_name
        ),
        source_path=source_path,
    )


def load_policy_document_from_path(policy_file_path: str | Path) -> PolicyFileDocument:
    resolved_policy_file_path = Path(policy_file_path).expanduser()
    try:
        policy_text = resolved_policy_file_path.read_text(encoding="utf-8")
    except OSError as read_error:
        raise PolicyConfigurationError(
            f"policy file could not be read: {read_error.strerror or read_error}",
            location=str(resolved_policy_file_path),
        ) from read_error
    return parse_policy_document(
        policy_text,
        source_name=str(resolved_policy_file_path),
        source_path=resolved_policy_file_path,
    )
