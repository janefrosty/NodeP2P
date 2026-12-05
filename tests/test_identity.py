import time
from pathlib import Path

import pytest

from src.identity import (
    Identity, load_or_create_identity, node_id_from_public_key,
    canonical_encode_public_key,
)


def test_node_id_is_sha256_of_pubkey():
    ident = Identity.generate()
    import hashlib
    expected = hashlib.sha256(ident.public_bytes()).digest()
    assert ident.node_id == expected
    assert node_id_from_public_key(ident.public_key) == ident.node_id


def test_identity_persists_across_loads(tmp_path: Path):
    ident1 = load_or_create_identity(tmp_path)
    ident2 = load_or_create_identity(tmp_path)
    assert ident1.node_id == ident2.node_id
    assert ident1.public_bytes() == ident2.public_bytes()


def test_new_identity_differs(tmp_path: Path):
    a = load_or_create_identity(tmp_path / "a")
    b = load_or_create_identity(tmp_path / "b")
    assert a.node_id != b.node_id


def test_public_key_is_32_bytes():
    ident = Identity.generate()
    assert len(ident.public_bytes()) == 32
    assert len(canonical_encode_public_key(ident.public_key)) == 32