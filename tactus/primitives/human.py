"""
Human Primitive - Human-in-the-Loop (HITL) operations.

Provides:
- Human.approve(opts) - Request yes/no approval (blocking)
- Human.input(opts) - Request free-form input (blocking)
- Human.select(opts) - Request selection from options (blocking)
- Human.multiple(items) - Request multiple inputs in one interaction (blocking)
- Human.review(opts) - Request review with options (blocking)
- Human.notify(opts) - Send notification (non-blocking)
- Human.escalate(opts) - Escalate to human (blocking)
- Human.custom(opts) - Request custom component interaction (blocking)

Deprecated:
- Human.inputs(items) - Use Human.multiple() instead
"""

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


def policy_output_values_for(interaction_kind: str, interaction_result: Any) -> dict[str, Any]:
    if interaction_kind == "approve":
        return {"approved": bool(interaction_result)}
    if interaction_kind == "review":
        decision = (
            interaction_result.get("decision") if isinstance(interaction_result, dict) else None
        )
        return {"decision": str(decision or "")}
    return {}


CHECKPOINT_TYPES_BY_HUMAN_INTERACTION_KIND = {
    "approve": "hitl_approval",
    "input": "hitl_input",
    "review": "hitl_review",
    "escalate": "hitl_escalation",
    "select": "hitl_select",
    "upload": "hitl_upload",
    "inputs": "hitl_inputs",
    "multiple": "hitl_inputs",
    "custom": "hitl_custom",
}


class HumanPrimitive:
    """
    Manages human-in-the-loop operations for procedures.

    Uses a pluggable HITLHandler protocol implementation to manage
    actual human interactions (via CLI, web UI, API, etc.).
    """

    def __init__(self, execution_context, hitl_config: Optional[dict[str, Any]] = None):
        """
        Initialize Human primitive.

        Args:
            execution_context: ExecutionContext with HITL handler
            hitl_config: Optional HITL declarations from YAML
        """
        self.execution_context = execution_context
        self.hitl_config = hitl_config or {}
        self.policy_decision_point_provider: Optional[Callable[[], Any]] = None
        logger.debug("HumanPrimitive initialized")

    def _convert_lua_to_python(self, lua_value: Any) -> Any:
        """Recursively convert Lua tables to Python dicts or lists."""
        if lua_value is None:
            return None
        # Check if it's a Lua table (has .items() but not a dict)
        if hasattr(lua_value, "items") and not isinstance(lua_value, dict):
            # Get all items from the Lua table
            table_items = list(lua_value.items())

            # Check if this is an array-like table (numeric keys starting from 1)
            if table_items and all(isinstance(key, int) for key, _ in table_items):
                # Sort by key and extract values to create a Python list
                sorted_items = sorted(table_items, key=lambda item: item[0])
                # Check if keys are consecutive starting from 1
                sorted_keys = [key for key, _ in sorted_items]
                expected_keys = list(range(1, len(sorted_items) + 1))
                if sorted_keys == expected_keys:
                    return [self._convert_lua_to_python(value) for _, value in sorted_items]

            # Otherwise, convert to dict (string keys or mixed)
            result = {}
            for key, value in table_items:
                result[key] = self._convert_lua_to_python(value)
            return result
        elif isinstance(lua_value, dict):
            # Recursively convert nested dicts
            return {key: self._convert_lua_to_python(value) for key, value in lua_value.items()}
        elif isinstance(lua_value, (list, tuple)):
            # Recursively convert lists
            return [self._convert_lua_to_python(item) for item in lua_value]
        else:
            # Primitive type, return as-is
            return lua_value

    _ACTION_METADATA_KEYS = (
        "action_key",
        "resource_refs",
        "preconditions",
        "expires_at",
        "response_schema",
        "ui_schema",
    )

    def _with_action_metadata(
        self,
        options: dict[str, Any],
        metadata: Optional[dict[str, Any]] = None,
        primitive_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """Add the host-neutral action contract without rewriting opaque values."""
        result = dict(metadata or {})
        for key in self._ACTION_METADATA_KEYS:
            if key in options:
                result[key] = self._convert_lua_to_python(options[key])
        if primitive_name and "response_schema" in result:
            try:
                import jsonschema

                jsonschema.validators.validator_for(result["response_schema"]).check_schema(
                    result["response_schema"]
                )
            except jsonschema.SchemaError as exc:
                raise ValueError(
                    f"Human.{primitive_name} response_schema is invalid: {exc.message}"
                ) from exc
        return result

    def _validated_response_value(
        self,
        value: Any,
        options: dict[str, Any],
        primitive_name: str,
    ) -> Any:
        """Validate a response when the procedure declared a JSON Schema."""
        response_schema = options.get("response_schema")
        if response_schema is None:
            return value

        schema = self._convert_lua_to_python(response_schema)
        try:
            import jsonschema

            jsonschema.validators.validator_for(schema).check_schema(schema)
            jsonschema.validate(instance=value, schema=schema)
        except jsonschema.SchemaError as exc:
            raise ValueError(
                f"Human.{primitive_name} response_schema is invalid: {exc.message}"
            ) from exc
        except jsonschema.ValidationError as exc:
            path = ".".join(str(part) for part in exc.absolute_path)
            location = f" at {path}" if path else ""
            raise ValueError(
                f"Human.{primitive_name} response does not match response_schema{location}: "
                f"{exc.message}"
            ) from exc
        return value

    def _approve_without_policy(self, options: Optional[dict[str, Any]] = None) -> bool:
        """
        Request yes/no approval from human (BLOCKING).

        Args:
            options: Dict with options OR string message for convenience
                - message: str - Message to show human
                - context: Dict - Additional context
                - timeout: int - Timeout in seconds (None = no timeout)
                - default: bool - Default if timeout (default: False)
                - config_key: str - Reference to hitl: declaration

        Returns:
            bool - True if approved, False if rejected/timeout

        Example (Lua):
            -- Simple form (just message string)
            local approved = Human.approve("Deploy to production?")

            -- Full form (with options)
            local approved = Human.approve({
                message = "Deploy to production?",
                context = {environment = "prod"},
                timeout = 3600,
                default = false
            })

            if approved then
                deploy()
            end
        """
        # Convert Lua tables to Python dicts recursively
        options_dict = self._convert_lua_to_python(options) or {}

        # Support string message shorthand: Human.approve("message")
        if isinstance(options_dict, str):
            options_dict = {"message": options_dict}

        # Check for config reference
        config_key = options_dict.get("config_key")
        if config_key and config_key in self.hitl_config:
            # Merge config with runtime options (runtime wins)
            config_opts = self.hitl_config[config_key].copy()
            config_opts.update(options_dict)
            options_dict = config_opts

        message = options_dict.get("message", "Approval requested")
        context = options_dict.get("context", {})
        timeout = options_dict.get("timeout")
        default = options_dict.get("default", False)

        logger.info("Human approval requested: %s...", message[:50])

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        # This allows kill/resume to work - procedure can be restarted and will resume from this point
        logger.debug("[CHECKPOINT] Creating checkpoint for Human.approve(), type=hitl_approval")

        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="approval",
                message=message,
                timeout_seconds=timeout,
                default_value=default,
                options=None,
                metadata=self._with_action_metadata(options_dict, context, "approve"),
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_approval")
        logger.debug(
            "[CHECKPOINT] Human.approve() checkpoint completed, response=%s",
            response,
        )

        return self._validated_response_value(response.value, options_dict, "approve")

    def _input_without_policy(self, options: Optional[dict[str, Any]] = None) -> Optional[str]:
        """
        Request free-form input from human (BLOCKING).

        Args:
            options: dict with:
                - message: str - Prompt for human
                - placeholder: str - Input placeholder
                - timeout: int - Timeout in seconds
                - default: str - Default if timeout
                - config_key: str - Reference to hitl: declaration

        Returns:
            str or None - Human's input, or None if timeout with no default

        Example (Lua):
            local topic = Human.input({
                message = "What topic?",
                placeholder = "Enter topic...",
                timeout = 600
            })

            if topic then
                State.set("topic", topic)
            end
        """
        # Convert Lua table to dict if needed
        options_dict = self._convert_lua_to_python(options) or {}

        # Check for config reference
        config_key = options_dict.get("config_key")
        if config_key and config_key in self.hitl_config:
            config_opts = self.hitl_config[config_key].copy()
            config_opts.update(options_dict)
            options_dict = config_opts

        message = options_dict.get("message", "Input requested")
        placeholder = options_dict.get("placeholder", "")
        timeout = options_dict.get("timeout")
        default = options_dict.get("default")

        logger.debug("Human input requested: %s...", message[:50])

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="input",
                message=message,
                timeout_seconds=timeout,
                default_value=default,
                options=None,
                metadata=self._with_action_metadata(
                    options_dict, {"placeholder": placeholder}, "input"
                ),
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_input")

        return self._validated_response_value(response.value, options_dict, "input")

    def _review_without_policy(
        self, options: Optional[dict[str, Any]] = None
    ) -> Optional[dict[str, Any]]:
        """
        Request human review (BLOCKING).

        Args:
            options: dict with:
                - message: str - Review prompt
                - artifact: Any - Thing to review
                - artifact_type: str - Type of artifact
                - options: list[str] - Available actions
                - timeout: int - Timeout in seconds
                - config_key: str - Reference to hitl: declaration

        Returns:
            dict with:
                - decision: str - Selected option
                - edited_artifact: Any - Modified artifact (if edited)
                - feedback: str - Human feedback

        Example (Lua):
            local review = Human.review({
                message = "Review this document",
                artifact = document,
                artifact_type = "document",
                options = {"approve", "edit", "reject"}
            })

            if review.decision == "approve" then
                publish(review.artifact)
            end
        """
        # Convert Lua table to dict if needed
        options_dict = self._convert_lua_to_python(options) or {}

        # Check for config reference
        config_key = options_dict.get("config_key")
        if config_key and config_key in self.hitl_config:
            config_opts = self.hitl_config[config_key].copy()
            config_opts.update(options_dict)
            options_dict = config_opts

        message = options_dict.get("message", "Review requested")
        artifact = options_dict.get("artifact")
        options_list = options_dict.get("options", ["approve", "reject"])
        artifact_type = options_dict.get("artifact_type", "artifact")
        timeout = options_dict.get("timeout")

        logger.info("Human review requested: %s...", message[:50])

        # Convert artifact from Lua table to Python dict
        artifact_python = self._convert_lua_to_python(artifact) if artifact is not None else None

        # Convert options list to format expected by protocol: [{label, type}, ...]
        formatted_options = []
        for option_entry in options_list:
            # If already a dict with label/type, use as-is
            if isinstance(option_entry, dict) and "label" in option_entry:
                formatted_options.append(option_entry)
            # Otherwise treat as string label, default to "action" type
            else:
                formatted_options.append({"label": str(option_entry).title(), "type": "action"})

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="review",
                message=message,
                timeout_seconds=timeout,
                default_value={
                    "decision": "reject",
                    "edited_artifact": artifact_python,
                    "feedback": "",
                },
                options=formatted_options,
                metadata=self._with_action_metadata(
                    options_dict,
                    {"artifact": artifact_python, "artifact_type": artifact_type},
                    "review",
                ),
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_review")

        return self._validated_response_value(response.value, options_dict, "review")

    def _notify_without_policy(self, options: Optional[dict[str, Any]] = None) -> None:
        """
        Send notification to human (NON-BLOCKING).

        Note: In Tactus core, notifications are logged but not sent to HITL handler
        (since they're non-blocking). Implementations that need actual notification
        delivery should use a custom notification system.

        Args:
            options: dict with:
                - message: str - Notification message (required)
                - level: str - info, warning, error (default: info)

        Example (Lua):
            Human.notify({
                message = "Processing complete",
                level = "info"
            })
        """
        # Convert Lua table to dict if needed
        options_dict = self._convert_lua_to_python(options) or {}

        message = options_dict.get("message", "Notification")
        level = options_dict.get("level", "info")

        logger.info("Human notification: [%s] %s", level, message)

        # Accept the common action metadata even though base Tactus notifications
        # remain log-only. Host notification adapters can consume the same keys.
        self._with_action_metadata(options_dict, {"level": level})

        # In base Tactus, notifications are just logged
        # Implementations can override this to send actual notifications

    def _escalate_without_policy(self, options: Optional[dict[str, Any]] = None) -> None:
        """
        Escalate to human (BLOCKING).

        Stops workflow execution until human resolves the issue.
        Unlike approve/input/review, escalate has NO timeout - it blocks
        indefinitely until a human manually resumes the procedure.

        Args:
            options: dict with:
                - message: str - Escalation message
                - context: Dict - Error context
                - severity: str - Severity level (info/warning/error/critical)
                - config_key: str - Reference to hitl: declaration

        Returns:
            None - Execution resumes when human resolves

        Example (Lua):
            if attempts > 3 then
                Human.escalate({
                    message = "Cannot resolve automatically",
                    context = {attempts = attempts, error = last_error},
                    severity = "error"
                })
                -- Workflow continues here after human resolves
            end
        """
        # Convert Lua tables to Python dicts recursively
        options_dict = self._convert_lua_to_python(options) or {}

        # Check for config reference
        config_key = options_dict.get("config_key")
        if config_key and config_key in self.hitl_config:
            # Merge config with runtime options (runtime wins)
            config_opts = self.hitl_config[config_key].copy()
            config_opts.update(options_dict)
            options_dict = config_opts

        message = options_dict.get("message", "Escalation required")
        context = options_dict.get("context", {})
        severity = options_dict.get("severity", "error")

        logger.warning("Human escalation: %s... (severity: %s)", message[:50], severity)

        # Prepare metadata with severity and context
        metadata = self._with_action_metadata(
            options_dict, {"severity": severity, "context": context}, "escalate"
        )

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="escalation",
                message=message,
                timeout_seconds=None,  # No timeout - wait indefinitely
                default_value=None,  # No default - human must resolve
                options=None,
                metadata=metadata,
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_escalation")

        self._validated_response_value(response.value, options_dict, "escalate")

        logger.info("Human escalation resolved - resuming workflow")

    def _select_without_policy(self, options: Optional[dict[str, Any]] = None) -> Any:
        """
        Request selection from options (BLOCKING).

        Supports both single-select (radio buttons/dropdown) and multi-select (checkboxes).

        Args:
            options: Dict with:
                - message: str - Prompt for human
                - options: list[str] or list[dict] - Available choices
                - mode: str - "single" (default) or "multiple"
                - style: str - UI hint: "radio", "dropdown", "checkbox" (optional)
                - min: int - Minimum selections required (for multiple mode)
                - max: int - Maximum selections allowed (for multiple mode)
                - default: Any - Default selection(s) if timeout
                - timeout: int - Timeout in seconds
                - config_key: str - Reference to hitl: declaration

        Returns:
            For single mode: str - Selected option value
            For multiple mode: list[str] - Selected option values

        Example (Lua):
            -- Single select (radio buttons)
            local target = Human.select({
                message = "Choose deployment target",
                options = {"staging", "production", "development"},
                mode = "single",
                style = "radio"
            })

            -- Multi-select (checkboxes)
            local features = Human.select({
                message = "Which features to enable?",
                options = {"dark_mode", "notifications", "analytics"},
                mode = "multiple",
                min = 1,
                max = 2
            })
        """
        # Convert Lua tables to Python dicts recursively
        options_dict = self._convert_lua_to_python(options) or {}

        # Check for config reference
        config_key = options_dict.get("config_key")
        if config_key and config_key in self.hitl_config:
            config_opts = self.hitl_config[config_key].copy()
            config_opts.update(options_dict)
            options_dict = config_opts

        message = options_dict.get("message", "Selection required")
        options_list = options_dict.get("options", [])
        mode = options_dict.get("mode", "single")
        style = options_dict.get("style")  # UI hint: radio, dropdown, checkbox
        min_selections = options_dict.get("min", 1 if mode == "multiple" else None)
        max_selections = options_dict.get("max")
        timeout = options_dict.get("timeout")
        default = options_dict.get("default", [] if mode == "multiple" else None)

        logger.info("Human selection requested (%s): %s...", mode, message[:50])

        # Convert options list to format expected by protocol: [{label, value}, ...]
        formatted_options = []
        for option_entry in options_list:
            if isinstance(option_entry, dict) and "label" in option_entry:
                # Already formatted: {label: "...", value: "..."}
                formatted_options.append(option_entry)
            elif isinstance(option_entry, dict) and "value" in option_entry:
                # Has value but no label - use value as label
                formatted_options.append(
                    {"label": str(option_entry["value"]), "value": option_entry["value"]}
                )
            else:
                # Simple string - use as both label and value
                formatted_options.append({"label": str(option_entry), "value": option_entry})

        # Build metadata with select-specific fields
        metadata = {
            "mode": mode,
            "min": min_selections,
            "max": max_selections,
        }
        if style:
            metadata["style"] = style
        metadata = self._with_action_metadata(options_dict, metadata, "select")

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="select",
                message=message,
                timeout_seconds=timeout,
                default_value=default,
                options=formatted_options,
                metadata=metadata,
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_select")

        return self._validated_response_value(response.value, options_dict, "select")

    def _upload_without_policy(
        self, options: Optional[dict[str, Any]] = None
    ) -> Optional[dict[str, Any]]:
        """
        Request file upload from human (BLOCKING).

        Files are stored locally on the filesystem. The response contains
        the file path and metadata, not the file contents.

        Args:
            options: Dict with:
                - message: str - Upload prompt
                - accept: str or list[str] - Accepted file types (e.g., ".pdf,.doc" or ["image/*"])
                - max_size: str or int - Maximum file size (e.g., "10MB" or 10485760)
                - multiple: bool - Allow multiple files (default: False)
                - timeout: int - Timeout in seconds
                - config_key: str - Reference to hitl: declaration

        Returns:
            dict with file info (or list[dict] if multiple=True):
                - path: str - Local filesystem path to uploaded file
                - name: str - Original filename
                - size: int - File size in bytes
                - mime_type: str - MIME type of file

            Returns None if timeout with no default.

        Example (Lua):
            -- Single file upload
            local file = Human.upload({
                message = "Upload your document",
                accept = ".pdf,.doc,.docx",
                max_size = "10MB"
            })

            if file then
                print("Uploaded: " .. file.name)
                print("Path: " .. file.path)
                print("Size: " .. file.size .. " bytes")
            end

            -- Multiple file upload
            local images = Human.upload({
                message = "Upload images",
                accept = "image/*",
                multiple = true,
                max_size = "5MB"
            })

            for _, img in ipairs(images or {}) do
                print("Image: " .. img.name)
            end
        """
        # Convert Lua tables to Python dicts recursively
        options_dict = self._convert_lua_to_python(options) or {}

        # Check for config reference
        config_key = options_dict.get("config_key")
        if config_key and config_key in self.hitl_config:
            config_opts = self.hitl_config[config_key].copy()
            config_opts.update(options_dict)
            options_dict = config_opts

        message = options_dict.get("message", "File upload requested")
        accept = options_dict.get("accept")  # File type filter
        max_size = options_dict.get("max_size")  # Size limit
        multiple = options_dict.get("multiple", False)
        timeout = options_dict.get("timeout")

        logger.info("Human file upload requested: %s...", message[:50])

        # Normalize accept to list
        if isinstance(accept, str):
            accept = [a.strip() for a in accept.split(",")]

        # Normalize max_size to bytes
        if isinstance(max_size, str):
            max_size = self._parse_size(max_size)

        # Build metadata with upload-specific fields
        metadata = {
            "accept": accept,
            "max_size": max_size,
            "multiple": multiple,
        }
        metadata = self._with_action_metadata(options_dict, metadata, "upload")

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="upload",
                message=message,
                timeout_seconds=timeout,
                default_value=None,
                options=None,
                metadata=metadata,
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_upload")

        return self._validated_response_value(response.value, options_dict, "upload")

    def _parse_size(self, size_str: str) -> int:
        """Parse human-readable size string to bytes."""
        size_str = size_str.strip().upper()
        multipliers = {
            "B": 1,
            "KB": 1024,
            "MB": 1024 * 1024,
            "GB": 1024 * 1024 * 1024,
        }
        for suffix, multiplier in multipliers.items():
            if size_str.endswith(suffix):
                try:
                    return int(float(size_str[: -len(suffix)].strip()) * multiplier)
                except ValueError:
                    pass
        # Try parsing as raw number
        try:
            return int(size_str)
        except ValueError:
            logger.warning("Could not parse size '%s', using default", size_str)
            return 10 * 1024 * 1024  # Default 10MB

    def _inputs_without_policy(
        self, items: Optional[list[dict[str, Any]]] = None
    ) -> dict[str, Any]:
        """
        Request multiple inputs from human in a single interaction (BLOCKING).

        DEPRECATED: Use Human.multiple() instead for clearer naming.
        This method will be removed in a future version.

        Presents inputs as tabs in the UI, allowing the human to fill them all
        before submitting a single response.

        Args:
            items: list of input items, each with:
                - id: str - Unique ID for this item (required)
                - label: str - Short label for tabs (required)
                - type: str - Request type: "approval", "input", "select", etc. (required)
                - message: str - Prompt for this input (required)
                - options: list - Options for select/review types
                - required: bool - Whether this input is required (default: True)
                - metadata: dict - Type-specific metadata
                - timeout: int - Timeout in seconds
                - default: Any - Default value

        Returns:
            dict keyed by item ID with response values:
                {
                    "target": "production",
                    "confirm": True,
                    "notes": "Deploy notes..."
                }

        Example (Lua):
            local responses = Human.inputs({
                {
                    id = "target",
                    label = "Target",
                    type = "select",
                    message = "Which environment?",
                    options = {"staging", "production"}
                },
                {
                    id = "confirm",
                    label = "Confirm",
                    type = "approval",
                    message = "Are you sure?"
                },
                {
                    id = "notes",
                    label = "Notes",
                    type = "input",
                    message = "Any notes?",
                    required = false
                }
            })

            if responses.confirm then
                deploy(responses.target, responses.notes)
            end
        """
        # Deprecation warning
        logger.warning(
            "Human.inputs() is deprecated. Use Human.multiple() instead for clearer naming. "
            "This method will be removed in a future version."
        )

        # Convert Lua tables to Python dicts recursively
        logger.debug("Human.inputs() called with items type: %s", type(items))
        items_list = self._convert_lua_to_python(items) or []
        logger.debug(
            "Converted to items_list, length: %s, type: %s",
            len(items_list),
            type(items_list),
        )

        if not items_list:
            raise ValueError("Human.inputs() requires at least one item")

        # Validate items
        seen_ids = set()
        for index, item in enumerate(items_list):
            logger.debug(
                "Validating item %s: type=%s, keys=%s",
                index,
                type(item),
                list(item.keys()) if isinstance(item, dict) else "NOT A DICT",
            )

            # Ensure item is a dict
            if not isinstance(item, dict):
                raise ValueError(
                    f"Item {index} is not a dictionary (got {type(item).__name__}): {item}"
                )

            # Validate required fields
            if "id" not in item:
                raise ValueError("Each item must have an 'id' field")
            if "label" not in item:
                raise ValueError("Each item must have a 'label' field")
            if "type" not in item:
                raise ValueError("Each item must have a 'type' field")
            if "message" not in item:
                raise ValueError("Each item must have a 'message' field")

            # Check for duplicate IDs
            item_id = item["id"]
            if item_id in seen_ids:
                raise ValueError(f"Duplicate item ID: {item_id}")
            seen_ids.add(item_id)

        logger.info("Human inputs requested: %s items", len(items_list))

        # Build ControlRequestItem list
        from tactus.protocols.control import ControlRequestItem

        request_items = []
        for item in items_list:
            # Convert options if present
            options_list = item.get("options", [])
            formatted_options = []
            for option_entry in options_list:
                if isinstance(option_entry, dict) and "label" in option_entry:
                    formatted_options.append(option_entry)
                elif isinstance(option_entry, dict) and "value" in option_entry:
                    formatted_options.append(
                        {
                            "label": str(option_entry["value"]),
                            "value": option_entry["value"],
                        }
                    )
                else:
                    formatted_options.append({"label": str(option_entry), "value": option_entry})

            # Build metadata
            metadata = item.get("metadata", {})

            # Create ControlRequestItem
            request_item = ControlRequestItem(
                item_id=item["id"],
                label=item["label"],
                request_type=item["type"],
                message=item["message"],
                options=formatted_options,
                default_value=item.get("default"),
                required=item.get("required", True),
                metadata=metadata,
            )
            request_items.append(request_item)

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="inputs",
                message=f"Multiple inputs requested ({len(items_list)} items)",
                timeout_seconds=None,  # Individual items can have timeouts
                default_value={},
                options=None,
                metadata={"items": [item.model_dump() for item in request_items]},
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_inputs")

        # Response value should be a dict keyed by item ID
        result = response.value if isinstance(response.value, dict) else {}

        # Convert Python lists to Lua tables for nested values
        # This is needed when frontend returns arrays (e.g., multi-select results)
        lua_runtime = self.execution_context.lua_sandbox.lua
        converted_result = {}
        for key, value in result.items():
            if isinstance(value, list):
                # Convert Python list to Lua table
                converted_result[key] = lua_runtime.table_from(value)
            else:
                converted_result[key] = value

        return lua_runtime.table_from(converted_result)

    def _multiple_without_policy(
        self, items: Optional[list[dict[str, Any]]] = None
    ) -> dict[str, Any]:
        """
        Request multiple inputs from human in a single interaction (BLOCKING).

        This is the preferred method name for collecting multiple inputs.
        Use this instead of inputs() for clearer intent.

        Presents inputs in a unified UI (inline or modal), allowing the human to fill
        them all before submitting a single response.

        Args:
            items: list of input items, each with:
                - id: str - Unique ID for this item (required)
                - label: str - Short label for tabs (required)
                - type: str - Request type: "approval", "input", "select", etc. (required)
                - message: str - Prompt for this input (required)
                - options: list - Options for select/review types
                - required: bool - Whether this input is required (default: True)
                - metadata: dict - Type-specific metadata
                - timeout: int - Timeout in seconds
                - default: Any - Default value

        Returns:
            dict keyed by item ID with response values:
                {
                    "target": "production",
                    "confirm": True,
                    "notes": "Deploy notes..."
                }

        Example (Lua):
            local responses = Human.multiple({
                {
                    id = "target",
                    label = "Target",
                    type = "select",
                    message = "Which environment?",
                    options = {"staging", "production"}
                },
                {
                    id = "confirm",
                    label = "Confirm",
                    type = "approval",
                    message = "Are you sure?"
                },
                {
                    id = "notes",
                    label = "Notes",
                    type = "input",
                    message = "Any notes?",
                    required = false
                }
            })

            if responses.confirm then
                deploy(responses.target, responses.notes)
            end
        """
        return self._inputs_without_policy(items)

    def _custom_without_policy(self, options: Optional[dict[str, Any]] = None) -> Any:
        """
        Request custom component interaction from human (BLOCKING).

        Renders a custom UI component specified by metadata.component_type.
        The component receives all metadata and can return arbitrary values.

        Args:
            options: dict with:
                - component_type: str - Which custom component to render (required)
                - message: str - Message to display (required)
                - data: dict - Component-specific data (images, options, etc.)
                - actions: list[dict] - Optional action buttons
                - timeout: int - Timeout in seconds
                - default: Any - Default value if timeout
                - config_key: str - Reference to hitl: declaration

        Returns:
            Any - Value returned by the custom component
                  Could be a simple value (string, dict) or complex object
                  depending on the component implementation

        Example (Lua):
            local result = Human.custom({
                component_type = "image-selector",
                message = "Select your favorite image",
                data = {
                    images = {
                        {url = "https://...", label = "Option 1"},
                        {url = "https://...", label = "Option 2"}
                    }
                },
                actions = {
                    {id = "regenerate", label = "Regenerate", style = "secondary"}
                }
            })

            if result.action == "regenerate" then
                -- User clicked regenerate
                return {regenerate = true}
            else
                -- User selected an image
                return {selected_url = result}
            end
        """
        if not isinstance(options, dict):
            raise TypeError("custom() requires a dict argument with component_type and message")

        component_type = options.get("component_type")
        if not component_type:
            raise ValueError("custom() requires 'component_type' field in options")

        message = options.get("message")
        if not message:
            raise ValueError("custom() requires 'message' field in options")

        # Extract parameters
        data = options.get("data", {})
        actions = options.get("actions", [])
        timeout = options.get("timeout")
        default = options.get("default")
        config_key = options.get("config_key")

        # Build metadata with custom component info
        metadata = {
            "component_type": component_type,
            "data": data,
            "actions": actions,
        }
        metadata = self._with_action_metadata(options, metadata, "custom")

        logger.info("Human custom component requested: %s", component_type)

        # CRITICAL: Wrap HITL call in checkpoint for transparent durability
        def checkpoint_fn():
            return self.execution_context.wait_for_human(
                request_type="custom",
                message=message,
                timeout_seconds=timeout,
                default_value=default,
                options=None,
                metadata=metadata,
                config_key=config_key,
            )

        response = self.execution_context.checkpoint(checkpoint_fn, "hitl_custom")

        return self._validated_response_value(response.value, options, "custom")

    def _policy_message_for(self, options_or_items: Any) -> str:
        converted_options = self._convert_lua_to_python(options_or_items)
        if isinstance(converted_options, str):
            return converted_options
        if isinstance(converted_options, dict):
            return str(converted_options.get("message", "") or "")
        if isinstance(converted_options, list):
            return "; ".join(
                str(item.get("message", "") or "")
                for item in converted_options
                if isinstance(item, dict)
            )
        return ""

    def _saved_checkpoint_state_for(self, interaction_kind: str) -> str:
        checkpoint_type = CHECKPOINT_TYPES_BY_HUMAN_INTERACTION_KIND.get(interaction_kind)
        saved_state_of_next_checkpoint = getattr(
            self.execution_context, "saved_state_of_next_checkpoint", None
        )
        if checkpoint_type is None or not callable(saved_state_of_next_checkpoint):
            return "fresh"
        return saved_state_of_next_checkpoint(checkpoint_type)

    def _interaction_under_policy(
        self, interaction_kind: str, options_or_items: Any, interact: Any
    ) -> Any:
        from tactus.reactive.rule_condition_guard import refuse_while_evaluating_rule_condition

        refuse_while_evaluating_rule_condition(f"Human.{interaction_kind}")
        from tactus.policy.procedure_code_actions import run_procedure_code_action_under_policy
        from tactus.policy.vocabulary import HUMAN_ACTION_GROUP, human_interaction_action

        policy_decision_point = (
            self.policy_decision_point_provider()
            if self.policy_decision_point_provider is not None
            else None
        )
        if policy_decision_point is None:
            return interact()
        return run_procedure_code_action_under_policy(
            policy_decision_point,
            saved_checkpoint_state=self._saved_checkpoint_state_for(interaction_kind),
            action_name=human_interaction_action(interaction_kind),
            action_group=HUMAN_ACTION_GROUP,
            input_arguments={"message": self._policy_message_for(options_or_items)},
            perform_action=interact,
            output_values_for_result=lambda interaction_result: policy_output_values_for(
                interaction_kind, interaction_result
            ),
        )

    def approve(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "approve", options, lambda: self._approve_without_policy(options)
        )

    def input(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "input", options, lambda: self._input_without_policy(options)
        )

    def review(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "review", options, lambda: self._review_without_policy(options)
        )

    def select(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "select", options, lambda: self._select_without_policy(options)
        )

    def inputs(self, items: Any = None) -> Any:
        return self._interaction_under_policy(
            "inputs", items, lambda: self._inputs_without_policy(items)
        )

    def multiple(self, items: Any = None) -> Any:
        return self._interaction_under_policy(
            "multiple", items, lambda: self._multiple_without_policy(items)
        )

    def notify(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "notify", options, lambda: self._notify_without_policy(options)
        )

    def escalate(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "escalate", options, lambda: self._escalate_without_policy(options)
        )

    def upload(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "upload", options, lambda: self._upload_without_policy(options)
        )

    def custom(self, options: Any = None) -> Any:
        return self._interaction_under_policy(
            "custom", options, lambda: self._custom_without_policy(options)
        )

    def __repr__(self) -> str:
        return f"HumanPrimitive(config_keys={list(self.hitl_config.keys())})"
