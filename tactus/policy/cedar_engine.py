"""
The optional Cedar policy engine, installed with the tactus[cedar] extra.

Requests map one to one onto Cedar: the procedure is the principal, the policy
action is a Cedar action, and the resource is an entity whose attributes are the
resource attributes of the built-in vocabulary. Context carries the run
identifier, the names of the call's arguments (never their values) and the
history facts the policy file declares. Cedar denies anything no permit allows,
so a Cedar policy is an allow list by construction.

Policies are parsed and validated against the generated schema when the engine
is built, so a policy that refers to an unknown action, attribute or history
fact stops the run before it starts.
"""

from __future__ import annotations

from pathlib import Path
from typing import AbstractSet, Any, Optional

from tactus.policy.engine import (
    PolicyConfigurationError,
    PolicyDecision,
    PolicyEngine,
    PolicyEngineUnavailableError,
)
from tactus.policy.policy_file import HistoryQueryDeclarations, PolicyFileDocument
from tactus.policy.vocabulary import (
    PRINCIPAL_TYPE_NAME,
    RESOURCE_ATTRIBUTE_NAMES_FOR_ACTION_KIND,
    RESOURCE_TYPE_FOR_ACTION_KIND,
    PolicyActionKind,
    PolicyRequest,
)

CEDAR_ENGINE_NAME = "cedar"
CEDAR_EXTRA_NAME = "tactus[cedar]"
CEDAR_DEFAULT_DENY_RULE_IDENTIFIER = "cedar.default-deny"
CEDAR_DEFAULT_DENY_RULE_DESCRIPTION = "No Cedar permit policy matched"
CEDAR_POLICY_ANNOTATION_FOR_DESCRIPTION = "description"


def import_cedarpy_or_explain_missing_extra():
    try:
        import cedarpy
    except ImportError as missing_cedarpy_error:
        raise PolicyEngineUnavailableError(
            "the cedar policy engine needs the Cedar extra. "
            f"Install it with: pip install '{CEDAR_EXTRA_NAME}'"
        ) from missing_cedarpy_error
    return cedarpy


def generate_cedar_schema_text(
    history_queries: Optional[HistoryQueryDeclarations] = None,
) -> str:
    history_queries = history_queries or HistoryQueryDeclarations()
    history_attribute_declarations = [
        f"{count_declaration.fact_name}: Long" for count_declaration in history_queries.counts
    ] + [f"{once_declaration.fact_name}: Bool" for once_declaration in history_queries.once]
    history_record_type = "{" + ", ".join(history_attribute_declarations) + "}"
    schema_lines = [f"entity {PRINCIPAL_TYPE_NAME};"]
    for action_kind, resource_type in RESOURCE_TYPE_FOR_ACTION_KIND.items():
        attribute_declarations = ", ".join(
            f"{attribute_name}: String"
            for attribute_name in RESOURCE_ATTRIBUTE_NAMES_FOR_ACTION_KIND[action_kind]
        )
        schema_lines.append(f"entity {resource_type.value} {{{attribute_declarations}}};")
    schema_lines.append(
        "type RequestContext = {run_id: String, argument_names: Set<String>, "
        f"history: {history_record_type}}};"
    )
    for action_kind, resource_type in RESOURCE_TYPE_FOR_ACTION_KIND.items():
        schema_lines.append(
            f'action "{action_kind.value}" appliesTo {{ principal: [{PRINCIPAL_TYPE_NAME}], '
            f"resource: [{resource_type.value}], context: RequestContext }};"
        )
    return "\n".join(schema_lines) + "\n"


def _read_cedar_policies_text(policy_document: PolicyFileDocument) -> tuple[str, str]:
    engine_settings = policy_document.engine_settings
    inline_policies = engine_settings.get("policies")
    policy_file_setting = engine_settings.get("policy_file")
    policy_document_name = (
        str(policy_document.source_path) if policy_document.source_path else "<policy>"
    )
    unknown_settings = set(engine_settings) - {"policies", "policy_file"}
    if unknown_settings:
        raise PolicyConfigurationError(
            f"unknown cedar settings: {', '.join(sorted(unknown_settings))}",
            location=f"{policy_document_name} (cedar)",
        )
    if bool(inline_policies) == bool(policy_file_setting):
        raise PolicyConfigurationError(
            "the cedar section needs exactly one of policies (inline Cedar) or policy_file",
            location=f"{policy_document_name} (cedar)",
        )
    if inline_policies:
        if not isinstance(inline_policies, str):
            raise PolicyConfigurationError(
                "cedar.policies must be a string of Cedar policies",
                location=f"{policy_document_name} (cedar.policies)",
            )
        return inline_policies, f"{policy_document_name} (cedar.policies)"
    cedar_policy_path = Path(str(policy_file_setting)).expanduser()
    if not cedar_policy_path.is_absolute() and policy_document.source_path is not None:
        cedar_policy_path = policy_document.source_path.parent / cedar_policy_path
    try:
        return cedar_policy_path.read_text(encoding="utf-8"), str(cedar_policy_path)
    except OSError as read_error:
        raise PolicyConfigurationError(
            f"Cedar policy file could not be read: {read_error.strerror or read_error}",
            location=str(cedar_policy_path),
        ) from read_error


class CedarPolicyEngine(PolicyEngine):
    engine_name = CEDAR_ENGINE_NAME

    def __init__(
        self,
        cedar_policies_text: str,
        *,
        history_queries: Optional[HistoryQueryDeclarations] = None,
        registered_host_tool_names: Optional[AbstractSet[str]] = None,
        policies_source_name: str = "<cedar>",
    ):
        self._cedarpy = import_cedarpy_or_explain_missing_extra()
        self._history_queries = history_queries or HistoryQueryDeclarations()
        self._registered_host_tool_names = (
            frozenset(registered_host_tool_names)
            if registered_host_tool_names is not None
            else None
        )
        self._schema_text = generate_cedar_schema_text(self._history_queries)
        try:
            self._parsed_policy_set = self._cedarpy.PolicySet.from_str(cedar_policies_text)
        except ValueError as parse_error:
            raise PolicyConfigurationError(
                f"Cedar policies could not be parsed: {parse_error}",
                location=policies_source_name,
            ) from parse_error
        validation_result = self._cedarpy.validate_policies(cedar_policies_text, self._schema_text)
        if not validation_result.validation_passed:
            validation_messages = "; ".join(
                str(getattr(validation_error, "error", validation_error))
                for validation_error in validation_result.errors
            )
            raise PolicyConfigurationError(
                f"Cedar policies do not match the Tactus schema: {validation_messages}",
                location=policies_source_name,
            )
        self._annotations_by_cedar_policy_id = self._read_policy_annotations(cedar_policies_text)

    def _read_policy_annotations(self, cedar_policies_text: str) -> dict[str, dict[str, str]]:
        import json

        policies_as_json = json.loads(self._cedarpy.policies_to_json_str(cedar_policies_text))
        return {
            cedar_policy_id: dict(policy_json.get("annotations") or {})
            for cedar_policy_id, policy_json in (
                policies_as_json.get("staticPolicies") or {}
            ).items()
        }

    def history_queries(self) -> HistoryQueryDeclarations:
        return self._history_queries

    @property
    def schema_text(self) -> str:
        return self._schema_text

    def _rule_identity(self, cedar_policy_id: str) -> tuple[str, str]:
        annotations = self._annotations_by_cedar_policy_id.get(cedar_policy_id, {})
        return (
            annotations.get("id", cedar_policy_id),
            annotations.get(CEDAR_POLICY_ANNOTATION_FOR_DESCRIPTION, ""),
        )

    def _history_context_with_every_declared_fact(self, policy_request: PolicyRequest):
        complete_history_context: dict[str, Any] = {}
        for count_declaration in self._history_queries.counts:
            complete_history_context[count_declaration.fact_name] = int(
                policy_request.history_context.get(count_declaration.fact_name, 0)
            )
        for once_declaration in self._history_queries.once:
            complete_history_context[once_declaration.fact_name] = bool(
                policy_request.history_context.get(once_declaration.fact_name, False)
            )
        return complete_history_context

    def _cedar_request_and_entities(self, policy_request: PolicyRequest):
        resource_type_name = policy_request.resource.resource_type.value
        resource_identifier = policy_request.resource.identifier
        resource_attributes = {
            attribute_name: str(policy_request.resource.attributes.get(attribute_name, ""))
            for attribute_name in RESOURCE_ATTRIBUTE_NAMES_FOR_ACTION_KIND[
                policy_request.action_kind
            ]
        }
        principal_reference = {
            "type": PRINCIPAL_TYPE_NAME,
            "id": policy_request.procedure_identifier,
        }
        resource_reference = {"type": resource_type_name, "id": resource_identifier}
        cedar_request = {
            "principal": principal_reference,
            "action": {"type": "Action", "id": policy_request.action_kind.value},
            "resource": resource_reference,
            "context": {
                "run_id": policy_request.run_identifier,
                "argument_names": list(policy_request.argument_names),
                "history": self._history_context_with_every_declared_fact(policy_request),
            },
        }
        cedar_entities = [
            {"uid": principal_reference, "attrs": {}, "parents": []},
            {"uid": resource_reference, "attrs": resource_attributes, "parents": []},
        ]
        return cedar_request, cedar_entities

    def decide(self, policy_request: PolicyRequest) -> PolicyDecision:
        from tactus.policy.builtin_allow_list_engine import (
            HOST_TOOL_ALLOW_LIST_RULE_DESCRIPTION,
            HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER,
        )

        if (
            policy_request.action_kind is PolicyActionKind.TOOL_CALL
            and self._registered_host_tool_names is not None
            and policy_request.resource.attributes.get("tool")
            not in self._registered_host_tool_names
        ):
            return PolicyDecision(
                permitted=False,
                rule_identifier=HOST_TOOL_ALLOW_LIST_RULE_IDENTIFIER,
                rule_description=HOST_TOOL_ALLOW_LIST_RULE_DESCRIPTION,
                engine_name=self.engine_name,
            )
        cedar_request, cedar_entities = self._cedar_request_and_entities(policy_request)
        authorization_result = self._cedarpy.is_authorized(
            cedar_request, self._parsed_policy_set, cedar_entities, self._schema_text
        )
        evaluation_errors = list(authorization_result.diagnostics.errors)
        deciding_policy_ids = list(authorization_result.diagnostics.reasons)
        if deciding_policy_ids:
            rule_identifier, rule_description = self._rule_identity(sorted(deciding_policy_ids)[0])
        elif authorization_result.allowed:
            rule_identifier, rule_description = ("cedar.permit", "")
        elif evaluation_errors:
            rule_identifier = CEDAR_DEFAULT_DENY_RULE_IDENTIFIER
            rule_description = (
                f"{CEDAR_DEFAULT_DENY_RULE_DESCRIPTION}; evaluation errors: "
                + "; ".join(str(evaluation_error) for evaluation_error in evaluation_errors)
            )
        else:
            rule_identifier = CEDAR_DEFAULT_DENY_RULE_IDENTIFIER
            rule_description = CEDAR_DEFAULT_DENY_RULE_DESCRIPTION
        return PolicyDecision(
            permitted=bool(authorization_result.allowed),
            rule_identifier=rule_identifier,
            rule_description=rule_description,
            engine_name=self.engine_name,
        )


def create_cedar_policy_engine(
    policy_document: PolicyFileDocument,
    *,
    registered_host_tool_names: Optional[AbstractSet[str]] = None,
) -> CedarPolicyEngine:
    import_cedarpy_or_explain_missing_extra()
    cedar_policies_text, policies_source_name = _read_cedar_policies_text(policy_document)
    return CedarPolicyEngine(
        cedar_policies_text,
        history_queries=policy_document.history_queries,
        registered_host_tool_names=registered_host_tool_names,
        policies_source_name=policies_source_name,
    )
