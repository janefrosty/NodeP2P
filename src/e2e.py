from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey, X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

HKDF_INFO = b"p2p-node-jane/e2e/v1"
NONCE_LEN = 32


def _x25519_pub_raw(pub: X25519PublicKey) -> bytes:
    return pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def _transcript_init(initiator_id, responder_id, init_pub, init_nonce) -> bytes:
    return b"|".join([
        b"p2p-node-jane/e2e-init/v1",
        initiator_id, responder_id, init_pub, init_nonce,
    ])


def _transcript_full(initiator_id, responder_id, init_pub, init_nonce,
                     resp_pub, resp_nonce) -> bytes:
    return b"|".join([
        b"p2p-node-jane/e2e-full/v1",
        initiator_id, responder_id,
        init_pub, init_nonce, resp_pub, resp_nonce,
    ])


@dataclass
class E2EInit:
    pubkey: bytes
    nonce: bytes
    signature: bytes
    ed25519_pub: bytes


@dataclass
class E2EResp:
    pubkey: bytes
    nonce: bytes
    signature: bytes
    ed25519_pub: bytes


class E2ESession:
    """Симметричный E2E канал, раздельные ключи направлений, монотонные счётчики."""

    def __init__(self, key_i2r: bytes, key_r2i: bytes, is_initiator: bool):
        self._enc = AESGCM(key_i2r)
        self._dec = AESGCM(key_r2i)
        self._send_ctr = 0
        self._recv_ctr = 0
        self.is_initiator = is_initiator

    @staticmethod
    def _nonce(ctr: int) -> bytes:
        return ctr.to_bytes(12, "big")

    def encrypt(self, plaintext: bytes) -> bytes:
        n = self._nonce(self._send_ctr)
        self._send_ctr += 1
        return self._enc.encrypt(n, plaintext, None)

    def decrypt(self, ciphertext: bytes) -> bytes:
        n = self._nonce(self._recv_ctr)
        self._recv_ctr += 1
        return self._dec.decrypt(n, ciphertext, None)


def initiator_start(initiator_identity, responder_id: bytes):
    priv = X25519PrivateKey.generate()
    pub = _x25519_pub_raw(priv.public_key())
    nonce = os.urandom(NONCE_LEN)
    sig = initiator_identity.private_key.sign(
        _transcript_init(initiator_identity.node_id, responder_id, pub, nonce)
    )
    init = E2EInit(
        pubkey=pub, nonce=nonce, signature=sig,
        ed25519_pub=initiator_identity.public_bytes(),
    )
    return init, priv


def responder_respond(responder_identity, initiator_id: bytes, init: E2EInit):
    if hashlib.sha256(init.ed25519_pub).digest() != initiator_id:
        raise ValueError("initiator ed25519 pub does not match initiator_id")
    try:
        ed_init = Ed25519PublicKey.from_public_bytes(init.ed25519_pub)
        ed_init.verify(init.signature,
                       _transcript_init(initiator_id, responder_identity.node_id,
                                        init.pubkey, init.nonce))
    except InvalidSignature as e:
        raise ValueError("init signature invalid") from e
    priv = X25519PrivateKey.generate()
    pub = _x25519_pub_raw(priv.public_key())
    nonce = os.urandom(NONCE_LEN)
    sig = responder_identity.private_key.sign(
        _transcript_full(initiator_id, responder_identity.node_id,
                         init.pubkey, init.nonce, pub, nonce)
    )
    resp = E2EResp(
        pubkey=pub, nonce=nonce, signature=sig,
        ed25519_pub=responder_identity.public_bytes(),
    )
    return resp, priv


def initiator_finish(initiator_id, responder_id, init, resp, init_priv):
    if hashlib.sha256(resp.ed25519_pub).digest() != responder_id:
        raise ValueError("responder ed25519 pub does not match responder_id")
    try:
        ed_resp = Ed25519PublicKey.from_public_bytes(resp.ed25519_pub)
        ed_resp.verify(resp.signature,
                       _transcript_full(initiator_id, responder_id,
                                        init.pubkey, init.nonce,
                                        resp.pubkey, resp.nonce))
    except InvalidSignature as e:
        raise ValueError("resp signature invalid") from e
    shared = init_priv.exchange(X25519PublicKey.from_public_bytes(resp.pubkey))
    return _derive(shared, is_initiator=True)


def responder_finish(init, resp, resp_priv):
    shared = resp_priv.exchange(X25519PublicKey.from_public_bytes(init.pubkey))
    return _derive(shared, is_initiator=False)


def _derive(shared: bytes, is_initiator: bool) -> E2ESession:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=64, salt=b"", info=HKDF_INFO)
    okm = hkdf.derive(shared)
    # okm[:32] — ключ направления initiator -> responder
    # okm[32:] — ключ направления responder -> initiator
    i2r, r2i = okm[:32], okm[32:]
    if is_initiator:
        return E2ESession(key_i2r=i2r, key_r2i=r2i, is_initiator=True)
    # у получателя направления зеркальные
    return E2ESession(key_i2r=r2i, key_r2i=i2r, is_initiator=False)