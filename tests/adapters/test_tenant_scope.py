import logging
from pathlib import Path

import pytest

from tactus.adapters import tenant_scope as tenant_scope_module
from tactus.adapters.agentcore.invocation_handler import (
    ProcedureInvocationHandler,
    tenant_scope_from_session_identifier,
)
from tactus.adapters.agentcore.memory_storage import (
    AgentCoreMemoryStorage,
    AgentCoreMemoryStorageError,
)
from tactus.adapters.file_storage import FileStorage
from tactus.adapters.tenant_scope import TenantScopeRequiredError
from tactus.protocols.models import ProcedureMetadata
from tactus.session.dynamodb_storage import DynamoDbSessionStorage
from tactus.session.locks import DynamoDbSessionLock
from tests.adapters.agentcore.fake_memory_client import FakeAgentCoreMemoryClient
from tests.session.support import FakeSessionTable


def metadata_with_secret(procedure_id, secret):
    metadata = ProcedureMetadata(procedure_id=procedure_id)
    metadata.state = {"secret": secret}
    return metadata


def test_dynamodb_tenants_with_the_same_session_id_do_not_see_each_other():
    table = FakeSessionTable()
    tenant_a = DynamoDbSessionStorage(table, tenant_scope="tenant-a")
    tenant_b = DynamoDbSessionStorage(table, tenant_scope="tenant-b")
    tenant_a.save_procedure_metadata("shared-id", metadata_with_secret("shared-id", "a-secret"))

    assert tenant_b.load_procedure_metadata("shared-id").state == {}
    tenant_b.save_procedure_metadata("shared-id", metadata_with_secret("shared-id", "b-secret"))

    fresh_a = DynamoDbSessionStorage(table, tenant_scope="tenant-a")
    assert fresh_a.load_procedure_metadata("shared-id").state == {"secret": "a-secret"}
    assert ("tenant#tenant-a#session#shared-id", "metadata") in table.items
    assert ("tenant#tenant-b#session#shared-id", "metadata") in table.items


def test_dynamodb_policy_history_is_scoped_too():
    table = FakeSessionTable()
    DynamoDbSessionStorage(table, tenant_scope="a").append_policy_event("p", {"n": 1})
    assert DynamoDbSessionStorage(table, tenant_scope="b").load_policy_events("p") == []
    assert DynamoDbSessionStorage(table, tenant_scope="a").load_policy_events("p") == [{"n": 1}]


def test_a_scoped_store_cannot_reach_the_unscoped_or_another_scopes_keys_through_an_id():
    table = FakeSessionTable()
    DynamoDbSessionStorage(table).save_procedure_metadata(
        "victim", metadata_with_secret("victim", "legacy")
    )
    scoped = DynamoDbSessionStorage(table, tenant_scope="a")
    for hostile_id in ("tenant#b#session#victim", "../victim", "a#b", "x/y", ""):
        with pytest.raises(ValueError):
            scoped.load_procedure_metadata(hostile_id)
    assert scoped.load_procedure_metadata("victim").state == {}


@pytest.mark.parametrize("bad_scope", ["a#b", "a/b", "../a", "-a", "a b"])
def test_a_scope_is_validated(bad_scope):
    with pytest.raises(ValueError):
        DynamoDbSessionStorage(FakeSessionTable(), tenant_scope=bad_scope)


def test_a_required_scope_is_enforced_by_flag_and_by_environment(monkeypatch):
    with pytest.raises(TenantScopeRequiredError):
        DynamoDbSessionStorage(FakeSessionTable(), require_tenant_scope=True)
    with pytest.raises(TenantScopeRequiredError):
        AgentCoreMemoryStorage("m", client=FakeAgentCoreMemoryClient(), require_tenant_scope=True)
    monkeypatch.setenv("TACTUS_REQUIRE_TENANT_SCOPE", "1")
    with pytest.raises(TenantScopeRequiredError):
        DynamoDbSessionStorage(FakeSessionTable())
    with pytest.raises(TenantScopeRequiredError):
        FileStorage(storage_dir="/tmp/unused-tenant-test")
    DynamoDbSessionStorage(FakeSessionTable(), tenant_scope="ok")


def test_an_unscoped_store_keeps_the_old_keys_and_warns_once(caplog, monkeypatch):
    monkeypatch.setattr(tenant_scope_module, "_stores_already_warned_about", set())
    table = FakeSessionTable()
    with caplog.at_level(logging.WARNING):
        store = DynamoDbSessionStorage(table)
        DynamoDbSessionStorage(table)
    store.save_procedure_metadata("p", metadata_with_secret("p", "x"))
    assert ("session#p", "metadata") in table.items
    assert len([r for r in caplog.records if "without a tenant scope" in r.message]) == 1


def test_agentcore_tenants_with_the_same_session_do_not_see_each_other():
    client = FakeAgentCoreMemoryClient()
    tenant_a = AgentCoreMemoryStorage("m", client=client, tenant_scope="tenant-a")
    tenant_b = AgentCoreMemoryStorage("m", client=client, tenant_scope="tenant-b")
    tenant_a.save_procedure_metadata("shared", metadata_with_secret("shared", "a-secret"))
    assert tenant_b.load_procedure_metadata("shared").state == {}
    tenant_b.append_policy_event("shared", {"who": "b"})
    assert tenant_a.load_policy_events("shared") == []
    again = AgentCoreMemoryStorage("m", client=client, tenant_scope="tenant-a")
    assert again.load_procedure_metadata("shared").state == {"secret": "a-secret"}
    assert {event["actorId"] for event in client.stored_events} == {
        "tactus-tenant-tenant-a",
        "tactus-tenant-tenant-b",
    }


def test_agentcore_rejects_a_scope_its_actor_id_cannot_carry():
    with pytest.raises(AgentCoreMemoryStorageError):
        AgentCoreMemoryStorage("m", client=FakeAgentCoreMemoryClient(), tenant_scope="a.b")


def test_the_tenant_comes_from_the_session_id_prefix_the_operator_configured():
    assert tenant_scope_from_session_identifier("acme:desk-1", ":") == "acme"
    assert tenant_scope_from_session_identifier("desk-1", ":") is None
    assert tenant_scope_from_session_identifier(":desk", ":") is None


def test_the_agentcore_handler_uses_the_session_prefix_and_refuses_an_unprefixed_session(tmp_path):
    procedure_path = tmp_path / "proc.tac"
    procedure_path.write_text("return 1")
    handler = ProcedureInvocationHandler(
        procedure_path,
        memory_id="memory-1",
        tenant_scope_session_delimiter=":",
        require_tenant_scope=True,
    )
    with pytest.raises(ValueError):
        handler._storage_for("no-prefix-session")


def test_file_storage_uses_a_subdirectory_per_tenant(tmp_path):
    tenant_a = FileStorage(storage_dir=str(tmp_path), tenant_scope="a")
    tenant_b = FileStorage(storage_dir=str(tmp_path), tenant_scope="b")
    tenant_a.save_procedure_metadata("same", metadata_with_secret("same", "a-secret"))
    assert tenant_b.load_procedure_metadata("same").state == {}
    assert (tmp_path / "tenants" / "a" / "same.json").exists()
    with pytest.raises(ValueError):
        FileStorage(storage_dir=str(tmp_path), tenant_scope="../a")
    with pytest.raises(TenantScopeRequiredError):
        FileStorage(storage_dir=str(tmp_path), require_tenant_scope=True)


def test_session_locks_are_scoped():
    table = FakeSessionTable()
    lock_a = DynamoDbSessionLock(table, tenant_scope="a")
    with lock_a.hold("s"):
        assert ("tenant#a#session-lock#s", "lease") in table.items


def test_the_lambda_handler_scopes_sessions_by_the_operator_named_event_field():
    from tactus.session.lambda_handler import (
        ShortRunHandlerConfigurationError,
        build_handler,
    )

    procedure_path = (
        Path(__file__).resolve().parents[2] / "examples" / "87-short-run-support-agent.tac"
    )
    table = FakeSessionTable()
    handler = build_handler(
        procedure_path, table, tenant_scope_event_field="tenant", mock_all_agents=True
    )
    for tenant in ("a", "b"):
        handler({"session_id": "desk", "tenant": tenant, "input": {"kind": "tick"}}, None)
    keys = {key[0] for key in table.items}
    assert {"tenant#a#session#desk", "tenant#b#session#desk"} <= keys
    assert "session#desk" not in keys
    with pytest.raises(ValueError):
        handler({"session_id": "desk", "input": {"kind": "tick"}}, None)
    with pytest.raises(ShortRunHandlerConfigurationError):
        build_handler(procedure_path, table, require_tenant_scope=True)
    with pytest.raises(ShortRunHandlerConfigurationError):
        build_handler(procedure_path, table, tenant_scope="a", tenant_scope_event_field="t")


def test_the_reactive_store_partition_includes_the_scope():
    pytest.importorskip("aws_durable_execution_sdk_python")
    from tactus.adapters.aws_durable.reactive_dynamodb_store import DynamoDbReactiveStore

    store = DynamoDbReactiveStore(FakeSessionTable(), "inbox", tenant_scope="a")
    assert store._key("x")["inbox_id"] == "tenant#a#inbox#inbox"
    with pytest.raises(TenantScopeRequiredError):
        DynamoDbReactiveStore(FakeSessionTable(), "inbox", require_tenant_scope=True)
