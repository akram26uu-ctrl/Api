"""AI review: prompt, tolerant verdict parsing, HTTP client and context builder."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from app.db.database import SessionLocal
from app.models.address_identifier import AddressIdentifier
from app.models.customer import Customer
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.models.phone_identifier import PhoneIdentifier
from app.services.ai_review.client import AIReviewClient, AIReviewUnavailable, parse_verdict
from app.services.ai_review.context import build_context
from app.services.ai_review.prompt import SYSTEM_PROMPT, render
from app.services.risk_service import RiskService

VERDICT = {"score": 72, "decision": "review", "action": "confirm_by_call",
           "reasons": ["المشتري جديد", "المبلغ مرتفع"], "confidence": 0.8}


def _completion(content: str, **extra) -> httpx.Response:
    body = {"model": "qwen-test", "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 40}, **extra}
    return httpx.Response(200, json=body)


class FakeProvider:
    """Answers each request with the next canned response and records them."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def body(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].content)


def _client(provider: FakeProvider) -> AIReviewClient:
    return AIReviewClient("https://llm.test/v1", "secret-key", "qwen-test", 5, 400,
                          transport=httpx.MockTransport(provider))


def test_review_happy_path():
    provider = FakeProvider(_completion(json.dumps(VERDICT, ensure_ascii=False)))
    result = _client(provider).review({"o": {"amt": 5000}})
    assert result.verdict.score == 72 and result.verdict.action == "confirm_by_call"
    assert (result.model, result.prompt_tokens, result.completion_tokens) == ("qwen-test", 120, 40)
    request = provider.requests[0]
    assert str(request.url) == "https://llm.test/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer secret-key"
    body = provider.body()
    assert body["temperature"] == 0 and body["max_tokens"] == 400
    assert body["response_format"] == {"type": "json_object"}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["messages"][0]["content"] == SYSTEM_PROMPT
    assert body["messages"][1]["content"] == '{"o":{"amt":5000}}'


@pytest.mark.parametrize("template", [
    "```json\n{}\n```",
    "Here is my verdict: {} Hope that helps.",
    "{}",
])
def test_parse_verdict_tolerates_fences_and_prose(template):
    text = template.replace("{}", json.dumps(VERDICT, ensure_ascii=False))
    assert parse_verdict(text).decision == "review"


def test_parse_verdict_ignores_braces_inside_strings():
    verdict = dict(VERDICT, reasons=["قيمة } غريبة"])
    assert parse_verdict("prose " + json.dumps(verdict, ensure_ascii=False)).reasons == ["قيمة } غريبة"]


@pytest.mark.parametrize("answer", [
    "not json at all",
    '{"score": 72, "decision": "review"',
    json.dumps(dict(VERDICT, score=140)),
    json.dumps(dict(VERDICT, decision="maybe")),
    json.dumps(dict(VERDICT, reasons=[])),
    json.dumps(dict(VERDICT, confidence=1.5)),
])
def test_invalid_verdicts_are_unavailable(answer):
    with pytest.raises(AIReviewUnavailable):
        _client(FakeProvider(_completion(answer))).review({})


def test_empty_content_is_unavailable():
    with pytest.raises(AIReviewUnavailable, match="empty"):
        _client(FakeProvider(_completion("  "))).review({})


@pytest.mark.parametrize("answer, reason", [
    (httpx.Response(500, text="boom"), "http 500"),
    (httpx.Response(503, text="busy"), "http 503"),
    (httpx.Response(429, text="slow down"), "http 429"),
    (httpx.Response(401, text="bad key"), "auth"),
    (httpx.Response(403, text="forbidden"), "auth"),  # AIProviderDown is an AIReviewUnavailable
    (httpx.ReadTimeout("slow"), "timeout"),
    (httpx.ConnectError("down"), "network"),
])
def test_provider_failures_are_unavailable(answer, reason):
    with pytest.raises(AIReviewUnavailable, match=reason) as caught:
        _client(FakeProvider(answer)).review({})
    assert "secret-key" not in str(caught.value)


def test_response_format_rejection_is_retried_once_and_remembered():
    rejection = httpx.Response(400, json={"error": {"message": "response_format is not supported"}})
    ok = json.dumps(VERDICT)
    provider = FakeProvider(rejection, _completion(ok), _completion(ok))
    client = _client(provider)
    assert client.review({}).verdict.score == 72
    assert "response_format" in provider.body(0)
    assert "response_format" not in provider.body(1)
    client.review({})
    assert len(provider.requests) == 3 and "response_format" not in provider.body(2)


def test_other_bad_requests_are_not_retried():
    provider = FakeProvider(httpx.Response(400, text="invalid model"))
    with pytest.raises(AIReviewUnavailable, match="http 400"):
        _client(provider).review({})
    assert len(provider.requests) == 1


def test_render_is_compact_and_keeps_arabic():
    text = render({"a": {"b": [1, 2]}, "n": "الجزائر"})
    assert text == '{"a":{"b":[1,2]},"n":"الجزائر"}'


def test_system_prompt_is_static_and_short():
    assert len(SYSTEM_PROMPT) < 1400
    assert not any(str(year) in SYSTEM_PROMPT for year in range(2020, 2031))


# --- build_context (needs the database) ---

def _order(db, merchant, customer, phone, **kw) -> Order:
    base = dict(
        merchant_id=merchant.id, customer_id=customer.id, phone_identifier_id=phone.id,
        external_order_id=f"AI-{uuid4()}", status=OrderStatus.PENDING, total_amount=5000,
        currency="DZD", first_name="Karim", last_name="Benali", environment="live", data_origin="real",
        created_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    base.update(kw)
    order = Order(**base)
    db.add(order)
    db.flush()
    return order


def _buyer(db):
    merchant = Merchant(name="AI", email=f"ai-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                        created_at=datetime.now(timezone.utc) - timedelta(days=60))
    customer = Customer(first_name="Karim", last_name="Benali", normalized_name=f"karim {uuid4().hex}")
    phone = PhoneIdentifier(phone=f"0662{uuid4().int % 10**6:06d}")
    db.add_all([merchant, customer, phone])
    db.flush()
    return merchant, customer, phone


def test_context_masks_phone_and_omits_name_without_pii():
    db = SessionLocal()
    try:
        merchant, customer, phone = _buyer(db)
        address = AddressIdentifier(normalized_address="rue 5 juillet alger centre", wilaya="Alger",
                                    commune="Alger Centre", address_hash=uuid4().hex + uuid4().hex)
        db.add(address)
        db.flush()
        order = _order(db, merchant, customer, phone, address_identifier_id=address.id,
                       created_at=datetime.now(timezone.utc))
        assessment = RiskService(db).assess_order(order).assessment

        private = build_context(db, order, assessment, send_pii=False)
        assert private["b"]["ph"] == f"{phone.phone[:2]}******{phone.phone[-2:]}"
        assert "name" not in private["b"] and "Karim" not in render(private)
        assert private["o"]["wil"] == "Alger" and private["o"]["amt"] == 5000

        shared = build_context(db, order, assessment, send_pii=True)
        assert shared["b"]["ph"] == phone.phone and shared["b"]["name"] == "Karim Benali"
    finally:
        db.rollback()
        db.close()


def test_context_history_last_orders_and_dropped_empties():
    db = SessionLocal()
    try:
        merchant, customer, phone = _buyer(db)
        for days, outcome in ((9, "delivered"), (6, "delivered"), (3, "cancelled")):
            previous = _order(db, merchant, customer, phone, total_amount=1000 * days,
                              created_at=datetime.now(timezone.utc) - timedelta(days=days))
            db.add(OrderOutcome(order_id=previous.id, outcome_status=outcome))
        db.flush()
        order = _order(db, merchant, customer, phone, created_at=datetime.now(timezone.utc))
        assessment = RiskService(db).assess_order(order).assessment

        buyer = build_context(db, order, assessment, send_pii=False)["b"]
        assert (buyer["prev"], buyer["deliv"]) == (3, 2)
        assert [entry["d"] for entry in buyer["last"]] == [3, 6, 9]  # newest first
        assert buyer["last"][0]["amt"] == 3000

        newcomer = _buyer(db)
        fresh = _order(db, newcomer[0], newcomer[1], newcomer[2], created_at=datetime.now(timezone.utc))
        context = build_context(db, fresh, RiskService(db).assess_order(fresh).assessment, send_pii=False)
        assert context["b"]["prev"] == 0 and "last" not in context["b"] and "deliv" not in context["b"]
        assert "score" in context["r"] and "ml" not in context
        assert "None" not in render(context) and '""' not in render(context)
    finally:
        db.rollback()
        db.close()


# --------------------------------------------------------------- review fixes

def test_think_block_and_drafts_are_ignored():
    draft = json.dumps(dict(VERDICT, score=10, decision="allow"))
    text = f"<think>first idea {draft} hmm</think> final: {json.dumps(VERDICT, ensure_ascii=False)}"
    assert parse_verdict(text).score == 72
    # Several objects outside a think block: the last valid one is the answer.
    assert parse_verdict(f"{draft} then {json.dumps(VERDICT)}").score == 72


def test_answer_in_reasoning_content_is_used():
    body = {"choices": [{"message": {"content": "", "reasoning_content": json.dumps(VERDICT)}}]}
    assert _client(FakeProvider(httpx.Response(200, json=body))).review({}).verdict.score == 72


def test_truncated_answer_is_reported_as_such():
    body = {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
    with pytest.raises(AIReviewUnavailable, match="truncated"):
        _client(FakeProvider(httpx.Response(200, json=body))).review({})


@pytest.mark.parametrize("answer, reason", [
    (httpx.Response(403, json={"error": {"code": "consent_required"}}), "consent required"),
    (httpx.Response(401, text="bad key"), "auth"),
    (httpx.Response(429, text="slow down"), "http 429"),
])
def test_provider_refusals_stop_the_batch(answer, reason):
    from app.services.ai_review.client import AIProviderDown
    with pytest.raises(AIProviderDown, match=reason):
        _client(FakeProvider(answer)).review({})


def test_street_is_not_sent_without_pii_permission():
    from app.services.ai_review.context import _order
    from types import SimpleNamespace
    address = SimpleNamespace(normalized_address="chez karim 0555123456,bab ezzouar,alger", wilaya="Alger", commune="Bab Ezzouar")
    order = SimpleNamespace(address_identifier=address, address_text=None, total_amount=1000, items=[], delivery_type="home", source="api",
                            created_at=datetime(2026, 1, 1, 22, 30, tzinfo=timezone.utc), status=SimpleNamespace(value="pending"), id=uuid4())

    class NoDB:
        def scalar(self, *_):
            return None

    hidden = _order(NoDB(), order, send_pii=False)
    assert "addr" not in hidden or hidden["addr"] is None
    assert hidden["addr_len"] == len("chez karim 0555123456") and hidden["hr"] == 23  # Algeria is UTC+1
    assert _order(NoDB(), order, send_pii=True)["addr"] == "chez karim 0555123456"
