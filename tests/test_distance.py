import pytest
from src.distance import xor_distance, bucket_index, is_closer, sha256


def test_xor_symmetry():
    a = b"\x00" * 32
    b = b"\x01" + b"\x00" * 31
    assert xor_distance(a, b) == xor_distance(b, a)


def test_xor_zero_for_same():
    a = b"\xab" * 32
    assert xor_distance(a, a) == 0


def test_bucket_index_edges():
    local = b"\x00" * 32
    # Старший бит отличается → bucket 0
    assert bucket_index(local, b"\x80" + b"\x00" * 31, 256) == 0
    # Младший бит отличается → bucket 255
    assert bucket_index(local, b"\x00" * 31 + b"\x01", 256) == 255


def test_bucket_index_same_raises():
    with pytest.raises(ValueError):
        bucket_index(b"\x00" * 32, b"\x00" * 32, 256)