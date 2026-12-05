import struct
import uuid
import msgpack

HEADER_FORMAT = "!BBH16sI"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)  # 24
MAX_FRAME_PAYLOAD = 65536
PROTOCOL_VERSION = 1

# Типы сообщений (раздел 8 ТЗ)
class MsgType:
    PING = 1
    PONG = 2
    FIND_NODE_REQUEST = 3
    FIND_NODE_RESPONSE = 4
    STORE_REQUEST = 5
    STORE_RESPONSE = 6
    FIND_VALUE_REQUEST = 7
    FIND_VALUE_RESPONSE = 8
    TUNNEL_BUILD = 9
    TUNNEL_BUILD_OK = 10
    TUNNEL_BUILD_FAIL = 11
    TUNNEL_DATA = 12
    TUNNEL_ACK = 13
    TUNNEL_CLOSE = 14
    APP_MESSAGE = 15
    APP_ACK = 16
    ERROR = 17
    HELLO_REQUEST = 100
    HELLO_RESPONSE = 101

class FrameError(Exception):
    pass

class FrameTooLarge(FrameError):
    pass

def new_request_id() -> bytes:
    return uuid.uuid4().bytes

def pack_frame(msg_type: int, payload: dict, request_id: bytes | None = None,
               flags: int = 0, version: int = PROTOCOL_VERSION) -> bytes:
    if request_id is None:
        request_id = new_request_id()
    if len(request_id) != 16:
        raise ValueError("request_id must be 16 bytes")
    body = msgpack.packb(payload, use_bin_type=True)
    if len(body) > MAX_FRAME_PAYLOAD:
        raise FrameTooLarge(f"payload {len(body)} > {MAX_FRAME_PAYLOAD}")
    header = struct.pack(HEADER_FORMAT, version, msg_type, flags, request_id, len(body))
    return header + body

def unpack_header(header: bytes):
    if len(header) != HEADER_SIZE:
        raise FrameError("incomplete header")
    version, msg_type, flags, request_id, payload_len = struct.unpack(HEADER_FORMAT, header)
    if version != PROTOCOL_VERSION:
        raise FrameError(f"unsupported version {version}")
    if payload_len > MAX_FRAME_PAYLOAD:
        # Проверка ДО выделения буфера — критерий приёмки раздела 16
        raise FrameTooLarge(f"declared payload {payload_len} > {MAX_FRAME_PAYLOAD}")
    return version, msg_type, flags, request_id, payload_len

def unpack_payload(payload: bytes) -> dict:
    return msgpack.unpackb(payload, raw=False)

import asyncio

async def read_frame(reader: asyncio.StreamReader):
    try:
        header = await reader.readexactly(HEADER_SIZE)
    except asyncio.IncompleteReadError as e:
        raise FrameError(f"connection closed mid-header ({len(e.partial)} bytes)") from e
    version, msg_type, flags, request_id, payload_len = unpack_header(header)
    try:
        payload = await reader.readexactly(payload_len) if payload_len else b""
    except asyncio.IncompleteReadError as e:
        raise FrameError("connection closed mid-payload") from e
    return version, msg_type, flags, request_id, unpack_payload(payload)
