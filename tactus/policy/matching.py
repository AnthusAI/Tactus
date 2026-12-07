"""Glob matching of policy requests against declared actions and resource patterns."""

from __future__ import annotations

from fnmatch import fnmatchcase

from tactus.policy.policy_file import WILDCARD_ACTION_NAME, ResourceMatcherDeclaration
from tactus.policy.vocabulary import PolicyActionKind, PolicyResource


def matcher_applies_to(
    matcher: ResourceMatcherDeclaration,
    action_kind: PolicyActionKind,
    resource: PolicyResource,
) -> bool:
    if (
        WILDCARD_ACTION_NAME not in matcher.action_names
        and action_kind.value not in matcher.action_names
    ):
        return False
    for attribute_name, attribute_pattern in matcher.resource_attribute_patterns.items():
        if attribute_name not in resource.attributes:
            return False
        attribute_value = resource.attributes[attribute_name]
        if attribute_name == "method":
            attribute_value = attribute_value.upper()
            attribute_pattern = attribute_pattern.upper()
        if not fnmatchcase(attribute_value, attribute_pattern):
            return False
    return True
