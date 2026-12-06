import pytest

from src.app import ApplicationService
from src.identity import Identity


class FakeTunnelMgr:
    def __init__(self, fail_build=False, fail_send=False):
        self.fail_build = fail_build
        self.fail_send = fail_send
        self.deliveries: list = []
        self.destination_app: ApplicationService | None = None
        self._tunnel_counter = 0

    async def build(self, dest_id):
        if self.fail_build:
            return None

        class Info:
            pass
        info = Info()
        info.tunnel_id = b"\x00" * 16
        info.route_log = [dest_id]
        return info

    async def send(self, tunnel_id, payload):
        if self.fail_send:
            return False
        if self.destination_app is not None:
            return await self.destination_app.on_incoming(payload, tunnel_id)
        return True


@pytest.mark.asyncio
async def test_send_delivers_and_acks():
    a = Identity.generate()
    b = Identity.generate()

    mgr_a = FakeTunnelMgr()
    mgr_b = FakeTunnelMgr()
    app_a = ApplicationService(a, mgr_a)
    app_b = ApplicationService(b, mgr_b)
    mgr_a.destination_app = app_b

    rec = await app_a.send_message(b.node_id, b"hello app")
    assert rec["acked"] is True
    assert len(app_b.received) == 1
    assert app_b.received[0]["text"] == b"hello app"


@pytest.mark.asyncio
async def test_send_fails_when_build_fails():
    a = Identity.generate()
    b = Identity.generate()
    mgr = FakeTunnelMgr(fail_build=True)
    app = ApplicationService(a, mgr)
    rec = await app.send_message(b.node_id, b"hi")
    assert rec["acked"] is False
    assert "build" in rec["error"]


@pytest.mark.asyncio
async def test_duplicate_rejected_by_app():
    a = Identity.generate()
    b = Identity.generate()
    mgr = FakeTunnelMgr()
    app_b = ApplicationService(b, mgr)

    import msgpack
    mid = b"\x01" * 16
    body = msgpack.packb({"_type": "APP_MESSAGE",
                          "message_id": mid, "text": b"once"}, use_bin_type=True)
    assert await app_b.on_incoming(body, b"\x00" * 16) is True
    assert await app_b.on_incoming(body, b"\x00" * 16) is False
    assert len(app_b.received) == 1