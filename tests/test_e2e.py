import pytest
from cryptography.exceptions import InvalidTag
from dataclasses import replace

from src.identity import Identity
from src.e2e import (
    initiator_start, responder_respond, initiator_finish, responder_finish,
)


def _pair():
    a, b = Identity.generate(), Identity.generate()
    init, a_priv = initiator_start(a, b.node_id)
    resp, b_priv = responder_respond(b, a.node_id, init)
    return a, b, init, resp, a_priv, b_priv


def test_roundtrip_both_directions():
    a, b, init, resp, a_priv, b_priv = _pair()
    sa = initiator_finish(a.node_id, b.node_id, init, resp, a_priv)
    sb = responder_finish(init, resp, b_priv)
    assert sb.decrypt(sa.encrypt(b"hello")) == b"hello"
    assert sa.decrypt(sb.encrypt(b"world")) == b"world"


def test_wrong_responder_id_rejected():
    a, b, init, resp, a_priv, _ = _pair()
    c = Identity.generate()
    with pytest.raises(ValueError):
        initiator_finish(a.node_id, c.node_id, init, resp, a_priv)


def test_tampered_ciphertext_rejected():
    a, b, init, resp, a_priv, b_priv = _pair()
    sa = initiator_finish(a.node_id, b.node_id, init, resp, a_priv)
    sb = responder_finish(init, resp, b_priv)
    ct = bytearray(sa.encrypt(b"hello"))
    ct[0] ^= 0xFF
    with pytest.raises(InvalidTag):
        sb.decrypt(bytes(ct))


def test_bad_init_signature_rejected():
    a, b = Identity.generate(), Identity.generate()
    init, _ = initiator_start(a, b.node_id)
    with pytest.raises(ValueError):
        responder_respond(b, a.node_id, replace(init, signature=b"\x00" * 64))


def test_wrong_initiator_id_rejected():
    a, b = Identity.generate(), Identity.generate()
    c = Identity.generate()
    init, _ = initiator_start(a, b.node_id)
    with pytest.raises(ValueError):
        responder_respond(b, c.node_id, init)