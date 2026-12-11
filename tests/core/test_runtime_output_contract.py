import pytest

from tactus.adapters.memory import MemoryStorage
from tactus.core.runtime import TactusRuntime

PROCEDURE_RETURNING_WRONG_TYPE = """
Procedure {
  output = { total = field.integer{required = true} },
  function(input)
    return { total = "many" }
  end
}
"""

PROCEDURE_RETURNING_RIGHT_TYPE = PROCEDURE_RETURNING_WRONG_TYPE.replace('"many"', "3")


@pytest.mark.asyncio
async def test_output_type_mismatch_fails_the_run_with_a_clear_message():
    runtime = TactusRuntime("output-contract", storage_backend=MemoryStorage())
    result = await runtime.execute(PROCEDURE_RETURNING_WRONG_TYPE, context={}, format="lua")
    assert result["success"] is False
    assert "Field 'total' should be integer, got str" in result["error"]
    assert not result["error"].startswith("Unexpected error")


@pytest.mark.asyncio
async def test_matching_output_succeeds():
    runtime = TactusRuntime("output-contract-ok", storage_backend=MemoryStorage())
    result = await runtime.execute(PROCEDURE_RETURNING_RIGHT_TYPE, context={}, format="lua")
    assert result["success"] is True
