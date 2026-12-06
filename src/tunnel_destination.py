from __future__ import annotations

import logging
from typing import Awaitable, Callable

from .e2e import E2EInit, responder_respond, responder_finish

log = logging.getLogger("destination")

MSG_TUNNEL_DATA = 12
MSG_TUNNEL_CLOSE = 14


class TunnelDestination:
    def __init__(self, identity,
                 on_message: Callable[[bytes, bytes], Awaitable[None]]):
        self.identity = identity
        self.on_message = on_message
        self.sessions: dict = {}

    async def handle_build(self, payload: dict) -> dict:
        if payload.get("route"):
            return {"ok": False, "error": "still relays left"}
        if payload["destination"]["node_id"] != self.identity.node_id:
            return {"ok": False, "error": "not for me"}
        initiator_id = payload["initiator_id"]
        d = payload["e2e_init"]
        init = E2EInit(
            pubkey=d["pubkey"], nonce=d["nonce"],
            signature=d["signature"], ed25519_pub=d["ed25519_pub"],
        )
        try:
            resp, resp_priv = responder_respond(self.identity, initiator_id, init)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        session = responder_finish(init, resp, resp_priv)
        self.sessions[payload["tunnel_id"]] = session
        return {
            "ok": True,
            "e2e_resp": {
                "pubkey": resp.pubkey, "nonce": resp.nonce,
                "signature": resp.signature,
                "ed25519_pub": resp.ed25519_pub,
            },
        }

    async def handle_data(self, payload: dict) -> dict:
        session = self.sessions.get(payload["tunnel_id"])
        if session is None:
            return {"acked": False, "error": "unknown tunnel"}
        try:
            plaintext = session.decrypt(payload["payload"])
        except Exception as e:
            return {"acked": False, "error": f"decrypt: {e}"}
        try:
            result = await self.on_message(plaintext, payload["tunnel_id"])
        except Exception as e:
            log.warning("app handler raised: %s", e)
            return {"acked": False, "error": f"app: {e}"}
        if result is False:
            return {"acked": False, "error": "rejected by app"}
        return {"acked": True}

    async def handle_close(self, payload: dict) -> dict:
        self.sessions.pop(payload["tunnel_id"], None)
        return {"ok": True}