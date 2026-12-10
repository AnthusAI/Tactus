import json
import logging

import pytest

from tactus.adapters.file_storage import FileStorage
from tactus.core.runtime import TactusRuntime


class StrictStorage(FileStorage):
    """Fails like a backend that serializes State values itself."""

    def state_set(self, procedure_id, key, value):
        json.dumps(value)
        return super().state_set(procedure_id, key, value)


PROCEDURE = """
Procedure {
    function(input)
        local seen = State.get("seen") or {}
        table.insert(seen, "m-1")
        State.set("seen", seen)
        return { count = #seen }
    end
}
"""


@pytest.mark.asyncio
async def test_a_lua_table_in_state_is_persisted_as_plain_data(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="tactus.primitives.state")
    storage = StrictStorage(storage_dir=str(tmp_path))
    runtime = TactusRuntime(procedure_id="desk", storage_backend=storage)
    result = await runtime.execute(PROCEDURE, context={}, format="lua")
    assert result["success"], result
    assert "on_set callback failed" not in caplog.text
    assert storage.load_procedure_metadata("desk").state["seen"] == ["m-1"]
