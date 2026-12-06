## Запуск одиночного узла без Docker

Для отладки на одной машине, без контейнеров:


# Первый терминал — CA и узел A
```powershell
python scripts\prepare_docker.py --n 2 --topology star
$env:BOOTSTRAP_PEERS = ""
docker compose down
python -m src.main --state-dir docker\nodes\node1 --ca-dir docker\ca --port 8001
```

# Второй терминал:

```powershell
$env:BOOTSTRAP_PEERS = "127.0.0.1:8001"
python -m src.main --state-dir docker\nodes\node2 --ca-dir docker\ca --port 8002
```

# Ожидаемое в логах:

```text
bootstrapped to 127.0.0.1:8001 (<node1_id>)
bootstrap refresh round 2: routing_size=N
```

# Логи контейнеров

```powershell
docker compose logs node2 --tail 40     # последние 40 строк
docker compose logs -f node2            # потоком
docker compose logs | Select-String "bootstrapped"
docker compose logs | Select-String "routing.add incoming"
```

# Остановка и перезапуск

```powershell
docker compose stop node5      # мягкий стоп одного узла
docker compose start node5     # поднять обратно
docker compose restart node5
docker compose down            # остановить всё
```

# Полный сброс окружения

```powershell
docker compose down
python scripts\prepare_docker.py --n 12 --topology star --clean
docker compose --env-file docker\.env up -d --build
```

# Просмотр метрик прошлых прогонов

```powershell
dir docker\results
type docker\results\<ts>\analysis\summary.txt
type docker\results\<ts>\metrics.jsonl
```

# Построение графиков для любого прогона

```powershell
python scripts\analyze.py --results docker\results\<ts>
start docker\results\<ts>\analysis\lookup_durations.png
```



# Проверка на чистой среде (раздел 23 ТЗ)

# 1. Удалите локальные артефакты
```powershell
docker compose down
Remove-Item -Recurse -Force docker\ca, docker\nodes, docker\results, docker\.env -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force .venv -ErrorAction SilentlyContinue
```
# 2. Свежий клон
```powershell
cd C:\dev
Rename-Item NodeP2P NodeP2P_old
git clone https://github.com/janefrosty/NodeP2P.git
cd NodeP2P
```

# 3. Точно как в README
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -v
python scripts\prepare_docker.py --n 12 --topology star
docker compose --env-file docker\.env up -d --build
Start-Sleep -Seconds 20
python scripts\orchestrate.py --scenario all --topology star
```