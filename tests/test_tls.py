import asyncio
import ssl

import pytest

from src.ca import generate_ca, load_ca, issue_node_certificate
from src.identity import load_or_create_identity
from src.protocol import MsgType
from src.tls import (
    make_server_context, make_client_context,
    establish_client, establish_server,
)


@pytest.fixture
def ca(tmp_path):
    ca_dir = tmp_path / "ca"
    generate_ca(ca_dir)
    key, cert = load_ca(ca_dir)
    return {"dir": ca_dir, "key": key, "cert": cert}


def _make_node(tmp_path, name, ca):
    state = tmp_path / name
    state.mkdir(parents=True, exist_ok=True)
    ident = load_or_create_identity(state)
    cert_path, key_path = issue_node_certificate(
        state, ident.node_id, ca["key"], ca["cert"]
    )
    server_ctx = make_server_context(cert_path, key_path, ca["dir"] / "ca.crt")
    client_ctx = make_client_context(cert_path, key_path, ca["dir"] / "ca.crt")
    return ident, server_ctx, client_ctx


@pytest.mark.asyncio
async def test_mutual_tls_and_hello(tmp_path, ca):
    alice, _, alice_cli = _make_node(tmp_path, "alice", ca)
    bob, bob_srv, _ = _make_node(tmp_path, "bob", ca)

    server_sessions = []
    server_done = asyncio.Event()

    async def handle(reader, writer):
        try:
            s = await establish_server(reader, writer, bob)
            server_sessions.append(s)
            await s.recv()
        finally:
            server_done.set()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=bob_srv)
    port = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection(
        "127.0.0.1", port, ssl=alice_cli, server_hostname=None,
    )
    client = await establish_client(reader, writer, alice,
                                    expected_peer_node_id=bob.node_id)
    assert client.peer_node_id == bob.node_id

    await client.send(MsgType.PING, {"nonce": 1})
    await asyncio.wait_for(server_done.wait(), timeout=2.0)

    assert len(server_sessions) == 1
    assert server_sessions[0].peer_node_id == alice.node_id

    await client.close()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_client_rejects_wrong_node_id(tmp_path, ca):
    alice, _, alice_cli = _make_node(tmp_path, "alice", ca)
    bob, bob_srv, _ = _make_node(tmp_path, "bob", ca)

    async def handle(reader, writer):
        try:
            await establish_server(reader, writer, bob)
        except Exception:
            pass

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=bob_srv)
    port = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection(
        "127.0.0.1", port, ssl=alice_cli, server_hostname=None,
    )
    with pytest.raises(ValueError):
        await establish_client(reader, writer, alice,
                               expected_peer_node_id=alice.node_id)  # заведомо неверный
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_client_rejects_unknown_ca(tmp_path, ca):
    # bob выпущен другим CA, alice ему не доверяет
    ca2_dir = tmp_path / "ca2"
    generate_ca(ca2_dir)
    ca2_key, ca2_cert = load_ca(ca2_dir)

    alice, _, alice_cli = _make_node(tmp_path, "alice", ca)
    bob_state = tmp_path / "bob"
    bob_state.mkdir()
    bob = load_or_create_identity(bob_state)
    bob_cert, bob_key = issue_node_certificate(bob_state, bob.node_id, ca2_key, ca2_cert)
    bob_srv = make_server_context(bob_cert, bob_key, ca2_dir / "ca.crt")

    async def handle(reader, writer):
        try:
            await establish_server(reader, writer, bob)
        except Exception:
            pass

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=bob_srv)
    port = server.sockets[0].getsockname()[1]

    with pytest.raises(ssl.SSLError):
        await asyncio.open_connection(
            "127.0.0.1", port, ssl=alice_cli, server_hostname=None,
        )

    server.close()
    await server.wait_closed()