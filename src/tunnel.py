from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from dataclasses import dataclass, field
from enum import Enum

from .contact import Contact
from .e2e import (
    E2EInit, E2EResp, E2ESession,
    initiator_start, initiator_finish,
)

log = logging.getLogger("tunnel")

MSG_TUNNEL_BUILD = 9
MSG_TUNNEL_DATA = 12
MSG_TUNNEL_CLOSE = 14


class TunnelState(str, Enum):
    BUILDING = "BUILDING"
    ACTIVE = "ACTIVE"
    DEGRADED = "DEGRADED"
    CLOSING = "CLOSING"
    DEAD = "DEAD"


@dataclass
class TunnelInfo:
    tunnel_id: bytes
    initiator_id: bytes
    destination_id: bytes
    relays: list[Contact]
    state: TunnelState = TunnelState.BUILDING
    created_at: float = field(default_factory=time.time)
    e2e: E2ESession | None = None
    message_counter: int = 0
    acks_received: int = 0
    failures: int = 0
    route_log: list[bytes] = field(default_factory=list)


class TunnelManager:
    def __init__(self, identity, dht, rpc_fn,
                 local_host: str = "127.0.0.1", local_port: int = 0,
                 min_relays: int = 2, max_hops: int = 5,
                 build_timeout: float = 5.0):
        self.identity = identity
        self.dht = dht
        self._rpc = rpc_fn
        self.local_host = local_host
        self.local_port = local_port
        self.min_relays = min_relays
        self.max_hops = max_hops
        self.build_timeout = build_timeout
        self.tunnels: dict[bytes, TunnelInfo] = {}
        self.tunnel_logs: list[dict] = []

    async def build(self, destination_id: bytes,
                    exclude: set[bytes] | None = None) -> TunnelInfo | None:
        if destination_id == self.identity.node_id:
            raise ValueError("cannot build tunnel to self")
        exclude = exclude or set()

        dest_contact = self.dht.routing.get(destination_id)
        if dest_contact is None:
            log.info("destination %s not in routing, running find_node",
                     destination_id.hex()[:8])
            try:
                await self.dht.find_node(destination_id)
            except Exception as e:
                log.warning("find_node failed: %s", e)
            dest_contact = self.dht.routing.get(destination_id)
        if dest_contact is None:
            log.warning("destination %s still not found after lookup",
                        destination_id.hex()[:8])
            return None

        candidates = [
            c for c in self.dht.routing.all_contacts()
            if c.node_id not in (destination_id, self.identity.node_id)
            and c.node_id not in exclude
        ]
        if len(candidates) < self.min_relays:
            log.warning("not enough relays: %d < %d",
                        len(candidates), self.min_relays)
            return None
        relays = random.sample(candidates, self.min_relays)

        e2e_init, e2e_priv = initiator_start(self.identity, destination_id)
        tunnel_id = os.urandom(16)
        info = TunnelInfo(
            tunnel_id=tunnel_id,
            initiator_id=self.identity.node_id,
            destination_id=destination_id,
            relays=relays,
        )
        self.tunnels[tunnel_id] = info

        payload = {
            "tunnel_id": tunnel_id,
            "route": [c.to_dict() for c in relays],
            "destination": dest_contact.to_dict(),
            "e2e_init": {
                "pubkey": e2e_init.pubkey,
                "nonce": e2e_init.nonce,
                "signature": e2e_init.signature,
                "ed25519_pub": e2e_init.ed25519_pub,
            },
            "initiator_id": self.identity.node_id,
            "initiator_addr": {
                "node_id": self.identity.node_id,
                "host": self.local_host,
                "port": self.local_port,
            },
            "max_hops": self.max_hops,
        }

        try:
            resp = await asyncio.wait_for(
                self._rpc(relays[0], MSG_TUNNEL_BUILD, payload),
                timeout=self.build_timeout,
            )
        except (asyncio.TimeoutError, Exception) as e:
            info.state = TunnelState.DEAD
            log.warning("build failed: %s", e)
            return None

        if not resp.get("ok"):
            info.state = TunnelState.DEAD
            return None

        rd = resp["e2e_resp"]
        e2e_resp = E2EResp(
            pubkey=rd["pubkey"], nonce=rd["nonce"],
            signature=rd["signature"], ed25519_pub=rd["ed25519_pub"],
        )
        try:
            session = initiator_finish(self.identity.node_id, destination_id,
                                       e2e_init, e2e_resp, e2e_priv)
        except ValueError as e:
            info.state = TunnelState.DEAD
            log.warning("e2e handshake failed: %s", e)
            return None

        info.e2e = session
        info.state = TunnelState.ACTIVE
        info.route_log = [c.node_id for c in relays] + [destination_id]
        self.tunnel_logs.append({
            "tunnel_id": tunnel_id.hex(),
            "route": [nid.hex() for nid in info.route_log],
            "build_time": time.time() - info.created_at,
        })
        return info

    async def send(self, tunnel_id: bytes, payload: bytes) -> bool:
        info = self.tunnels.get(tunnel_id)
        if info is None or info.state != TunnelState.ACTIVE:
            return False
        ciphertext = info.e2e.encrypt(payload)
        info.message_counter += 1
        try:
            resp = await asyncio.wait_for(
                self._rpc(info.relays[0], MSG_TUNNEL_DATA, {
                    "tunnel_id": tunnel_id,
                    "payload": ciphertext,
                }),
                timeout=self.build_timeout,
            )
            if resp.get("acked"):
                info.acks_received += 1
                return True
            info.failures += 1
            info.state = TunnelState.DEGRADED
        except (asyncio.TimeoutError, Exception) as e:
            info.failures += 1
            info.state = TunnelState.DEGRADED
            log.warning("send failed: %s", e)
        return False

    async def close(self, tunnel_id: bytes) -> None:
        info = self.tunnels.get(tunnel_id)
        if info is None:
            return
        info.state = TunnelState.CLOSING
        try:
            await asyncio.wait_for(
                self._rpc(info.relays[0], MSG_TUNNEL_CLOSE,
                          {"tunnel_id": tunnel_id}),
                timeout=2.0,
            )
        except Exception:
            pass
        info.state = TunnelState.DEAD

    async def rebuild(self, tunnel_id: bytes) -> TunnelInfo | None:
        old = self.tunnels.get(tunnel_id)
        if old is None:
            return None
        old.state = TunnelState.DEAD
        excluded = {c.node_id for c in old.relays}
        for _ in range(3):
            info = await self.build(old.destination_id, exclude=excluded)
            if info is not None:
                return info
        return None