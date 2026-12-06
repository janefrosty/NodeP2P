from __future__ import annotations

import os

import asyncio
import logging
import time
from pathlib import Path

from .app import ApplicationService
from .contact import Contact
from .dht import DHT
from .identity import Identity
from .protocol import MsgType
from .record import NodeRecord
from .routing import RoutingTable
from .tls import (
    make_server_context, make_client_context,
    establish_client, establish_server,
)
from .tunnel import TunnelManager
from .tunnel_destination import TunnelDestination
from .tunnel_relay import TunnelRelay

log = logging.getLogger("node")


class Node:
    def __init__(self, identity: Identity, config: dict,
                 state_dir: str | Path, ca_dir: str | Path):
        self.identity = identity
        self.cfg = config
        self.state_dir = Path(state_dir)
        self.ca_dir = Path(ca_dir)
        self.host = config["node"].get("host", "0.0.0.0")
        self.port = config["node"]["port"]

        self.debug_peer_ips = set(
            config["node"].get("debug_peer_ips", ["127.0.0.1", "::1"])
        )

        env_ips = os.environ.get("DEBUG_PEER_IPS", "").strip()
        if env_ips:
            self.debug_peer_ips |= {s.strip() for s in env_ips.split(",") if s.strip()}

        tls_cert = self.state_dir / "tls.crt"
        tls_key = self.state_dir / "tls.key"
        ca_crt = self.ca_dir / "ca.crt"
        if not tls_cert.exists() or not ca_crt.exists():
            raise RuntimeError(
                f"missing TLS materials: cert={tls_cert.exists()} ca={ca_crt.exists()}"
            )

        self.server_ctx = make_server_context(tls_cert, tls_key, ca_crt)
        self.client_ctx = make_client_context(tls_cert, tls_key, ca_crt)

        k = config["node"]["k_bucket_size"]
        self.routing = RoutingTable(identity.node_id, id_bits=256, k=k)
        self.dht = DHT(
            identity.node_id, self.routing, self._dht_rpc,
            alpha=config["node"]["alpha"],
            replication=config["node"]["replication_factor"],
            ttl=config["node"]["ttl_seconds"],
        )

        self.tunnel_mgr = TunnelManager(
            identity, self.dht, self._tunnel_rpc,
            local_host=self.host, local_port=self.port,
            min_relays=2,
        )
        self.tunnel_relay = TunnelRelay(identity, self._tunnel_rpc,
                                        self.host, self.port)
        self.destination = TunnelDestination(identity, self._on_incoming)
        self.app = ApplicationService(identity, self.tunnel_mgr)

        self.server: asyncio.Server | None = None
        self._bg_tasks: list[asyncio.Task] = []

    # ---------- RPC ----------

    async def _dht_rpc(self, contact, msg_type, payload):
        return await self._send_rpc(contact, msg_type, payload)

    async def _tunnel_rpc(self, contact, msg_type, payload):
        return await self._send_rpc(contact, msg_type, payload)

    async def _send_rpc(self, contact, msg_type, payload, timeout=None) -> dict:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    contact.host, contact.port,
                    ssl=self.client_ctx, server_hostname=None,
                ),
                timeout=self.cfg["network"]["connect_timeout"],
            )
        except Exception as e:
            log.warning("connect %s failed: %s", contact.address, e)
            raise
        try:
            try:
                session = await establish_client(
                    reader, writer, self.identity,
                    expected_peer_node_id=contact.node_id,
                )
            except Exception as e:
                log.warning("handshake %s failed: %s", contact.address, e)
                raise
            await session.send(msg_type, payload)
            recv_timeout = timeout or self.cfg["network"]["rpc_timeout"]
            resp_type, _rid, resp_payload = await asyncio.wait_for(
                session.recv(), timeout=recv_timeout,
            )
            if resp_type == MsgType.ERROR:
                raise RuntimeError(resp_payload.get("error", "rpc error"))
            return resp_payload
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    # ---------- incoming ----------

    async def _on_incoming(self, plaintext: bytes, tunnel_id: bytes):
        return await self.app.on_incoming(plaintext, tunnel_id)

    async def _handle_connection(self, reader, writer):
        try:
            session = await establish_server(reader, writer, self.identity)
        except Exception as e:
            log.warning("handshake failed: %s", e)
            try:
                writer.close()
            except Exception:
                pass
            return

        try:
            peer = writer.get_extra_info("peername")
            if peer and len(peer) >= 2 and peer[0] not in self.debug_peer_ips:
                await self.routing.add(
                    Contact(session.peer_node_id, peer[0], self.port)
                )
                log.info("routing.add incoming %s (%s)",
                         session.peer_node_id.hex()[:16], peer[0])
            else:
                log.debug("skip routing.add for debug peer %s", peer[0] if peer else "?")
        except Exception as e:
            log.debug("routing.add incoming failed: %s", e)

        try:
            while True:
                msg_type, _rid, payload = await session.recv()
                response = await self._dispatch(msg_type, payload)
                if response is not None:
                    await session.send(response["type"], response["payload"])
        except Exception as e:
            log.debug("connection closed: %s", e)
        finally:
            await session.close()

    async def _dispatch(self, msg_type: int, payload: dict):
        if msg_type == MsgType.PING:
            return {"type": MsgType.PONG, "payload": {"nonce": payload.get("nonce")}}

        if msg_type == MsgType.FIND_NODE_REQUEST:
            k = self.cfg["node"]["k_bucket_size"]
            contacts = self.routing.closest(payload["target"], n=k)
            return {"type": MsgType.FIND_NODE_RESPONSE,
                    "payload": {"contacts": [c.to_dict() for c in contacts]}}

        if msg_type == MsgType.STORE_REQUEST:
            try:
                rec = NodeRecord.from_bytes(payload["record"])
                ok = self.dht.store.put(payload["key"], rec)
            except Exception as e:
                return {"type": MsgType.STORE_RESPONSE,
                        "payload": {"ok": False, "error": str(e)}}
            return {"type": MsgType.STORE_RESPONSE, "payload": {"ok": bool(ok)}}

        if msg_type == MsgType.FIND_VALUE_REQUEST:
            rec = self.dht.store.get(payload["key"])
            if rec is not None:
                return {"type": MsgType.FIND_VALUE_RESPONSE,
                        "payload": {"record": rec.to_bytes()}}
            k = self.cfg["node"]["k_bucket_size"]
            contacts = self.routing.closest(payload["key"], n=k)
            return {"type": MsgType.FIND_VALUE_RESPONSE,
                    "payload": {"contacts": [c.to_dict() for c in contacts]}}

        if msg_type == MsgType.TUNNEL_BUILD:
            if payload.get("destination", {}).get("node_id") == self.identity.node_id:
                result = await self.destination.handle_build(payload)
            else:
                result = await self.tunnel_relay.handle_build(payload)
            rt = MsgType.TUNNEL_BUILD_OK if result.get("ok") else MsgType.TUNNEL_BUILD_FAIL
            return {"type": rt, "payload": result}

        if msg_type == MsgType.TUNNEL_DATA:
            if payload["tunnel_id"] in self.destination.sessions:
                result = await self.destination.handle_data(payload)
            else:
                result = await self.tunnel_relay.handle_data(payload)
            return {"type": MsgType.TUNNEL_ACK, "payload": result}

        if msg_type == MsgType.TUNNEL_CLOSE:
            if payload["tunnel_id"] in self.destination.sessions:
                result = await self.destination.handle_close(payload)
            else:
                result = await self.tunnel_relay.handle_close(payload)
            return {"type": MsgType.TUNNEL_ACK, "payload": result}

        # ---------- debug endpoints для оркестратора (раздел 15.1 ТЗ) ----------

        if msg_type == 200:  # DEBUG_STATS
            return {"type": 201, "payload": {
                "node_id": self.identity.node_id.hex(),
                "routing_size": len(self.routing),
                "routing_node_ids": [c.node_id.hex()
                                     for c in self.routing.all_contacts()],
                "routing_buckets": self.routing.table_size_report()["buckets"],
                "app_received": list(self.app.received),
                "tunnels": [
                    {"id": t.tunnel_id.hex(), "state": t.state.value,
                     "relays": [c.node_id.hex() for c in t.relays]}
                    for t in self.tunnel_mgr.tunnels.values()
                ],
                "relays_active": len(self.tunnel_relay.relays),
                "dest_sessions": len(self.destination.sessions),
            }}

        if msg_type == 202:  # DEBUG_LOOKUP
            target = payload["target"]
            lookup_log = await self.dht.find_node(target)
            return {"type": 203, "payload": lookup_log.to_dict()}

        if msg_type == 204:  # DEBUG_BUILD_TUNNEL
            dest_id = payload["destination_id"]
            t0 = time.time()
            try:
                info = await self.tunnel_mgr.build(dest_id)
            except Exception as e:
                log.warning("debug build_tunnel failed: %s", e)
                return {"type": 205, "payload": {"ok": False, "error": str(e)}}
            dur = (time.time() - t0) * 1000
            if info is None:
                return {"type": 205, "payload": {
                    "ok": False, "error": "build returned None"}}
            return {"type": 205, "payload": {
                "ok": True,
                "tunnel_id": info.tunnel_id,
                "relays": [c.node_id.hex() for c in info.relays],
                "build_ms": dur,
            }}

        if msg_type == 206:  # DEBUG_SEND_TUNNEL
            tunnel_id = payload["tunnel_id"]
            data = payload["data"]
            t0 = time.time()
            try:
                ok = await self.tunnel_mgr.send(tunnel_id, data)
            except Exception as e:
                return {"type": 207, "payload": {"ok": False, "error": str(e)}}
            dur = (time.time() - t0) * 1000
            return {"type": 207, "payload": {"ok": bool(ok), "send_ms": dur}}

        if msg_type == 208:  # DEBUG_CLOSE_TUNNEL
            tunnel_id = payload["tunnel_id"]
            try:
                await self.tunnel_mgr.close(tunnel_id)
                return {"type": 209, "payload": {"ok": True}}
            except Exception as e:
                return {"type": 209, "payload": {"ok": False, "error": str(e)}}

        return {"type": MsgType.ERROR,
                "payload": {"error": f"unknown msg {msg_type}"}}

    # ---------- lifecycle ----------

    async def start(self):
        self.server = await asyncio.start_server(
            self._handle_connection, self.host, self.port, ssl=self.server_ctx,
        )
        self._bg_tasks.append(asyncio.create_task(self._maintenance_loop()))
        log.info("node %s listening on %s:%s",
                 self.identity.node_id.hex()[:16], self.host, self.port)

    async def stop(self):
        for t in self._bg_tasks:
            t.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _maintenance_loop(self):
        await asyncio.sleep(5.0)
        try:
            await self.dht.refresh_all()
        except Exception:
            log.exception("initial refresh failed")
        interval = self.cfg["node"].get("refresh_interval", 60)
        while True:
            await asyncio.sleep(interval)
            try:
                await self.dht.refresh_all()
            except Exception:
                log.exception("refresh failed")

    async def join(self, bootstrap_peers: list[Contact]):
        for peer in bootstrap_peers:
            try:
                await self.routing.add(peer)
                await self.dht.find_node(self.identity.node_id)
            except Exception as e:
                log.warning("bootstrap to %s failed: %s", peer.address, e)

    async def _try_bootstrap_one(self, addr: str) -> bool:
        host, _, port_s = addr.rpartition(":")
        if not host or not port_s.isdigit():
            log.warning("bad bootstrap address: %s", addr)
            return False
        port = int(port_s)
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    host, port, ssl=self.client_ctx, server_hostname=None,
                ),
                timeout=self.cfg["network"]["connect_timeout"],
            )
        except (OSError, asyncio.TimeoutError) as e:
            log.debug("bootstrap connect %s failed: %s", addr, e)
            return False
        try:
            session = await establish_client(
                reader, writer, self.identity, expected_peer_node_id=None,
            )
            peer_id = session.peer_node_id
            if peer_id == self.identity.node_id:
                return False
            await self.routing.add(Contact(peer_id, host, port))
            log.info("bootstrapped to %s (%s)", addr, peer_id.hex()[:16])
            return True
        except Exception as e:
            log.warning("bootstrap handshake %s failed: %s", addr, e)
            return False
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def bootstrap_from_addresses(self, addresses: list[str],
                                       max_wait: float = 30.0) -> None:
        if not addresses:
            return
        remaining = list(addresses)
        deadline = asyncio.get_event_loop().time() + max_wait
        while remaining:
            for addr in list(remaining):
                if await self._try_bootstrap_one(addr):
                    remaining.remove(addr)
            if not remaining:
                break
            if asyncio.get_event_loop().time() > deadline:
                log.warning("bootstrap timed out for: %s", remaining)
                break
            await asyncio.sleep(1.0)
        for round_i in range(3):
            try:
                await self.dht.find_node(self.identity.node_id)
                await self.dht.refresh_all()
            except Exception as e:
                log.warning("bootstrap refresh round %d failed: %s", round_i, e)
            log.info("bootstrap refresh round %d: routing_size=%d",
                     round_i, len(self.routing))
            await asyncio.sleep(0.5)