"""Ecotrack adapter against the shapes of the official reference
(https://documenter.getpostman.com/view/14517169/Tz5je15g)."""
import json
from decimal import Decimal

import httpx
import pytest

from app.services.carriers import ecotrack, ecotrack_companies, registry
from app.services.carriers.base import (
    CarrierApiDisabled,
    CarrierAuthError,
    CarrierUnavailable,
    CarrierValidationError,
    Recipient,
    ShipmentLine,
    ShipmentRequest,
)
from app.services.carriers.ecotrack import EcotrackCarrier
from app.services.carriers.ecotrack_companies import load_companies, normalize_base_url
from app.services.carriers.registry import CarrierNotAvailable, available_carriers, get_adapter

# get/communes answers with a list or with an index-keyed object; both are in the reference.
COMMUNES_12 = {
    "0": {"nom": "Tebessa", "wilaya_id": 12, "code_postal": "1201", "has_stop_desk": 1, "is_active": 1},
    "1": {"nom": "Bir El Ater", "wilaya_id": 12, "code_postal": "1202", "has_stop_desk": 0, "is_active": 1},
    "2": {"nom": "Negrine", "wilaya_id": 12, "code_postal": "1203", "has_stop_desk": 0, "is_active": 0},
}


class FakeEcotrack:
    """Answers like an Ecotrack courier and records every request."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.routes.get((request.method, request.url.path.removeprefix("/api/v1/")))
        if answer is None:
            return httpx.Response(404, json={"message": "not found"})
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    def last(self, path: str) -> httpx.Request:
        return [r for r in self.requests if r.url.path == f"/api/v1/{path}"][-1]


@pytest.fixture
def fake(monkeypatch):
    server = FakeEcotrack({})
    real_client = httpx.Client

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(server)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(ecotrack.httpx, "Client", client)
    return server


def _carrier(**extra) -> EcotrackCarrier:
    return EcotrackCarrier({"api_token": "tok-123", **extra}, base_url="https://my-courier.ecotrack.dz",
                           code="my_courier", name="My Courier")


def _request(**overrides) -> ShipmentRequest:
    recipient = overrides.pop("recipient", Recipient("Mohamed", "Saadi", "+213550123456", "12 - Tébessa - تبسة", "بئر العاتر", "حي 200 مسكن"))
    base = dict(
        idempotency_key="shp-1", recipient=recipient, delivery_type="home", stop_desk_id=None,
        cod_amount=Decimal("1800.00"), lines=[ShipmentLine("SKU", "Montre", 2)], warehouse_external_id=None,
    )
    base.update(overrides)
    return ShipmentRequest(**base)


# ---- catalogue -----------------------------------------------------------------
def test_bundled_catalogue_is_valid():
    companies = load_companies(ecotrack_companies.ECOTRACK_COMPANIES)
    assert companies and all(c.base_url.startswith("https://") for c in companies.values())


@pytest.mark.parametrize("raw,expected", [
    ("my-courier.ecotrack.dz", "https://my-courier.ecotrack.dz"),
    ("https://My-Courier.ecotrack.dz/api/v1/", "https://my-courier.ecotrack.dz"),
    ("https://platform.dhd-dz.com", "https://platform.dhd-dz.com"),
])
def test_base_url_is_normalized(raw, expected):
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize("entry", [
    {"code": "x", "name": "X", "base_url": "https://x.ecotrack.dz"},  # code too short
    {"code": "sandbox", "name": "X", "base_url": "https://x.ecotrack.dz"},  # reserved
    {"code": "Bad-Code", "name": "X", "base_url": "https://x.ecotrack.dz"},
    {"code": "good", "name": "", "base_url": "https://x.ecotrack.dz"},
    {"code": "good", "name": "X", "base_url": "http://x.ecotrack.dz"},
    {"code": "good", "name": "X", "base_url": "https://x.ecotrack.dz:8443"},
    {"code": "good", "name": "X", "base_url": "https://localhost"},
    {"code": "good", "name": "X", "base_url": ""},
])
def test_bad_catalogue_entries_fail_loudly(entry):
    with pytest.raises(ValueError):
        load_companies([entry])


def test_duplicate_codes_fail_loudly():
    entry = {"code": "good", "name": "X", "base_url": "https://x.ecotrack.dz"}
    with pytest.raises(ValueError):
        load_companies([entry, dict(entry)])


def test_catalogue_companies_are_linkable_in_live_only(monkeypatch):
    monkeypatch.setattr(ecotrack_companies, "COMPANIES", load_companies([
        {"code": "alpha", "name": "Alpha Express", "base_url": "https://alpha.ecotrack.dz"},
        {"code": "beta", "name": "Beta", "base_url": "https://beta.ecotrack.dz", "enabled": False},
    ]))
    live = available_carriers("live")
    assert [(c["code"], c["display_name"], c["platform"]) for c in live] == [("alpha", "Alpha Express", "ecotrack")]
    assert [c["code"] for c in available_carriers("test")] == ["sandbox"]

    adapter = get_adapter("alpha", {"api_token": "t"}, "live")
    assert isinstance(adapter, EcotrackCarrier)
    assert (adapter.code, adapter.name, adapter.base_url) == ("alpha", "Alpha Express", "https://alpha.ecotrack.dz")
    for code, environment in (("alpha", "test"), ("beta", "live"), ("unknown", "live")):
        with pytest.raises(CarrierNotAvailable):
            get_adapter(code, {"api_token": "t"}, environment)


def test_merchant_cannot_choose_the_address(monkeypatch):
    monkeypatch.setattr(ecotrack_companies, "COMPANIES", load_companies([
        {"code": "alpha", "name": "Alpha", "base_url": "https://alpha.ecotrack.dz"}]))
    adapter = registry.get_adapter("alpha", {"api_token": "t", "base_url": "https://evil.example"}, "live")
    assert adapter.base_url == "https://alpha.ecotrack.dz"


# ---- linking: validate/token -----------------------------------------------------
def test_valid_token_links(fake):
    fake.routes[("GET", "validate/token")] = {"success": True, "message": "VALID_TOKEN"}
    _carrier().validate_credentials()
    request = fake.requests[0]
    assert str(request.url).startswith("https://my-courier.ecotrack.dz/api/v1/validate/token")
    assert request.url.params["api_token"] == "tok-123"
    assert request.headers["Authorization"] == "Bearer tok-123"


def test_pasted_bearer_prefix_is_stripped(fake):
    fake.routes[("GET", "validate/token")] = {"success": True, "message": "VALID_TOKEN"}
    _carrier(api_token="Bearer tok-9").validate_credentials()
    assert fake.requests[0].url.params["api_token"] == "tok-9"


def test_answer_with_single_quotes_is_understood(fake):
    # The reference prints this answer with single quotes, which is not strict JSON.
    fake.routes[("GET", "validate/token")] = "{ 'success' : true, 'message' : 'VALID_TOKEN'}"
    _carrier().validate_credentials()


def test_invalid_token_is_an_auth_error(fake):
    fake.routes[("GET", "validate/token")] = {"success": False, "message": "INVALID_TOKEN"}
    with pytest.raises(CarrierAuthError) as caught:
        _carrier().validate_credentials()
    assert not isinstance(caught.value, CarrierApiDisabled)


def test_token_not_allowed_means_api_access_is_off(fake):
    fake.routes[("GET", "validate/token")] = {"success": False, "message": "TOKEN_NOT_ALLOWED"}
    with pytest.raises(CarrierApiDisabled):
        _carrier().validate_credentials()


def test_missing_token_never_calls_the_courier(fake):
    with pytest.raises(CarrierAuthError):
        _carrier(api_token="  ").validate_credentials()
    assert fake.requests == []


@pytest.mark.parametrize("status,error", [
    (401, CarrierAuthError), (429, CarrierUnavailable), (503, CarrierUnavailable), (404, CarrierUnavailable),
])
def test_validate_http_errors(fake, status, error):
    fake.routes[("GET", "validate/token")] = (status, {"message": "x"})
    with pytest.raises(error):
        _carrier().validate_credentials()


# ---- creating parcels: create/order -----------------------------------------------
def test_create_shipment_uses_documented_query_params(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "ECQFLD2103047673"}
    result = _carrier().create_shipment(_request())
    assert result.tracking_number == "ECQFLD2103047673"
    assert result.raw["validated"] is False
    create = fake.requests[-1]
    assert create.content == b""  # query parameters, never a JSON body
    assert dict(create.url.params) == {
        "reference": "shp-1", "nom_client": "Mohamed Saadi", "telephone": "0550123456",
        "adresse": "حي 200 مسكن", "commune": "Bir El Ater", "code_wilaya": "12", "montant": "1800",
        "produit": "Montre x2", "type": "1", "stop_desk": "0",
    }
    assert fake.last("get/communes").url.params["wilaya_id"] == "12"


def test_communes_as_a_list_work_too(fake):
    fake.routes[("GET", "get/communes")] = list(COMMUNES_12.values())
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "T1"}
    assert _carrier().create_shipment(_request()).tracking_number == "T1"


def test_stop_desk_in_a_commune_with_a_desk(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "T2"}
    recipient = Recipient("A", "B", "0550123456", "12", "Tebessa", "")
    _carrier().create_shipment(_request(recipient=recipient, delivery_type="stop_desk"))
    params = dict(fake.requests[-1].url.params)
    assert (params["stop_desk"], params["commune"], params["adresse"]) == ("1", "Tebessa", "Tebessa")


def test_stop_desk_falls_back_to_the_only_desk_of_the_wilaya(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "T3"}
    recipient = Recipient("A", "B", "0550123456", "12", "Bir El Ater", "x")
    _carrier().create_shipment(_request(recipient=recipient, delivery_type="stop_desk"))
    assert dict(fake.requests[-1].url.params)["commune"] == "Tebessa"


def test_stop_desk_with_several_desks_asks_the_merchant_to_choose(fake):
    communes = dict(COMMUNES_12)
    communes["3"] = {"nom": "Cheria", "wilaya_id": 12, "has_stop_desk": 1, "is_active": 1}
    fake.routes[("GET", "get/communes")] = communes
    recipient = Recipient("A", "B", "0550123456", "12", "Bir El Ater", "x")
    with pytest.raises(CarrierValidationError, match="Tebessa, Cheria"):
        _carrier().create_shipment(_request(recipient=recipient, delivery_type="stop_desk"))


def test_unknown_commune_is_a_clear_validation_error(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    recipient = Recipient("A", "B", "0550123456", "12", "Nowhere", "x")
    with pytest.raises(CarrierValidationError, match="commune"):
        _carrier().create_shipment(_request(recipient=recipient))


def test_inactive_commune_is_refused_before_calling_create(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    recipient = Recipient("A", "B", "0550123456", "12", "Negrine", "x")
    with pytest.raises(CarrierValidationError, match="does not deliver"):
        _carrier().create_shipment(_request(recipient=recipient))
    assert all(r.method == "GET" for r in fake.requests)


def test_business_error_comes_back_as_http_200(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {
        "success": False, "error": 10002, "message": "Pas de livraison pour la wilaya sélectionnée"}
    with pytest.raises(CarrierValidationError, match="does not deliver to this wilaya"):
        _carrier().create_shipment(_request())


def test_field_errors_come_back_as_http_422(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = (422, {
        "message": "The given data was invalid.",
        "errors": {"telephone": ["Le champ téléphone est obligatoire."]}})
    with pytest.raises(CarrierValidationError, match="telephone: Le champ téléphone est obligatoire."):
        _carrier().create_shipment(_request())


def test_rate_limit_is_retryable_and_reports_the_wait(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12

    def limited(request):
        fake.requests.append(request)
        if request.url.path.endswith("create/order"):
            return httpx.Response(429, json={"message": "Too Many Attempts."}, headers={"Retry-After": "37"})
        return httpx.Response(200, json=COMMUNES_12)

    fake.__class__ = type("Limited", (FakeEcotrack,), {"__call__": lambda self, request: limited(request)})
    with pytest.raises(CarrierUnavailable, match="37 seconds"):
        _carrier().create_shipment(_request())


def test_auto_validate_ships_and_asks_for_pickup(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "T5"}
    fake.routes[("POST", "valid/order")] = {"success": True, "message": "Commande expedier avec succès"}
    result = _carrier(auto_validate=True).create_shipment(_request())
    assert result.raw["validated"] is True
    assert dict(fake.requests[-1].url.params) == {"tracking": "T5", "ask_collection": "1"}


def test_failed_auto_validate_keeps_the_parcel(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "T6"}
    fake.routes[("POST", "valid/order")] = (503, {})
    result = _carrier(auto_validate=True).create_shipment(_request())
    assert result.tracking_number == "T6"
    assert result.raw["validated"] is False and "validate_error" in result.raw


# ---- cancelling: delete/order -------------------------------------------------------
def test_cancel_deletes_the_order(fake):
    fake.routes[("DELETE", "delete/order")] = {"success": True, "message": "Commande supprimée"}
    _carrier().cancel_shipment("T1")
    assert dict(fake.requests[-1].url.params) == {"tracking": "T1"}


def test_cancel_after_shipping_is_refused(fake):
    fake.routes[("DELETE", "delete/order")] = {"success": False, "error": 10001, "message": "Commande non modifiable"}
    with pytest.raises(CarrierValidationError, match="already shipped"):
        _carrier().cancel_shipment("T1")


# ---- tracking -------------------------------------------------------------------------
def test_tracking_history_maps_documented_activity(fake):
    fake.routes[("GET", "get/tracking/info")] = {
        "recipientName": "client", "shippedBy": "Test Shop", "originCity": 16, "destLocationCity": 16,
        "activity": [
            {"date": "2021-03-04", "time": "22:32:47", "status": "order_information_received_by_carrier"},
            {"date": "2021-03-05", "time": "11:04:49", "status": "notification_on_order"},
            {"date": "2021-03-05", "time": "11:15:26", "status": "picked"},
            {"date": "2021-03-05", "time": "11:16:05", "status": "accepted_by_carrier"},
            {"date": "2021-03-05", "time": "11:16:37", "status": "dispatched_to_driver", "scanLocation": "HUB"},
            {"date": "2021-03-05", "time": "11:16:57", "status": "attempt_delivery"},
            {"date": "2021-03-06", "time": "15:20:00", "status": "livred"},
        ]}
    events = _carrier().get_tracking("ECQFLD2103047673")
    assert [event.status for event in events] == [
        "accepted", "picked_up", "in_transit", "out_for_delivery", "delivery_attempt_failed", "delivered"]
    assert events[3].location == "HUB"
    assert events[-1].occurred_at.isoformat() == "2021-03-06T14:20:00+00:00"  # Algiers is UTC+1
    # Polling the same history twice yields the same keys, so events are not duplicated.
    assert [e.dedupe_key for e in events] == [e.dedupe_key for e in _carrier().get_tracking("ECQFLD2103047673")]


def test_tracking_return_received_is_case_insensitive(fake):
    fake.routes[("GET", "get/tracking/info")] = {"activity": [
        {"date": "2021-03-07", "time": "10:00:00", "status": "Return_received"}]}
    assert [event.status for event in _carrier().get_tracking("T1")] == ["returned"]


def test_bulk_tracking_reads_current_statuses_in_one_request(fake):
    fake.routes[("GET", "get/orders/status")] = {"data": {
        "A1": {"status": "en_livraison", "order_id": "", "driver_phone": "0123456789", "activity": []},
        "A2": {"status": "encaisse_non_paye", "order_id": "", "estimated_fee": 700, "activity": []},
        "A3": {"status": "Payé_et_archivé"},
        "A4": {"status": "something_new"},
        "ZZ": {"status": "annule"},  # not asked for
    }}
    events = _carrier().get_tracking_many(["A1", "A2", "A3", "A4", "A5", "A1"])
    assert {key: [e.status for e in value] for key, value in events.items()} == {
        "A1": ["out_for_delivery"], "A2": ["delivered"], "A3": ["delivered"], "A4": [], "A5": []}
    assert events["A1"][0].dedupe_key == "A1:status:en_livraison"
    assert len(fake.requests) == 1
    params = dict(fake.requests[0].url.params)
    assert params == {"api_token": "tok-123", "trackings": "A1,A2,A3,A4,A5", "status": "all"}


def test_bulk_tracking_caps_at_one_hundred(fake):
    fake.routes[("GET", "get/orders/status")] = {"data": {}}
    result = _carrier().get_tracking_many([f"T{i}" for i in range(150)])
    assert len(result) == 100
    assert fake.requests[0].url.params["trackings"].count(",") == 99


def test_bulk_tracking_of_nothing_makes_no_request(fake):
    assert _carrier().get_tracking_many([]) == {}
    assert fake.requests == []


def test_ecotrack_has_no_webhooks():
    with pytest.raises(CarrierValidationError):
        _carrier().parse_webhook({}, json.dumps({}).encode())


# ---- courier stock (stock=1) ------------------------------------------------------
def test_stock_warehouse_is_offered():
    carrier = _carrier()
    assert carrier.capabilities.warehouses is True
    [warehouse] = carrier.list_warehouses()
    assert warehouse.external_id == ecotrack.STOCK_WAREHOUSE_ID and "My Courier" in warehouse.name
    assert carrier.list_stock() == []  # the API exposes no stock listing: quantities are the merchant's


def test_order_from_courier_stock_sends_codes_and_quantities(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "T-STOCK"}
    lines = [ShipmentLine("SKU-A", "Montre", 2, carrier_ref="prod001"), ShipmentLine("SKU-B", "Sac", 1)]
    _carrier().create_shipment(_request(lines=lines, warehouse_external_id=ecotrack.STOCK_WAREHOUSE_ID))
    params = dict(fake.last("create/order").url.params)
    # documented: references comma-separated in "produit", quantities in the same order in "quantite"
    assert params["stock"] == "1" and params["produit"] == "prod001,SKU-B" and params["quantite"] == "2,1"


def test_order_not_from_stock_keeps_the_product_text(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    fake.routes[("POST", "create/order")] = {"success": True, "tracking": "T3"}
    _carrier().create_shipment(_request(lines=[ShipmentLine("SKU", "Montre", 2, carrier_ref="prod001")]))
    params = dict(fake.last("create/order").url.params)
    assert "stock" not in params and "quantite" not in params and params["produit"] == "Montre x2"


def test_order_from_stock_without_a_product_code_is_refused(fake):
    fake.routes[("GET", "get/communes")] = COMMUNES_12
    with pytest.raises(CarrierValidationError):
        _carrier().build_order_params(_request(lines=[ShipmentLine("", "Montre", 1)],
                                               warehouse_external_id=ecotrack.STOCK_WAREHOUSE_ID))


def test_details_read_fees_places_and_remarks(fake):
    fake.routes[("GET", "get/orders")] = {"current_page": 1, "data": [
        {"tracking": "ECX1", "tarif_prestation": 600, "tarif_retour": "250", "status": "encaisse_non_paye",
         "Frais de poids": "0", "Frais de stockage": "100", "Commission de recouvrement": None,
         "driver_name": "Karim", "driver_phone": "0550000000", "status_reason": [{"reason": "Client absent"}]}]}
    fake.routes[("GET", "get/tracking/info")] = {"currentStation": "Hub Blida", "reasons": ["Client absent", "Adresse"], "activity": [
        {"date": "2026-11-19", "time": "15:05:00", "status": "En livraison", "scanLocation": "Blida"},
        {"date": "2026-11-19", "time": "09:00:00", "status": "Expédié"}]}
    fake.routes[("GET", "get/maj")] = [
        {"remarque": "client injoignable", "station": "Blida", "livreur": "Ali", "created_at": "2026-11-19 14:00:00"},
        {"remarque": "", "station": "x"}]
    details = _carrier().get_details("ECX1")
    assert (str(details.delivery_fee), str(details.return_fee), details.raw_status) == ("600.00", "250.00", "encaisse_non_paye")
    assert [t["status"] for t in details.timeline] == ["Expédié", "En livraison"]  # oldest first
    assert details.timeline[1]["location"] == "Blida"
    assert details.remarks == [{"text": "client injoignable", "by": "Ali", "station": "Blida", "at": "2026-11-19 14:00:00"}]
    assert fake.last("get/orders").url.params["tracking"] == "ECX1"
    assert (str(details.other_fees), details.driver_name, details.driver_phone, details.station) == (
        "100.00", "Karim", "0550000000", "Hub Blida")
    assert details.reasons == ["Client absent", "Adresse"]


@pytest.mark.parametrize("raw,stage", [("Livré_non_encaissé", "delivered"), ("encaisse_non_paye", "collected"),
                                       ("paiements_prets", "payout_ready"), ("Payé_et_archivé", "paid"),
                                       ("en_hub", None)])
def test_payment_stage(raw, stage):
    assert _carrier().payment_stage(raw) == stage
