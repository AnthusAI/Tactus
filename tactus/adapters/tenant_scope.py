"""
Tenant scope for storage that several tenants share.

The scope is chosen by the host from its own authenticated context, never taken from a request
field the caller controls. Every key a store builds is made of separately validated parts, and the
scope part can never be produced by the identifiers a caller supplies, so one scope cannot address
another scope's records.
"""

import logging
import os
from typing import Mapping, Optional

from tactus.adapters.storage_identifiers import validate_storage_identifier

TENANT_SCOPE_ENVIRONMENT_VARIABLE = "TACTUS_TENANT_SCOPE"
REQUIRE_TENANT_SCOPE_ENVIRONMENT_VARIABLE = "TACTUS_REQUIRE_TENANT_SCOPE"
TRUTHY_ENVIRONMENT_VALUES = ("1", "true", "yes")

logger = logging.getLogger(__name__)
_stores_already_warned_about = set()


class TenantScopeRequiredError(ValueError):
    pass


def tenant_scope_is_required(
    require_tenant_scope: bool = False, environment: Optional[Mapping[str, str]] = None
) -> bool:
    environment = os.environ if environment is None else environment
    configured = environment.get(REQUIRE_TENANT_SCOPE_ENVIRONMENT_VARIABLE, "").strip().lower()
    return bool(require_tenant_scope) or configured in TRUTHY_ENVIRONMENT_VALUES


def resolve_tenant_scope(
    tenant_scope: Optional[str],
    store_description: str,
    require_tenant_scope: bool = False,
    environment: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Validate the scope; refuse a missing one when required, otherwise warn once."""
    if tenant_scope is None or tenant_scope == "":
        if tenant_scope_is_required(require_tenant_scope, environment):
            raise TenantScopeRequiredError(
                f"{store_description} needs a tenant scope in a multi-tenant deployment: pass "
                f"tenant_scope or set {TENANT_SCOPE_ENVIRONMENT_VARIABLE}"
            )
        if store_description not in _stores_already_warned_about:
            _stores_already_warned_about.add(store_description)
            logger.warning(
                "%s is running without a tenant scope: every caller shares one key space. "
                "Set %s if more than one tenant uses this deployment.",
                store_description,
                TENANT_SCOPE_ENVIRONMENT_VARIABLE,
            )
        return None
    return validate_storage_identifier(tenant_scope, "tenant scope")


def scoped_partition_prefix(tenant_scope: Optional[str], kind: str) -> str:
    """`session#` without a scope, `tenant#<scope>#session#` with one."""
    if tenant_scope is None:
        return f"{kind}#"
    return f"tenant#{tenant_scope}#{kind}#"
