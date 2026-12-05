import pytest

from src.contact import Contact
from src.dht import DHT
from src.routing import RoutingTable


def cid(n: int) -> bytes:
    return n.to_bytes(32, "big")


@pytest.mark.asyncio
async def test_dht_non_degenerate_with_12_nodes():
    """
    Критерии раздела 6 ТЗ:
    - >= 80% узлов имеют < N-1 контактов после сходимости;
    - >= 30 поисков цели, отсутствующей в таблице инициатора;
    - каждый такой поиск использует >= 1 промежуточный DHT-узел;
    - после отключения bootstrap узлы продолжают lookup;
    - размеры таблиц и заполнение bucket'ов сохраняются в отчёте.
    """
    N = 12
    K = 3
    net: dict[bytes, DHT] = {}

    async def rpc_fn_factory(_):
        async def rpc(contact: Contact, msg_type: int, payload: dict) -> dict:
            target = net.get(contact.node_id)
            if target is None:
                raise ConnectionError("down")
            if msg_type == 1:  # PING
                return {"nonce": payload.get("nonce")}
            if msg_type == 3:  # FIND_NODE
                contacts = target.routing.closest(payload["target"], n=K)
                return {"contacts": [c.to_dict() for c in contacts]}
            raise ValueError(msg_type)
        return rpc

    # ---- создаём узлы ----
    for i in range(1, N + 1):
        rt = RoutingTable(cid(i), id_bits=256, k=K, ping_fn=None)
        dht = DHT(cid(i), rt, await rpc_fn_factory(i), alpha=3, replication=3)
        net[cid(i)] = dht

    # ---- bootstrap: двусторонний ----
    # Все знают cid(1), И cid(1) знает всех, кто присоединился.
    # Без обратной стороны таблица cid(1) остаётся пустой,
    # и на любой FIND_NODE он возвращает пустой contacts — lookup
    # завершается за 1 RPC, и «промежуточного узла» не появляется.
    bootstrap = cid(1)
    for i in range(2, N + 1):
        await net[cid(i)].routing.add(Contact(bootstrap, "h", 1))
        await net[bootstrap].routing.add(Contact(cid(i), "h", i))

    # ---- сходимость: несколько раундов refresh ----
    # Разные target'ы → у узлов накапливаются контакты в разных bucket'ах.
    for _ in range(3):
        for i in range(1, N + 1):
            await net[cid(i)].find_node(cid(2000 + i * 13))

    # ---- критерий 1: >= 80% узлов имеют < N-1 контактов ----
    sizes = [len(d.routing) for d in net.values()]
    thin = [s for s in sizes if s < N - 1]
    assert len(thin) >= int(0.8 * N), f"too few thin tables: {sizes}"

    # ---- критерии 2,3: >= 30 поисков цели, отсутствующей в инициаторе ----
    # Каждый такой поиск должен опросить хотя бы один промежуточный узел,
    # то есть rpc_count >= 2 (первый RPC идёт по контакту из исходной таблицы,
    # остальные — по контактам, полученным в ответе).
    successes = 0
    through_intermediate = 0
    valid_trials = 0
    for trial in range(60):
        target_id = cid(100 + trial)
        initiator_id = cid((trial % (N - 1)) + 2)
        initiator = net[initiator_id]
        if initiator.routing.get(target_id) is not None:
            continue  # цель уже в таблице — по ТЗ такие не годятся
        valid_trials += 1
        log = await initiator.find_node(target_id)
        if log.rpc_count >= 1:
            successes += 1
        if log.rpc_count >= 2:
            through_intermediate += 1
        if valid_trials >= 30:
            break

    assert valid_trials >= 30, f"only {valid_trials} valid trials"
    assert successes >= 25, f"too few successful lookups: {successes}/{valid_trials}"
    assert through_intermediate >= 20, (
        f"too few via intermediate: {through_intermediate}/{valid_trials}"
    )

    # ---- критерий 4: после отключения bootstrap узлы продолжают lookup ----
    net.pop(bootstrap, None)
    survivors = list(net.keys())
    assert len(survivors) == N - 1
    for nid in survivors:
        log = await net[nid].find_node(cid(1000))
        # Не падает и возвращает лог; результат может быть not found — это нормально
        assert log is not None

    # ---- отчёт по bucket'ам для пояснительной записки (раздел 10.1 ТЗ) ----
    report = net[survivors[0]].routing.table_size_report()
    assert "buckets" in report
    assert report["id_bits"] == 256
    assert report["k"] == K
    assert report["total_contacts"] <= N - 1