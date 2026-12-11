"""
What `triage = Decision { ... }` puts in the procedure's variable: something
procedure code calls with evidence, and asks for the facts of its last call.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from tactus.decisions.decision_primitive import DecisionPrimitive

TEMPORARY_DECISION_NAME_PREFIX = "_temp_decision_"

LuaValueConverter = Callable[[Any], Any]


class DecisionHandle:
    lua_readable_attribute_names = frozenset({"last_call"})

    def __init__(
        self,
        name: str,
        primitive_for_name: Callable[[str], DecisionPrimitive],
        python_value_from_lua: LuaValueConverter,
    ):
        self.name = name
        self._primitive_for_name = primitive_for_name
        self._python_value_from_lua = python_value_from_lua
        self._primitive: Optional[DecisionPrimitive] = None

    @property
    def primitive(self) -> DecisionPrimitive:
        if self._primitive is None or self._primitive.name != self.name:
            self._primitive = self._primitive_for_name(self.name)
        return self._primitive

    def __call__(self, evidence: Any = None, call_options: Any = None) -> Any:
        return self.primitive.ask(
            self._python_value_from_lua(evidence),
            self._python_value_from_lua(call_options) if call_options is not None else None,
        )

    def last_call(self) -> Any:
        return self.primitive.facts_about_the_last_call

    def __repr__(self) -> str:
        return f"DecisionHandle('{self.name}')"
