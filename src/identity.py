from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def canonical_encode_public_key(pub: Ed25519PublicKey) -> bytes:
    """Сырое 32-байтное представление Ed25519 public key (RFC 8032)."""
    return pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def node_id_from_public_key(pub: Ed25519PublicKey) -> bytes:
    """NodeID = SHA-256(canonical_encode(identity_public_key))."""
    return hashlib.sha256(canonical_encode_public_key(pub)).digest()


@dataclass
class Identity:
    private_key: Ed25519PrivateKey
    public_key: Ed25519PublicKey
    node_id: bytes  # 32 байта

    @classmethod
    def generate(cls) -> "Identity":
        priv = Ed25519PrivateKey.generate()
        pub = priv.public_key()
        return cls(priv, pub, node_id_from_public_key(pub))

    @classmethod
    def from_private_bytes(cls, raw: bytes) -> "Identity":
        priv = Ed25519PrivateKey.from_private_bytes(raw)
        pub = priv.public_key()
        return cls(priv, pub, node_id_from_public_key(pub))

    def private_bytes(self) -> bytes:
        return self.private_key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )

    def public_bytes(self) -> bytes:
        return canonical_encode_public_key(self.public_key)

    def node_id_hex(self) -> str:
        return self.node_id.hex()


def load_or_create_identity(state_dir: str | Path) -> Identity:
    """
    Загружает ключ из <state_dir>/identity.key или создаёт новый.
    На POSIX выставляет права 0600. На Windows — скрытый атрибут не критичен.
    """
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    key_path = state_dir / "identity.key"

    if key_path.exists():
        raw = key_path.read_bytes()
        if len(raw) != 32:
            raise ValueError(f"identity.key must be 32 bytes, got {len(raw)}")
        return Identity.from_private_bytes(raw)

    ident = Identity.generate()
    key_path.write_bytes(ident.private_bytes())
    try:
        os.chmod(key_path, stat.S_IRUSR | stat.S_IWUSR)  # 0600
    except OSError:
        pass  # Windows может не поддерживать POSIX-права
    return ident