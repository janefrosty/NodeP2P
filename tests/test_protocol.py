import pytest
from src.protocol import (
    pack_frame, unpack_header, unpack_payload, read_frame,
    MsgType, MAX_FRAME_PAYLOAD, FrameTooLarge, FrameError, new_request_id,
)

def test_roundtrip():
    rid = new_request_id()
    data = pack_frame(MsgType.PING, {"nonce": 1}, request_id=rid)
    version, mt, flags, r, ln = unpack_header(data[:24])
    assert mt == MsgType.PING and r == rid and ln == len(data) - 24
    assert unpack_payload(data[24:]) == {"nonce": 1}

def test_oversized_declared_rejected_before_buffer():
    header = pack_frame(MsgType.PING, {"x": 1})[:24]
    # Подменяем payload_length на завышенный
    import struct
    bad = struct.pack("!BBH16sI", 1, 1, 0, b"\x00"*16, MAX_FRAME_PAYLOAD + 1)
    with pytest.raises(FrameTooLarge):
        unpack_header(bad)

def test_oversized_pack_rejected():
    with pytest.raises(FrameTooLarge):
        pack_frame(MsgType.PING, {"data": "x" * (MAX_FRAME_PAYLOAD + 1)})

def test_wrong_version_rejected():
    import struct
    bad = struct.pack("!BBH16sI", 99, 1, 0, b"\x00"*16, 0)
    with pytest.raises(FrameError):
        unpack_header(bad)

@pytest.mark.asyncio
async def test_partial_header_and_payload():
    # Два кадра склеены, читаем через StreamReader
    import asyncio
    f1 = pack_frame(MsgType.PING, {"n": 1})
    f2 = pack_frame(MsgType.PONG, {"n": 2})
    reader = asyncio.StreamReader()
    reader.feed_data(f1 + f2)
    reader.feed_eof()
    v, mt, fl, rid, pl = await read_frame(reader)
    assert mt == MsgType.PING
    v, mt, fl, rid, pl = await read_frame(reader)
    assert mt == MsgType.PONG