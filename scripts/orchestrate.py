from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import load_config
from src.contact import Contact
from src.identity import Identity, load_or_create_identity
from src.node import Node
from src.protocol import MsgType
from src.record import build_record
from src.storage import record_key
from src.tls import establish_client

HOST = "127.0.0.1"
PORT_BASE = 18001
N_NODES = 12


class Orchestrator:
    def __init__(self, results_dir: Path):
        self.results_dir = results_dir
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.metrics: list[dict] = []
        self.node: Node | None = None
        self.node_ids: dict[int, bytes] = {}
        self.node_id_to_idx: dict[bytes, int] = {}

    async def setup(self):
        cfg = load_config()
        cfg["node"]["host"] = HOST
        cfg["node"]["port"] = 0
        cfg["node"]["k_bucket_size"] = 10
        cfg["network"]["rpc_timeout"] = 30.0
        orch_state = ROOT / "docker" / "nodes" / "orchestrator"
        ca_dir = ROOT / "docker" / "ca"
        identity = load_or_create_identity(orch_state)
        self.node = Node(identity, cfg, orch_state, ca_dir)

        # Патч: любой contact из внутренней Docker-сети → (127.0.0.1, хост-порт).
        # Оркестратор живёт на хосте, не в bridge-сети.
        original_send = self.node._send_rpc

        async def send_patched(contact, msg_type, payload, timeout=None):
            idx = self.node_id_to_idx.get(contact.node_id)
            if idx is not None:
                contact = Contact(contact.node_id, HOST, PORT_BASE + idx - 1)
            return await original_send(contact, msg_type, payload, timeout)

        self.node._send_rpc = send_patched
        self.node.dht._rpc = send_patched
        self.node.tunnel_mgr._rpc = send_patched

        for i in range(1, N_NODES + 1):
            try:
                reader, writer = await asyncio.open_connection(
                    HOST, PORT_BASE + i - 1,
                    ssl=self.node.client_ctx, server_hostname=None,
                )
                try:
                    session = await establish_client(
                        reader, writer, identity, expected_peer_node_id=None,
                    )
                    pid = session.peer_node_id
                    self.node_ids[i] = pid
                    self.node_id_to_idx[pid] = i
                    await self.node.routing.add(
                        Contact(pid, HOST, PORT_BASE + i - 1)
                    )
                finally:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass
            except Exception as e:
                print(f"[orchestrate] node{i} unreachable: {e}")
        print(f"[orchestrate] discovered {len(self.node_ids)}/{N_NODES} nodes")

    def contact(self, idx: int) -> Contact:
        return Contact(self.node_ids[idx], HOST, PORT_BASE + idx - 1)

    async def stats(self, idx: int) -> dict:
        return await self.node._send_rpc(self.contact(idx), 200, {}, timeout=30)

    async def debug_lookup(self, idx: int, target: bytes) -> dict:
        return await self.node._send_rpc(
            self.contact(idx), 202, {"target": target}, timeout=60,
        )

    def record(self, **kw):
        kw["ts"] = time.time()
        self.metrics.append(kw)

    def dump(self, extra: dict):
        with open(self.results_dir / "metrics.jsonl", "w", encoding="utf-8") as f:
            for row in self.metrics:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        with open(self.results_dir / "config.json", "w", encoding="utf-8") as f:
            json.dump({
                "N": N_NODES,
                "node_ids": {i: self.node_ids[i].hex() for i in self.node_ids},
                "orchestrator_id": self.node.identity.node_id.hex(),
                **extra,
            }, f, indent=2, ensure_ascii=False)
        print(f"[orchestrate] results saved to {self.results_dir}")

    # ---------- сценарий 1: холодная сходимость ----------

    async def scenario_cold_start(self):
        print("[orchestrate] scenario 1: cold start")
        prev_sizes = None
        t_start = time.time()
        first_lookup_ms = None
        for round_i in range(30):
            sizes, ok = [], 0
            for i in range(1, N_NODES + 1):
                try:
                    s = await self.stats(i)
                    sizes.append(s["routing_size"])
                    ok += 1
                except Exception:
                    sizes.append(-1)
            avg = sum(s for s in sizes if s >= 0) / max(1, ok)
            enough = ok == N_NODES and avg >= 3.0
            stable = False
            if prev_sizes is not None and enough:
                deltas = [abs(a - b) for a, b in zip(sizes, prev_sizes)
                          if a >= 0 and b >= 0]
                stable = all(d <= max(1, int(0.1 * max(b, 1)))
                             for d, b in zip(deltas, prev_sizes))

            # На первом же "enough" раунде делаем пробный lookup и фиксируем время
            if enough and first_lookup_ms is None:
                target = os.urandom(32)
                try:
                    lk = await self.debug_lookup(2, target)
                    first_lookup_ms = (time.time() - t_start) * 1000
                    self.record(scenario="cold_start",
                                step="first_lookup_ok",
                                time_since_start_ms=first_lookup_ms,
                                rpc_count=lk["rpc_count"],
                                iterations=lk["iteration_count"])
                    print(f"[cold_start] first lookup at "
                          f"{first_lookup_ms:.1f}ms "
                          f"(rpc={lk['rpc_count']})")
                except Exception as e:
                    print(f"[cold_start] first lookup failed: {e}")

            self.record(scenario="cold_start", round=round_i, nodes_ok=ok,
                        avg_routing=avg, sizes_json=json.dumps(sizes))
            print(f"[cold_start] round {round_i}: ok={ok}/{N_NODES} "
                  f"avg={avg:.2f} sizes={sizes}")
            if enough and stable and round_i >= 1:
                print(f"[cold_start] converged at round {round_i}")
                return
            prev_sizes = sizes
            await asyncio.sleep(2.0)

    # ---------- сценарий 2: 30 lookup ----------

    async def scenario_lookup(self, n_queries: int = 30):
        print(f"[orchestrate] scenario 2: {n_queries} lookups")
        for trial in range(n_queries):
            init_idx = (trial % N_NODES) + 1
            target = os.urandom(32)
            start = time.time()
            try:
                log = await self.debug_lookup(init_idx, target)
                dur = (time.time() - start) * 1000
                self.record(scenario="lookup", trial=trial, initiator=init_idx,
                            rpc_count=log["rpc_count"],
                            iterations=log["iteration_count"],
                            timeouts=log["timeouts"], errors=log["errors"],
                            success=log["success"], duration_ms=dur)
            except Exception as e:
                self.record(scenario="lookup", trial=trial,
                            initiator=init_idx, error=str(e))

    # ---------- сценарии 3+4: store/find + отказ хранителя ----------

    async def scenario_store_find(self):
        print("[orchestrate] scenario 3+4: store/find, holder failure")
        rec_identity = Identity.generate()
        rec = build_record(rec_identity, ["10.0.0.1:8001"], sequence_number=1)
        key = record_key(rec_identity.node_id)

        acks = await self.node.dht.store_record(rec)
        print(f"[store_find] acks={acks}")

        held_by = []
        for i in range(1, N_NODES + 1):
            try:
                resp = await self.node._send_rpc(
                    self.contact(i), MsgType.FIND_VALUE_REQUEST, {"key": key},
                )
                if "record" in resp:
                    held_by.append(i)
            except Exception:
                pass
        print(f"[store_find] holders: {held_by}")
        self.record(scenario="store_find", step="store", acks=acks,
                    holders=json.dumps(held_by))

        if not held_by:
            return
        candidates_for_victim = [i for i in held_by if i != 5]
        victim = candidates_for_victim[0] if candidates_for_victim else held_by[0]
        subprocess.run(["docker", "stop", f"NodeP2P{victim}"],
                       check=False, capture_output=True)
        await asyncio.sleep(2.0)
        found_at = None
        for i in range(1, N_NODES + 1):
            if i == victim:
                continue
            try:
                resp = await self.node._send_rpc(
                    self.contact(i), MsgType.FIND_VALUE_REQUEST, {"key": key},
                )
                if "record" in resp:
                    found_at = i
                    break
            except Exception:
                pass
        print(f"[store_find] after stopping node{victim}: found_at={found_at}")
        self.record(scenario="store_find", step="after_fail",
                    victim=victim, found_at=found_at)
        # поднять узел обратно, чтобы не сломать следующие сценарии
        subprocess.run(["docker", "start", f"NodeP2P{victim}"],
                       check=False, capture_output=True)
        await asyncio.sleep(15.0)

    # ---------- сценарий 6: туннель ----------

    async def scenario_tunnel(self):
        import msgpack
        print("[orchestrate] scenario 6: tunnel build + send (from node2)")
        initiator_idx = 2
        dest_idx = 5
        dest_id = self.node_ids[dest_idx]

        # Pre-check: убеждаемся, что initiator видит destination в routing
        try:
            stats = await self.stats(initiator_idx)
            visible = dest_id.hex() in stats.get("routing_node_ids", [])
            if not visible:
                print(f"[tunnel] destination not in node{initiator_idx} routing, "
                      f"forcing find_node")
                await self.debug_lookup(initiator_idx, dest_id)
                await asyncio.sleep(1.0)
        except Exception as e:
            print(f"[tunnel] pre-check failed: {e}")

        # ---- Build ----
        resp = None
        try:
            resp = await self.node._send_rpc(
                self.contact(initiator_idx),
                204, {"destination_id": dest_id}, timeout=60,
            )
        except Exception as e:
            print(f"[tunnel] build request failed: {e}")
            self.record(scenario="tunnel", step="build",
                        success=False, error=str(e))
            return

        if not resp or not resp.get("ok"):
            err = (resp or {}).get("error", "unknown")
            print(f"[tunnel] build failed: {err}")
            self.record(scenario="tunnel", step="build",
                        success=False, error=err)
            return

        tunnel_id = resp["tunnel_id"]
        relays = resp["relays"]
        build_ms = resp["build_ms"]
        print(f"[tunnel] build ok: id={tunnel_id.hex()[:8]} "
              f"relays={len(relays)} build_ms={build_ms:.1f}")
        self.record(scenario="tunnel", step="build", success=True,
                    relays=len(relays), duration_ms=build_ms,
                    relay_ids=json.dumps(relays))

        # ---- Send: оборачиваем в APP_MESSAGE, иначе ApplicationService отклонит ----
        message_id = os.urandom(16)
        body = msgpack.packb(
            {"_type": "APP_MESSAGE",
             "message_id": message_id,
             "text": b"hello tunnel test"},
            use_bin_type=True,
        )

        resp = None
        try:
            resp = await self.node._send_rpc(
                self.contact(initiator_idx),
                206, {"tunnel_id": tunnel_id, "data": body},
                timeout=30,
            )
        except Exception as e:
            print(f"[tunnel] send request failed: {e}")
            self.record(scenario="tunnel", step="send",
                        acked=False, error=str(e))
            return

        acked = (resp or {}).get("ok", False)
        send_ms = (resp or {}).get("send_ms", 0)
        print(f"[tunnel] send ok: acked={acked} send_ms={send_ms:.1f}")
        self.record(scenario="tunnel", step="send", acked=acked,
                    duration_ms=send_ms)

        # Даём destination время обработать асинхронно
        await asyncio.sleep(0.5)

        # ---- Verify ----
        try:
            stats = await self.stats(dest_idx)
            received = stats.get("app_received", [])
            match = [r for r in received
                     if r.get("text") in (b"hello tunnel test",
                                          "hello tunnel test")]
            print(f"[tunnel] destination received: {len(received)} total, "
                  f"{len(match)} match")
            self.record(scenario="tunnel", step="verify",
                        total_received=len(received), matched=len(match))
        except Exception as e:
            print(f"[tunnel] verify failed: {e}")

        # ---- Cleanup ----
        try:
            await self.node._send_rpc(
                self.contact(initiator_idx),
                208, {"tunnel_id": tunnel_id}, timeout=10,
            )
        except Exception:
            pass

async def amain(args):
    ts = time.strftime("%Y%m%d-%H%M%S")
    results_dir = ROOT / "docker" / "results" / ts
    orch = Orchestrator(results_dir)
    await orch.setup()

    if args.scenario in ("all", "cold_start"):
        await orch.scenario_cold_start()
    if args.scenario in ("all", "lookup"):
        await orch.scenario_lookup(n_queries=30)
    if args.scenario in ("all", "store_find"):
        await orch.scenario_store_find()
    if args.scenario in ("all", "tunnel"):
        await orch.scenario_tunnel()

    # Топология: явный --topology > env TOPOLOGY > чтение из docker/.env > unknown
    topology = args.topology
    if topology is None:
        topology = os.environ.get("TOPOLOGY")
    if topology is None:
        topology = _topology_from_dotenv(ROOT / "docker" / ".env")
    topology = topology or "unknown"

    orch.dump({"scenario": args.scenario, "topology": topology})


def _topology_from_dotenv(env_path: Path) -> str | None:
    if not env_path.exists():
        return None
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("#") and "topology=" in line:
                # формат: "# generated by prepare_docker.py, topology=star, n=12"
                part = line.split("topology=", 1)[1].split(",")[0].strip()
                return part or None
    except Exception:
        return None
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="all",
                    choices=["all", "cold_start", "lookup",
                             "store_find", "tunnel"])
    ap.add_argument("--topology", default=None,
                    help="star/ring/multi-seed/tree; по умолчанию читается из docker/.env")
    args = ap.parse_args()
    asyncio.run(amain(args))


if __name__ == "__main__":
    main()