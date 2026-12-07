"""
Finding the policy engine a policy file selects.

The built-in engine is part of core. Every other engine is a separate
distribution that registers itself under the tactus.policy_engines entry point
group, so core never imports an optional engine or its dependencies.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import AbstractSet, Callable, Optional

from tactus.policy.builtin_allow_list_engine import BuiltinAllowListPolicyEngine
from tactus.policy.engine import PolicyEngine, PolicyEngineUnavailableError
from tactus.policy.policy_file import BUILTIN_ENGINE_NAME, PolicyFileDocument

POLICY_ENGINE_ENTRY_POINT_GROUP = "tactus.policy_engines"

EXTRA_TO_INSTALL_FOR_KNOWN_OPTIONAL_ENGINE = {
    "cedar": "tactus[cedar]",
}

PolicyEngineFactory = Callable[..., PolicyEngine]


def _discover_entry_point_engine_factory(engine_name: str) -> Optional[PolicyEngineFactory]:
    for engine_entry_point in entry_points(group=POLICY_ENGINE_ENTRY_POINT_GROUP):
        if engine_entry_point.name == engine_name:
            return engine_entry_point.load()
    return None


def _load_known_optional_engine_factory(engine_name: str) -> Optional[PolicyEngineFactory]:
    if engine_name == "cedar":
        from tactus.policy.cedar_engine import create_cedar_policy_engine

        return create_cedar_policy_engine
    return None


def build_policy_engine(
    policy_document: Optional[PolicyFileDocument],
    *,
    registered_host_tool_names: Optional[AbstractSet[str]] = None,
) -> PolicyEngine:
    policy_document = policy_document or PolicyFileDocument()
    engine_name = policy_document.engine_name
    if engine_name == BUILTIN_ENGINE_NAME:
        return BuiltinAllowListPolicyEngine(
            policy_document, registered_host_tool_names=registered_host_tool_names
        )

    engine_factory = _discover_entry_point_engine_factory(engine_name)
    if engine_factory is None:
        engine_factory = _load_known_optional_engine_factory(engine_name)
    if engine_factory is None:
        extra_to_install = EXTRA_TO_INSTALL_FOR_KNOWN_OPTIONAL_ENGINE.get(engine_name)
        install_hint = (
            f" Install it with: pip install '{extra_to_install}'" if extra_to_install else ""
        )
        raise PolicyEngineUnavailableError(
            f"policy engine {engine_name!r} is not installed.{install_hint}",
            location=str(policy_document.source_path) if policy_document.source_path else None,
        )
    return engine_factory(policy_document, registered_host_tool_names=registered_host_tool_names)
