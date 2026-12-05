import argparse
import asyncio
import logging
import sys

from .config import load_config
from .node import Node

def parse_args():
    p = argparse.ArgumentParser(description="P2P node")
    p.add_argument("--config", default=None)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--ping", default=None, help="host:port to ping and exit")
    return p.parse_args()

async def amain():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = parse_args()
    cfg = load_config(args.config)
    port = args.port or cfg["node"]["port"]
    node = Node(args.host, port)
    await node.start()

    if args.ping:
        host, port_s = args.ping.split(":")
        ok = await node.ping(host, int(port_s))
        print("PONG received" if ok else "ping failed")
        await node.stop()
        return 0 if ok else 1

    try:
        await asyncio.Event().wait()  # работать до Ctrl+C
    finally:
        await node.stop()
    return 0

def main():
    sys.exit(asyncio.run(amain()))

if __name__ == "__main__":
    main()