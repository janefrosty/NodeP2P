import asyncio
import logging
from .protocol import (
    MsgType, pack_frame, read_frame, FrameError
)

log = logging.getLogger("node")

class Node:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.server: asyncio.Server | None = None
        self._running = asyncio.Event()

    async def start(self):
        self.server = await asyncio.start_server(self._handle_client, self.host, self.port)
        log.info("listening on %s:%s", self.host, self.port)
    async def _maintenance_loop(self):
        while True:
            await asyncio.sleep(self.cfg["node"]["refresh_interval"])
            try:
                await self.dht.refresh_all()
            except Exception:
                log.exception("refresh failed")
    async def _republish_loop(self, own_record):
        while True:
            await asyncio.sleep(self.cfg["node"]["republish_interval"])
            try:
                await self.dht.republish(own_record)
            except Exception:
                log.exception("republish failed")

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        peer = writer.get_extra_info("peername")
        log.info("connection from %s", peer)
        try:
            while True:
                version, msg_type, flags, request_id, payload = await read_frame(reader)
                await self._dispatch(msg_type, request_id, payload, writer)
        except (FrameError, asyncio.IncompleteReadError) as e:
            log.info("closing %s: %s", peer, e)
        except Exception:
            log.exception("unexpected error from %s", peer)
        finally:
            writer.close()
            await writer.wait_closed()

    async def _dispatch(self, msg_type, request_id, payload, writer):
        from .protocol import (
            MsgType, pack_frame,
        )
        from .record import NodeRecord, RecordError

        if msg_type == MsgType.PING:
            writer.write(pack_frame(MsgType.PONG, {"echo": payload.get("nonce")},
                                    request_id=request_id, flags=0x01))
            await writer.drain()
            return

        if msg_type == MsgType.FIND_NODE_REQUEST:
            if not hasattr(self, "dht") or self.dht is None:
                writer.write(pack_frame(MsgType.ERROR, {"error": "dht not ready"},
                                        request_id=request_id, flags=0x02))
                await writer.drain()
                return
            target = payload["target"]
            contacts = self.dht.routing.closest(target, 10)
            writer.write(pack_frame(
                MsgType.FIND_NODE_RESPONSE,
                {"contacts": [c.to_dict() for c in contacts]},
                request_id=request_id, flags=0x01,
            ))
            await writer.drain()
            return

        if msg_type == MsgType.STORE_REQUEST:
            try:
                record = NodeRecord.from_bytes(payload["record"])
                ok = self.dht.store.put(payload["key"], record)
            except (RecordError, KeyError, Exception) as e:
                writer.write(pack_frame(MsgType.STORE_RESPONSE,
                                        {"ok": False, "error": str(e)},
                                        request_id=request_id, flags=0x02))
                await writer.drain()
                return
            writer.write(pack_frame(MsgType.STORE_RESPONSE, {"ok": bool(ok)},
                                    request_id=request_id, flags=0x01))
            await writer.drain()
            return

        if msg_type == MsgType.FIND_VALUE_REQUEST:
            key = payload["key"]
            rec = self.dht.store.get(key)
            if rec is not None:
                writer.write(pack_frame(MsgType.FIND_VALUE_RESPONSE,
                                        {"record": rec.to_bytes()},
                                        request_id=request_id, flags=0x01))
            else:
                contacts = self.dht.routing.closest(key, 10)
                writer.write(pack_frame(
                    MsgType.FIND_VALUE_RESPONSE,
                    {"contacts": [c.to_dict() for c in contacts]},
                    request_id=request_id, flags=0x01,
                ))
            await writer.drain()
            return

        log.warning("unknown message type %s", msg_type)

    async def ping(self, host: str, port: int, timeout: float = 3.0) -> bool:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout
            )
        except (OSError, asyncio.TimeoutError) as e:
            log.warning("connect to %s:%s failed: %s", host, port, e)
            return False
        try:
            from .protocol import new_request_id
            req_id = new_request_id()
            writer.write(pack_frame(MsgType.PING, {"nonce": 42}, request_id=req_id))
            await writer.drain()
            version, msg_type, flags, r_id, payload = await asyncio.wait_for(
                read_frame(reader), timeout
            )
            return msg_type == MsgType.PONG and r_id == req_id
        except (FrameError, asyncio.TimeoutError) as e:
            log.warning("ping failed: %s", e)
            return False
        finally:
            writer.close()
            await writer.wait_closed()

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()