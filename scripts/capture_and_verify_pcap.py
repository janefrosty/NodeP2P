from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTAINER = "NodeP2P3"          # узел-ретранслятор (можно любой, кроме 2 и 5)
PCAP_REMOTE = "/tmp/relay.pcap"
PLAINTEXT = b"hello tunnel test"


def run(cmd: str, check: bool = True, quiet: bool = True) -> subprocess.CompletedProcess:
    print(f"[*] {cmd}")
    return subprocess.run(
        cmd, shell=True, check=check, capture_output=quiet, text=True,
    )


def main():
    ts = time.strftime("%Y%m%d-%H%M%S")
    results_dir = ROOT / "docker" / "results" / ts
    results_dir.mkdir(parents=True, exist_ok=True)
    pcap_local = results_dir / "relay.pcap"

    # 1. Запускаем tcpdump в фоне внутри контейнера
    print(f"[*] Starting tcpdump in {CONTAINER}...")
    run(f"docker exec -d {CONTAINER} tcpdump -i eth0 -w {PCAP_REMOTE} -U -s 0")
    time.sleep(2)  # даём tcpdump запуститься

    # 2. Прогоняем только tunnel-сценарий
    print("[*] Running tunnel scenario...")
    run("python scripts\\orchestrate.py --scenario tunnel", check=False, quiet=False)

    # 3. Останавливаем tcpdump (SIGINT, чтобы он сбросил буферы на диск)
    print("[*] Stopping tcpdump...")
    run(f"docker exec {CONTAINER} pkill -SIGINT tcpdump", check=False)
    time.sleep(2)

    # 4. Забираем pcap на хост
    print(f"[*] Copying {PCAP_REMOTE} -> {pcap_local}")
    run(f"docker cp {CONTAINER}:{PCAP_REMOTE} {pcap_local}", check=False)

    if not pcap_local.exists():
        print("[!] ERROR: pcap file not found. Проверьте, что контейнер "
              f"{CONTAINER} запущен и tcpdump доступен.")
        sys.exit(1)

    # 5. Проверяем отсутствие открытого текста
    print(f"[*] Pcap size: {pcap_local.stat().st_size} bytes")
    data = pcap_local.read_bytes()

    # Ищем не только точную строку, но и ключевые фрагменты
    if PLAINTEXT in data:
        print(f"[!] FAIL: plaintext {PLAINTEXT!r} found in pcap!")
        sys.exit(1)

    # Дополнительно: ищем просто "hello" и "tunnel" отдельно (на случай фрагментации)
    hello_count = data.count(b"hello")
    tunnel_count = data.count(b"tunnel")
    print(f"[*] substrings: 'hello'={hello_count}, 'tunnel'={tunnel_count}")
    if hello_count > 0 or tunnel_count > 0:
        print("[!] WARNING: fragments of plaintext found in pcap!")
        sys.exit(1)

    print(f"[+] PASS: plaintext NOT found in pcap ({pcap_local.name}).")
    print(f"[+] Результат сохранён в {results_dir}")
    # Сохраним также отчёт
    (results_dir / "pcap_check.json").write_text(
        f'{{"pcap": "{pcap_local.name}", "size_bytes": {pcap_local.stat().st_size}, '
        f'"plaintext_found": false, "substring_hello": 0, "substring_tunnel": 0}}',
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()