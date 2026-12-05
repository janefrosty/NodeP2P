import asyncio
import socket
import pytest
from src.node import Node

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p

@pytest.mark.asyncio
async def test_ping_between_two_nodes():
    p1, p2 = free_port(), free_port()
    a, b = Node("127.0.0.1", p1), Node("127.0.0.1", p2)
    await a.start(); await b.start()
    try:
        assert await a.ping("127.0.0.1", p2) is True
    finally:
        await a.stop(); await b.stop()