"""Confirmation queue (D10/D11), agent identity (D18) and order claims (D12/D13)."""
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.actor import get_actor
from app.core.config import settings
from app.db.database import SessionLocal
from app.main import app
from app.models.address_identifier import AddressIdentifier
from app.models.enums import MerchantStatus, OrderStatus, RiskDecision
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.phone_identifier import PhoneIdentifier
from app.models.risk_assessment import RiskAssessment
from app.models.store import Store
from app.services.api_key_service import ApiKeyService
from app.services.confirmation_queue_service import QueueScope, claim_next
from app.services.confirmation_service import Actor

client = TestClient(app)
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _member(actor_id="member-a", name="سارة بن علي", workspace=True):
    headers = {
        "X-ORDIUM-Internal-Key": settings.ordium_internal_shared_secret,
        "X-Ordium-Actor-Id": actor_id,
        "X-Ordium-Actor-Name-Encoded": quote(name, safe=""),
    }
    if workspace:
        headers["X-Ordium-Workspace"] = "queue"
    return headers


def _merchant(db, environment="live"):
    merchant = Merchant(name="Q", email=f"q-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                        is_shadow_mode_enabled=False)
    db.add(merchant)
    db.flush()
    key, raw = ApiKeyService(db).create_key(merchant, "queue", environment, ["orders:read", "orders:write"])
    db.commit()
    return merchant, key, {"Authorization": f"Bearer {raw}"}


def _order(db, merchant, *, store_id=None, environment="live", created_ago=timedelta(hours=1),
           decision=RiskDecision.ALLOW, status=OrderStatus.PENDING, queue_state="open", **fields):
    phone = PhoneIdentifier(phone=f"0555{uuid4().int % 10**6:06d}")
    address = AddressIdentifier(normalized_address="1 a", wilaya="Oran", commune="Oran", address_hash=uuid4().hex * 2)
    db.add_all([phone, address])
    db.flush()
    if store_id is None:
        store_id = db.query(Store.id).filter(Store.merchant_id == merchant.id).order_by(Store.created_at.asc()).limit(1).scalar()
    order = Order(
        merchant_id=merchant.id, store_id=store_id, phone_identifier_id=phone.id, address_identifier_id=address.id,
        external_order_id=f"Q-{uuid4().hex[:8]}", status=status, total_amount=4000, currency="DZD",
        first_name="Amina", last_name="B", environment=environment, data_origin="real",
        queue_state=queue_state, created_at=NOW - created_ago, **fields,
    )
    db.add(order)
    db.flush()
    if decision is not None:
        db.add(RiskAssessment(order_id=order.id, score=30 if decision != RiskDecision.REJECT else 90,
                              decision=decision, model_version="t", rules_version="t",
                              created_at=NOW - created_ago))
    db.flush()
    return order


def _scheduled(db, order, *, outcome, due_in, attempts=0, last_ago=timedelta(hours=3)):
    order.queue_state = "scheduled"
    order.callback_at = NOW + due_in
    order.attempt_count = attempts
    order.last_attempt_at = NOW - last_ago
    db.add(OrderConfirmationAttempt(order_id=order.id, merchant_id=order.merchant_id, store_id=order.store_id,
                                    environment=order.environment, channel="manual_call", outcome=outcome,
                                    callback_at=order.callback_at, created_at=NOW - last_ago))
    db.flush()


def _queue(headers, scope="all"):
    response = client.get(f"/api/v1/confirmation/queue?scope={scope}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_queue_order_follows_rules():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        a = _order(db, merchant, created_ago=timedelta(hours=3))
        b = _order(db, merchant, created_ago=timedelta(hours=1))
        c = _order(db, merchant, created_ago=timedelta(hours=9))
        _scheduled(db, c, outcome="callback", due_in=-timedelta(minutes=30))
        d = _order(db, merchant, created_ago=timedelta(hours=2))
        _scheduled(db, d, outcome="callback", due_in=-timedelta(hours=2))
        e = _order(db, merchant, created_ago=timedelta(hours=8))
        _scheduled(db, e, outcome="no_answer", due_in=-timedelta(minutes=10), attempts=2, last_ago=timedelta(hours=3))
        f = _order(db, merchant, created_ago=timedelta(hours=7))
        _scheduled(db, f, outcome="no_answer", due_in=-timedelta(minutes=5), attempts=1, last_ago=timedelta(hours=2))
        g = _order(db, merchant)
        _scheduled(db, g, outcome="callback", due_in=timedelta(hours=5))
        h = _order(db, merchant, queue_state="unreachable", attempt_count=4)
        a.assigned_to = "member-a"
        db.commit()

        body = _queue(headers)
        assert [row["order_id"] for row in body["data"]] == [str(x.id) for x in (d, c, a, b, f, e)]
        assert body["counts"] == {"due": 6, "scheduled": 1, "unreachable": 1, "mine": 0}
        row = body["data"][0]
        for field in ("external_order_id", "customer_name", "phone", "wilaya", "total_amount", "decision",
                      "risk_score", "attempt_count", "callback_at", "assigned_to", "claimed_by", "last_outcome",
                      "created_at"):
            assert field in row, field
        assert row["last_outcome"] == "callback" and row["decision"] == "allow"

        member = {**headers, **_member("member-a")}
        mine = _queue(member, "mine")
        assert [row["order_id"] for row in mine["data"]] == [str(a.id)]
        assert mine["counts"]["mine"] == 1
        assert [row["order_id"] for row in _queue(headers, "scheduled")["data"]] == [str(g.id)]
        assert [row["order_id"] for row in _queue(headers, "unreachable")["data"]] == [str(h.id)]
        assert client.get("/api/v1/confirmation/queue?scope=bogus", headers=headers).status_code == 422
    finally:
        db.rollback()
        db.close()


def test_rejected_and_closed_orders_not_in_queue():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        allowed = _order(db, merchant)
        _order(db, merchant, decision=RiskDecision.REJECT)
        _order(db, merchant, status=OrderStatus.CONFIRMED, queue_state="closed")
        _order(db, merchant, status=OrderStatus.CANCELLED, queue_state="closed")
        _order(db, merchant, queue_state="closed")
        # Latest assessment wins: rejected first, re-scored to review later.
        rescored = _order(db, merchant, decision=RiskDecision.REJECT, created_ago=timedelta(hours=4))
        db.add(RiskAssessment(order_id=rescored.id, score=50, decision=RiskDecision.REVIEW, model_version="t",
                              rules_version="t", created_at=NOW - timedelta(hours=1)))
        db.commit()
        body = _queue(headers)
        assert {row["order_id"] for row in body["data"]} == {str(allowed.id), str(rescored.id)}
        assert body["counts"]["due"] == 2
    finally:
        db.rollback()
        db.close()


def test_next_claims_distinct_orders_concurrently():
    db = SessionLocal()
    try:
        merchant, key, headers = _merchant(db)
        first = _order(db, merchant, created_ago=timedelta(hours=2))
        second = _order(db, merchant, created_ago=timedelta(hours=1))
        db.commit()
        scope = QueueScope(merchant_id=merchant.id, environment="live", store_id=key.store_id)
    finally:
        db.close()

    barrier = threading.Barrier(2)
    results: dict[str, object] = {}
    errors: list[BaseException] = []

    def worker(actor_id):
        session = SessionLocal()
        try:
            barrier.wait()
            claimed = claim_next(session, scope, Actor(id=actor_id, name=None))
            session.commit()
            results[actor_id] = claimed[0] if claimed else None
        except BaseException as exc:  # surfaced below
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=worker, args=(name,)) for name in ("member-a", "member-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors, errors
    assert {results["member-a"], results["member-b"]} == {first.id, second.id}

    # Queue empty for a third agent: 204.
    response = client.post("/api/v1/confirmation/queue/next", headers={**headers, **_member("member-c")})
    assert response.status_code == 204
    db = SessionLocal()
    try:
        rows = {o.id: o.claimed_by for o in db.query(Order).filter(Order.id.in_([first.id, second.id]))}
        assert sorted(rows.values()) == ["member-a", "member-b"]
    finally:
        db.close()


def test_next_prefers_orders_assigned_to_the_actor():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        older = _order(db, merchant, created_ago=timedelta(hours=5))
        other = _order(db, merchant, created_ago=timedelta(hours=6), assigned_to="member-b")
        mine = _order(db, merchant, created_ago=timedelta(hours=1), assigned_to="member-a")
        db.commit()
        member = {**headers, **_member("member-a")}
        first = client.post("/api/v1/confirmation/queue/next", headers=member)
        assert first.status_code == 200, first.text
        assert first.json()["order_id"] == str(mine.id) and first.json()["claimed_until"]
        assert client.post("/api/v1/confirmation/queue/next", headers=member).json()["order_id"] == str(older.id)
        # Pressing "next" released the unsaved claim on the first order.
        db.expire_all()
        assert db.get(Order, mine.id).claimed_by is None and db.get(Order, mine.id).claimed_by_name is None
        assert db.get(Order, older.id).claimed_by == "member-a"
        assert db.get(Order, older.id).claimed_by_name == "سارة بن علي"
        # The skipped order comes back; the one assigned to someone else never does.
        assert client.post("/api/v1/confirmation/queue/next", headers=member).json()["order_id"] == str(mine.id)
        db.expire_all()
        assert db.get(Order, older.id).claimed_by is None
        assert db.get(Order, other.id).claimed_by is None
    finally:
        db.rollback()
        db.close()


def test_expired_claim_can_be_taken():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        order = _order(db, merchant, claimed_by="member-a", claimed_until=NOW - timedelta(minutes=1))
        db.commit()
        taken = client.post(f"/api/v1/orders/{order.id}/claim", headers={**headers, **_member("member-b", "Karim")})
        assert taken.status_code == 200, taken.text
        assert taken.json()["claimed_by"] == "member-b"
        refused = client.post(f"/api/v1/orders/{order.id}/claim", headers={**headers, **_member("member-a")})
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "claimed_by_other"
        assert refused.json()["detail"]["claimed_by"] == "member-b"
        # Only the holder can release it.
        assert client.delete(f"/api/v1/orders/{order.id}/claim", headers={**headers, **_member("member-a")}).status_code == 409
        assert client.delete(f"/api/v1/orders/{order.id}/claim", headers={**headers, **_member("member-b")}).status_code == 204
        db.expire_all()
        assert db.get(Order, order.id).claimed_by is None
    finally:
        db.rollback()
        db.close()


def test_save_by_non_claimer_conflicts():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        order = _order(db, merchant)
        db.commit()
        holder = {**headers, **_member("member-a", "سارة بن علي")}
        other = {**headers, **_member("member-b", "Karim")}
        assert client.post(f"/api/v1/orders/{order.id}/claim", headers=holder).status_code == 200
        url = f"/api/v1/orders/{order.id}/confirmation-attempts"

        refused = client.post(url, json={"channel": "manual_call", "outcome": "confirmed"}, headers=other)
        assert refused.status_code == 409
        detail = refused.json()["detail"]
        assert detail["code"] == "claimed_by_other"
        assert detail["claimed_by"] == "member-a" and detail["claimed_by_name"] == "سارة بن علي"
        assert detail["message"]
        # An API client without a member identity is refused too, with a plain string detail.
        plain = client.post(url, json={"channel": "manual_call", "outcome": "no_answer"}, headers=headers)
        assert plain.status_code == 409
        assert plain.json()["detail"] == "سارة بن علي is working on this order"
        outside = client.post(url, json={"channel": "manual_call", "outcome": "no_answer"},
                              headers={**headers, **_member("member-b", "Karim", workspace=False)})
        assert outside.status_code == 409 and isinstance(outside.json()["detail"], str)

        saved = client.post(url, json={"channel": "manual_call", "outcome": "no_answer"}, headers=holder)
        assert saved.status_code == 201, saved.text
        db.expire_all()
        fresh = db.get(Order, order.id)
        assert fresh.claimed_by is None and fresh.queue_state == "scheduled"

        # Assignment needs no claim and can be cleared.
        assigned = client.put(f"/api/v1/orders/{order.id}/assignee", json={"assigned_to": "member-b"}, headers=holder)
        assert assigned.status_code == 200 and assigned.json()["assigned_to"] == "member-b"
        cleared = client.put(f"/api/v1/orders/{order.id}/assignee", json={"assigned_to": None}, headers=holder)
        assert cleared.status_code == 200 and cleared.json()["assigned_to"] is None
    finally:
        db.rollback()
        db.close()


def test_whatsapp_reply_releases_claim(monkeypatch):
    from tests.test_whatsapp_confirmation import (  # noqa: F401 - fixture import registers it
        _button, _create_order, _merchant_key, _message_for, _signed_post, _webhook, _whatsapp_settings,
    )
    from app.services import whatsapp_service

    class _Ok:
        status_code = 200

        def json(self):
            return {"messages": [{"id": "wamid.thanks"}]}

    monkeypatch.setattr(settings, "whatsapp_enabled", True)
    monkeypatch.setattr(settings, "whatsapp_phone_number_id", "PNID")
    monkeypatch.setattr(settings, "whatsapp_access_token", "token")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "test-app-secret")
    monkeypatch.setattr(whatsapp_service.httpx, "post", lambda *a, **k: _Ok())
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        order_id, _ = _create_order(headers)
        message = _message_for(db, order_id)
        message.status = "sent"
        message.provider_message_id = f"wamid.out.{uuid4().hex}"
        message.sent_at = datetime.now(timezone.utc)
        db.commit()

        holder = {**headers, **_member("member-a")}
        assert client.post(f"/api/v1/orders/{order_id}/claim", headers=holder).status_code == 200
        assert _signed_post(_webhook(messages=[_button(message, "c:")])).status_code == 200
        db.expire_all()
        order = db.get(Order, order_id)
        assert order.status is OrderStatus.CONFIRMED
        assert order.claimed_by is None and order.claimed_until is None and order.queue_state == "closed"
        assert order.claimed_by_name is None

        late = client.post(f"/api/v1/orders/{order_id}/confirmation-attempts",
                           json={"channel": "manual_call", "outcome": "cancelled", "reason_code": "other"},
                           headers=holder)
        assert late.status_code == 409
        assert late.json()["detail"]["code"] == "already_resolved"
        assert late.json()["detail"]["order_status"] == "confirmed"
        db.expire_all()
        assert db.get(Order, order_id).status is OrderStatus.CONFIRMED
        claim = client.post(f"/api/v1/orders/{order_id}/claim", headers=holder)
        assert claim.status_code == 409 and claim.json()["detail"]["code"] == "already_resolved"
    finally:
        db.rollback()
        db.close()


def test_actor_header_ignored_without_internal_key(monkeypatch):
    db = SessionLocal()
    try:
        merchant, key, headers = _merchant(db)
        order = _order(db, merchant)
        db.commit()
        url = f"/api/v1/orders/{order.id}/confirmation-attempts"
        spoofed = {**headers, "X-Ordium-Actor-Id": "owner", "X-Ordium-Actor-Name": "Boss"}
        assert client.post(url, json={"channel": "manual_call", "outcome": "contact_started"}, headers=spoofed).status_code == 201
        wrong = {**_member("owner"), "X-ORDIUM-Internal-Key": "x" * 60}
        assert client.post(url, json={"channel": "manual_call", "outcome": "contact_started"},
                           headers={**headers, **wrong}).status_code == 201
        trusted = client.post(url, json={"channel": "manual_call", "outcome": "contact_started"},
                              headers={**headers, **_member("owner", "سارة بن علي")})
        assert trusted.status_code == 201
        rows = (db.query(OrderConfirmationAttempt).filter(OrderConfirmationAttempt.order_id == order.id)
                .order_by(OrderConfirmationAttempt.created_at.asc()).all())
        ids = sorted((row.actor_id, row.actor_name) for row in rows)
        assert ids == sorted([(f"api_key:{key.id}", None), (f"api_key:{key.id}", None), ("owner", "سارة بن علي")])

        # An empty configured secret never trusts the headers.
        from starlette.requests import Request
        monkeypatch.setattr(settings, "ordium_internal_shared_secret", "")
        raw = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in
               {"X-ORDIUM-Internal-Key": "", "X-Ordium-Actor-Id": "owner"}.items()]
        actor = get_actor(Request({"type": "http", "headers": raw}), key)
        assert actor.id == f"api_key:{key.id}" and actor.name is None
    finally:
        db.rollback()
        db.close()


def test_queue_isolated_by_store_and_environment():
    db = SessionLocal()
    try:
        merchant, live_key, live_headers = _merchant(db)
        test_key, raw = ApiKeyService(db).create_key(merchant, "queue-test", "test", ["orders:read", "orders:write"],
                                                     store_id=live_key.store_id)
        test_headers = {"Authorization": f"Bearer {raw}"}
        other_store = Store(merchant_id=merchant.id, name="Second", slug=f"s2-{uuid4().hex[:10]}", is_active=True)
        db.add(other_store)
        db.flush()
        own = _order(db, merchant, store_id=live_key.store_id)
        foreign_store = _order(db, merchant, store_id=other_store.id, created_ago=timedelta(hours=9))
        test_order = _order(db, merchant, store_id=live_key.store_id, environment="test", created_ago=timedelta(hours=8))
        other_merchant, _, _ = _merchant(db)
        _order(db, other_merchant, created_ago=timedelta(hours=10))
        db.commit()

        assert [row["order_id"] for row in _queue(live_headers)["data"]] == [str(own.id)]
        assert _queue(live_headers)["counts"]["due"] == 1
        assert [row["order_id"] for row in _queue(test_headers)["data"]] == [str(test_order.id)]
        member = _member("member-a")
        assert client.post("/api/v1/confirmation/queue/next", headers={**live_headers, **member}).json()["order_id"] == str(own.id)
        assert client.post("/api/v1/confirmation/queue/next", headers={**live_headers, **member}).status_code == 204
        db.expire_all()
        assert db.get(Order, own.id).claimed_by == "member-a"  # an empty "next" keeps the current claim
        # A store-restricted key cannot claim another store's order.
        assert client.post(f"/api/v1/orders/{foreign_store.id}/claim", headers={**live_headers, **member}).status_code == 404
        assert client.post(f"/api/v1/orders/{test_order.id}/claim", headers={**live_headers, **member}).status_code == 404
    finally:
        db.rollback()
        db.close()


def test_dashboard_without_workspace_header_keeps_old_rules():
    """The current order drawer (no opt-in header) may still log a call on a confirmed
    order and cancel it when the customer changes their mind."""
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        order = _order(db, merchant, status=OrderStatus.CONFIRMED, queue_state="closed")
        db.commit()
        url = f"/api/v1/orders/{order.id}/confirmation-attempts"
        legacy = {**headers, **_member("member-a", workspace=False)}
        assert client.post(url, json={"channel": "whatsapp", "outcome": "contact_started"}, headers=legacy).status_code == 201
        cancelled = client.post(url, json={"channel": "manual_call", "outcome": "cancelled", "reason_code": "changed_mind"},
                                headers=legacy)
        assert cancelled.status_code == 201, cancelled.text
        db.expire_all()
        assert db.get(Order, order.id).status is OrderStatus.CANCELLED
        # Old ConfirmationConflict rule, old string message.
        again = client.post(url, json={"channel": "manual_call", "outcome": "confirmed"}, headers=legacy)
        assert again.status_code == 409 and again.json()["detail"] == "This order can no longer be confirmed"

        other = _order(db, merchant, status=OrderStatus.CONFIRMED, queue_state="closed")
        db.commit()
        url = f"/api/v1/orders/{other.id}/confirmation-attempts"
        for body in ({"channel": "manual_call", "outcome": "contact_started"},
                     {"channel": "manual_call", "outcome": "cancelled", "reason_code": "changed_mind"}):
            refused = client.post(url, json=body, headers={**headers, **_member("member-a")})
            assert refused.status_code == 409
            assert refused.json()["detail"]["code"] == "already_resolved"
            assert refused.json()["detail"]["order_status"] == "confirmed"
        db.expire_all()
        assert db.get(Order, other.id).status is OrderStatus.CONFIRMED
    finally:
        db.rollback()
        db.close()


def test_next_in_one_store_keeps_claim_in_another_store():
    from app.services.confirmation_queue_service import try_claim
    db = SessionLocal()
    try:
        merchant, key, _ = _merchant(db)
        store_b = Store(merchant_id=merchant.id, name="B", slug=f"b-{uuid4().hex[:10]}", is_active=True)
        db.add(store_b)
        db.flush()
        in_a = _order(db, merchant, store_id=key.store_id)
        held_b = _order(db, merchant, store_id=store_b.id)
        free_b = _order(db, merchant, store_id=store_b.id, created_ago=timedelta(minutes=30))
        db.commit()
        actor = Actor(id="member-a", name="Sara")
        assert try_claim(db, held_b.id, actor) is not None
        db.commit()
        picked = claim_next(db, QueueScope(merchant_id=merchant.id, environment="live", store_id=key.store_id), actor)
        db.commit()
        assert picked is not None and picked[0] == in_a.id
        db.expire_all()
        assert db.get(Order, held_b.id).claimed_by == "member-a"
        # The all-stores selection still releases every earlier claim of the caller.
        other = claim_next(db, QueueScope(merchant_id=merchant.id, environment="live", store_id=None), actor)
        db.commit()
        db.expire_all()
        assert other is not None and other[0] == free_b.id
        held = {o.id for o in db.query(Order).filter(Order.merchant_id == merchant.id, Order.claimed_by == "member-a")}
        assert held == {other[0]}
    finally:
        db.rollback()
        db.close()


def test_queue_item_shows_claimer_name_and_own_claim():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        theirs = _order(db, merchant, created_ago=timedelta(hours=3), claimed_by="member-a",
                        claimed_by_name="سارة بن علي", claimed_until=NOW + timedelta(minutes=5))
        mine = _order(db, merchant, created_ago=timedelta(hours=2), claimed_by="member-b",
                      claimed_by_name="Karim", claimed_until=NOW + timedelta(minutes=5))
        stale = _order(db, merchant, created_ago=timedelta(hours=1), claimed_by="member-a",
                       claimed_by_name="سارة بن علي", claimed_until=NOW - timedelta(minutes=1))
        db.commit()

        rows = {row["order_id"]: row for row in _queue({**headers, **_member("member-b", "Karim")})["data"]}
        assert rows[str(theirs.id)]["claimed_by_name"] == "سارة بن علي"
        assert rows[str(theirs.id)]["claimed_by_me"] is False
        assert rows[str(mine.id)]["claimed_by_me"] is True
        assert rows[str(stale.id)]["claimed_by"] is None and rows[str(stale.id)]["claimed_by_name"] is None
        assert rows[str(stale.id)]["claimed_by_me"] is False
        assert "last_attempt_at" in rows[str(stale.id)]
    finally:
        db.rollback()
        db.close()


def test_claim_responses_carry_attempt_count_and_limit():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        merchant.confirmation_max_attempts = 6
        retried = _order(db, merchant, created_ago=timedelta(hours=5))
        _scheduled(db, retried, outcome="no_answer", due_in=timedelta(minutes=-5), attempts=2)
        fresh = _order(db, merchant, created_ago=timedelta(hours=1))
        db.commit()
        member = {**headers, **_member("member-a")}
        taken = client.post(f"/api/v1/orders/{retried.id}/claim", headers=member)
        assert taken.status_code == 200, taken.text
        assert taken.json()["attempt_count"] == 2 and taken.json()["max_attempts"] == 6
        nxt = client.post("/api/v1/confirmation/queue/next", headers=member)
        assert nxt.status_code == 200, nxt.text
        assert nxt.json()["order_id"] == str(fresh.id)
        assert nxt.json()["attempt_count"] == 0 and nxt.json()["max_attempts"] == 6
    finally:
        db.rollback()
        db.close()


def test_next_can_exclude_the_order_just_finished():
    db = SessionLocal()
    try:
        merchant, _, headers = _merchant(db)
        first = _order(db, merchant, created_ago=timedelta(hours=5))
        second = _order(db, merchant, created_ago=timedelta(hours=1))
        db.commit()
        member = {**headers, **_member("member-a")}
        claimed = client.post("/api/v1/confirmation/queue/next", headers=member)
        assert claimed.json()["order_id"] == str(first.id)
        # needs_review reopens the order and frees the claim: it stays first in the queue.
        saved = client.post(f"/api/v1/orders/{first.id}/confirmation-attempts", headers=member,
                            json={"channel": "manual_call", "outcome": "needs_review"})
        assert saved.status_code == 201, saved.text
        db.expire_all()
        assert db.get(Order, first.id).queue_state == "open" and db.get(Order, first.id).claimed_by is None
        # Without a body the behaviour is unchanged: the same order comes back.
        again = client.post("/api/v1/confirmation/queue/next", headers=member)
        assert again.json()["order_id"] == str(first.id)
        client.delete(f"/api/v1/orders/{first.id}/claim", headers=member)
        # With exclude, the next pick skips it.
        other = client.post("/api/v1/confirmation/queue/next", headers=member, json={"exclude": [str(first.id)]})
        assert other.status_code == 200, other.text
        assert other.json()["order_id"] == str(second.id)
        # Only that pick: excluding everything due gives 204, and bad bodies are rejected.
        client.delete(f"/api/v1/orders/{second.id}/claim", headers=member)
        none = client.post("/api/v1/confirmation/queue/next", headers=member,
                           json={"exclude": [str(first.id), str(second.id)]})
        assert none.status_code == 204
        assert client.post("/api/v1/confirmation/queue/next", headers=member, json={"exclude": ["x"]}).status_code == 422
        too_many = [str(uuid4()) for _ in range(21)]
        assert client.post("/api/v1/confirmation/queue/next", headers=member, json={"exclude": too_many}).status_code == 422
    finally:
        db.rollback()
        db.close()
