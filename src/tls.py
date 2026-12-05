from __future__ import annotations

import hashlib
import logging
import os
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .identity import Identity
from .protocol import MsgType, pack_frame, read_frame, new_request_id
from .replay import ReplayGuard

log = logging.getLogger("tls")


def make_server_context(cert_path: str | Path, key_path: str | Path,
                        ca_path: str | Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # Только TLS 1.3; 0-RTT не включаем (в Python ssl 0-RTT не активируется через API)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = False  # SAN = node://..., а не hostname
    ctx.load_cert_chain(str(cert_path), str(key_path))
    ctx.load_verify_locations(str(ca_path))
    return ctx


def make_client_context(cert_path: str | Path, key_path: str | Path,
                        ca_path: str | Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = False
    ctx.load_cert_chain(str(cert_path), str(key_path))
    ctx.load_verify_locations(str(ca_path))
    return ctx


def extract_peer_node_id(writer) -> bytes:
    ssl_obj = writer.get_extra_info("ssl_object")
    if ssl_obj is None:
        raise RuntimeError("transport is not TLS")
    der = ssl_obj.getpeercert(binary_form=True)
    cert = x509.load_der_x509_certificate(der)
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    for uri in san.get_values_for_type(x509.UniformResourceIdentifier):
        if uri.startswith("node://"):
            return bytes.fromhex(uri[len("node://"):])
    raise ValueError("peer certificate has no node:// SAN")


class SecureSession:
    """
    Обёртка над (reader, writer), прошедшими TLS 1.3 mTLS + hello-handshake.
    session_id уникален для сессии, каждое прикладное сообщение помечается _mid.
    """

    def __init__(self, reader, writer, own_identity: Identity,
                 peer_node_id: bytes, session_id: bytes,
                 guard: ReplayGuard | None = None, is_server: bool = False):
        self.reader = reader
        self.writer = writer
        self.own_identity = own_identity
        self.peer_node_id = peer_node_id
        self.session_id = session_id
        self.guard = guard or ReplayGuard()
        self.is_server = is_server
        self.guard.start_session(session_id)

    async def send(self, msg_type: int, payload: dict) -> bytes:
        rid = new_request_id()
        full = dict(payload)
        full["_sid"] = self.session_id
        full["_mid"] = rid
        self.writer.write(pack_frame(msg_type, full, request_id=rid))
        await self.writer.drain()
        return rid

    async def recv(self):
        version, msg_type, flags, rid, payload = await read_frame(self.reader)
        sid = payload.get("_sid")
        mid = payload.get("_mid")
        if sid != self.session_id:
            raise ValueError("session_id mismatch")
        if mid is None:
            raise ValueError("missing _mid")
        if not self.guard.check_message(sid, mid):
            raise ValueError(f"replay or unknown session {sid.hex()[:8]}")
        return msg_type, rid, payload

    async def close(self):
        self.guard.complete_session(self.session_id)
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass


def _make_hello(identity: Identity, session_id: bytes) -> dict:
    pub = identity.public_bytes()
    sig = identity.private_key.sign(session_id + pub)
    return {"session_id": session_id, "public_key": pub, "signature": sig}


def _verify_hello(payload: dict, expected_peer_node_id: bytes) -> bytes:
    if not all(k in payload for k in ("session_id", "public_key", "signature")):
        raise ValueError("malformed hello")
    pub_bytes = payload["public_key"]
    if hashlib.sha256(pub_bytes).digest() != expected_peer_node_id:
        raise ValueError("hello public_key does not match peer NodeID")
    try:
        pub = Ed25519PublicKey.from_public_bytes(pub_bytes)
        pub.verify(payload["signature"], payload["session_id"] + pub_bytes)
    except Exception as e:
        raise ValueError(f"hello signature invalid: {e}") from e
    return pub_bytes


async def establish_client(reader, writer, identity: Identity,
                           expected_peer_node_id: bytes | None = None) -> SecureSession:
    peer_node_id = extract_peer_node_id(writer)
    if expected_peer_node_id is not None and peer_node_id != expected_peer_node_id:
        raise ValueError(
            f"peer NodeID mismatch: got {peer_node_id.hex()}, "
            f"expected {expected_peer_node_id.hex()}"
        )

    session_id = os.urandom(16)
    writer.write(pack_frame(MsgType.HELLO_REQUEST, _make_hello(identity, session_id)))
    await writer.drain()

    v, mt, fl, rid, payload = await read_frame(reader)
    if mt != MsgType.HELLO_RESPONSE:
        raise ValueError(f"expected HELLO_RESPONSE, got {mt}")
    if payload.get("session_id") != session_id:
        raise ValueError("session_id mismatch in response")
    _verify_hello(payload, peer_node_id)

    return SecureSession(reader, writer, identity, peer_node_id,
                         session_id, is_server=False)


async def establish_server(reader, writer, identity: Identity) -> SecureSession:
    peer_node_id = extract_peer_node_id(writer)

    v, mt, fl, rid, payload = await read_frame(reader)
    if mt != MsgType.HELLO_REQUEST:
        raise ValueError(f"expected HELLO_REQUEST, got {mt}")
    session_id = payload.get("session_id")
    if not isinstance(session_id, (bytes, bytearray)) or len(session_id) != 16:
        raise ValueError("bad session_id")
    _verify_hello(payload, peer_node_id)

    writer.write(pack_frame(MsgType.HELLO_RESPONSE, _make_hello(identity, session_id)))
    await writer.drain()

    return SecureSession(reader, writer, identity, peer_node_id,
                         session_id, is_server=True)