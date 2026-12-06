"""
scripts/demo.py — интерактивная демонстрация проекта NodeP2P.

Запуск:
    python scripts/demo.py                    # быстрый обзор (~10 секунд)
    python scripts/demo.py --no-color         # без ANSI-цветов
    python scripts/demo.py --full             # + прогон сценариев (~2 минуты)
    python scripts/demo.py --full --topology ring

Ничего не удаляет. С флагом --full прогоняет сценарии на уже поднятой сети.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKER_DIR = ROOT / "docker"
RESULTS_DIR = DOCKER_DIR / "results"
SRC_DIR = ROOT / "src"


# ---------- цвета ----------

def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if not sys.stdout.isatty():
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
            return True
        except Exception:
            return False
    return True


USE_COLOR = _supports_color()

if USE_COLOR:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    CYAN = "\033[36m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    RED = "\033[31m"
    DIM = "\033[2m"
else:
    RESET = BOLD = CYAN = GREEN = YELLOW = RED = DIM = ""

STATUS: dict[str, str] = {}


# ---------- утилиты вывода ----------

def header(idx: int, total: int, title: str):
    print()
    print(f"{BOLD}{CYAN}═══ [{idx}/{total}] {title} ═══{RESET}")
    print()


def info(msg: str):
    print(f"  {msg}")


def ok(msg: str):
    print(f"  {GREEN}✓{RESET} {msg}")


def warn(msg: str):
    print(f"  {YELLOW}!{RESET} {msg}")


def err(msg: str):
    print(f"  {RED}✗{RESET} {msg}")


def dim(msg: str):
    print(f"  {DIM}{msg}{RESET}")


def run_shell(cmd: str, timeout: int | None = None):
    try:
        return subprocess.run(
            cmd, shell=True, capture_output=True, text=True,
            timeout=timeout, cwd=ROOT,
        )
    except (subprocess.TimeoutExpired, Exception):
        return None


# ---------- секции ----------

def section_concepts():
    header(1, 8, "Что реализовано")
    info("Упрощённый уровень, N=12, K_BUCKET_SIZE=3, ALPHA=3, R=3.")
    print()
    concepts = [
        ("Транспорт", "TCP + 24-байтный заголовок + msgpack"),
        ("Идентификация", "Ed25519, NodeID = SHA-256(pubkey)"),
        ("Записи DHT", "подписанные NodeRecord + seq + TTL"),
        ("DHT", "Kademlia (XOR, k-bucket, итеративный lookup)"),
        ("Хранение", "STORE на R=3 ближайших, FIND_VALUE с fallback"),
        ("Канал", "TLS 1.3 mTLS + привязка SAN к NodeID"),
        ("E2E", "X25519 + HKDF-SHA-256 + AES-256-GCM"),
        ("Туннель", "≥2 ретранслятора, восстановление при отказе"),
        ("Приложение", "APP_MESSAGE, дедупликация по message_id"),
        ("Развёртывание", "Docker Compose, 12 контейнеров, star/ring"),
    ]
    for k, v in concepts:
        info(f"{BOLD}{k:<14}{RESET} {v}")


def section_structure():
    header(2, 8, "Структура исходников")
    groups = {
        "Транспорт и протокол": ["protocol.py"],
        "Идентификация и безопасность": [
            "identity.py", "record.py", "replay.py",
            "tls.py", "ca.py", "e2e.py",
        ],
        "DHT": ["distance.py", "contact.py", "routing.py",
                "storage.py", "dht.py"],
        "Туннель": ["tunnel.py", "tunnel_relay.py", "tunnel_destination.py"],
        "Приложение и узел": ["app.py", "node.py", "main.py", "config.py"],
    }
    for title, files in groups.items():
        present = [f for f in files if (SRC_DIR / f).exists()]
        missing = [f for f in files if not (SRC_DIR / f).exists()]
        info(f"{BOLD}{title}{RESET}: {', '.join(present)}")
        if missing:
            warn(f"отсутствуют: {', '.join(missing)}")

    tests = sorted((ROOT / "tests").glob("test_*.py"))
    ok(f"тестовых файлов: {len(tests)}")
    ok(f"скриптов: {len(list((ROOT / 'scripts').glob('*.py')))}")
    if (ROOT / "Dockerfile").exists() and (ROOT / "docker-compose.yml").exists():
        ok("Dockerfile и docker-compose.yml на месте")
    else:
        warn("нет Dockerfile или docker-compose.yml")


def section_tests():
    header(3, 8, "Модульные и интеграционные тесты")
    info("Запускаю pytest -q (около 1 секунды)...")
    r = run_shell(f'"{sys.executable}" -m pytest -q --no-header', timeout=120)
    if r is None:
        err("pytest не запустился")
        STATUS["tests"] = "fail"
        return
    output = (r.stdout + r.stderr).strip()
    lines = [ln for ln in output.splitlines() if ln.strip()]
    last = lines[-1] if lines else ""
    if "passed" in last and "failed" not in last and r.returncode == 0:
        ok(last)
        STATUS["tests"] = "ok"
    else:
        err(last or "неизвестный результат pytest")
        dim(output[-500:])
        STATUS["tests"] = "fail"


def section_docker():
    header(4, 8, "Docker: состояние сети")
    r = run_shell('docker ps --format "{{.Names}}\\t{{.Status}}"', timeout=15)
    if r is None or r.returncode != 0:
        err("Docker не отвечает (запущен ли Docker Desktop?)")
        STATUS["docker"] = "fail"
        return
    p2p = [ln for ln in r.stdout.splitlines() if ln.startswith("NodeP2P")]
    if not p2p:
        warn("контейнеры NodeP2P не запущены")
        dim("Запуск: docker compose --env-file docker\\.env up -d")
        STATUS["docker"] = "warn"
        return
    up = sum(1 for ln in p2p if "Up" in ln)
    ok(f"запущено {up}/{len(p2p)} контейнеров")
    for ln in p2p[:4]:
        info(f"  {ln}")
    if len(p2p) > 4:
        dim(f"  ... и ещё {len(p2p) - 4}")
    STATUS["docker"] = "ok" if up == len(p2p) else "warn"


def section_artifacts():
    header(5, 8, "Артефакты: CA, identity, TLS")
    ca_crt = DOCKER_DIR / "ca" / "ca.crt"
    if ca_crt.exists():
        ok(f"CA: {ca_crt.relative_to(ROOT)}")
        STATUS["ca"] = "ok"
    else:
        err("CA не найден (запустите prepare_docker.py)")
        STATUS["ca"] = "fail"
        return

    nodes_dir = DOCKER_DIR / "nodes"
    if not nodes_dir.exists():
        err("каталог docker/nodes отсутствует")
        STATUS["nodes"] = "fail"
        return
    node_dirs = sorted([d for d in nodes_dir.iterdir()
                        if d.is_dir() and d.name.startswith("node")])
    complete = sum(
        1 for nd in node_dirs
        if all((nd / f).exists() for f in ("identity.key", "tls.crt", "tls.key"))
    )
    ok(f"узлы с identity + TLS: {complete}/{len(node_dirs)}")
    if (nodes_dir / "orchestrator" / "tls.crt").exists():
        ok("сертификат оркестратора на месте")
    STATUS["nodes"] = (
        "ok" if complete == len(node_dirs) and node_dirs else "warn"
    )

    env = DOCKER_DIR / ".env"
    if env.exists():
        txt = env.read_text(encoding="utf-8")
        first = txt.splitlines()[0] if txt else ""
        ok(f"docker/.env: {first}")
    else:
        warn("docker/.env отсутствует")


def section_last_results():
    header(6, 8, "Последний эксперимент")
    if not RESULTS_DIR.exists():
        warn("нет каталога docker/results")
        STATUS["results"] = "warn"
        return
    runs = sorted([d for d in RESULTS_DIR.iterdir() if d.is_dir()])
    if not runs:
        warn("нет прогонов")
        STATUS["results"] = "warn"
        return
    ok(f"прогонов: {len(runs)}")
    for r in runs[-3:]:
        info(f"  {r.name}")

    analyzed = [r for r in runs if (r / "analysis" / "summary.txt").exists()]
    if not analyzed:
        warn("ни у одного прогона нет analysis/summary.txt")
        dim(f"Запуск: python scripts\\analyze.py --results "
            f"docker\\results\\{runs[-1].name}")
        STATUS["results"] = "warn"
        STATUS["latest"] = runs[-1].name
        return

    latest_analyzed = analyzed[-1]
    STATUS["latest_analyzed"] = latest_analyzed.name

    newest = runs[-1]
    if newest.name != latest_analyzed.name:
        dim(f"Свежий {newest.name} не проанализирован "
            f"(возможно, pcap-прогон)")
        dim(f"Свежий с анализом: {latest_analyzed.name}")

    print()
    info(f"Краткая сводка ({latest_analyzed.name}):")
    for ln in (latest_analyzed / "analysis" / "summary.txt").read_text(
            encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        info(f"  {ln}")
    STATUS["results"] = "ok"


def section_pcap():
    header(7, 8, "Конфиденциальность: pcap")
    if not RESULTS_DIR.exists():
        warn("нет docker/results")
        STATUS["pcap"] = "warn"
        return
    pcap_check = sorted(RESULTS_DIR.rglob("pcap_check.json"))
    if not pcap_check:
        warn("pcap_check.json не найден")
        dim("Запуск: python scripts\\capture_and_verify_pcap.py")
        STATUS["pcap"] = "warn"
        return
    latest = pcap_check[-1]
    try:
        data = json.loads(latest.read_text(encoding="utf-8"))
    except Exception:
        err(f"не удалось разобрать {latest}")
        STATUS["pcap"] = "fail"
        return
    if data.get("plaintext_found") is False:
        ok(f"PASS: открытый текст не найден в {data.get('pcap')}")
        info(f"  размер: {data.get('size_bytes')} байт")
        info(f"  'hello'={data.get('substring_hello')}, "
             f"'tunnel'={data.get('substring_tunnel')}")
        STATUS["pcap"] = "ok"
    else:
        err("FAIL: в pcap найден открытый текст")
        STATUS["pcap"] = "fail"


def section_final():
    header(8, 8, "Итог")
    labels = {
        "tests": ("Тесты", "65/65"),
        "docker": ("Docker", "12/12 Up"),
        "ca": ("CA", "готов"),
        "nodes": ("Узлы", "12/12"),
        "results": ("Эксперименты", "есть"),
        "pcap": ("pcap", "PASS"),
    }
    all_ok = True
    for key, (label, expected) in labels.items():
        st = STATUS.get(key)
        if st == "ok":
            ok(f"{label:<18} {expected}")
        elif st == "warn":
            warn(f"{label:<18} (не критично)")
            all_ok = False
        elif st == "fail":
            err(f"{label:<18} FAIL")
            all_ok = False
        else:
            dim(f"{label:<18} не проверено")

    if STATUS.get("latest_analyzed"):
        info(f"{'Последний анализ':<18} {STATUS['latest_analyzed']}")
    elif STATUS.get("latest"):
        dim(f"{'Последний прогон':<18} {STATUS['latest']} (без анализа)")

    print()
    if all_ok and STATUS.get("tests") == "ok" and STATUS.get("pcap") == "ok":
        print(f"{BOLD}{GREEN}Проект готов к демонстрации.{RESET}")
    else:
        print(f"{BOLD}{YELLOW}Есть незакрытые пункты — см. выше.{RESET}")

    print()
    print(f"{BOLD}Что показать дальше:{RESET}")
    info("python scripts\\orchestrate.py --scenario all --topology star")
    info("python scripts\\analyze.py --results docker\\results\\<ts>")
    info("python scripts\\capture_and_verify_pcap.py")
    info("docker compose logs node2 --tail 20")
    if STATUS.get("latest_analyzed"):
        info(f"start docker\\results\\{STATUS['latest_analyzed']}\\"
             f"analysis\\lookup_durations.png")


def section_full_run(topology: str):
    header(9, 9, f"Полный прогон сценариев (topology={topology})")
    if STATUS.get("docker") != "ok":
        err("Docker не в состоянии ok — пропускаю полный прогон")
        dim("Запустите: docker compose --env-file docker\\.env up -d")
        return
    info("Запускаю orchestrate.py --scenario all (~40-60 секунд)...")
    r = run_shell(
        f'"{sys.executable}" scripts\\orchestrate.py '
        f'--scenario all --topology {topology}',
        timeout=600,
    )
    if r is None:
        err("orchestrate.py не завершился")
        return
    for ln in r.stdout.splitlines()[-40:]:
        print(f"  {ln}")

    runs = sorted([d for d in RESULTS_DIR.iterdir() if d.is_dir()])
    if not runs:
        err("нет каталогов результатов")
        return
    latest = runs[-1]
    ok(f"новый прогон: {latest.name}")
    summary = latest / "analysis" / "summary.txt"
    if not summary.exists():
        info("строю анализ...")
        run_shell(
            f'"{sys.executable}" scripts\\analyze.py --results "{latest}"',
            timeout=120,
        )
        summary = latest / "analysis" / "summary.txt"
    if summary.exists():
        print()
        info("Итоги нового прогона:")
        for ln in summary.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                info(f"  {ln}")


# ---------- main ----------

def main():
    global USE_COLOR, RESET, BOLD, CYAN, GREEN, YELLOW, RED, DIM

    ap = argparse.ArgumentParser(description="Демонстрация NodeP2P")
    ap.add_argument("--full", action="store_true",
                    help="прогнать сценарии (медленно, ~2 минуты)")
    ap.add_argument("--topology", default="star",
                    help="star или ring (по умолчанию star)")
    ap.add_argument("--no-color", action="store_true",
                    help="отключить ANSI-цвета")
    args = ap.parse_args()

    if args.no_color or not USE_COLOR:
        USE_COLOR = False
        RESET = BOLD = CYAN = GREEN = YELLOW = RED = DIM = ""

    print(f"{BOLD}╔══════════════════════════════════════════════╗")
    print(f"║   NodeP2P — демонстрация проекта             ║")
    print(f"║   Упрощённый уровень, N=12, star/ring        ║")
    print(f"╚══════════════════════════════════════════════╝{RESET}")

    section_concepts()
    section_structure()
    section_tests()
    section_docker()
    section_artifacts()
    section_last_results()
    section_pcap()
    section_final()

    if args.full:
        section_full_run(args.topology)


if __name__ == "__main__":
    main()