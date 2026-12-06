from __future__ import annotations

import logging
from dataclasses import dataclass

from .contact import Contact

log = logging.getLogger("relay")

MSG_TUNNEL_BUILD = 9
MSG_TUNNEL_DATA = 12
MSG_TUNNEL_CLOSE = 14


@dataclass
class RelayState:
    tunnel_id: bytes
    next_contact: Contact
    prev_contact: dict | None


class TunnelRelay:
    def __init__(self, identity, rpc_fn,
                 local_host: str = "127.0.0.1", local_port: int = 0):
        self.identity = identity
        self._rpc = rpc_fn
        self.local_host = local_host
        self.local_port = local_port
        self.relays: dict[bytes, RelayState] = {}

    async def handle_build(self, payload: dict) -> dict:
        tunnel_id = payload["tunnel_id"]
        route = payload["route"]
        if not route:
            return {"ok": False, "error": "no route"}
        if route[0]["node_id"] != self.identity.node_id:
            return {"ok": False, "error": "not my turn"}

        remaining = route[1:]
        if remaining:
            next_contact = Contact.from_dict(remaining[0])
        else:
            next_contact = Contact.from_dict(payload["destination"])

        self.relays[tunnel_id] = RelayState(
            tunnel_id=tunnel_id,
            next_contact=next_contact,
            prev_contact=payload.get("origin"),
        )

        new_payload = dict(payload)
        new_payload["route"] = remaining
        new_payload["origin"] = {
            "node_id": self.identity.node_id,
            "host": self.local_host,
            "port": self.local_port,
        }

        try:
            resp = await self._rpc(next_contact, MSG_TUNNEL_BUILD, new_payload)
        except Exception as e:
            self.relays.pop(tunnel_id, None)
            return {"ok": False, "error": str(e)}
        if not resp.get("ok"):
            self.relays.pop(tunnel_id, None)
        return resp

    async def handle_data(self, payload: dict) -> dict:
        state = self.relays.get(payload["tunnel_id"])
        if state is None:
            return {"acked": False, "error": "unknown tunnel"}
        try:
            return await self._rpc(state.next_contact, MSG_TUNNEL_DATA, payload)
        except Exception as e:
            return {"acked": False, "error": str(e)}

    async def handle_close(self, payload: dict) -> dict:
        state = self.relays.pop(payload["tunnel_id"], None)
        if state is not None:
            try:
                await self._rpc(state.next_contact, MSG_TUNNEL_CLOSE, payload)
            except Exception:
                pass
        return {"ok": True}