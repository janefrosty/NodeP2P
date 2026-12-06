import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from .ca import generate_ca, load_ca, issue_node_certificate
from .config import load_config
from .identity import load_or_create_identity
from .node import Node


def parse_args():
    p = argparse.ArgumentParser(description="P2P node")
    p.add_argument("--config", default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--state-dir", default="state")
    p.add_argument("--ca-dir", default="ca")
    p.add_argument(
        "--init-ca", action="store_true",
        help="создать CA, если его нет (только для локального запуска)",
    )
    return p.parse_args()


def _ensure_ca(ca_dir: Path, allow_init: bool) -> None:
    ca_crt = ca_dir / "ca.crt"
    if ca_crt.exists():
        return
    if not allow_init:
        raise SystemExit(
            f"CA cert not found: {ca_crt}\n"
            f"Сначала на хосте: python scripts\\prepare_docker.py --n 12 --topology star"
        )
    logging.info("creating CA in %s", ca_dir)
    generate_ca(ca_dir)


def _ensure_node_tls(state_dir: Path, ca_dir: Path, identity) -> None:
    tls_crt = state_dir / "tls.crt"
    tls_key = state_dir / "tls.key"
    if tls_crt.exists() and tls_key.exists():
        return
    ca_key_path = ca_dir / "ca.key"
    if not ca_key_path.exists():
        raise SystemExit(
            f"TLS cert missing in {state_dir}, and {ca_key_path} not available.\n"
            f"Сгенерируй материалы на хосте:\n"
            f"    python scripts\\prepare_docker.py --n 12 --topology star"
        )
    logging.info("issuing TLS cert for node in %s", state_dir)
    ca_key, ca_cert = load_ca(ca_dir)
    issue_node_certificate(state_dir, identity.node_id, ca_key, ca_cert)


async def amain():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = parse_args()
    cfg = load_config(args.config)

    state_dir = Path(args.state_dir).resolve()
    ca_dir = Path(args.ca_dir).resolve()
    state_dir.mkdir(parents=True, exist_ok=True)

    _ensure_ca(ca_dir, allow_init=args.init_ca)
    identity = load_or_create_identity(state_dir)
    _ensure_node_tls(state_dir, ca_dir, identity)

    if args.port:
        cfg["node"]["port"] = args.port

    node = Node(identity, cfg, state_dir, ca_dir)
    await node.start()
    print(f"node_id = {identity.node_id.hex()}", flush=True)
    print(f"listening = {node.host}:{node.port}", flush=True)
    print(f"state_dir = {state_dir}", flush=True)
    print(f"ca_dir    = {ca_dir}", flush=True)

    bootstrap_env = os.environ.get("BOOTSTRAP_PEERS", "").strip()
    if bootstrap_env:
        addresses = [s.strip() for s in bootstrap_env.split(",") if s.strip()]
        logging.info("bootstrap candidates: %s", addresses)
        await node.bootstrap_from_addresses(addresses)

    try:
        await asyncio.Event().wait()
    finally:
        await node.stop()


def main():
    try:
        sys.exit(asyncio.run(amain()))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()