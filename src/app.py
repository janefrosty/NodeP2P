from __future__ import annotations

import logging
import os
import time

import msgpack

log = logging.getLogger("app")

APP_MESSAGE = "APP_MESSAGE"


class ApplicationService:
    """Прикладной слой: сообщения через туннель с дедупликацией."""

    def __init__(self, identity, tunnel_mgr):
        self.identity = identity
        self.tunnel_mgr = tunnel_mgr
        self.sent: list[dict] = []
        self.received: list[dict] = []
        self._received_ids: set[bytes] = set()

    async def send_message(self, to_node_id: bytes, text: bytes,
                           constraints: dict | None = None) -> dict:
        rec = {
            "to": to_node_id.hex(),
            "text_len": len(text),
            "sent_at": time.time(),
            "tunnel_id": None,
            "acked": False,
            "error": None,
            "route": None,
        }
        info = await self.tunnel_mgr.build(to_node_id)
        if info is None:
            rec["error"] = "tunnel build failed"
            self.sent.append(rec)
            return rec

        rec["tunnel_id"] = info.tunnel_id.hex()
        rec["route"] = [nid.hex() for nid in info.route_log]

        message_id = os.urandom(16)
        body = msgpack.packb({
            "_type": APP_MESSAGE,
            "message_id": message_id,
            "text": text,
        }, use_bin_type=True)
        ok = await self.tunnel_mgr.send(info.tunnel_id, body)
        rec["acked"] = bool(ok)
        if not ok:
            rec["error"] = "delivery failed"
        self.sent.append(rec)
        return rec

    async def on_incoming(self, plaintext: bytes, tunnel_id: bytes) -> bool:
        try:
            payload = msgpack.unpackb(plaintext, raw=False)
        except Exception as e:
            log.warning("malformed app payload: %s", e)
            return False
        if payload.get("_type") != APP_MESSAGE:
            return False
        mid = payload.get("message_id")
        if not isinstance(mid, (bytes, bytearray)) or len(mid) != 16:
            return False
        mid = bytes(mid)
        if mid in self._received_ids:
            log.info("duplicate message_id %s, dropped", mid.hex()[:8])
            return False
        self._received_ids.add(mid)
        self.received.append({
            "message_id": mid.hex(),
            "text": payload.get("text", b""),
            "tunnel_id": tunnel_id.hex(),
            "received_at": time.time(),
        })
        return True