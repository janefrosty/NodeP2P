from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from .contact import Contact
from .distance import bucket_index, xor_distance

log = logging.getLogger("routing")


@dataclass
class KBucket:
    index: int
    capacity: int
    contacts: list[Contact] = field(default_factory=list)

    def find(self, node_id: bytes) -> Contact | None:
        for c in self.contacts:
            if c.node_id == node_id:
                return c
        return None

    def is_full(self) -> bool:
        return len(self.contacts) >= self.capacity

    def oldest(self) -> Contact:
        return self.contacts[0]

    def touch(self, node_id: bytes) -> None:
        c = self.find(node_id)
        if c is None:
            return
        self.contacts.remove(c)
        self.contacts.append(c)

    def evict_oldest(self, newcomer: Contact) -> Contact:
        old = self.contacts.pop(0)
        self.contacts.append(newcomer)
        return old


class RoutingTable:
    def __init__(self, local_id: bytes, id_bits: int = 160, k: int = 3,
                 ping_fn=None):
        if len(local_id) * 8 != id_bits:
            raise ValueError("local_id length must match id_bits")
        self.local_id = local_id
        self.id_bits = id_bits
        self.k = k
        self.buckets = [KBucket(i, k) for i in range(id_bits)]
        self._ping = ping_fn

    def __len__(self) -> int:
        return sum(len(b.contacts) for b in self.buckets)

    def all_contacts(self) -> list[Contact]:
        out = []
        for b in self.buckets:
            out.extend(b.contacts)
        return out

    def get(self, node_id: bytes) -> Contact | None:
        if node_id == self.local_id:
            return None
        b = self.buckets[bucket_index(self.local_id, node_id, self.id_bits)]
        return b.find(node_id)

    async def add(self, contact: Contact) -> str:
        if contact.node_id == self.local_id:
            return "self"
        b = self.buckets[bucket_index(self.local_id, contact.node_id, self.id_bits)]

        existing = b.find(contact.node_id)
        if existing is not None:
            existing.host = contact.host
            existing.port = contact.port
            existing.touch()
            b.touch(contact.node_id)
            return "updated"

        if not b.is_full():
            b.contacts.append(contact)
            return "inserted"

        oldest = b.oldest()
        alive = False
        if self._ping is not None:
            try:
                alive = await asyncio.wait_for(self._ping(oldest), timeout=3.0)
            except (asyncio.TimeoutError, Exception) as e:
                log.debug("ping oldest %s failed: %s", oldest.address, e)
                alive = False

        if alive:
            oldest.touch()
            b.touch(oldest.node_id)
            return "rejected"
        b.evict_oldest(contact)
        return "replaced"

    def closest(self, target: bytes, n: int) -> list[Contact]:
        contacts = self.all_contacts()
        contacts.sort(key=lambda c: xor_distance(target, c.node_id))
        return contacts[:n]

    def table_size_report(self) -> dict:
        return {
            "total_contacts": len(self),
            "id_bits": self.id_bits,
            "k": self.k,
            "buckets": [
                {"index": b.index, "size": len(b.contacts),
                 "node_ids": [c.node_id.hex() for c in b.contacts]}
                for b in self.buckets if b.contacts
            ],
        }