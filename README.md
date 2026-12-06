# NodeP2P — защищённая оверлейная P2P-сеть

Курсовая работа: «Защищённая оверлейная сеть передачи данных на основе
пиринговых протоколов». Упрощённый уровень.

Реализовано:
- Kademlia DHT (XOR-метрика, k-bucket, итеративный lookup с `ALPHA=3`,
  `STORE`/`FIND_VALUE`, репликация `R=3`, refresh/republish).
- Идентичность Ed25519, `NodeID = SHA-256(pubkey)`, подписанные `NodeRecord`.
- TLS 1.3 mTLS, привязка SAN к `NodeID`, hello-handshake на Ed25519.
- Многопереходный туннель через ≥2 ретранслятора, E2E-канал
  (X25519 + HKDF-SHA-256 + AES-256-GCM), восстановление после отказа.
- Прикладные сообщения с `message_id` и дедупликацией.
- Docker Compose на 12 узлов, две bootstrap-схемы (`star` и `ring`).
- Оркестратор сценариев, анализ и графики, проверка pcap на отсутствие
  открытого текста.

## Требования

- Windows 11 (проверено), Linux/macOS — по аналогии.
- Python 3.13.
- Docker Desktop (Windows) или Docker Engine + Compose v2.
- ~2 ГБ свободной памяти для 12 контейнеров.

## Быстрый старт (одна последовательность)

```powershell
git clone https://github.com/janefrosty/NodeP2P.git
cd NodeP2P
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 1. Модульные и интеграционные тесты (65 штук, ~1 секунда)
pytest -v

# 2. Подготовка CA, identity и TLS-сертификатов для 12 узлов
python scripts\prepare_docker.py --n 12 --topology star

# 3. Запуск сети из 12 контейнеров
docker compose --env-file docker\.env up -d --build
Start-Sleep -Seconds 20

# 4. Прогон всех сценариев из раздела 15.1 ТЗ
python scripts\orchestrate.py --scenario all --topology star

# 5. Анализ и графики
python scripts\analyze.py --results docker\results\<latest>

# 6. Проверка pcap на отсутствие открытого текста
python scripts\capture_and_verify_pcap.py
```

## Либо одной командой
```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_experiment.ps1 -Topology star
```

## Cтруктура
```text
src/                    # исходный код узла
  protocol.py           # кадрирование (24-байтный заголовок, msgpack)
  identity.py           # Ed25519 + NodeID
  record.py             # подписанные записи
  distance.py routing.py dht.py storage.py
  ca.py tls.py replay.py
  e2e.py tunnel.py tunnel_relay.py tunnel_destination.py
  app.py node.py main.py
tests/                  # 65 тестов
scripts/
  prepare_docker.py
  orchestrate.py
  analyze.py
  capture_and_verify_pcap.py
  run_experiment.ps1
config/default.yaml
Dockerfile
docker-compose.yml
docker/                 # создаётся prepare_docker.py (в .gitignore)
  ca/                   # ca.crt + ca.key (ключ только на хосте)
  nodes/node1..12/      # identity.key, tls.crt, tls.key
  nodes/orchestrator/
  .env                  # BOOTSTRAP_NODE1..12
  results/<ts>/         # metrics.jsonl, config.json, analysis/, relay.pcap
```

## Параметры
Все параметры в `config/default.yaml` и `docker/.env`:

`NODE_ID_BITS=256`, `K_BUCKET_SIZE=3`, `ALPHA=3`, `REPLICATION_FACTOR=3`

`ttl_seconds=180`, `refresh_interval=60`, `republish_interval=90`

`MAX_FRAME_PAYLOAD=65536`, `max_hops=5`, `min_relays=2`


## Сценарии и метрики
`scripts/orchestrate.py --scenario all` выполняет:

`cold_start` — сходимость DHT, время до первого lookup.

`lookup` — 30 запросов FIND_NODE к цели, отсутствующей у инициатора.

`store_find` — STORE на 3 реплики, отказ хранителя, повторный FIND_VALUE.

`tunnel` — построение туннеля через 2 ретранслятора, отправка
`APP_MESSAGE`, проверка доставки.

Результаты в `docker/results/<ts>/`:

`config.json` — N, топология, NodeID, orchestrator_id

`metrics.jsonl` — сырые метрики (min/median/mean, RPC, итерации, длительности)

`analysis/summary.txt`, `analysis/summary.json`

`analysis/*.png` — графики

`relay.pcap` + `pcap_check.json` (при запуске capture_and_verify_pcap.py)

# Сравнение топологий
```powershell
python scripts\prepare_docker.py --n 12 --topology ring
docker compose down
docker compose --env-file docker\.env up -d
Start-Sleep -Seconds 20
python scripts\orchestrate.py --scenario all --topology ring

python scripts\analyze.py --results docker\results\<star_ts> `
                          --compare docker\results\<ring_ts>
```

Результат: `docker/results/<star_ts>/analysis/comparison_star_vs_ring.png`.

# Проверка конфиденциальности (pcap)
```powershell
python scripts\capture_and_verify_pcap.py
```
Запускает tcpdump на NodeP2P3, прогоняет scenario_tunnel, копирует
pcap и ищет b"hello tunnel test". Ожидается PASS.

## Ограничения
Не доказывается анонимность относительно глобального наблюдателя.

Не рассматривается устойчивость к неограниченной Sybil-атаке.

Размеры и временные характеристики пакетов не скрываются.

Упрощённый уровень; файлы, пул туннелей и tc/netem — расширения
(раздел 21 ТЗ).
