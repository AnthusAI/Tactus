import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.core.execution_context import BaseExecutionContext
from tactus.core.runtime import TactusRuntime

TRIVIAL_PROCEDURE = """
Procedure {
    output = { value = field.number{required = true} },
    function(input)
        local value = Step.checkpoint(function() return 7 end)
        return { value = value }
    end
}
"""


class RecordingExecutionContext(BaseExecutionContext):
    created_with_procedure_ids = []
    checkpoint_types = []

    def __init__(self, **base_context_arguments):
        super().__init__(**base_context_arguments)
        RecordingExecutionContext.created_with_procedure_ids.append(self.procedure_id)

    def checkpoint(self, fn, checkpoint_type, source_info=None):
        RecordingExecutionContext.checkpoint_types.append(checkpoint_type)
        return super().checkpoint(fn, checkpoint_type, source_info)


@pytest.fixture(autouse=True)
def reset_recording():
    RecordingExecutionContext.created_with_procedure_ids = []
    RecordingExecutionContext.checkpoint_types = []


async def test_a_supplied_factory_builds_the_execution_context():
    runtime = TactusRuntime(
        procedure_id="factory-procedure",
        storage_backend=MemoryStorage(),
        execution_context_factory=RecordingExecutionContext,
    )

    result = await runtime.execute(source=TRIVIAL_PROCEDURE, context={}, format="lua")

    assert result["success"] is True
    assert result["result"] == {"value": 7}
    assert isinstance(runtime.execution_context, RecordingExecutionContext)
    assert RecordingExecutionContext.created_with_procedure_ids == ["factory-procedure"]
    assert RecordingExecutionContext.checkpoint_types == ["explicit_checkpoint"]


async def test_without_a_factory_the_base_execution_context_is_used():
    runtime = TactusRuntime(procedure_id="default-procedure", storage_backend=MemoryStorage())

    await runtime.execute(source=TRIVIAL_PROCEDURE, context={}, format="lua")

    assert type(runtime.execution_context) is BaseExecutionContext


def test_sub_procedure_runtimes_inherit_the_factory():
    runtime = TactusRuntime(
        procedure_id="parent",
        storage_backend=MemoryStorage(),
        execution_context_factory=RecordingExecutionContext,
    )

    sub_runtime = runtime._create_runtime_for_procedure("child.tac", {})

    assert sub_runtime.execution_context_factory is RecordingExecutionContext
