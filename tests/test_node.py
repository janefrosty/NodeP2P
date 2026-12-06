import socket

import pytest

from src.ca import generate_ca, load_ca, issue_node_certificate
from src.contact import Contact
from src.identity import load_or_create_identity
from src.node import Node
from src.protocol import MsgType


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def node_pair(tmp_path):
    ca_dir = tmp_path / "ca"
    generate_ca(ca_dir)
    ca_key, ca_cert = load_ca(ca_dir)

    nodes = []
    for i in range(2):
        state = tmp_path / f"node{i}"
        state.mkdir()
        ident = load_or_create_identity(state)
        issue_node_certificate(state, ident.node_id, ca_key, ca_cert)
        config = {
            "node": {
                "host": "127.0.0.1", "port": free_port(),
                "id_bits": 256, "k_bucket_size": 3, "alpha": 3,
                "replication_factor": 3, "ttl_seconds": 180,
                "refresh_interval": 3600, "republish_interval": 3600,
            },
            "network": {
                "max_frame_payload": 65536,
                "connect_timeout": 5.0, "rpc_timeout": 3.0,
            },
        }
        nodes.append(Node(ident, config, state, ca_dir))
    return nodes


@pytest.mark.asyncio
async def test_ping_over_tls(node_pair):
    a, b = node_pair
    await a.start()
    await b.start()
    try:
        resp = await a._send_rpc(
            Contact(b.identity.node_id, b.host, b.port),
            MsgType.PING, {"nonce": 42},
        )
        assert resp["nonce"] == 42
    finally:
        await a.stop()
        await b.stop()


@pytest.mark.asyncio
async def test_find_node_over_tls(node_pair):
    a, b = node_pair
    await a.start()
    await b.start()
    try:
        await b.routing.add(Contact(a.identity.node_id, a.host, a.port))
        resp = await b._send_rpc(
            Contact(a.identity.node_id, a.host, a.port),
            MsgType.FIND_NODE_REQUEST, {"target": a.identity.node_id},
        )
        assert "contacts" in resp
    finally:
        await a.stop()
        await b.stop()