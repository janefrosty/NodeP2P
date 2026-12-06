from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


# ---------- IO ----------

def load_metrics(path: Path) -> list[dict]:
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            out.append(json.loads(line))
    return out


def load_config(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------- статистика ----------

def percentile(values: list[float], p: float) -> float:
    if not values:
        raise ValueError("empty values")
    s = sorted(values)
    k = (len(s) - 1) * (p / 100)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    if f == c:
        return s[int(k)]
    return s[f] + (s[c] - s[f]) * (k - f)


def stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    n = len(values)
    out = {
        "count": n,
        "min": min(values),
        "max": max(values),
        "mean": sum(values) / n,
        "median": statistics.median(values),
    }
    if n >= 20:
        out["p95"] = percentile(values, 95)
    if n >= 100:
        out["p99"] = percentile(values, 99)
    return out


# ---------- анализ по сценариям ----------

def analyze_cold_start(metrics: list[dict]) -> dict:
    rounds = [m for m in metrics if m.get("scenario") == "cold_start"]
    if not rounds:
        return {"present": False}
    actual_rounds = [m for m in rounds if "round" in m]
    first_lookup = next((m for m in rounds
                         if m.get("step") == "first_lookup_ok"), None)
    sizes_per_round = [json.loads(m["sizes_json"]) for m in actual_rounds]
    avgs = [m["avg_routing"] for m in actual_rounds]
    result = {
        "present": True,
        "n_rounds": len(actual_rounds),
        "sizes_first": sizes_per_round[0] if sizes_per_round else None,
        "sizes_last": sizes_per_round[-1] if sizes_per_round else None,
        "avg_first": avgs[0] if avgs else None,
        "avg_last": avgs[-1] if avgs else None,
        "avg_stats": stats(avgs),
    }
    if first_lookup:
        result["first_lookup"] = {
            "time_since_start_ms": first_lookup.get("time_since_start_ms"),
            "rpc_count": first_lookup.get("rpc_count"),
            "iterations": first_lookup.get("iterations"),
        }
    return result


def analyze_lookup(metrics: list[dict]) -> dict:
    rows = [m for m in metrics if m.get("scenario") == "lookup"]
    if not rows:
        return {"present": False}
    durations = [m["duration_ms"] for m in rows if "duration_ms" in m]
    rpcs = [m["rpc_count"] for m in rows if "rpc_count" in m]
    iters = [m["iterations"] for m in rows if "iterations" in m]
    timeouts_total = sum(m.get("timeouts", 0) for m in rows)
    errors_total = sum(m.get("errors", 0) for m in rows)
    rpc_completed = sum(1 for m in rows if m.get("rpc_count", 0) >= 1)
    return {
        "present": True,
        "n_trials": len(rows),
        "rpc_completed": rpc_completed,
        "rpc_completed_rate": rpc_completed / len(rows) if rows else 0,
        "timeouts_total": timeouts_total,
        "errors_total": errors_total,
        "durations": stats(durations),
        "rpc_counts": stats(rpcs),
        "iterations": stats(iters),
    }


def analyze_store_find(metrics: list[dict]) -> dict:
    rows = [m for m in metrics if m.get("scenario") == "store_find"]
    if not rows:
        return {"present": False}
    store_step = next((m for m in rows if m.get("step") == "store"), None)
    fail_step = next((m for m in rows if m.get("step") == "after_fail"), None)
    return {
        "present": True,
        "acks": (store_step or {}).get("acks"),
        "holders": (store_step or {}).get("holders"),
        "victim": (fail_step or {}).get("victim"),
        "found_at": (fail_step or {}).get("found_at"),
        "recovery_ok": (fail_step or {}).get("found_at") is not None,
    }


def analyze_tunnel(metrics: list[dict]) -> dict:
    rows = [m for m in metrics if m.get("scenario") == "tunnel"]
    if not rows:
        return {"present": False}
    build = next((m for m in rows if m.get("step") == "build"), None)
    send = next((m for m in rows if m.get("step") == "send"), None)
    verify = next((m for m in rows if m.get("step") == "verify"), None)
    return {
        "present": True,
        "build_ok": (build or {}).get("success"),
        "relays": (build or {}).get("relays"),
        "build_ms": (build or {}).get("duration_ms"),
        "send_acked": (send or {}).get("acked"),
        "send_ms": (send or {}).get("duration_ms"),
        "delivery_matched": (verify or {}).get("matched"),
    }


def analyze_all(metrics: list[dict]) -> dict:
    return {
        "cold_start": analyze_cold_start(metrics),
        "lookup": analyze_lookup(metrics),
        "store_find": analyze_store_find(metrics),
        "tunnel": analyze_tunnel(metrics),
    }


# ---------- графики ----------

def plot_cold_start(cs: dict, out_dir: Path) -> None:
    if not cs.get("present"):
        return
    sizes = cs["sizes_last"]
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.bar(range(1, len(sizes) + 1), sizes, color="steelblue", edgecolor="black")
    ax.axhline(cs["avg_last"], color="red", linestyle="--",
               label=f"avg={cs['avg_last']:.2f}")
    ax.set_xlabel("Узел")
    ax.set_ylabel("Размер таблицы маршрутизации")
    ax.set_title(f"Сходимость DHT — финальные размеры (N={len(sizes)})")
    ax.legend()
    ax.grid(True, alpha=0.3, axis="y")
    fig.tight_layout()
    fig.savefig(out_dir / "cold_start_sizes.png", dpi=120)
    plt.close(fig)


def plot_lookup(metrics: list[dict], out_dir: Path) -> None:
    rows = [m for m in metrics
            if m.get("scenario") == "lookup" and "duration_ms" in m]
    if not rows:
        return
    durations = [m["duration_ms"] for m in rows]
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.hist(durations, bins=min(20, max(5, len(durations) // 2)),
            color="steelblue", edgecolor="black")
    ax.axvline(statistics.mean(durations), color="red", linestyle="--",
               label=f"mean={statistics.mean(durations):.1f} ms")
    ax.axvline(statistics.median(durations), color="green", linestyle="--",
               label=f"median={statistics.median(durations):.1f} ms")
    ax.set_xlabel("Длительность lookup, мс")
    ax.set_ylabel("Число запросов")
    ax.set_title(f"Распределение длительности FIND_NODE (n={len(durations)})")
    ax.legend()
    ax.grid(True, alpha=0.3, axis="y")
    fig.tight_layout()
    fig.savefig(out_dir / "lookup_durations.png", dpi=120)
    plt.close(fig)

    rpcs = [m["rpc_count"] for m in rows if "rpc_count" in m]
    iters = [m["iterations"] for m in rows if "iterations" in m]
    if rpcs and iters:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 5))
        ax1.hist(rpcs, bins=min(15, max(3, len(rpcs))),
                 color="coral", edgecolor="black")
        ax1.set_xlabel("Число RPC")
        ax1.set_ylabel("Число запросов")
        ax1.set_title("RPC на lookup")
        ax1.grid(True, alpha=0.3, axis="y")

        ax2.hist(iters, bins=min(10, max(3, len(iters))),
                 color="seagreen", edgecolor="black")
        ax2.set_xlabel("Число итераций")
        ax2.set_ylabel("Число запросов")
        ax2.set_title("Итерации на lookup")
        ax2.grid(True, alpha=0.3, axis="y")

        fig.tight_layout()
        fig.savefig(out_dir / "lookup_rpc_iterations.png", dpi=120)
        plt.close(fig)


def plot_tunnel(tu: dict, out_dir: Path) -> None:
    if not tu.get("present") or not tu.get("build_ok"):
        return
    labels, values, colors = [], [], []
    if tu.get("build_ms") is not None:
        labels.append("build")
        values.append(tu["build_ms"])
        colors.append("steelblue")
    if tu.get("send_ms") is not None:
        labels.append("send")
        values.append(tu["send_ms"])
        colors.append("coral")
    if not values:
        return
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.bar(labels, values, color=colors, edgecolor="black")
    for i, v in enumerate(values):
        ax.text(i, v, f"{v:.1f} ms", ha="center", va="bottom")
    ax.set_ylabel("Время, мс")
    ax.set_title(f"Туннель через {tu.get('relays')} ретранслятора: "
                 f"build + send")
    ax.grid(True, alpha=0.3, axis="y")
    fig.tight_layout()
    fig.savefig(out_dir / "tunnel_timings.png", dpi=120)
    plt.close(fig)


# ---------- summary ----------

def write_summary(results_dir: Path, cfg: dict, ana: dict) -> None:
    out_dir = results_dir / "analysis"
    out_dir.mkdir(parents=True, exist_ok=True)

    with open(out_dir / "summary.json", "w", encoding="utf-8") as f:
        json.dump({"config": cfg, "analysis": ana}, f,
                  indent=2, ensure_ascii=False)

    lines = []
    lines.append(f"=== Результаты {results_dir.name} ===")
    lines.append(f"N={cfg.get('N')}, topology={cfg.get('topology')}, "
                 f"scenario={cfg.get('scenario')}")
    lines.append("")

    cs = ana["cold_start"]
    if cs.get("present"):
        lines.append("--- cold_start ---")
        lines.append(f"Раундов наблюдения: {cs['n_rounds']}")
        lines.append(f"Размеры (первый раунд): {cs['sizes_first']}")
        lines.append(f"Размеры (последний):    {cs['sizes_last']}")
        lines.append(f"Средний размер: {cs['avg_first']:.2f} → {cs['avg_last']:.2f}")
        s = cs["avg_stats"]
        lines.append(f"Стат. по раундам: n={s['count']}, "
                     f"min={s['min']:.2f}, max={s['max']:.2f}, "
                     f"mean={s['mean']:.2f}, median={s['median']:.2f}")
        lines.append("")

    lu = ana["lookup"]
    if lu.get("present"):
        lines.append("--- lookup ---")
        lines.append(f"Всего запросов: {lu['n_trials']}")
        lines.append(f"Завершилось с RPC≥1: {lu['rpc_completed']} "
                     f"({lu['rpc_completed_rate']*100:.1f}%)")
        lines.append(f"Таймаутов: {lu['timeouts_total']}, "
                     f"ошибок: {lu['errors_total']}")
        d = lu["durations"]
        if d["count"]:
            line = (f"Длительность (мс): n={d['count']}, min={d['min']:.2f}, "
                    f"max={d['max']:.2f}, mean={d['mean']:.2f}, "
                    f"median={d['median']:.2f}")
            if "p95" in d:
                line += f", p95={d['p95']:.2f}"
            if "p99" in d:
                line += f", p99={d['p99']:.2f}"
            lines.append(line)
        r = lu["rpc_counts"]
        if r["count"]:
            lines.append(f"RPC: n={r['count']}, min={r['min']}, max={r['max']}, "
                         f"mean={r['mean']:.2f}, median={r['median']:.1f}")
        i = lu["iterations"]
        if i["count"]:
            lines.append(f"Итераций: n={i['count']}, min={i['min']}, "
                         f"max={i['max']}, mean={i['mean']:.2f}, "
                         f"median={i['median']:.1f}")
        lines.append("")

    sf = ana["store_find"]
    if sf.get("present"):
        lines.append("--- store_find ---")
        lines.append(f"Подтверждений STORE: {sf['acks']} (требуется ≥2)")
        lines.append(f"Хранители: {sf['holders']}")
        lines.append(f"Отказ хранителя: node{sf['victim']}, "
                     f"запись найдена на node{sf['found_at']}")
        lines.append(f"Восстановление: {'OK' if sf['recovery_ok'] else 'FAIL'}")
        lines.append("")

    tu = ana["tunnel"]
    if tu.get("present"):
        lines.append("--- tunnel ---")
        lines.append(f"Build: success={tu['build_ok']}, relays={tu['relays']}, "
                     f"build_ms={tu['build_ms']:.2f}"
                     if tu.get("build_ms") is not None else
                     f"Build: success={tu['build_ok']}")
        if tu.get("send_ms") is not None:
            lines.append(f"Send: acked={tu['send_acked']}, "
                         f"send_ms={tu['send_ms']:.2f}")
        lines.append(f"Доставлено получателю: {tu['delivery_matched']} сообщений")
        lines.append("")

    (out_dir / "summary.txt").write_text("\n".join(lines), encoding="utf-8")


# ---------- сравнение ----------

def compare(results_a: Path, results_b: Path, out_dir: Path) -> None:
    cfg_a = load_config(results_a / "config.json")
    cfg_b = load_config(results_b / "config.json")
    ana_a = analyze_all(load_metrics(results_a / "metrics.jsonl"))
    ana_b = analyze_all(load_metrics(results_b / "metrics.jsonl"))

    name_a = cfg_a.get("topology") or results_a.name
    name_b = cfg_b.get("topology") or results_b.name
    if name_a == "unknown":
        name_a = results_a.name
    if name_b == "unknown":
        name_b = results_b.name
    if name_a == name_b:
        name_b = f"{name_b}_b"   # защита от коллизии ключей

    out_dir.mkdir(parents=True, exist_ok=True)

    # Собираем плоскую таблицу ключевых метрик
    keys = [
        ("avg_routing", "avg_routing",
         ana_a["cold_start"].get("avg_last"),
         ana_b["cold_start"].get("avg_last")),
        ("lookup_mean_ms", "lookup_mean_ms",
         ana_a["lookup"]["durations"].get("mean"),
         ana_b["lookup"]["durations"].get("mean")),
        ("lookup_median_ms", "lookup_median_ms",
         ana_a["lookup"]["durations"].get("median"),
         ana_b["lookup"]["durations"].get("median")),
        ("tunnel_build_ms", "tunnel_build_ms",
         ana_a["tunnel"].get("build_ms"),
         ana_b["tunnel"].get("build_ms")),
        ("tunnel_send_ms", "tunnel_send_ms",
         ana_a["tunnel"].get("send_ms"),
         ana_b["tunnel"].get("send_ms")),
        ("first_lookup_ms", "first_lookup_ms",
         ana_a["cold_start"].get("first_lookup", {}).get("time_since_start_ms"),
         ana_b["cold_start"].get("first_lookup", {}).get("time_since_start_ms")),
    ]

    usable = [k for k in keys if k[2] is not None and k[3] is not None]
    if usable:
        fig, ax = plt.subplots(figsize=(11, 5))
        labels = [k[0] for k in usable]
        v_a = [k[2] for k in usable]
        v_b = [k[3] for k in usable]
        x = list(range(len(labels)))
        w = 0.35
        ax.bar([i - w/2 for i in x], v_a, w, label=name_a, color="steelblue")
        ax.bar([i + w/2 for i in x], v_b, w, label=name_b, color="coral")
        ax.set_xticks(x)
        ax.set_xticklabels(labels, rotation=15)
        ax.set_ylabel("Значение")
        ax.set_title(f"Сравнение топологий: {name_a} vs {name_b}")
        ax.legend()
        ax.grid(True, alpha=0.3, axis="y")
        fig.tight_layout()
        fig.savefig(out_dir / f"comparison_{name_a}_vs_{name_b}.png", dpi=120)
        plt.close(fig)

    with open(out_dir / "comparison_summary.json", "w", encoding="utf-8") as f:
        json.dump({
            name_a: {"config": cfg_a, "analysis": ana_a},
            name_b: {"config": cfg_b, "analysis": ana_b},
            "metrics": {
                k[0]: {name_a: k[2], name_b: k[3]}
                for k in keys
            },
        }, f, indent=2, ensure_ascii=False)

    print(f"[analyze] comparison saved to {out_dir}")


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True, type=Path,
                    help="каталог с metrics.jsonl")
    ap.add_argument("--compare", type=Path, default=None,
                    help="второй каталог результатов для сравнения")
    ap.add_argument("--out", type=Path, default=None,
                    help="куда писать графики (по умолчанию <results>/analysis)")
    args = ap.parse_args()

    if not (args.results / "metrics.jsonl").exists():
        print(f"[analyze] no metrics.jsonl in {args.results}", file=sys.stderr)
        sys.exit(1)

    if args.compare is not None:
        if not (args.compare / "metrics.jsonl").exists():
            print(f"[analyze] no metrics.jsonl in {args.compare}", file=sys.stderr)
            sys.exit(1)
        out_dir = args.out or (args.results / "analysis")
        compare(args.results, args.compare, out_dir)
        return

    cfg = load_config(args.results / "config.json")
    metrics = load_metrics(args.results / "metrics.jsonl")
    ana = analyze_all(metrics)

    out_dir = args.out or (args.results / "analysis")
    out_dir.mkdir(parents=True, exist_ok=True)

    write_summary(args.results, cfg, ana)
    plot_cold_start(ana["cold_start"], out_dir)
    plot_lookup(metrics, out_dir)
    plot_tunnel(ana["tunnel"], out_dir)

    print(f"[analyze] results: {out_dir}")
    print(f"[analyze] summary: {out_dir / 'summary.txt'}")


if __name__ == "__main__":
    main()