import pytest

from src.contact import Contact
from src.dht import DHT
from src.identity import Identity
from src.routing import RoutingTable
from src.tunnel import (
    TunnelManager, TunnelState,
    MSG_TUNNEL_BUILD, MSG_TUNNEL_DATA, MSG_TUNNEL_CLOSE,
)
from src.tunnel_relay import TunnelRelay
from src.tunnel_destination import TunnelDestination


class FakeTunnelNet:
    """In-memory сеть: DHT + туннельные обработчики + fail-управление."""

    def __init__(self):
        self.nodes: dict[bytes, dict] = {}
        self.received: dict[bytes, list] = {}
        self.fail_nodes: set[bytes] = set()

    def add_node(self, identity: Identity, k: int = 3) -> dict:
        node_id = identity.node_id

        async def dht_rpc(contact, msg_type, payload):
            if contact.node_id in self.fail_nodes:
                raise ConnectionError("down")
            t = self.nodes.get(contact.node_id)
            if t is None:
                raise ConnectionError("unreachable")
            if msg_type == 1:
                return {"nonce": payload.get("nonce")}
            if msg_type == 3:
                contacts = t["dht"].routing.closest(payload["target"], n=k)
                return {"contacts": [c.to_dict() for c in contacts]}
            raise ValueError(f"unknown dht msg {msg_type}")

        async def tunnel_rpc(contact, msg_type, payload):
            if contact.node_id in self.fail_nodes:
                raise ConnectionError("down")
            t = self.nodes.get(contact.node_id)
            if t is None:
                raise ConnectionError("unreachable")
            if msg_type == MSG_TUNNEL_BUILD:
                if payload["destination"]["node_id"] == contact.node_id:
                    return await t["dest"].handle_build(payload)
                return await t["relay"].handle_build(payload)
            if msg_type == MSG_TUNNEL_DATA:
                if payload["tunnel_id"] in t["dest"].sessions:
                    return await t["dest"].handle_data(payload)
                return await t["relay"].handle_data(payload)
            if msg_type == MSG_TUNNEL_CLOSE:
                if payload["tunnel_id"] in t["dest"].sessions:
                    return await t["dest"].handle_close(payload)
                return await t["relay"].handle_close(payload)
            raise ValueError(f"unknown tunnel msg {msg_type}")

        rt = RoutingTable(node_id, id_bits=256, k=k, ping_fn=None)
        dht = DHT(node_id, rt, dht_rpc, alpha=3)

        async def on_message(plaintext, tunnel_id):
            self.received.setdefault(node_id, []).append((plaintext, tunnel_id))

        relay = TunnelRelay(identity, tunnel_rpc)
        dest = TunnelDestination(identity, on_message)
        node = {"identity": identity, "dht": dht,
                "relay": relay, "dest": dest, "tunnel_rpc": tunnel_rpc}
        self.nodes[node_id] = node
        return node

    def make_manager(self, identity) -> TunnelManager:
        node = self.nodes[identity.node_id]
        return TunnelManager(
            identity=identity, dht=node["dht"],
            rpc_fn=node["tunnel_rpc"], min_relays=2,
        )

    async def wire_full(self):
        for i in self.nodes:
            for j in self.nodes:
                if i != j:
                    await self.nodes[i]["dht"].routing.add(Contact(j, "h", 0))


@pytest.mark.asyncio
async def test_tunnel_build_and_send():
    net = FakeTunnelNet()
    ids = [Identity.generate() for _ in range(5)]
    for ident in ids:
        net.add_node(ident, k=10)
    await net.wire_full()

    a, d = ids[0], ids[3]
    mgr = net.make_manager(a)
    info = await mgr.build(d.node_id)
    assert info is not None and info.state == TunnelState.ACTIVE
    assert len(info.relays) >= 2
    assert d.node_id not in [c.node_id for c in info.relays]

    assert await mgr.send(info.tunnel_id, b"hello through tunnel")
    assert net.received[d.node_id][0][0] == b"hello through tunnel"


@pytest.mark.asyncio
async def test_tunnel_route_log():
    net = FakeTunnelNet()
    ids = [Identity.generate() for _ in range(5)]
    for ident in ids:
        net.add_node(ident, k=10)
    await net.wire_full()
    a, d = ids[0], ids[3]
    info = await net.make_manager(a).build(d.node_id)
    assert len(info.route_log) == len(info.relays) + 1
    assert info.route_log[-1] == d.node_id


@pytest.mark.asyncio
async def test_tunnel_recovery_after_relay_failure():
    net = FakeTunnelNet()
    ids = [Identity.generate() for _ in range(6)]
    for ident in ids:
        net.add_node(ident, k=10)
    await net.wire_full()

    a, d = ids[0], ids[3]
    mgr = net.make_manager(a)
    info1 = await mgr.build(d.node_id)
    assert info1 is not None
    old_relay = info1.relays[0].node_id

    net.fail_nodes.add(old_relay)
    assert not await mgr.send(info1.tunnel_id, b"will fail")
    assert info1.state == TunnelState.DEGRADED

    info2 = await mgr.rebuild(info1.tunnel_id)
    assert info2 is not None and info2.state == TunnelState.ACTIVE
    assert old_relay not in [c.node_id for c in info2.relays]
    assert await mgr.send(info2.tunnel_id, b"after recovery")
    assert any(p == b"after recovery" for p, _ in net.received[d.node_id])


@pytest.mark.asyncio
async def test_relay_cannot_read_plaintext():
    net = FakeTunnelNet()
    ids = [Identity.generate() for _ in range(5)]
    for ident in ids:
        net.add_node(ident, k=10)
    await net.wire_full()

    a, d = ids[0], ids[3]
    mgr = net.make_manager(a)
    info = await mgr.build(d.node_id)
    assert info is not None

    # Шпионим за первым ретранслятором: что он видит в payload'е?
    seen = []
    first_relay_id = info.relays[0].node_id
    orig_rpc = net.nodes[first_relay_id]["tunnel_rpc"]

    async def spy(contact, msg_type, payload):
        if msg_type == MSG_TUNNEL_DATA:
            seen.append(payload["payload"])
        return await orig_rpc(contact, msg_type, payload)

    net.nodes[first_relay_id]["tunnel_rpc"] = spy
    net.nodes[first_relay_id]["relay"]._rpc = spy

    await mgr.send(info.tunnel_id, b"TOP SECRET MESSAGE")
    assert len(seen) == 1
    assert b"TOP SECRET MESSAGE" not in seen[0]