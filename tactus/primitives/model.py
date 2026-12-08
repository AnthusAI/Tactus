"""
Model primitive for ML inference with automatic checkpointing.
"""

import logging
import time
from typing import Any, Optional, Type

from pydantic import BaseModel, ValidationError
from tactus.core.execution_context import ExecutionContext
from tactus.models.schema import resolve_schema
from tactus.models.types import PredictionCost, PredictionResult
from tactus.registry.storage import resolve_path

logger = logging.getLogger(__name__)


class ModelPrimitive:
    """
    Model primitive for ML inference operations.

    Unlike agents (conversational LLMs), models handle:
    - Classification (sentiment, intent, NER)
    - Extraction (quotes, entities, facts)
    - Embeddings (semantic search, clustering)
    - Custom ML inference (any trained model)

    Each .predict() call is automatically checkpointed for durability.
    """

    def __init__(
        self,
        model_name: str,
        config: dict,
        context: Optional[ExecutionContext] = None,
        mock_manager: Optional[Any] = None,
        reasoning_effort: Optional[str] = None,
        verbosity: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ):
        """
        Initialize model primitive.

        Args:
            model_name: Name of the model (for checkpointing)
            config: Model configuration dict with:
                - type: Backend type (http, pytorch, bert, sklearn, etc.)
                - input: Optional input schema
                - output: Optional output schema
                - Backend-specific config (endpoint, path, etc.)
            context: Execution context for checkpointing
            reasoning_effort: Optional runtime-level GPT-5-family reasoning effort control
            verbosity: Optional runtime-level GPT-5-family response verbosity control
            max_tokens: Optional runtime-level maximum response token control
            temperature: Optional runtime-level sampling temperature control
        """
        self.model_name = model_name
        self.config = config
        self.context = context
        self.mock_manager = mock_manager
        self.reasoning_effort = reasoning_effort
        self.verbosity = verbosity
        self.max_tokens = max_tokens
        self.temperature = temperature

        # Resolve input/output schemas to Pydantic models
        self.input_schema_dict = config.get("input", {})
        self.output_schema_dict = config.get("output", {})

        try:
            self.input_schema: Optional[Type[BaseModel]] = resolve_schema(
                self.input_schema_dict, f"{model_name}_Input"
            )
            self.output_schema: Optional[Type[BaseModel]] = resolve_schema(
                self.output_schema_dict, f"{model_name}_Output"
            )
        except (ImportError, AttributeError, TypeError) as e:
            raise ValueError(f"Failed to resolve schema for model '{model_name}': {e}") from e

        self.backend = self._create_backend(config)

        # Cumulative statistics tracking
        self._total_inference_cost: float = 0.0
        self._total_compute_time_ms: float = 0.0
        self._prediction_count: int = 0

    def _create_backend(self, config: dict):
        """
        Create appropriate backend based on model type.

        Args:
            config: Model configuration

        Returns:
            Backend instance
        """
        model_type = config.get("type")

        if model_type == "mock":
            from tactus.backends.ensemble_backend import MockBackend

            return MockBackend(config.get("value"))

        if model_type == "http":
            from tactus.backends.http_backend import HTTPModelBackend

            return HTTPModelBackend(
                endpoint=config["endpoint"],
                timeout=config.get("timeout", 30.0),
                headers=config.get("headers"),
                cost_per_call=config.get("cost_per_call"),
            )

        if model_type == "pytorch":
            from tactus.backends.pytorch_backend import PyTorchModelBackend

            resolved_path = resolve_path(
                config["path"],
                cache_dir=config.get("cache_dir"),
                client=config.get("s3_client"),
            )

            return PyTorchModelBackend(
                path=resolved_path,
                device=config.get("device", "cpu"),
                labels=config.get("labels"),
            )

        if model_type == "sklearn":
            from tactus.backends.sklearn_backend import SklearnModelBackend

            resolved_path = resolve_path(
                config["path"],
                cache_dir=config.get("cache_dir"),
                client=config.get("s3_client"),
            )

            return SklearnModelBackend(
                path=resolved_path,
                labels=config.get("labels"),
            )

        if model_type == "hf_sequence_classifier":
            from tactus.backends.hf_sequence_classifier_backend import (
                HFSequenceClassifierBackend,
            )

            return HFSequenceClassifierBackend(
                model=config["model"],
                revision=config.get("revision"),
                device=config.get("device"),
            )

        if model_type == "llm":
            from tactus.backends.llm_backend import LLMModelBackend

            resolved_temperature = (
                config["temperature"] if "temperature" in config else self.temperature
            )
            resolved_max_tokens = (
                config["max_tokens"] if "max_tokens" in config else self.max_tokens
            )
            resolved_reasoning_effort = (
                config["reasoning_effort"]
                if "reasoning_effort" in config
                else config.get("openai_reasoning_effort", self.reasoning_effort)
            )
            resolved_verbosity = config["verbosity"] if "verbosity" in config else self.verbosity

            return LLMModelBackend(
                model=config["model"],
                system_prompt=config.get("system_prompt", ""),
                provider=config.get("provider"),
                temperature=resolved_temperature,
                max_tokens=resolved_max_tokens,
                reasoning_effort=resolved_reasoning_effort,
                verbosity=resolved_verbosity,
                mock_manager=self.mock_manager,
                registry=None,  # TODO: Pass registry when available
                execution_context=None,  # Don't checkpoint internal agent turns
            )

        if model_type == "registry":
            from tactus.backends.registry_backend import RegistryBackend
            from tactus.registry.factory import create_registry

            # Get or create registry
            registry_dir = config.get("registry_dir")
            registry = create_registry(
                registry_type=config.get("registry_type"),
                registry_dir=registry_dir,
                tracking_uri=config.get("tracking_uri"),
                region_name=config.get("region"),
            )

            return RegistryBackend(
                registry=registry,
                model_name=config["name"],
                version=config.get("version"),
                fallback_config=config.get("fallback"),
            )

        if model_type == "ensemble":
            from tactus.backends.ensemble_backend import EnsembleBackend

            members = config.get("members", [])
            backends = [
                ModelPrimitive(
                    m.get("name", "member"), m, context=None, mock_manager=self.mock_manager
                ).backend
                for m in members
            ]
            return EnsembleBackend(backends=backends, strategy=config.get("strategy", "vote"))

        if model_type in {"ab_test", "traffic_split"}:
            from tactus.backends.ensemble_backend import ABTestBackend

            arms = config.get("arms", [])
            backends = [
                ModelPrimitive(
                    a.get("name", "arm"), a, context=None, mock_manager=self.mock_manager
                ).backend
                for a in arms
            ]
            return ABTestBackend(
                backends=backends, weights=config.get("weights"), seed=config.get("seed")
            )

        raise ValueError(
            "Unknown model type: "
            f"{model_type}. Supported types: http, pytorch, sklearn, hf_sequence_classifier, llm, registry"
        )

    def predict(self, input_data: Any) -> Any:
        """
        Run model inference with automatic checkpointing.

        Args:
            input_data: Input to the model (format depends on backend)

        Returns:
            Model prediction result
        """
        if self.context is None:
            # No context - run directly without checkpointing but still validate
            return self._execute_predict_under_policy(input_data)

        # With context - checkpoint the operation
        # Capture source location
        import inspect

        current_frame = inspect.currentframe()
        if current_frame and current_frame.f_back:
            caller_frame = current_frame.f_back
            source_info = {
                "file": caller_frame.f_code.co_filename,
                "line": caller_frame.f_lineno,
                "function": caller_frame.f_code.co_name,
            }
        else:
            source_info = None

        return self.context.checkpoint(
            fn=lambda: self._execute_predict_under_policy(input_data),
            checkpoint_type="model_predict",
            source_info=source_info,
        )

    def _execute_predict_under_policy(self, input_data: Any) -> Any:
        from tactus.policy.procedure_code_policy import run_under_the_current_procedure_policy
        from tactus.policy.vocabulary import MODEL_ACTION_GROUP, MODEL_PREDICT_ACTION

        return run_under_the_current_procedure_policy(
            action_name=MODEL_PREDICT_ACTION,
            action_group=MODEL_ACTION_GROUP,
            input_arguments={
                "name": str(self.model_name),
                "type": str((self.config or {}).get("type") or ""),
            },
            perform_action=lambda: self._execute_predict(input_data),
        )

    def _execute_predict(self, input_data: Any) -> Any:
        """
        Execute the actual prediction.

        Args:
            input_data: Input to the model

        Returns:
            Model prediction result (wrapped in PredictionResult)

        Raises:
            ValidationError: If input_data doesn't match input_schema
        """
        # Validate input if schema is defined
        if self.input_schema is not None:
            try:
                # For dict input, validate directly
                if isinstance(input_data, dict):
                    validated_input = self.input_schema(**input_data)
                    input_data = validated_input.model_dump()
                else:
                    # For non-dict, wrap in a dict with single "input" field if schema expects it
                    # Otherwise, validation will fail with clear error message
                    validated_input = self.input_schema(input=input_data)
                    input_data = validated_input.model_dump()["input"]
            except ValidationError as e:
                logger.error(
                    f"Model '{self.model_name}' input validation failed: {e}",
                    extra={"model_name": self.model_name, "input_data": input_data},
                )
                raise

        if self.mock_manager is not None:
            args_payload = input_data if isinstance(input_data, dict) else {"input": input_data}
            mock_result = self.mock_manager.get_mock_response(
                self.model_name,
                args_payload,
            )
            if mock_result is not None:
                # Ensure temporal mocks advance and calls are available for assertions.
                try:
                    self.mock_manager.record_call(
                        self.model_name,
                        args_payload,
                        mock_result,
                    )
                except Exception as exc:
                    logger.debug(
                        "Failed to record model mock call for %s: %s", self.model_name, exc
                    )
                # Wrap mock result in PredictionResult for API consistency
                cost = PredictionCost(compute_time_ms=0.0)
                prediction_result = PredictionResult(
                    output=mock_result,
                    cost=cost,
                    model_version=None,
                    backend_type=self.config.get("type"),
                )
                return prediction_result

        # Track timing
        start_time = time.perf_counter()
        result = self.backend.predict_sync(input_data)
        elapsed_ms = (time.perf_counter() - start_time) * 1000

        # Extract cost and output from backend result
        # LLM backend returns: {"result": <output>, "cost": {...}, "usage": {...}}
        # HTTP/PyTorch backends return raw output
        metadata = None
        if isinstance(result, dict) and "result" in result and "cost" in result:
            # LLM backend format (has both "result" and "cost" keys)
            output = result["result"]
            backend_cost = result.get("cost", {})
            backend_usage = result.get("usage", {})
            metadata = result.get("meta") or result.get("metadata")

            # Create PredictionCost from backend data
            cost = PredictionCost(
                inference_cost=backend_cost.get("total_cost"),
                compute_time_ms=elapsed_ms,
                tokens_in=backend_usage.get("prompt_tokens"),
                tokens_out=backend_usage.get("completion_tokens"),
            )
        else:
            # HTTP/PyTorch backend format (raw output)
            output = result
            cost = PredictionCost(compute_time_ms=elapsed_ms)

        # Validate output if schema is defined
        if self.output_schema is not None:
            try:
                if isinstance(output, dict):
                    _ = self.output_schema(**output)
                else:
                    # Wrap non-dict result
                    _ = self.output_schema(output=output)
            except ValidationError as e:
                # Log warning but don't fail - backend may be external/untrusted
                logger.warning(
                    f"Model '{self.model_name}' output validation failed: {e}. "
                    f"Backend returned: {output}",
                    extra={"model_name": self.model_name, "result": output},
                )

        # Wrap in PredictionResult
        prediction_result = PredictionResult(
            output=output,
            cost=cost,
            model_version=None,
            backend_type=self.config.get("type"),
            metadata=metadata,
        )

        # Accumulate statistics
        self._prediction_count += 1
        if cost.compute_time_ms is not None:  # pragma: no branch
            self._total_compute_time_ms += cost.compute_time_ms
        if cost.inference_cost is not None:
            self._total_inference_cost += cost.inference_cost

        # Emit CostEvent so CostCollectorLogHandler (used by TactusScore) can
        # aggregate costs from ClassifyProcedure/LLMModel predictions the same
        # way DSPyAgentHandle does for Agent-based scores.
        self._emit_cost_event(cost)

        return prediction_result

    def _emit_cost_event(self, cost: "PredictionCost") -> None:
        """Emit a CostEvent to the execution context log handler for cost tracking."""
        if self.context is None:
            return

        log_handler = getattr(self.context, "log_handler", None)
        if log_handler is None:
            return
        from tactus.protocols.models import CostEvent

        inference_cost = cost.inference_cost or 0.0
        cost_event = CostEvent(
            agent_name=self.model_name,
            model=self.config.get("model") or self.model_name,
            provider=self.config.get("provider") or "unknown",
            prompt_tokens=cost.tokens_in or 0,
            completion_tokens=cost.tokens_out or 0,
            total_tokens=(cost.tokens_in or 0) + (cost.tokens_out or 0),
            prompt_cost=0.0,
            completion_cost=inference_cost,
            total_cost=inference_cost,
            duration_ms=int(cost.compute_time_ms or 0),
        )
        log_handler.log(cost_event)

    @property
    def total_cost(self) -> float:
        """Return total accumulated inference cost across all predictions."""
        return self._total_inference_cost

    @property
    def prediction_count(self) -> int:
        """Return total number of predictions made."""
        return self._prediction_count

    @property
    def avg_latency_ms(self) -> float:
        """Return average latency in milliseconds across all predictions."""
        if self._prediction_count == 0:
            return 0.0
        return self._total_compute_time_ms / self._prediction_count

    def __call__(self, input_data: Any) -> Any:
        """
        Execute model inference using the callable interface.

        This is an alias for predict() that enables the unified callable syntax:
            result = classifier({text = "Hello"})

        Args:
            input_data: Input to the model (format depends on backend)

        Returns:
            Model prediction result
        """
        return self.predict(input_data)

    def __repr__(self) -> str:
        return f"ModelPrimitive({self.model_name}, type={self.config.get('type')})"
