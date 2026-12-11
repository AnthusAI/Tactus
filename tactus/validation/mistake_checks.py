"""
Static mistake checks for Tactus DSL source.

Walks the ANTLR parse tree without executing any code and reports the
mistakes that are syntactically valid Lua but meaningless to Tactus:

- unknown blocks such as ``Proceduer {``
- unknown field types such as ``field.strng``
- unknown keys in a Procedure block such as ``inputs =``
- undefined names, including tools referenced by name

Every finding carries a line and column and, where a close match exists,
a "did you mean" suggestion.

The checks are deliberately conservative: a name is only reported when it is
not declared anywhere in the file, is not a Lua standard name, and is not a
name the Tactus runtime provides. String tool references can legitimately come
from configuration the file cannot see, so they are reported as warnings.
"""

import difflib
from dataclasses import dataclass
from typing import Optional

from antlr4 import ParserRuleContext
from antlr4.tree.Tree import TerminalNode

from tactus.core.registry import ValidationMessage
from .generated.LuaParser import LuaParser

LUA_STANDARD_NAMES = frozenset(
    {
        "assert",
        "collectgarbage",
        "coroutine",
        "debug",
        "dofile",
        "error",
        "getmetatable",
        "io",
        "ipairs",
        "load",
        "loadstring",
        "math",
        "next",
        "os",
        "package",
        "pairs",
        "pcall",
        "print",
        "rawequal",
        "rawget",
        "rawlen",
        "rawset",
        "require",
        "select",
        "setmetatable",
        "string",
        "table",
        "tonumber",
        "tostring",
        "type",
        "unpack",
        "utf8",
        "xpcall",
        "_G",
        "_VERSION",
        "bit",
        "bit32",
        "jit",
    }
)

RUNTIME_PROVIDED_NAMES = frozenset(
    {
        "Checkpoint",
        "checkpoint",
        "File",
        "Host",
        "Human",
        "Iterations",
        "Json",
        "Log",
        "MessageHistory",
        "Retry",
        "Sleep",
        "State",
        "state",
        "Step",
        "Stop",
        "System",
        "Tool",
        "Toolset",
        "params",
        "Procedure",
        "Session",
        "Sandbox",
    }
)

FIELD_TYPE_NAMES = frozenset(
    {
        "string",
        "number",
        "boolean",
        "array",
        "object",
        "integer",
        "equals_expected",
        "min_length",
        "contains",
    }
)

SCHEMA_FIELD_TYPE_NAMES = frozenset({"string", "number", "boolean", "array", "object", "integer"})

PROCEDURE_BLOCK_KEYS = frozenset(
    {
        "input",
        "output",
        "state",
        "dependencies",
        "mode",
        "run",
        "name",
        "description",
        "version",
        "reactive",
        "inbox",
        "outbox",
        "rules",
        "on",
        "timers",
        "silence",
        "policy",
        "max_depth",
        "max_turns",
        "async",
    }
)

NAMING_BLOCK_FUNCTIONS = frozenset(
    {
        "Agent",
        "Tool",
        "Toolset",
        "Procedure",
        "Model",
        "Context",
        "Corpus",
        "Retriever",
        "Compactor",
        "Task",
        "Prompt",
        "Hitl",
        "Specification",
        "Classify",
        "ClassifyProcedure",
        "Decision",
        "DSPyAgent",
        "Signature",
        "Module",
        "LM",
    }
)

SUGGESTION_SIMILARITY_CUTOFF = 0.75


class _RecordingNameSet(set):
    every_declared_name: set = set()

    def add(self, name):
        _RecordingNameSet.every_declared_name.add(name)
        super().add(name)


@dataclass
class _Scope:
    names: set
    parent: Optional["_Scope"]

    def __post_init__(self):
        self.names = _RecordingNameSet(self.names)

    def declares(self, name: str) -> bool:
        scope: Optional[_Scope] = self
        while scope is not None:
            if name in scope.names:
                return True
            scope = scope.parent
        return False


def _dsl_global_names() -> frozenset:
    from tactus.core.dsl_stubs import create_dsl_stubs
    from tactus.core.registry import RegistryBuilder

    stub_names = create_dsl_stubs(RegistryBuilder())
    return frozenset(name for name in stub_names if not name.startswith("_tactus_register"))


_cached_known_names: Optional[frozenset] = None


def known_global_names() -> frozenset:
    global _cached_known_names
    if _cached_known_names is None:
        _cached_known_names = LUA_STANDARD_NAMES | RUNTIME_PROVIDED_NAMES | _dsl_global_names()
    return _cached_known_names


def suggest_close_match(name: str, candidates) -> Optional[str]:
    candidate_list = sorted(set(candidates))
    lowered = {candidate.lower(): candidate for candidate in candidate_list}
    if name.lower() in lowered and lowered[name.lower()] != name:
        return lowered[name.lower()]
    matches = difflib.get_close_matches(
        name, candidate_list, n=1, cutoff=SUGGESTION_SIMILARITY_CUTOFF
    )
    return matches[0] if matches else None


def _string_literal_value(string_context) -> Optional[str]:
    text = string_context.getText()
    if text.startswith("[["):
        return text[2:-2]
    if len(text) >= 2 and text[0] in "\"'" and text[-1] == text[0]:
        return text[1:-1]
    return None


def _is_terminal_named(node, token_text: str) -> bool:
    return isinstance(node, TerminalNode) and node.getText() == token_text


class MistakeChecker:
    """Two-pass static analysis over a parsed Lua DSL chunk."""

    def __init__(self) -> None:
        self.errors: list[ValidationMessage] = []
        self.warnings: list[ValidationMessage] = []
        self._assigned_global_names: set = set()
        self._declared_block_names: set = set()
        self._declared_tool_names: set = set()
        self._tool_string_references: list = []
        self._known_names = known_global_names()
        self._reported_name_locations: set = set()

    def check(self, parse_tree) -> None:
        _RecordingNameSet.every_declared_name = set()
        self._collect_declarations(parse_tree)
        self._walk_block(parse_tree.chunk().block(), _Scope(set(), None))
        self._check_tool_string_references()

    def _suggestion_pool(self) -> set:
        return self._assigned_global_names | _RecordingNameSet.every_declared_name

    def _location_of(self, node) -> tuple:
        if isinstance(node, TerminalNode):
            return (node.symbol.line, node.symbol.column)
        return (node.start.line, node.start.column)

    def _add_error(self, node, message: str, declaration: Optional[str] = None) -> None:
        self.errors.append(
            ValidationMessage(
                level="error",
                message=message,
                location=self._location_of(node),
                declaration=declaration,
            )
        )

    def _add_warning(self, node, message: str, declaration: Optional[str] = None) -> None:
        self.warnings.append(
            ValidationMessage(
                level="warning",
                message=message,
                location=self._location_of(node),
                declaration=declaration,
            )
        )

    def _collect_declarations(self, node) -> None:
        if isinstance(node, LuaParser.StatContext):
            self._collect_from_statement(node)
        if isinstance(node, LuaParser.FunctioncallContext):
            self._collect_from_call(node)
        if isinstance(node, ParserRuleContext):
            for child in node.getChildren():
                self._collect_declarations(child)

    def _collect_from_statement(self, statement) -> None:
        variable_list = statement.varlist()
        if variable_list is not None:
            for variable in variable_list.var():
                if variable.NAME() is not None and variable.getChildCount() == 1:
                    self._assigned_global_names.add(variable.NAME().getText())
        first_child = statement.getChild(0)
        if _is_terminal_named(first_child, "function"):
            function_name = statement.funcname()
            if function_name is not None:
                names = function_name.NAME()
                if names:
                    self._assigned_global_names.add(names[0].getText())

    def _collect_from_call(self, call) -> None:
        callee = call.getChild(0)
        if not isinstance(callee, TerminalNode) or callee.getText() not in NAMING_BLOCK_FUNCTIONS:
            return
        arguments = call.args()
        if len(arguments) >= 2 and arguments[0].string() is not None:
            declared_name = _string_literal_value(arguments[0].string())
            if declared_name:
                self._assigned_global_names.add(declared_name)
                self._declared_block_names.add(declared_name)
                if callee.getText() in {"Tool", "Toolset"}:
                    self._declared_tool_names.add(declared_name)

    def _walk_block(self, block, scope: _Scope, share_scope: bool = False) -> None:
        active_scope = scope if share_scope else _Scope(set(), scope)
        for statement in block.stat():
            self._walk_statement(statement, active_scope)
        return_statement = block.retstat()
        if return_statement is not None and return_statement.explist() is not None:
            self._walk_expression_list(return_statement.explist(), active_scope)

    def _walk_statement(self, statement, scope: _Scope) -> None:
        first_child = statement.getChild(0)
        first_text = first_child.getText()
        if statement.functioncall() is not None:
            self._walk_call(statement.functioncall(), scope)
            return
        if statement.varlist() is not None:
            self._walk_expression_list(statement.explist(), scope)
            for variable in statement.varlist().var():
                self._walk_variable(variable, scope, is_assignment_target=True)
            return
        if first_text == "do":
            self._walk_block(statement.block(0), scope)
            return
        if first_text == "while":
            self._walk_expression(statement.exp(0), scope)
            self._walk_block(statement.block(0), scope)
            return
        if first_text == "repeat":
            loop_scope = _Scope(set(), scope)
            self._walk_block(statement.block(0), loop_scope, share_scope=True)
            self._walk_expression(statement.exp(0), loop_scope)
            return
        if first_text == "if":
            for condition in statement.exp():
                self._walk_expression(condition, scope)
            for branch in statement.block():
                self._walk_block(branch, scope)
            return
        if first_text == "for":
            self._walk_for(statement, scope)
            return
        if first_text == "function":
            self._walk_named_function(statement, scope)
            return
        if first_text == "local":
            self._walk_local(statement, scope)

    def _walk_for(self, statement, scope: _Scope) -> None:
        loop_scope = _Scope(set(), scope)
        if _is_terminal_named(statement.getChild(2), "="):
            for bound in statement.exp():
                self._walk_expression(bound, scope)
            loop_scope.names.add(statement.NAME().getText())
        else:
            self._walk_expression_list(statement.explist(), scope)
            for name in statement.namelist().NAME():
                loop_scope.names.add(name.getText())
        self._walk_block(statement.block(0), loop_scope)

    def _walk_named_function(self, statement, scope: _Scope) -> None:
        function_name = statement.funcname()
        names = function_name.NAME()
        is_method = any(_is_terminal_named(child, ":") for child in function_name.getChildren())
        if len(names) > 1 or is_method:
            self._reference_name(names[0], scope)
        self._walk_function_body(statement.funcbody(), scope, implicit_self=is_method)

    def _walk_local(self, statement, scope: _Scope) -> None:
        if _is_terminal_named(statement.getChild(1), "function"):
            scope.names.add(statement.NAME().getText())
            self._walk_function_body(statement.funcbody(), scope)
            return
        if statement.explist() is not None:
            self._walk_expression_list(statement.explist(), scope)
        for name in statement.attnamelist().NAME():
            scope.names.add(name.getText())

    def _walk_function_body(self, body, scope: _Scope, implicit_self: bool = False) -> None:
        function_scope = _Scope(set(), scope)
        if implicit_self:
            function_scope.names.add("self")
        parameters = body.parlist()
        if parameters is not None and parameters.namelist() is not None:
            for name in parameters.namelist().NAME():
                function_scope.names.add(name.getText())
        self._walk_block(body.block(), function_scope)

    def _walk_expression_list(self, expression_list, scope: _Scope) -> None:
        if expression_list is None:
            return
        for expression in expression_list.exp():
            self._walk_expression(expression, scope)

    def _walk_expression(self, expression, scope: _Scope) -> None:
        for child in expression.getChildren():
            self._walk_generic(child, scope)

    def _walk_generic(self, node, scope: _Scope) -> None:
        if isinstance(node, LuaParser.ExpContext):
            self._walk_expression(node, scope)
        elif isinstance(node, LuaParser.FunctiondefContext):
            self._walk_function_body(node.funcbody(), scope)
        elif isinstance(node, LuaParser.PrefixexpContext):
            self._walk_prefix_expression(node, scope)
        elif isinstance(node, LuaParser.TableconstructorContext):
            self._walk_table(node, scope)
        elif isinstance(node, LuaParser.FunctioncallContext):
            self._walk_call(node, scope)

    def _walk_prefix_expression(self, node, scope: _Scope) -> None:
        for index, child in enumerate(node.getChildren()):
            if isinstance(child, TerminalNode):
                if index == 0 and child.symbol.type == LuaParser.NAME:
                    self._reference_name(child, scope)
            else:
                self._walk_generic(child, scope)

    def _walk_variable(self, variable, scope: _Scope, is_assignment_target: bool) -> None:
        if variable.getChildCount() == 1 and variable.NAME() is not None:
            if not is_assignment_target:
                self._reference_name(variable.NAME(), scope)
            return
        for child in variable.getChildren():
            if not isinstance(child, TerminalNode):
                self._walk_generic(child, scope)

    def _walk_table(self, table, scope: _Scope) -> None:
        field_list = table.fieldlist()
        if field_list is None:
            return
        for table_field in field_list.field():
            for expression in table_field.exp():
                self._walk_expression(expression, scope)

    def _walk_call(self, call, scope: _Scope) -> None:
        callee = call.getChild(0)
        callee_name = None
        if isinstance(callee, TerminalNode) and callee.symbol.type == LuaParser.NAME:
            callee_name = callee.getText()
            shadowed_locally = scope.declares(callee_name)
            self._check_call_target(call, callee, callee_name, shadowed_locally, scope)
            self._reference_name(callee, scope, call_with_block=self._has_block_argument(call))
        for child in call.getChildren():
            if isinstance(child, TerminalNode):
                continue
            if isinstance(child, LuaParser.ArgsContext):
                self._walk_arguments(child, scope)
            else:
                self._walk_generic(child, scope)
        if callee_name is not None and not scope.declares(callee_name):
            self._check_block_keys_and_tools(call, callee_name, scope)

    def _has_block_argument(self, call) -> bool:
        return any(argument.tableconstructor() is not None for argument in call.args())

    def _walk_arguments(self, arguments, scope: _Scope) -> None:
        if arguments.explist() is not None:
            self._walk_expression_list(arguments.explist(), scope)
        elif arguments.tableconstructor() is not None:
            self._walk_table(arguments.tableconstructor(), scope)

    def _check_call_target(
        self, call, callee, callee_name: str, shadowed_locally: bool, scope: _Scope
    ) -> None:
        if shadowed_locally or callee_name != "field":
            return
        children = list(call.getChildren())
        if len(children) >= 3 and _is_terminal_named(children[1], "."):
            type_token = children[2]
            if isinstance(type_token, TerminalNode):
                type_name = type_token.getText()
                if type_name not in FIELD_TYPE_NAMES:
                    suggestion = suggest_close_match(type_name, FIELD_TYPE_NAMES)
                    hint = (
                        f" Did you mean 'field.{suggestion}'?"
                        if suggestion
                        else f" Known field types: {', '.join(sorted(SCHEMA_FIELD_TYPE_NAMES))}."
                    )
                    self._add_error(
                        type_token,
                        f"Unknown field type 'field.{type_name}'.{hint}",
                        declaration="field",
                    )

    def _check_block_keys_and_tools(self, call, callee_name: str, scope: _Scope) -> None:
        arguments = call.args()
        table = None
        for argument in arguments:
            if argument.tableconstructor() is not None:
                table = argument.tableconstructor()
                break
        if table is None or table.fieldlist() is None:
            return
        keys = []
        for table_field in table.fieldlist().field():
            if table_field.NAME() is not None and not table_field.exp() == []:
                keys.append(table_field)
        if callee_name == "Procedure":
            self._check_procedure_keys(keys)
        if callee_name == "Agent":
            self._collect_agent_tool_references(keys)

    def _check_procedure_keys(self, key_fields) -> None:
        for table_field in key_fields:
            key_name = table_field.NAME().getText()
            if key_name in PROCEDURE_BLOCK_KEYS:
                continue
            suggestion = suggest_close_match(key_name, PROCEDURE_BLOCK_KEYS)
            if suggestion is None and key_name.endswith("s"):
                suggestion = suggest_close_match(key_name[:-1], PROCEDURE_BLOCK_KEYS)
            hint = f" Did you mean '{suggestion}'?" if suggestion else ""
            allowed = ", ".join(sorted(PROCEDURE_BLOCK_KEYS)[:8]) + ", ..."
            self._add_error(
                table_field.NAME(),
                f"Unknown key '{key_name}' in Procedure block.{hint}"
                + ("" if suggestion else f" Allowed keys include: {allowed}"),
                declaration="Procedure",
            )

    def _collect_agent_tool_references(self, key_fields) -> None:
        for table_field in key_fields:
            if table_field.NAME().getText() != "tools":
                continue
            value = table_field.exp(0)
            for string_context in self._string_literals_in_table_value(value):
                tool_name = _string_literal_value(string_context)
                if tool_name:
                    self._tool_string_references.append((string_context, tool_name))

    def _string_literals_in_table_value(self, expression):
        found = []
        table_nodes = []
        self._find_nodes(expression, LuaParser.TableconstructorContext, table_nodes)
        if not table_nodes:
            return found
        outer_table = table_nodes[0]
        if outer_table.fieldlist() is None:
            return found
        for table_field in outer_table.fieldlist().field():
            if table_field.NAME() is not None or len(table_field.exp()) != 1:
                continue
            element = table_field.exp(0)
            if element.getChildCount() == 1 and element.string() is not None:
                found.append(element.string())
        return found

    def _find_nodes(self, node, node_type, collector) -> None:
        if isinstance(node, node_type):
            collector.append(node)
        if isinstance(node, ParserRuleContext):
            for child in node.getChildren():
                self._find_nodes(child, node_type, collector)

    def _check_tool_string_references(self) -> None:
        for string_context, tool_name in self._tool_string_references:
            if tool_name in self._declared_tool_names or tool_name in self._suggestion_pool():
                continue
            suggestion = suggest_close_match(
                tool_name, self._declared_tool_names | self._suggestion_pool()
            )
            if suggestion is None:
                continue
            self._add_warning(
                string_context,
                f"Tool '{tool_name}' is not defined in this file. Did you mean '{suggestion}'? "
                "(If it comes from an MCP server or configured toolset, ignore this.)",
                declaration="Agent",
            )

    def _reference_name(self, name_node, scope: _Scope, call_with_block: bool = False) -> None:
        name = name_node.getText()
        if scope.declares(name) or name in self._known_names:
            return
        if name in self._assigned_global_names:
            return
        location = self._location_of(name_node)
        if location in self._reported_name_locations:
            return
        self._reported_name_locations.add(location)
        candidates = self._known_names | self._suggestion_pool()
        suggestion = suggest_close_match(name, candidates)
        hint = f" Did you mean '{suggestion}'?" if suggestion else ""
        if call_with_block:
            self._add_error(name_node, f"Unknown block '{name}'.{hint}", declaration=name)
        else:
            self._add_error(name_node, f"Undefined name '{name}'.{hint}", declaration=name)


def check_for_mistakes(parse_tree) -> tuple:
    """Return (errors, warnings) found by static analysis of the parse tree."""
    checker = MistakeChecker()
    checker.check(parse_tree)
    return checker.errors, checker.warnings
