"""Team permissions: what each member may do in the dashboard.

Dashboard API keys carry full merchant access, so the control plane is the
gate: every proxied (path, method) maps to the permissions that allow it, and
the member's stored permission list is checked on every request.
"""
from __future__ import annotations

import re

ORDERS_VIEW = "orders.view"
ORDERS_CONFIRM = "orders.confirm"
ORDERS_EXPORT = "orders.export"
ANALYTICS_VIEW = "analytics.view"
SHIPPING_MANAGE = "shipping.manage"
INVENTORY_MANAGE = "inventory.manage"
SETTINGS_MANAGE = "settings.manage"
DEVELOPERS_MANAGE = "developers.manage"
BILLING_MANAGE = "billing.manage"
TEAM_MANAGE = "team.manage"

ALL_PERMISSIONS: tuple[str, ...] = (
    ORDERS_VIEW, ORDERS_CONFIRM, ORDERS_EXPORT, ANALYTICS_VIEW, SHIPPING_MANAGE,
    INVENTORY_MANAGE, SETTINGS_MANAGE, DEVELOPERS_MANAGE, BILLING_MANAGE, TEAM_MANAGE,
)

OWNER = "owner"
ROLE_PRESETS: dict[str, tuple[str, ...]] = {
    "admin": tuple(p for p in ALL_PERMISSIONS if p != BILLING_MANAGE),
    "confirmation": (ORDERS_VIEW, ORDERS_CONFIRM),
    "shipping": (ORDERS_VIEW, SHIPPING_MANAGE, INVENTORY_MANAGE),
    "viewer": (ORDERS_VIEW, ANALYTICS_VIEW),
}
ASSIGNABLE_ROLES = (*ROLE_PRESETS.keys(), "custom")


def normalize(permissions) -> list[str]:
    """Known permissions only, in canonical order, without duplicates."""
    wanted = set(permissions or [])
    return [p for p in ALL_PERMISSIONS if p in wanted]


def effective(membership) -> frozenset[str]:
    if membership is None:
        return frozenset()
    if membership.role == OWNER:
        return frozenset(ALL_PERMISSIONS)
    return frozenset(normalize(membership.permissions))


def has(membership, permission: str) -> bool:
    return permission in effective(membership)


# ---- dashboard proxy map ---------------------------------------------------

_UUID = r"[0-9a-fA-F-]{36}"
_READ = frozenset({"GET", "HEAD", "OPTIONS"})
ANY_MEMBER = frozenset({"*"})


def _rule(pattern: str, read: frozenset[str] | set[str], write: frozenset[str] | set[str]):
    return re.compile(pattern), frozenset(read), frozenset(write)


_ORDERS_READ = {ORDERS_VIEW}
_SHIP_READ = {ORDERS_VIEW, SHIPPING_MANAGE}
_STOCK_READ = {ORDERS_VIEW, SHIPPING_MANAGE, INVENTORY_MANAGE}

# First match wins. read = GET/HEAD/OPTIONS, write = everything else.
_RULES = (
    _rule(r"^/orders/export$", {ORDERS_EXPORT}, {ORDERS_EXPORT}),
    _rule(rf"^/orders/{_UUID}/(?:outcome|confirmation-attempts)$", _ORDERS_READ, {ORDERS_CONFIRM}),
    _rule(rf"^/orders/{_UUID}/(?:claim|assignee)$", _ORDERS_READ, {ORDERS_CONFIRM}),
    _rule(r"^/confirmation/queue$", _ORDERS_READ, {ORDERS_CONFIRM}),
    _rule(r"^/confirmation/queue/next$", {ORDERS_CONFIRM}, {ORDERS_CONFIRM}),
    _rule(rf"^/orders/{_UUID}$", _ORDERS_READ, {ORDERS_CONFIRM}),
    # Creating orders from the dashboard is the TEST simulator.
    _rule(r"^/orders$", _ORDERS_READ, {DEVELOPERS_MANAGE}),
    _rule(r"^/order-confirmations/metrics$", _ORDERS_READ, _ORDERS_READ),
    _rule(r"^/order-confirmations/(?:agents|cancel-reasons)$", {ANALYTICS_VIEW}, {ANALYTICS_VIEW}),
    _rule(r"^/phone-lists/lookup$", _ORDERS_READ, _ORDERS_READ),
    _rule(rf"^/phone-lists(?:/{_UUID})?$", _ORDERS_READ, {SETTINGS_MANAGE}),
    _rule(r"^/analytics/report$", {ANALYTICS_VIEW}, {ANALYTICS_VIEW}),
    _rule(r"^/metrics/.+$", {ANALYTICS_VIEW}, {ANALYTICS_VIEW}),
    _rule(r"^/identity-graph$", {ANALYTICS_VIEW}, {ANALYTICS_VIEW}),
    _rule(r"^/confirmation-settings$", ANY_MEMBER, {SETTINGS_MANAGE}),
    _rule(r"^/risk-profile$", ANY_MEMBER, {SETTINGS_MANAGE}),
    _rule(r"^/risk-features$", ANY_MEMBER, {SETTINGS_MANAGE}),
    _rule(r"^/usage$", ANY_MEMBER, {BILLING_MANAGE}),
    _rule(r"^/notifications.*$", ANY_MEMBER, ANY_MEMBER),
    _rule(rf"^/stores(?:/{_UUID})?$", ANY_MEMBER, {SETTINGS_MANAGE}),
    _rule(r"^/integrations/connections.*$", {SETTINGS_MANAGE}, {SETTINGS_MANAGE}),
    # A new or rotated key is a raw credential that skips this gate and outlives the member's
    # removal, and a webhook streams order data to any URL: both stay with the owner.
    # Members with developers.manage may still list keys and revoke them.
    _rule(r"^/api-keys$", {DEVELOPERS_MANAGE}, {OWNER}),
    _rule(rf"^/api-keys/{_UUID}/rotate$", {DEVELOPERS_MANAGE}, {OWNER}),
    _rule(r"^/api-keys.*$", {DEVELOPERS_MANAGE}, {DEVELOPERS_MANAGE}),
    _rule(r"^/webhooks$", {DEVELOPERS_MANAGE}, {OWNER}),
    _rule(r"^/webhooks.*$", {DEVELOPERS_MANAGE}, {DEVELOPERS_MANAGE}),
    _rule(r"^/audit-logs$", {DEVELOPERS_MANAGE}, {DEVELOPERS_MANAGE}),
    _rule(r"^/shipping/(?:carriers|routes|settings).*$", {SHIPPING_MANAGE, SETTINGS_MANAGE}, {SETTINGS_MANAGE}),
    _rule(r"^/shipping/(?:shipments|pending|next-pickups).*$", _SHIP_READ, {SHIPPING_MANAGE}),
    _rule(r"^/inventory/.+$", _STOCK_READ, {INVENTORY_MANAGE}),
    _rule(r"^/billing/.+$", {BILLING_MANAGE}, {BILLING_MANAGE}),
    # Reference data (wilayas and communes) for editing orders: read with orders.view, never written.
    _rule(r"^/geo/wilayas$", _ORDERS_READ, {OWNER}),
)


def required_for(path: str, method: str) -> frozenset[str] | None:
    """Permissions any one of which allows the request; ANY_MEMBER for all members;
    None when the path is not mapped (owner only)."""
    write = method.upper() not in _READ
    for pattern, read_perms, write_perms in _RULES:
        if pattern.fullmatch(path):
            return write_perms if write else read_perms
    return None


def allows(membership, path: str, method: str) -> tuple[bool, str | None]:
    """(allowed, permission to name in the refusal)."""
    if membership is not None and membership.role == OWNER:
        return True, None
    needed = required_for(path, method)
    if needed is None:
        return False, OWNER
    if needed == ANY_MEMBER:
        return True, None
    granted = effective(membership)
    if granted & needed:
        return True, None
    return False, sorted(needed)[0]
