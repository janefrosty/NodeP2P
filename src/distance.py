from __future__ import annotations

import hashlib


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def xor_distance(a: bytes, b: bytes) -> int:
    if len(a) != len(b):
        raise ValueError("ids must be equal length")
    return int.from_bytes(a, "big") ^ int.from_bytes(b, "big")


def bucket_index(local_id: bytes, remote_id: bytes, id_bits: int = 160) -> int:
    """
    Индекс bucket по Kademlia: позиция старшего различающегося бита,
    считая от 0 (старший бит) до id_bits-1 (младший).
    Если id равны — ValueError (себя в таблицу не кладём).
    """
    d = xor_distance(local_id, remote_id)
    if d == 0:
        raise ValueError("cannot compute bucket index for identical ids")
    return id_bits - d.bit_length()


def is_closer(target: bytes, a: bytes, b: bytes | None) -> bool:
    if b is None:
        return True
    return xor_distance(target, a) < xor_distance(target, b)