import time
import pytest

from src.identity import Identity
from src.record import build_record
from src.storage import LocalStore, record_key


def _make_record(seq: int, ttl: float = 180.0) -> tuple:
    ident = Identity.generate()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=ttl, sequence_number=seq)
    return record_key(rec.node_id), rec


def test_put_get_roundtrip():
    store = LocalStore()
    key, rec = _make_record(1)
    assert store.put(key, rec) is True
    assert store.get(key) == rec
    assert len(store) == 1


def test_reject_lower_sequence():
    ident = Identity.generate()
    key = record_key(ident.node_id)
    store = LocalStore()
    rec_hi = build_record(ident, ["127.0.0.1:8001"], sequence_number=10)
    rec_lo = build_record(ident, ["127.0.0.1:8001"], sequence_number=5)
    assert store.put(key, rec_hi) is True
    assert store.put(key, rec_lo) is False
    assert store.get(key).sequence_number == 10


def test_reject_expired():
    store = LocalStore()
    ident = Identity.generate()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=0.01, sequence_number=1)
    key = record_key(rec.node_id)
    # запись уже протухла к моменту put
    time.sleep(0.02)
    assert store.put(key, rec) is False


def test_expire_removes():
    store = LocalStore()
    ident = Identity.generate()
    rec = build_record(ident, ["127.0.0.1:8001"], ttl=0.01, sequence_number=1)
    key = record_key(rec.node_id)
    store.put(key, rec)
    time.sleep(0.02)
    assert store.get(key) is None
    assert store.expire() == 0  # уже удалено через get


def test_reject_rollback_during_runtime():
    ident = Identity.generate()
    key = record_key(ident.node_id)
    store = LocalStore()
    rec_hi = build_record(ident, ["127.0.0.1:8001"], sequence_number=10)
    store.put(key, rec_hi)
    # Через какое-то время запись удалена (истёк TTL), но _last_seq помнит 10
    store._entries.clear()
    rec_lo = build_record(ident, ["127.0.0.1:8001"], sequence_number=3)
    assert store.put(key, rec_lo) is False