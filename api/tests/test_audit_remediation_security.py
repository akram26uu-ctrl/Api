"""Regression tests: webhook DNS rebinding, provider allowlist, ALLOWED_HOSTS."""
import socket
import ssl

import pytest

from app.core.config import Settings


# ---------------------------------------------------------------- webhook SSRF

def test_webhook_delivery_connects_to_validated_ip_not_a_rebound_answer(monkeypatch):
    """DNS rebinding: first lookup is public, any later lookup would be loopback."""
    import scripts.dispatch_webhooks as dispatcher

    answers = iter(["93.184.216.34", "127.0.0.1", "127.0.0.1"])
    lookups = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        lookups.append(host)
        ip = next(answers)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    dialled = []

    def fake_create_connection(address, timeout=None, *args, **kwargs):
        dialled.append(address)
        raise ConnectionRefusedError("stop before network")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", fake_create_connection)

    pinned = dispatcher.WebhookService(None).validate_delivery_target("https://hooks.example.com/x")
    assert pinned == "93.184.216.34"
    with pytest.raises(ConnectionRefusedError):
        dispatcher._open_pinned("https://hooks.example.com/x", pinned, b"{}", {})
    assert dialled == [("93.184.216.34", 443)]
    assert lookups == ["hooks.example.com"]  # never re-resolved


def test_pinned_https_keeps_hostname_for_sni_and_cert_verification(monkeypatch):
    import scripts.dispatch_webhooks as dispatcher

    class FakeSock:
        def close(self):
            pass

    monkeypatch.setattr(socket, "create_connection", lambda address, timeout=None: FakeSock())
    seen = {}

    class FakeContext:
        verify_mode = ssl.CERT_REQUIRED
        check_hostname = True

        def wrap_socket(self, sock, server_hostname=None):
            seen["server_hostname"] = server_hostname
            return sock

    conn = dispatcher._PinnedHTTPSConnection("hooks.example.com", "93.184.216.34", context=FakeContext())
    conn.connect()
    assert seen["server_hostname"] == "hooks.example.com"
    default = dispatcher._PinnedHTTPSConnection("hooks.example.com", "93.184.216.34")
    assert default._tls_context.verify_mode == ssl.CERT_REQUIRED
    assert default._tls_context.check_hostname is True


def test_pinned_request_sends_original_host_header(monkeypatch):
    import scripts.dispatch_webhooks as dispatcher

    sent = []

    class FakeResponse:
        status = 302

        def read(self, n=-1):
            return b""

    monkeypatch.setattr(dispatcher._PinnedHTTPSConnection, "connect", lambda self: None)
    monkeypatch.setattr(
        dispatcher._PinnedHTTPSConnection, "putheader",
        lambda self, k, *v: sent.append((k, v)),
    )
    monkeypatch.setattr(dispatcher._PinnedHTTPSConnection, "endheaders", lambda self, *a, **k: None)
    monkeypatch.setattr(dispatcher._PinnedHTTPSConnection, "getresponse", lambda self: FakeResponse())
    status = dispatcher._open_pinned("https://hooks.example.com:8443/p?q=1", "93.184.216.34", b"{}", {})
    # Redirects are reported as a failure status, never followed.
    assert status == 302
    hosts = [v for k, v in sent if k.lower() == "host"]
    assert hosts and "hooks.example.com" in str(hosts[0][0])


def test_webhook_rejects_private_resolution(monkeypatch):
    from app.services.webhook_service import WebhookService

    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))],
    )
    with pytest.raises(ValueError):
        WebhookService(None).validate_delivery_target("https://internal.example.com/")


# --------------------------------------------------- network intelligence config

def _settings(**overrides):
    base = dict(
        ENVIRONMENT="development",
        DATABASE_URL="sqlite:///:memory:",
        NETWORK_INTELLIGENCE_PROVIDER="mock",
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_unknown_network_provider_is_rejected():
    with pytest.raises(ValueError, match="NETWORK_INTELLIGENCE_PROVIDER"):
        _settings(NETWORK_INTELLIGENCE_PROVIDER="ipsq")


def test_mock_provider_allowed_outside_production():
    assert _settings(NETWORK_INTELLIGENCE_PROVIDER="MOCK").network_intelligence_provider == "MOCK"


def test_builder_never_silently_falls_back_to_mock(monkeypatch):
    from app.services import network_intelligence as ni

    build = ni.build_network_intelligence_provider
    build.cache_clear()
    monkeypatch.setattr(ni, "build_network_intelligence_provider", lambda: (build.cache_clear(), build())[1])
    monkeypatch.setattr(ni.settings, "network_intelligence_provider", "unknown")
    with pytest.raises(RuntimeError):
        ni.build_network_intelligence_provider()
    monkeypatch.setattr(ni.settings, "network_intelligence_provider", "ipqs")
    monkeypatch.setattr(ni.settings, "ipqs_api_key", "")
    with pytest.raises(RuntimeError):
        ni.build_network_intelligence_provider()
    monkeypatch.setattr(ni.settings, "network_intelligence_provider", "mock")
    monkeypatch.setattr(ni.settings, "environment", "production")
    with pytest.raises(RuntimeError):
        ni.build_network_intelligence_provider()
    monkeypatch.setattr(ni.settings, "environment", "test")
    assert isinstance(ni.build_network_intelligence_provider(), ni.MockNetworkIntelligenceProvider)
    build.cache_clear()


# ----------------------------------------------------------------- ALLOWED_HOSTS

@pytest.mark.parametrize("hosts", ["*", "*,api.ordium.dev", "api.ordium.dev,*", "api.ordium.dev, * ", "*.ordium.dev"])
def test_production_rejects_wildcard_hosts_in_any_position(hosts):
    with pytest.raises(ValueError, match="ALLOWED_HOSTS"):
        _prod_settings(ALLOWED_HOSTS=hosts)


def test_production_accepts_explicit_host_list():
    # Other production checks may still fail; the hosts check itself must not.
    try:
        _prod_settings(ALLOWED_HOSTS="api,api.ordium.dev,localhost")
    except ValueError as exc:
        assert "ALLOWED_HOSTS" not in str(exc)


def _prod_settings(**overrides):
    base = dict(
        ENVIRONMENT="production",
        DEBUG="false",
        ENABLE_DOCS="false",
        DATABASE_URL="postgresql+psycopg://u:p@db/ordium",
        NETWORK_INTELLIGENCE_PROVIDER="ipqs",
        IPQS_API_KEY="k" * 20,
        CORS_ALLOWED_ORIGINS="https://app.ordium.dev",
        ORDIUM_INTERNAL_SHARED_SECRET="s" * 40,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


# --------------------------------------------------- order.shipment.updated

def test_shipment_event_can_be_subscribed_and_is_enqueued():
    from uuid import uuid4 as _u

    from app.db.database import SessionLocal
    from app.models.enums import MerchantStatus
    from app.models.merchant import Merchant
    from app.services.webhook_service import WebhookService

    with SessionLocal() as db:
        merchant = Merchant(name="Wh", email=f"wh-{_u()}@ordium.local", status=MerchantStatus.ACTIVE,
                            is_shadow_mode_enabled=False)
        db.add(merchant)
        db.flush()
        service = WebhookService(db)
        only_shipments, _ = service.create_endpoint(merchant.id, "live", "https://1.1.1.1/s", ["order.shipment.updated"])
        only_risk, _ = service.create_endpoint(merchant.id, "live", "https://1.1.1.1/r", ["order.risk_assessed"])
        deliveries = service.enqueue(merchant.id, "live", "order.shipment.updated", {"status": "picked_up"})
        assert [d.endpoint_id for d in deliveries] == [only_shipments.id]
        db.rollback()
