import socket

import pytest

from src.ca import generate_ca, load_ca, issue_node_certificate
from src.contact import Contact
from src.identity import load_or_create_identity
from src.node import Node
from src.tunnel import TunnelState


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.mark.asyncio
async def test_tunnel_and_message_over_real_tcp(tmp_path):
    """
    4 узла: A (инициатор), B, C (ретрансляторы), D (получатель).
    A строит туннель A -> B -> C -> D, отправляет APP_MESSAGE.
    D получает. Проверяем через реальные TLS-соединения.
    """
    ca_dir = tmp_path / "ca"
    generate_ca(ca_dir)
    ca_key, ca_cert = load_ca(ca_dir)

    nodes = []
    for i in range(4):
        state = tmp_path / f"node{i}"
        state.mkdir()
        ident = load_or_create_identity(state)
        issue_node_certificate(state, ident.node_id, ca_key, ca_cert)
        config = {
            "node": {
                "host": "127.0.0.1", "port": free_port(),
                "id_bits": 256, "k_bucket_size": 10, "alpha": 3,
                "replication_factor": 3, "ttl_seconds": 180,
                "refresh_interval": 3600, "republish_interval": 3600,
            },
            "network": {
                "max_frame_payload": 65536,
                "connect_timeout": 5.0, "rpc_timeout": 5.0,
            },
        }
        node = Node(ident, config, state, ca_dir)
        await node.start()
        nodes.append(node)

    a, b, c, d = nodes
    try:
        # wiring: все знают всех (bootstrap)
        for n in nodes:
            for m in nodes:
                if n is not m:
                    await n.routing.add(Contact(m.identity.node_id,
                                                m.host, m.port))

        # A строит туннель до D
        info = await a.tunnel_mgr.build(d.identity.node_id)
        assert info is not None, "build вернул None"
        assert info.state == TunnelState.ACTIVE
        assert len(info.relays) == 2
        relay_ids = {r.node_id for r in info.relays}
        assert relay_ids == {b.identity.node_id, c.identity.node_id}

        # A отправляет сообщение через туннель
        rec = await a.app.send_message(d.identity.node_id, b"hello over TCP")
        assert rec["acked"] is True, f"send failed: {rec}"
        assert rec["route"] is not None
        assert len(rec["route"]) == 3  # A -> B -> C -> D (без A в списке, но с D)

        # D получил
        assert len(d.app.received) == 1
        assert d.app.received[0]["text"] == b"hello over TCP"
    finally:
        for n in nodes:
            await n.stop()