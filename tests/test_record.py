import time

import pytest

from src.identity import Identity
from src.record import (
    build_record, verify_record, NodeRecord,
    RecordIdentityMismatch, RecordSignatureError, RecordExpired,
    RecordRollback, RecordFormatError,
)


def _identity() -> Identity:
    return Identity.generate()


def test_build_and_verify_ok():
    ident = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=1)
    verify_record(rec, last_seen_seq=None)  # не падает


def test_serialization_roundtrip():
    ident = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=5)
    rec2 = NodeRecord.from_bytes(rec.to_bytes())
    verify_record(rec2, last_seen_seq=None)


def test_node_id_mismatch_rejected():
    ident = _identity()
    other = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=1)
    # Подменяем node_id на чужой — подпись уже не сойдётся, но сначала ловим несоответствие ключу
    rec.node_id = other.node_id
    with pytest.raises(RecordIdentityMismatch):
        rec.verify()


def test_public_key_substitution_rejected():
    ident = _identity()
    other = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=1)
    # Подменяем публичный ключ — node_id перестаёт соответствовать ключу
    rec.public_key = other.public_bytes()
    with pytest.raises(RecordIdentityMismatch):
        rec.verify()


def test_signature_substitution_rejected():
    ident = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=1)
    # Портим один байт подписи
    sig = bytearray(rec.signature)
    sig[0] ^= 0xFF
    rec.signature = bytes(sig)
    with pytest.raises(RecordSignatureError):
        rec.verify()


def test_address_tamper_breaks_signature():
    ident = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=1)
    rec.addresses = ["evil:6666"]
    with pytest.raises(RecordSignatureError):
        rec.verify()


def test_expired_record_rejected():
    ident = _identity()
    now = time.time()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=1, sequence_number=1)
    with pytest.raises(RecordExpired):
        rec.verify(now=now + 10)


def test_rollback_rejected():
    ident = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=3)
    with pytest.raises(RecordRollback):
        verify_record(rec, last_seen_seq=5)


def test_equal_seq_accepted():
    ident = _identity()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=180, sequence_number=5)
    verify_record(rec, last_seen_seq=5)  # равенство — не откат


def test_too_many_addresses_rejected():
    ident = _identity()
    rec = build_record(ident, [f"1.2.3.{i}:{8000+i}" for i in range(20)],
                       ttl=180, sequence_number=1)
    with pytest.raises(RecordFormatError):
        rec.verify()


def test_malformed_bytes_rejected():
    with pytest.raises(RecordFormatError):
        NodeRecord.from_bytes(b"\x00\x01\x02")