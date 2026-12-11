"""
Asking a decision: one call sends the evidence and every question to the
provider, and returns one answer per question.

Each call is one checkpoint that holds the answers and the facts about the
call, never the evidence. A resumed run gets the saved answers back, so the
provider is not asked twice and the answers cannot change between the first
run and its replay.
"""

from __future__ import annotations

import dataclasses
import inspect
import logging
import os
import time
from typing import Any, Callable, Mapping, Optional, Sequence

from tactus.decisions.answers import (
    DecisionAnswerError,
    answer_with_declared_verdict,
    complete_answer_from_mocked_value,
)
from tactus.decisions.decision_declaration import (
    DecisionDeclaration,
    require_that_the_provider_can_answer,
)
from tactus.decisions.evidence import DecisionEvidence, decision_evidence_from
from tactus.decisions.policy_declarations import (
    policy_input_arguments_for,
    policy_output_values_for,
)
from tactus.decisions.provider_requests import (
    ProviderRequestSender,
    send_provider_request_over_https,
)
from tactus.decisions.question_definitions import (
    DecisionDeclarationError,
    DecisionQuestion,
    decision_questions_from_definitions,
)

logger = logging.getLogger(__name__)

DECISION_CHECKPOINT_TYPE = "decision_ask"
MOCK_MODEL_NAME = "mock"
CALL_OPTIONS_FIELDS = frozenset({"questions"})

TemplateResolver = Callable[[str], str]


class DecisionPrimitive:
    def __init__(
        self,
        declaration: DecisionDeclaration,
        *,
        execution_context: Any = None,
        mock_manager: Any = None,
        log_handler: Any = None,
        resolve_template: Optional[TemplateResolver] = None,
        send_provider_request: Optional[ProviderRequestSender] = None,
        answers_given_by_the_scenario: Optional[Callable[[], Mapping[str, Any]]] = None,
    ):
        self.declaration = declaration
        self.execution_context = execution_context
        self.mock_manager = mock_manager
        self.log_handler = log_handler
        self.resolve_template = resolve_template
        self.send_provider_request = send_provider_request
        self.answers_given_by_the_scenario = answers_given_by_the_scenario
        self.facts_about_the_last_call: Optional[dict[str, Any]] = None
        self.answers_of_the_last_call: Optional[dict[str, Any]] = None
        self.number_of_times_asked = 0

    @property
    def name(self) -> str:
        return self.declaration.name

    def ask(self, evidence_value: Any, call_options: Any = None) -> dict[str, Any]:
        evidence = decision_evidence_from(evidence_value)
        questions = self._questions_for_this_call(call_options)

        if self.execution_context is None:
            saved_call = self._ask_under_policy(evidence, questions)
        else:
            calling_frame = inspect.currentframe()
            calling_frame = calling_frame.f_back if calling_frame else None
            source_info = (
                {
                    "file": calling_frame.f_code.co_filename,
                    "line": calling_frame.f_lineno,
                    "function": calling_frame.f_code.co_name,
                }
                if calling_frame
                else None
            )
            saved_call = self.execution_context.checkpoint(
                fn=lambda: self._ask_under_policy(evidence, questions),
                checkpoint_type=DECISION_CHECKPOINT_TYPE,
                source_info=source_info,
            )

        self.facts_about_the_last_call = dict(saved_call["call"])
        self.answers_of_the_last_call = dict(saved_call["answers"])
        self.number_of_times_asked += 1
        return dict(saved_call["answers"])

    def _questions_for_this_call(self, call_options: Any) -> tuple[DecisionQuestion, ...]:
        questions = self.declaration.questions
        if call_options:
            if not isinstance(call_options, Mapping):
                raise DecisionDeclarationError(
                    f"Decision '{self.name}': the second value of a call is a table of "
                    "options, such as { questions = { ... } }"
                )
            undeclared_option_names = sorted(
                str(option_name)
                for option_name in call_options
                if option_name not in CALL_OPTIONS_FIELDS
            )
            if undeclared_option_names:
                raise DecisionDeclarationError(
                    f"Decision '{self.name}': a call does not take "
                    f"'{undeclared_option_names[0]}'; it takes questions"
                )
            questions_added_by_this_call = decision_questions_from_definitions(
                self.name, call_options.get("questions")
            )
            for added_question in questions_added_by_this_call:
                if added_question.name in self.declaration.question_names:
                    raise DecisionDeclarationError(
                        f"Decision '{self.name}': the call adds a question named "
                        f"'{added_question.name}', which the block already declares"
                    )
            require_that_the_provider_can_answer(
                self.name, self.declaration.provider_adapter, questions_added_by_this_call
            )
            questions = questions + questions_added_by_this_call

        if self.resolve_template is None:
            return questions
        return tuple(
            dataclasses.replace(
                question, instructions=self.resolve_template(question.instructions)
            )
            for question in questions
        )

    def _ask_under_policy(
        self, evidence: DecisionEvidence, questions: Sequence[DecisionQuestion]
    ) -> dict[str, Any]:
        from tactus.policy.procedure_code_policy import run_under_the_current_procedure_policy
        from tactus.policy.vocabulary import DECISION_ACTION_GROUP

        return run_under_the_current_procedure_policy(
            action_name=self.name,
            action_group=DECISION_ACTION_GROUP,
            input_arguments=policy_input_arguments_for(self.declaration, len(questions)),
            perform_action=lambda: self._answers_and_call_facts(evidence, questions),
            output_values_for_result=lambda saved_call: policy_output_values_for(
                self.declaration, saved_call["answers"]
            ),
        )

    def _answers_and_call_facts(
        self, evidence: DecisionEvidence, questions: Sequence[DecisionQuestion]
    ) -> dict[str, Any]:
        started_at = time.perf_counter()
        mocked_answers = self._mocked_answers_for(evidence, questions)
        if mocked_answers is not None:
            answers_by_question_name = mocked_answers
            call_facts = self._call_facts(MOCK_MODEL_NAME, 0, 0, 0, request_count=0)
        else:
            answers_by_question_name, call_facts = self._answers_from_the_provider(
                evidence, questions
            )
        call_facts["duration_ms"] = round((time.perf_counter() - started_at) * 1000, 3)
        call_facts["question_count"] = len(questions)

        saved_call = {
            "answers": {
                question.name: answer_with_declared_verdict(
                    question, answers_by_question_name[question.name]
                )
                for question in questions
            },
            "call": call_facts,
        }
        self._emit_cost_event(call_facts)
        return saved_call

    def _mocked_answers_for(
        self, evidence: DecisionEvidence, questions: Sequence[DecisionQuestion]
    ) -> Optional[dict[str, dict[str, Any]]]:
        arguments_a_mock_condition_can_match = {"evidence": evidence.as_one_text()}
        mocked_values = (
            self.mock_manager.get_mock_response(self.name, arguments_a_mock_condition_can_match)
            if self.mock_manager is not None
            else None
        )
        scenario_answers = (
            dict(self.answers_given_by_the_scenario() or {})
            if self.answers_given_by_the_scenario is not None
            else {}
        )
        if scenario_answers:
            mocked_values = {
                **(mocked_values if isinstance(mocked_values, Mapping) else {}),
                **scenario_answers,
            }
        if mocked_values is None:
            if os.environ.get("TACTUS_MOCK_MODE") == "1":
                raise DecisionAnswerError(
                    f"Decision '{self.name}' has no mock, and mock mode never contacts a "
                    f"provider. Add it to Mocks, such as Mocks {{ {self.name} = {{ returns = "
                    "{ question_name = 0.9 } } }, or give its answers in the scenario."
                )
            return None
        if not isinstance(mocked_values, Mapping):
            raise DecisionAnswerError(
                f"Mock for decision '{self.name}' must return a table of question names "
                "to answers"
            )
        questions_by_name = {question.name: question for question in questions}
        for mocked_question_name in mocked_values:
            if mocked_question_name not in questions_by_name:
                raise DecisionAnswerError(
                    f"Mock for decision '{self.name}' answers '{mocked_question_name}', "
                    f"which is not one of its questions: {', '.join(sorted(questions_by_name))}"
                )
        for question in questions:
            if question.name not in mocked_values:
                raise DecisionAnswerError(
                    f"Mock for decision '{self.name}' gives no answer for question "
                    f"'{question.name}'"
                )
        mocked_answers = {
            question.name: complete_answer_from_mocked_value(
                self.name, question, mocked_values[question.name]
            )
            for question in questions
        }
        try:
            if self.mock_manager is not None:
                self.mock_manager.record_call(
                    self.name, arguments_a_mock_condition_can_match, dict(mocked_values)
                )
        except Exception as recording_failure:
            logger.debug(
                "Could not record the mocked call to decision %s: %s",
                self.name,
                recording_failure,
            )
        return mocked_answers

    def _answers_from_the_provider(
        self, evidence: DecisionEvidence, questions: Sequence[DecisionQuestion]
    ) -> tuple[dict[str, Mapping[str, Any]], dict[str, Any]]:
        provider_adapter = self.declaration.provider_adapter
        questions_per_request = provider_adapter.maximum_questions_per_request or len(questions)
        answers_by_question_name: dict[str, Mapping[str, Any]] = {}
        model_that_answered: Optional[str] = None
        input_tokens = output_tokens = cached_input_tokens = request_count = 0

        for first_question_position in range(0, len(questions), questions_per_request):
            questions_in_this_request = questions[
                first_question_position : first_question_position + questions_per_request
            ]
            http_request = provider_adapter.http_request_for(
                model=self.declaration.model,
                evidence=evidence,
                questions=questions_in_this_request,
                provider_options=self.declaration.provider_options,
            )
            if self.send_provider_request is not None:
                response_body = self.send_provider_request(
                    provider_adapter, http_request, self.declaration.timeout_seconds
                )
            else:
                response_body = self._send_from_this_process_or_through_the_broker(
                    provider_adapter, http_request
                )
            provider_response = provider_adapter.response_from(
                questions_in_this_request, response_body
            )
            answers_by_question_name.update(provider_response.answers_by_question_name)
            model_that_answered = provider_response.model_that_answered or model_that_answered
            input_tokens += provider_response.input_tokens
            output_tokens += provider_response.output_tokens
            cached_input_tokens += provider_response.cached_input_tokens
            request_count += 1

        return answers_by_question_name, self._call_facts(
            model_that_answered or self.declaration.model,
            input_tokens,
            output_tokens,
            cached_input_tokens,
            request_count=request_count,
        )

    def _send_from_this_process_or_through_the_broker(
        self, provider_adapter: Any, http_request: Any
    ) -> Any:
        if not os.environ.get(provider_adapter.api_key_environment_variable):
            from tactus.broker.client import BrokerClient

            broker_client = BrokerClient.from_environment()
            if broker_client is not None:
                from tactus.decisions.host_requests import (
                    send_provider_request_through_the_broker,
                )

                return send_provider_request_through_the_broker(
                    broker_client,
                    provider_adapter,
                    http_request,
                    self.declaration.timeout_seconds,
                    decision_name=self.name,
                )
        return send_provider_request_over_https(
            provider_adapter,
            http_request,
            self.declaration.timeout_seconds,
            decision_name=self.name,
        )

    def _call_facts(
        self,
        model_that_answered: str,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int,
        *,
        request_count: int,
    ) -> dict[str, Any]:
        return {
            "provider": self.declaration.provider,
            "model": model_that_answered,
            "request_count": request_count,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_input_tokens": cached_input_tokens,
            },
        }

    def _emit_cost_event(self, call_facts: Mapping[str, Any]) -> None:
        log_handler = self.log_handler or getattr(self.execution_context, "log_handler", None)
        if log_handler is None:
            return
        from tactus.protocols.models import CostEvent

        usage = call_facts["usage"]
        try:
            log_handler.log(
                CostEvent(
                    agent_name=self.name,
                    model=str(call_facts["model"]),
                    provider=self.declaration.provider,
                    prompt_tokens=usage["input_tokens"],
                    completion_tokens=usage["output_tokens"],
                    total_tokens=usage["input_tokens"] + usage["output_tokens"],
                    prompt_cost=0.0,
                    completion_cost=0.0,
                    total_cost=0.0,
                    duration_ms=int(call_facts.get("duration_ms") or 0),
                )
            )
        except Exception as logging_failure:
            logger.debug(
                "Could not log the usage of decision %s: %s", self.name, logging_failure
            )
