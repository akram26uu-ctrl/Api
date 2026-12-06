"""Shared identifiers (phone, device, address) are unique. When a concurrent
request inserts the same one first, create() must return that row instead of
failing the order with an IntegrityError."""
from uuid import uuid4

import pytest

from app.db.database import SessionLocal
from app.models.address_identifier import AddressIdentifier
from app.models.device_identifier import DeviceIdentifier
from app.models.phone_identifier import PhoneIdentifier
from app.repositories.address_identifier_repository import AddressIdentifierRepository
from app.repositories.device_identifier_repository import DeviceIdentifierRepository
from app.repositories.phone_identifier_repository import PhoneIdentifierRepository


def _cases():
    token = uuid4().hex
    phone = "05" + str(int(token[:8], 16)).zfill(8)[:8]
    return [
        (PhoneIdentifierRepository, lambda: PhoneIdentifier(phone=phone)),
        (DeviceIdentifierRepository, lambda: DeviceIdentifier(fingerprint=f"fp-{token}")),
        (AddressIdentifierRepository, lambda: AddressIdentifier(
            normalized_address=f"rue {token}", wilaya="Oran", commune="Oran", address_hash=token * 2)),
    ]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_create_returns_the_row_another_request_inserted_first(index):
    repository, build = _cases()[index]
    with SessionLocal() as other:  # the concurrent request that wins
        winner = repository(other).create(build())
        other.commit()
        winner_id = winner.id
    with SessionLocal() as db:
        marker = PhoneIdentifier(phone="06" + str(uuid4().int)[:8])
        db.add(marker)  # earlier work in the same order transaction
        db.flush()
        result = repository(db).create(build())
        assert result.id == winner_id
        db.commit()  # the transaction survived the conflict
        assert db.get(PhoneIdentifier, marker.id) is not None
