from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from .contact import Contact
from .distance import xor_distance
from .routing import RoutingTable

log = logging.getLogger("dht")

# Типы сообщений (совпадают с protocol.MsgType, но здесь продублированы,
# чтобы dht.py не зависел от protocol.py — удобнее для тестов).
MSG_PING = 1
MSG_FIND_NODE_REQUEST = 3

import hashlib

from .storage import LocalStore, record_key
from .record import NodeRecord, RecordError

MSG_STORE_REQUEST = 5
MSG_FIND_VALUE_REQUEST = 7


def _contact_from_payload(obj) -> Contact:
    if isinstance(obj, Contact):
        return obj
    return Contact.from_dict(obj)


@dataclass
class LookupLog:
    lookup_id: str
    initiator_id: bytes
    target_id: bytes
    rounds: list[list[bytes]] = field(default_factory=list)
    rpc_count: int = 0
    iteration_count: int = 0
    timeouts: int = 0
    errors: int = 0
    result_node_id: bytes | None = None
    duration: float = 0.0
    success: bool = False

    def to_dict(self) -> dict:
        return {
            "lookup_id": self.lookup_id,
            "initiator_id": self.initiator_id.hex(),
            "target_id": self.target_id.hex(),
            "rounds": [[nid.hex() for nid in r] for r in self.rounds],
            "rpc_count": self.rpc_count,
            "iteration_count": self.iteration_count,
            "timeouts": self.timeouts,
            "errors": self.errors,
            "result_node_id": self.result_node_id.hex() if self.result_node_id else None,
            "duration": self.duration,
            "success": self.success,
        }


class DHT:
    def __init__(self, local_id: bytes, routing: RoutingTable,
                 rpc_fn, alpha: int = 3, rpc_timeout: float = 3.0,
                 replication: int = 3, ttl: float = 180.0):
        self.local_id = local_id
        self.routing = routing
        self._rpc = rpc_fn
        self.alpha = alpha
        self.rpc_timeout = rpc_timeout
        self.replication = replication
        self.store = LocalStore(default_ttl=ttl)
        self.lookup_logs: list[LookupLog] = []

    async def ping(self, contact: Contact) -> bool:
        try:
            await asyncio.wait_for(
                self._rpc(contact, MSG_PING, {"nonce": 1}), timeout=self.rpc_timeout
            )
            contact.touch()
            return True
        except (asyncio.TimeoutError, Exception):
            contact.mark_failed()
            return False

    async def find_node(self, target_id: bytes) -> LookupLog:
        started = time.time()
        log_entry = LookupLog(
            lookup_id=uuid.uuid4().hex,
            initiator_id=self.local_id,
            target_id=target_id,
        )

        shortlist = self.routing.closest(target_id, self.alpha * 3)
        queried: set[bytes] = set()
        closest_found_id: bytes | None = None
        if shortlist:
            closest_found_id = shortlist[0].node_id

        while True:
            candidates = [c for c in shortlist if c.node_id not in queried]
            if not candidates:
                break
            batch = candidates[: self.alpha]
            log_entry.iteration_count += 1
            round_ids: list[bytes] = []

            async def do_rpc(c: Contact):
                try:
                    resp = await asyncio.wait_for(
                        self._rpc(c, MSG_FIND_NODE_REQUEST, {"target": target_id}),
                        timeout=self.rpc_timeout,
                    )
                    return c, resp, None
                except asyncio.TimeoutError:
                    return c, None, "timeout"
                except Exception as e:
                    return c, None, f"error:{e}"

            tasks = [asyncio.create_task(do_rpc(c)) for c in batch]
            for coro in asyncio.as_completed(tasks):
                c, resp, err = await coro
                queried.add(c.node_id)
                log_entry.rpc_count += 1
                round_ids.append(c.node_id)
                if err == "timeout":
                    log_entry.timeouts += 1
                    continue
                if err is not None:
                    log_entry.errors += 1
                    log.debug("rpc error from %s: %s", c.address, err)
                    continue

                c.touch()
                await self.routing.add(c)

                for raw in resp.get("contacts", []):
                    nc = _contact_from_payload(raw)
                    if nc.node_id == self.local_id:
                        continue
                    if not any(s.node_id == nc.node_id for s in shortlist):
                        shortlist.append(nc)

            log_entry.rounds.append(round_ids)

            shortlist.sort(key=lambda c: xor_distance(target_id, c.node_id))
            if shortlist and (closest_found_id is None or
                              xor_distance(target_id, shortlist[0].node_id) <
                              xor_distance(target_id, closest_found_id)):
                closest_found_id = shortlist[0].node_id

            best_unqueried = next(
                (c for c in shortlist if c.node_id not in queried), None
            )
            if best_unqueried is None:
                break

        log_entry.duration = time.time() - started
        log_entry.result_node_id = closest_found_id
        log_entry.success = (
            closest_found_id is not None and
            xor_distance(target_id, closest_found_id) == 0
        )
        self.lookup_logs.append(log_entry)
        return log_entry

    async def store_record(self, record: NodeRecord) -> int:
        """
        Кладём запись на R ближайших к ключу узлов (плюс локально, если мы среди них).
        Возвращает число подтверждений.
        """
        key = record_key(record.node_id)
        # Сначала пробуем локально
        self.store.put(key, record)

        # Находим ближайших к ключу
        candidates = self.routing.closest(key, self.replication)
        if len(candidates) < self.replication:
            # расширяем через lookup
            await self.find_node(key)
            candidates = self.routing.closest(key, self.replication)

        async def do_store(c: Contact) -> bool:
            try:
                resp = await asyncio.wait_for(
                    self._rpc(c, MSG_STORE_REQUEST,
                              {"key": key, "record": record.to_bytes()}),
                    timeout=self.rpc_timeout,
                )
                return bool(resp.get("ok"))
            except (asyncio.TimeoutError, Exception) as e:
                log.debug("store to %s failed: %s", c.address, e)
                return False

        results = await asyncio.gather(*(do_store(c) for c in candidates))
        return sum(1 for r in results if r)

    async def find_value(self, key: bytes) -> tuple[NodeRecord | None, LookupLog | None]:
        """
        Сначала локально; при промахе — итеративный поиск.
        Возвращает (record, lookup_log) — log=None, если попали в локальный кэш.
        """
        local = self.store.get(key)
        if local is not None:
            return local, None
        return await self.iterative_find_value(key)

    async def iterative_find_value(self, key: bytes) -> tuple[NodeRecord | None, LookupLog]:
        started = time.time()
        log_entry = LookupLog(
            lookup_id=uuid.uuid4().hex,
            initiator_id=self.local_id,
            target_id=key,
        )
        shortlist = self.routing.closest(key, self.alpha * 3)
        queried: set[bytes] = set()
        best_record: NodeRecord | None = None

        while True:
            candidates = [c for c in shortlist if c.node_id not in queried]
            if not candidates:
                break
            batch = candidates[: self.alpha]
            log_entry.iteration_count += 1
            round_ids: list[bytes] = []

            async def do_rpc(c: Contact):
                try:
                    resp = await asyncio.wait_for(
                        self._rpc(c, MSG_FIND_VALUE_REQUEST, {"key": key}),
                        timeout=self.rpc_timeout,
                    )
                    return c, resp, None
                except asyncio.TimeoutError:
                    return c, None, "timeout"
                except Exception as e:
                    return c, None, f"error:{e}"

            tasks = [asyncio.create_task(do_rpc(c)) for c in batch]
            for coro in asyncio.as_completed(tasks):
                c, resp, err = await coro
                queried.add(c.node_id)
                log_entry.rpc_count += 1
                round_ids.append(c.node_id)
                if err == "timeout":
                    log_entry.timeouts += 1
                    continue
                if err is not None:
                    log_entry.errors += 1
                    continue

                c.touch()
                await self.routing.add(c)

                if resp.get("record") is not None:
                    try:
                        rec = NodeRecord.from_bytes(resp["record"])
                        rec.verify()
                        if best_record is None or rec.sequence_number > best_record.sequence_number:
                            best_record = rec
                            self.store.put(key, rec)
                    except RecordError as e:
                        log.debug("invalid record from %s: %s", c.address, e)
                elif "contacts" in resp:
                    for raw in resp["contacts"]:
                        nc = _contact_from_payload(raw)
                        if nc.node_id == self.local_id:
                            continue
                        if not any(s.node_id == nc.node_id for s in shortlist):
                            shortlist.append(nc)

            log_entry.rounds.append(round_ids)
            if best_record is not None:
                break  # нашли — дальше искать не надо
            best_unqueried = next(
                (c for c in shortlist if c.node_id not in queried), None
            )
            if best_unqueried is None:
                break

        log_entry.duration = time.time() - started
        log_entry.result_node_id = best_record.node_id if best_record else None
        log_entry.success = best_record is not None
        self.lookup_logs.append(log_entry)
        return best_record, log_entry

    async def refresh_bucket(self, index: int) -> None:
        """Refresh: ищем случайный target из диапазона bucket'а index."""
        # генерируем случайный target с тем же префиксом, что и bucket
        import secrets
        rand = secrets.token_bytes(len(self.local_id))
        target = bytearray(self.local_id)
        # инвертируем бит index, остальные — случайные
        byte_i = index // 8
        bit_i = 7 - (index % 8)
        for i in range(byte_i + 1, len(target)):
            target[i] = rand[i]
        target[byte_i] ^= (1 << bit_i) | (rand[byte_i] & ((1 << bit_i) - 1))
        try:
            await self.find_node(bytes(target))
        except Exception as e:
            log.debug("refresh bucket %d failed: %s", index, e)

    async def refresh_all(self) -> None:
        # refresh только непустых bucket'ов, у которых давно не было активности
        for b in self.routing.buckets:
            if b.contacts:
                await self.refresh_bucket(b.index)

    async def republish(self, own_record: NodeRecord) -> int:
        """Владелец переотправляет свою запись. Возвращает число подтверждений."""
        return await self.store_record(own_record)