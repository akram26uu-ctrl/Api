from pathlib import Path


def test_dashboard_proxy_allows_identity_and_notifications():
    source = Path("app/api/dashboard_proxy.py").read_text(encoding="utf-8")
    assert 're.compile(r"^/identity-graph$")' in source
    assert 're.compile(r"^/notifications$")' in source
    assert 're.compile(r"^/notifications/[0-9a-fA-F-]{36}/read$")' in source
    assert 're.compile(r"^/notifications/read-all$")' in source
    assert 're.compile(r"^/notifications/summary$")' in source


def test_dashboard_cors_allows_store_selector_header():
    source = Path("app/main.py").read_text(encoding="utf-8")
    assert "X-Ordium-Store-ID" in source

def test_dashboard_proxy_allows_store_integrations():
    source = Path("app/api/dashboard_proxy.py").read_text(encoding="utf-8")
    assert 're.compile(r"^/integrations/connections(?:/[0-9a-fA-F-]{36})?$")' in source



def test_dashboard_proxy_allows_confirmation_settings():
    from app.api.dashboard_proxy import _allowed
    assert _allowed("/confirmation-settings")
    assert not _allowed("/confirmation-settings/x")
    assert not _allowed("/whatsapp/webhook")  # Meta calls the API directly, never via the dashboard


def test_dashboard_proxy_allows_analytics_report_only():
    from app.api.dashboard_proxy import _allowed
    assert _allowed("/analytics/report")
    assert not _allowed("/analytics/report/raw")
    assert not _allowed("/analytics")


def test_dashboard_proxy_allows_order_export_and_phone_lists():
    from app.api.dashboard_proxy import _allowed
    assert _allowed("/orders/export")
    assert not _allowed("/orders/export/all")
    assert _allowed("/phone-lists")
    assert _allowed("/phone-lists/lookup")
    assert _allowed("/phone-lists/123e4567-e89b-12d3-a456-426614174000")
    assert not _allowed("/phone-lists/123e4567-e89b-12d3-a456-426614174000/extra")


def test_dashboard_proxy_allows_inventory_product_stock_and_bulk():
    from app.api.dashboard_proxy import _allowed
    uuid = "123e4567-e89b-12d3-a456-426614174000"
    assert _allowed(f"/inventory/products/{uuid}/stock")
    assert _allowed("/inventory/products/bulk")
    assert not _allowed(f"/inventory/products/{uuid}/other")
    assert not _allowed("/inventory/products/anything")


def test_phone_list_writes_use_the_live_credential():
    from app.api.dashboard_proxy import _credential_environment
    assert _credential_environment("/phone-lists", "POST", "test") == "live"
    assert _credential_environment("/phone-lists/123e4567-e89b-12d3-a456-426614174000", "DELETE", "test") == "live"
    assert _credential_environment("/phone-lists", "GET", "test") == "test"
    assert _credential_environment("/orders", "POST", "test") == "test"
