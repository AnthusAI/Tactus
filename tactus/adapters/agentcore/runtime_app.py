"""Ready-made AgentCore Runtime application for a packaged Tactus procedure.

Set TACTUS_PROCEDURE_PATH to the procedure file packaged with the runtime. Set
TACTUS_AGENTCORE_MEMORY_ID to keep checkpoints and policy history in an AgentCore Memory
resource. The HTTP contract is the runtime's own: POST /invocations and GET /ping.

Run it as the runtime entry point with: python -m tactus.adapters.agentcore.runtime_app
"""

import os
from pathlib import Path
from typing import Any, Mapping, Optional

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from tactus.adapters.agentcore.invocation_handler import create_invocation_handler

PROCEDURE_PATH_ENVIRONMENT_VARIABLE = "TACTUS_PROCEDURE_PATH"
MEMORY_ID_ENVIRONMENT_VARIABLE = "TACTUS_AGENTCORE_MEMORY_ID"
REGION_ENVIRONMENT_VARIABLE = "AWS_REGION"


class RuntimeAppConfigurationError(RuntimeError):
    pass


def build_runtime_app(
    procedure_path: Path,
    *,
    memory_id: Optional[str] = None,
    region_name: Optional[str] = None,
) -> BedrockAgentCoreApp:
    invocation_handler = create_invocation_handler(
        procedure_path, memory_id=memory_id, region_name=region_name
    )
    app = BedrockAgentCoreApp()

    @app.entrypoint
    async def entrypoint(payload: Any, context: Any) -> Any:
        return await invocation_handler.invoke_async(payload or {}, context.session_id)

    return app


def build_runtime_app_from_environment(environment: Optional[Mapping[str, str]] = None):
    environment = os.environ if environment is None else environment
    configured_path = environment.get(PROCEDURE_PATH_ENVIRONMENT_VARIABLE)
    if not configured_path:
        raise RuntimeAppConfigurationError(
            f"Set {PROCEDURE_PATH_ENVIRONMENT_VARIABLE} to the procedure file packaged "
            "with this runtime."
        )
    procedure_path = Path(configured_path)
    if not procedure_path.is_file():
        raise RuntimeAppConfigurationError(f"{procedure_path} is not a file.")
    return build_runtime_app(
        procedure_path,
        memory_id=environment.get(MEMORY_ID_ENVIRONMENT_VARIABLE),
        region_name=environment.get(REGION_ENVIRONMENT_VARIABLE),
    )


if __name__ == "__main__":
    build_runtime_app_from_environment().run()
