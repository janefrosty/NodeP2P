import pytest

from src.contact import Contact
from src.dht import DHT
from src.routing import RoutingTable


def cid(n: int) -> bytes:
    return n.to_bytes(32, "big")


class FakeNet:
    """In-memory транспорт: узлы идентифицируются по node_id."""

    def __init__(self):
        self.nodes: dict[bytes, DHT] = {}

    def make_dht(self, node_id: bytes, k: int = 3, alpha: int = 3) -> DHT:
        async def rpc_fn(contact: Contact, msg_type: int, payload: dict) -> dict:
            target = self.nodes.get(contact.node_id)
            if target is None:
                raise ConnectionError("unreachable")
            if msg_type == 1:  # PING
                return {"nonce": payload.get("nonce")}
            if msg_type == 3:  # FIND_NODE_REQUEST
                want = payload["target"]
                contacts = target.routing.closest(want, n=10)  # ← было k=10
                return {"contacts": [c.to_dict() for c in contacts]}
            raise ValueError(f"unknown msg_type {msg_type}")

        rt = RoutingTable(node_id, id_bits=256, k=k, ping_fn=None)
        dht = DHT(node_id, rt, rpc_fn, alpha=alpha)
        self.nodes[node_id] = dht
        return dht


@pytest.mark.asyncio
async def test_lookup_through_intermediate_node():
    net = FakeNet()
    dht0 = net.make_dht(cid(0))
    dht1 = net.make_dht(cid(1))
    dht2 = net.make_dht(cid(2))

    await dht0.routing.add(Contact(cid(1), "h", 1))
    await dht1.routing.add(Contact(cid(2), "h", 2))

    assert dht0.routing.get(cid(2)) is None

    log = await dht0.find_node(cid(2))
    assert log.success is True
    assert log.result_node_id == cid(2)
    assert log.iteration_count >= 2
    assert log.rpc_count >= 2
    assert cid(2) in [nid for r in log.rounds for nid in r]


@pytest.mark.asyncio
async def test_lookup_not_found_returns_closest():
    net = FakeNet()
    dht0 = net.make_dht(cid(0))
    dht1 = net.make_dht(cid(1))
    await dht0.routing.add(Contact(cid(1), "h", 1))
    log = await dht0.find_node(cid(999))
    assert log.success is False
    assert log.result_node_id is not None
    assert log.rpc_count >= 1


@pytest.mark.asyncio
async def test_lookup_logs_are_saved():
    net = FakeNet()
    dht0 = net.make_dht(cid(0))
    dht1 = net.make_dht(cid(1))
    await dht0.routing.add(Contact(cid(1), "h", 1))
    await dht0.find_node(cid(1))
    assert len(dht0.lookup_logs) == 1
    d = dht0.lookup_logs[0].to_dict()
    for key in ("lookup_id", "initiator_id", "target_id", "rpc_count",
                "iteration_count", "duration", "success"):
        assert key in d