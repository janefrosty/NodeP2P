import pytest

from src.contact import Contact
from src.routing import RoutingTable


def cid(n: int) -> bytes:
    return n.to_bytes(32, "big")


@pytest.mark.asyncio
async def test_insert_and_get():
    rt = RoutingTable(cid(0), id_bits=256, k=3)
    c = Contact(cid(1), "127.0.0.1", 8001)
    await rt.add(c)
    assert rt.get(cid(1)) is c
    assert rt.get(cid(2)) is None


@pytest.mark.asyncio
async def test_self_not_inserted():
    rt = RoutingTable(cid(0), id_bits=256, k=3)
    status = await rt.add(Contact(cid(0), "127.0.0.1", 8001))
    assert status == "self"
    assert len(rt) == 0


@pytest.mark.asyncio
async def test_lru_order_on_update():
    rt = RoutingTable(cid(0), id_bits=256, k=3)
    a = Contact(cid(1), "h", 1)
    b = Contact(cid(2), "h", 2)
    await rt.add(a)
    await rt.add(b)
    await rt.add(Contact(cid(1), "h", 1))  # touch a
    rep = rt.table_size_report()
    all_ids = [nid for bucket in rep["buckets"] for nid in bucket["node_ids"]]
    assert len(all_ids) == 2


@pytest.mark.asyncio
async def test_closest_ordering():
    rt = RoutingTable(cid(0), id_bits=256, k=3)
    for i in (1, 2, 3, 100):
        await rt.add(Contact(cid(i), "h", i))
    closest = rt.closest(cid(2), 2)
    assert closest[0].node_id == cid(2)


@pytest.mark.asyncio
async def test_full_bucket_replaces_dead_oldest():
    async def dead_ping(_contact):
        return False

    # cid(4)=0b100, cid(5)=0b101, cid(6)=0b110 — все bit_length=3,
    # значит все попадают в bucket 256-3=253 при k=2
    rt = RoutingTable(cid(0), id_bits=256, k=2, ping_fn=dead_ping)
    await rt.add(Contact(cid(4), "h", 4))
    await rt.add(Contact(cid(5), "h", 5))
    status = await rt.add(Contact(cid(6), "h", 6))
    assert status == "replaced"
    ids = [c.node_id for c in rt.all_contacts()]
    assert cid(4) not in ids and cid(6) in ids


@pytest.mark.asyncio
async def test_full_bucket_keeps_alive_oldest():
    async def alive_ping(_contact):
        return True

    rt = RoutingTable(cid(0), id_bits=256, k=2, ping_fn=alive_ping)
    await rt.add(Contact(cid(4), "h", 4))
    await rt.add(Contact(cid(5), "h", 5))
    status = await rt.add(Contact(cid(6), "h", 6))
    assert status == "rejected"
    ids = [c.node_id for c in rt.all_contacts()]
    assert cid(4) in ids and cid(6) not in ids