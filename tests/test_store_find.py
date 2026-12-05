import pytest

from src.contact import Contact
from src.dht import DHT
from src.identity import Identity
from src.record import build_record
from src.routing import RoutingTable
from src.storage import record_key


def cid(n: int) -> bytes:
    return n.to_bytes(32, "big")


class FakeNet:
    """In-memory транспорт с полной обработкой STORE / FIND_VALUE."""
    def __init__(self):
        self.nodes: dict[bytes, DHT] = {}

    def make_dht(self, node_id: bytes, k: int = 3, alpha: int = 3,
                 replication: int = 3, ttl: float = 180.0) -> DHT:
        async def rpc_fn(contact: Contact, msg_type: int, payload: dict) -> dict:
            target = self.nodes.get(contact.node_id)
            if target is None:
                raise ConnectionError("unreachable")
            if msg_type == 1:
                return {"nonce": payload.get("nonce")}
            if msg_type == 3:  # FIND_NODE
                contacts = target.routing.closest(payload["target"], n=10)
                return {"contacts": [c.to_dict() for c in contacts]}
            if msg_type == 5:  # STORE
                from src.record import NodeRecord
                rec = NodeRecord.from_bytes(payload["record"])
                ok = target.store.put(payload["key"], rec)
                return {"ok": bool(ok)}
            if msg_type == 7:  # FIND_VALUE
                rec = target.store.get(payload["key"])
                if rec is not None:
                    return {"record": rec.to_bytes()}
                contacts = target.routing.closest(payload["key"], n=10)
                return {"contacts": [c.to_dict() for c in contacts]}
            raise ValueError(f"unknown msg_type {msg_type}")

        rt = RoutingTable(node_id, id_bits=256, k=k, ping_fn=None)
        dht = DHT(node_id, rt, rpc_fn, alpha=alpha,
                  replication=replication, ttl=ttl)
        self.nodes[node_id] = dht
        return dht

    async def wire_all(self):
        """Соединяем все узлы в полный граф — только для тестов."""
        ids = list(self.nodes.keys())
        for i in ids:
            for j in ids:
                if i != j:
                    await self.nodes[i].routing.add(
                        Contact(j, "h", int.from_bytes(j[-2:], "big"))
                    )


@pytest.mark.asyncio
async def test_store_and_find_value_local():
    net = FakeNet()
    dht = net.make_dht(cid(1))
    ident = Identity.generate()
    rec = build_record(ident, ["127.0.0.1:8001"], sequence_number=1)
    key = record_key(rec.node_id)
    acks = await dht.store_record(rec)
    # локально положено; реплики отсутствуют (нет соседей)
    assert dht.store.get(key) == rec
    found, _ = await dht.find_value(key)
    assert found.node_id == rec.node_id


@pytest.mark.asyncio
async def test_replication_and_find_after_holder_fail():
    net = FakeNet()
    for i in range(1, 8):
        net.make_dht(cid(i))
    await net.wire_all()

    owner = net.nodes[cid(1)]
    ident = Identity.generate()
    rec = build_record(ident, ["127.0.0.1:8001"], sequence_number=1)
    key = record_key(rec.node_id)

    acks = await owner.store_record(rec)
    assert acks >= 2

    holders = [d for d in net.nodes.values() if d.store.get(key) is not None]
    assert len(holders) >= 3

    # Отключаем одну реплику, ищем с другого узла
    dead = holders[0]
    dead_id = next(k for k, v in net.nodes.items() if v is dead)
    del net.nodes[dead_id]

    seeker = net.nodes[cid(7)] if dead_id != cid(7) else net.nodes[cid(6)]
    found, log = await seeker.find_value(key)
    assert found is not None
    assert found.node_id == rec.node_id


@pytest.mark.asyncio
async def test_find_value_returns_none_if_all_holders_gone():
    net = FakeNet()
    for i in range(1, 5):
        net.make_dht(cid(i))
    await net.wire_all()

    owner = net.nodes[cid(1)]
    ident = Identity.generate()
    rec = build_record(ident, ["127.0.0.1:8001"], sequence_number=1)
    key = record_key(rec.node_id)
    await owner.store_record(rec)

    seeker = net.nodes[cid(4)]
    # Гарантируем, что у seeker'а записи нет (при N=4 он мог оказаться репликой)
    seeker.store._entries.clear()

    # Удаляем всех остальных — сеть пуста с точки зрения seeker'а
    for k in list(net.nodes.keys()):
        if k != cid(4):
            del net.nodes[k]

    found, _ = await seeker.find_value(key)
    assert found is None