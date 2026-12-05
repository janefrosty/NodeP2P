from __future__ import annotations

import time
import logging
from dataclasses import dataclass

from .record import NodeRecord, verify_record, RecordError

log = logging.getLogger("storage")


@dataclass
class StoredEntry:
    record: NodeRecord
    stored_at: float

    def is_expired(self, now: float | None = None) -> bool:
        if now is None:
            now = time.time()
        return now >= self.record.expires_at


class LocalStore:
    """
    Локальное хранилище DHT-записей. Ключ — SHA-256("node:" || NodeID).
    Хранит одну (наибольшую по sequence_number) запись на ключ.
    """
    def __init__(self, default_ttl: float = 180.0):
        self._entries: dict[bytes, StoredEntry] = {}
        self.default_ttl = default_ttl
        # last known sequence number per node_id — для защиты от отката
        self._last_seq: dict[bytes, int] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def put(self, key: bytes, record: NodeRecord, ttl: float | None = None) -> bool:
        try:
            verify_record(record, last_seen_seq=self._last_seq.get(record.node_id))
        except RecordError as e:
            log.warning("reject record for %s: %s", record.node_id.hex()[:8], e)
            return False

        existing = self._entries.get(key)
        if existing is not None:
            if record.sequence_number < existing.record.sequence_number:
                return False
            if (record.sequence_number == existing.record.sequence_number
                    and existing.record.signature == record.signature):
                existing.stored_at = time.time()
                return True

        self._entries[key] = StoredEntry(record=record, stored_at=time.time())
        self._last_seq[record.node_id] = max(
            record.sequence_number,
            self._last_seq.get(record.node_id, 0),
        )
        return True

    def get(self, key: bytes) -> NodeRecord | None:
        e = self._entries.get(key)
        if e is None:
            return None
        if e.is_expired():
            del self._entries[key]
            return None
        return e.record
    
    def expire(self) -> int:
        now = time.time()
        dead = [k for k, e in self._entries.items() if e.is_expired(now)]
        for k in dead:
            del self._entries[k]
        return len(dead)

    def all_entries(self) -> list[tuple[bytes, NodeRecord]]:
        self.expire()
        return [(k, e.record) for k, e in self._entries.items()]

    def last_seq(self, node_id: bytes) -> int | None:
        return self._last_seq.get(node_id)


def record_key(node_id: bytes) -> bytes:
    """Ключ записи для упрощённого уровня: SHA-256("node:" || NodeID)."""
    import hashlib
    return hashlib.sha256(b"node:" + node_id).digest()