from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List

import msgpack
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .identity import canonical_encode_public_key, node_id_from_public_key

RECORD_VERSION = 1
MAX_RECORD_ADDRESSES = 8
MAX_ADDRESS_LEN = 256


class RecordError(Exception):
    pass


class RecordSignatureError(RecordError):
    pass


class RecordIdentityMismatch(RecordError):
    pass


class RecordExpired(RecordError):
    pass


class RecordRollback(RecordError):
    pass


class RecordFormatError(RecordError):
    pass


@dataclass
class NodeRecord:
    node_id: bytes            # 32
    public_key: bytes         # 32 raw Ed25519
    addresses: List[str]
    sequence_number: int
    issued_at: float
    expires_at: float
    signature: bytes = b""    # 64

    # ---- подпись/проверка ----

    def _signed_bytes(self) -> bytes:
        return msgpack.packb(
            {
                "v": RECORD_VERSION,
                "node_id": self.node_id,
                "public_key": self.public_key,
                "addresses": list(self.addresses),
                "sequence_number": self.sequence_number,
                "issued_at": self.issued_at,
                "expires_at": self.expires_at,
            },
            use_bin_type=True,
        )

    def sign(self, private_key: Ed25519PrivateKey) -> None:
        self.signature = private_key.sign(self._signed_bytes())

    def to_bytes(self) -> bytes:
        return msgpack.packb(
            {
                "v": RECORD_VERSION,
                "node_id": self.node_id,
                "public_key": self.public_key,
                "addresses": list(self.addresses),
                "sequence_number": self.sequence_number,
                "issued_at": self.issued_at,
                "expires_at": self.expires_at,
                "signature": self.signature,
            },
            use_bin_type=True,
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "NodeRecord":
        try:
            obj = msgpack.unpackb(data, raw=False)
        except Exception as e:
            raise RecordFormatError(f"cannot decode record: {e}") from e
        if obj.get("v") != RECORD_VERSION:
            raise RecordFormatError(f"unsupported record version {obj.get('v')}")
        try:
            rec = cls(
                node_id=obj["node_id"],
                public_key=obj["public_key"],
                addresses=list(obj["addresses"]),
                sequence_number=int(obj["sequence_number"]),
                issued_at=float(obj["issued_at"]),
                expires_at=float(obj["expires_at"]),
                signature=obj["signature"],
            )
        except (KeyError, TypeError, ValueError) as e:
            raise RecordFormatError(f"malformed record: {e}") from e
        return rec

    # ---- проверки (раздел 10.3 ТЗ) ----

    def verify(self, now: float | None = None) -> None:
        if now is None:
            now = time.time()

        if len(self.node_id) != 32 or len(self.public_key) != 32:
            raise RecordFormatError("node_id/public_key must be 32 bytes")

        # 1. node_id == SHA-256(public_key)
        try:
            pub = Ed25519PublicKey.from_public_bytes(self.public_key)
        except Exception as e:
            raise RecordFormatError(f"invalid public key: {e}") from e
        expected_id = node_id_from_public_key(pub)
        if expected_id != self.node_id:
            raise RecordIdentityMismatch("node_id does not match public_key")

        # 2. подпись
        try:
            pub.verify(self.signature, self._signed_bytes())
        except InvalidSignature as e:
            raise RecordSignatureError("invalid record signature") from e

        # 3. формат адресов
        if len(self.addresses) > MAX_RECORD_ADDRESSES:
            raise RecordFormatError("too many addresses")
        for a in self.addresses:
            if not isinstance(a, str) or len(a) > MAX_ADDRESS_LEN:
                raise RecordFormatError("address too long or not a string")

        # 4. срок действия
        if self.expires_at <= now:
            raise RecordExpired(f"record expired at {self.expires_at}, now {now}")
        if self.issued_at > self.expires_at:
            raise RecordFormatError("issued_at > expires_at")


def verify_record(record: NodeRecord, last_seen_seq: int | None = None,
                  now: float | None = None) -> None:
    """
    verify + проверка отката sequence_number.
    last_seen_seq — наибольший известный sequence_number для этого node_id.
    """
    record.verify(now=now)
    if last_seen_seq is not None and record.sequence_number < last_seen_seq:
        raise RecordRollback(
            f"rollback: seq {record.sequence_number} < known {last_seen_seq}"
        )


def build_record(identity, addresses: list[str], ttl: float = 180.0,
                 sequence_number: int | None = None) -> NodeRecord:
    """Собрать подписанную запись владельца."""
    now = time.time()
    if sequence_number is None:
        sequence_number = int(now)
    rec = NodeRecord(
        node_id=identity.node_id,
        public_key=identity.public_bytes(),
        addresses=list(addresses),
        sequence_number=sequence_number,
        issued_at=now,
        expires_at=now + ttl,
    )
    rec.sign(identity.private_key)
    return rec