# -*- coding: utf-8 -*-
"""
baseline_summary.py —— 把基线跑测结果汇总成 手工基线数据.csv，并生成 thresholds.json

用法：
    python baseline_summary.py

做三件事：
    1. 扫描 data/ 下的基线 run，按场景分组，写成一张扁平 CSV（一次 run 一行）
    2. 算每个场景的 P95 / 1% Low 自然波动（离散度 = 极差 / 均值）
    3. 用 δ = 2 × 波动（上限 10%）生成分场景阈值，写回 thresholds.json

为什么阈值必须按场景分组：
    TP-01 的 P95 在 26ms 量级，CB-01 在 12ms 量级。共用一套阈值，
    要么 TP 永远红，要么 CB 永远绿，门禁就废了。
"""

import csv
import json
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
CSV_PATH = BASE_DIR / "手工基线数据.csv"
THRESHOLDS_FILE = BASE_DIR / "thresholds.json"

# 场景注册表：ID -> (名称, 基线 tag 前缀)
# 前缀带 m（move），表示这一批基线是「带自动巡航」采集的
SCENES = {
    "TP-01": ("第三人称模板关卡", "tpm"),
    "CB-01": ("战斗变体关卡", "cbm"),
    "PF-01": ("平台跳跃变体关卡", "pfm"),
}

CSV_HEADER = [
    "场景ID", "场景名", "轮次", "run_id", "关卡", "机型", "分辨率", "画质",
    "采集帧数", "有效帧", "平均FPS", "FrameTime_mean", "p50", "p95", "p99", "max",
    "GameThread_p95", "GPU_p95", "1%Low_FPS", "Jank%", "verdict",
]

# δ 上限。3 轮样本下「极差」很容易被单次尖峰带偏（实测有一轮 43ms 的尖峰，
# 把 1% Low 的波动拉到 23%，算出来的阈值比基线低 47%，等于没有门禁）。
# 超过这个值说明场景本身不稳，正确动作是加跑轮次或排查尖峰来源，不是放宽阈值。
DELTA_CAP_PCT = 10.0

# 超过这个 CV 就在报告里标「不稳定」
CV_WARN_PCT = 8.0


def tag_of(run_dir):
    """run_20261208_114804_tpr1b -> tpr1b"""
    parts = run_dir.name.split("_")
    return parts[3] if len(parts) > 3 else ""


def scene_of(tag):
    for scene_id, (_, prefix) in SCENES.items():
        if tag.startswith(prefix):
            return scene_id
    return None


def load_runs():
    """收集每个场景的有效运行，按 p95 排序后编轮次。"""
    runs = {scene_id: [] for scene_id in SCENES}
    for path in sorted(DATA_DIR.glob("run_*")):
        tag = tag_of(path)
        scene_id = scene_of(tag)
        if not scene_id:
            continue
        report, meta = path / "report.json", path / "meta.json"
        if not (report.exists() and meta.exists()):
            print(f"[跳过] {path.name}：没有 report.json（上次启动失败）")
            continue
        data = json.loads(report.read_text(encoding="utf-8"))
        info = json.loads(meta.read_text(encoding="utf-8"))
        if data.get("verdict") != "valid":
            print(f"[跳过] {path.name}：verdict={data.get('verdict')}")
            continue
        metrics = data["metrics"]
        runs[scene_id].append({
            "run_id": path.name,
            "frames_total": data.get("frames_total", 0),
            "frames_used": data.get("frames_used", 0),
            "avg_fps": data.get("avg_fps"),
            "ft": metrics.get("FrameTime", {}),
            "gt": metrics.get("GameThreadTime", {}),
            "gpu": metrics.get("GPUTime", {}),
            "low1": data.get("low_1pct_fps"),
            "jank": data.get("jank_percent"),
            "verdict": data.get("verdict"),
            "map": info.get("config", {}).get("map") or info.get("command", ["", "", ""])[2],
            "machine": info.get("host", {}).get("machine", ""),
            "res": f"{info.get('config', {}).get('res_x')}x{info.get('config', {}).get('res_y')}",
        })
    for items in runs.values():
        items.sort(key=lambda r: r["ft"].get("p95", 0))
    return runs


def write_csv(runs):
    lines = 0
    with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        for scene_id, (name, _) in SCENES.items():
            for idx, r in enumerate(runs[scene_id], start=1):
                ft, gt, gpu = r["ft"], r["gt"], r["gpu"]
                writer.writerow([
                    scene_id, name, idx, r["run_id"], r["map"], r["machine"], r["res"],
                    "引擎默认（未锁定）", r["frames_total"], r["frames_used"],
                    f"{r['avg_fps']:.2f}", f"{ft.get('mean', 0):.2f}",
                    f"{ft.get('p50', 0):.2f}", f"{ft.get('p95', 0):.2f}",
                    f"{ft.get('p99', 0):.2f}", f"{ft.get('max', 0):.2f}",
                    f"{gt.get('p95', 0):.2f}", f"{gpu.get('p95', 0):.2f}",
                    f"{r['low1']:.2f}", f"{r['jank']:.2f}", r["verdict"],
                ])
                lines += 1
    return lines


def stat(values):
    mean = sum(values) / len(values)
    lo, hi = min(values), max(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    return {
        "n": len(values),
        "mean": mean,
        "min": lo,
        "max": hi,
        "dispersion_pct": (hi - lo) / mean * 100 if mean else 0.0,
        "cv_pct": (var ** 0.5) / mean * 100 if mean else 0.0,
    }


def build_thresholds(runs):
    """
    δ = 2 × 该指标自身的离散度，逐个指标算，并设 10% 上限。

    不能几个指标共用一个 δ：实测 1% Low 的波动比 P95 大 3~5 倍，
    用 P95 的 δ 去卡 1% Low，基线自己就会被判黄。
    """
    scenes = {}
    for scene_id, (name, _) in SCENES.items():
        items = runs[scene_id]
        if not items:
            continue
        p95 = stat([r["ft"]["p95"] for r in items])
        low = stat([r["low1"] for r in items])
        raw_p95, raw_low = 2 * p95["dispersion_pct"], 2 * low["dispersion_pct"]
        delta_p95, delta_low = min(raw_p95, DELTA_CAP_PCT), min(raw_low, DELTA_CAP_PCT)
        up = round(p95["mean"] * (1 + delta_p95 / 100), 2)
        down = round(low["mean"] * (1 - delta_low / 100), 2)
        scenes[scene_id] = {
            "name": name,
            "baseline": {
                "runs": p95["n"],
                "p95_mean": round(p95["mean"], 2),
                "p95_range": [round(p95["min"], 2), round(p95["max"], 2)],
                "p95_dispersion_pct": round(p95["dispersion_pct"], 2),
                "p95_cv_pct": round(p95["cv_pct"], 2),
                "p95_delta_pct": round(delta_p95, 2),
                "p95_delta_capped": raw_p95 > DELTA_CAP_PCT,
                "low1_mean": round(low["mean"], 2),
                "low1_dispersion_pct": round(low["dispersion_pct"], 2),
                "low1_cv_pct": round(low["cv_pct"], 2),
                "low1_delta_pct": round(delta_low, 2),
                "low1_delta_capped": raw_low > DELTA_CAP_PCT,
                "unstable": max(p95["cv_pct"], low["cv_pct"]) > CV_WARN_PCT,
            },
            "rules": [
                {"metric": "FrameTime.p95", "op": "<=", "value": up, "level": "Warn",
                 "desc": f"P95 帧时间（基线 {p95['mean']:.2f}ms，含 {delta_p95:.2f}% 噪声余量）"},
                {"metric": "low_1pct_fps", "op": ">=", "value": down, "level": "Warn",
                 "desc": f"1% Low FPS（基线 {low['mean']:.2f}，含 {delta_low:.2f}% 噪声余量）"},
            ],
        }
    return {
        "_note": "由 baseline_summary.py 从基线跑测自动生成。阈值 = 基线均值 ± 2×该指标实测波动"
                 f"（δ 上限 {DELTA_CAP_PCT}%），级别为 Warn（基线锚）。"
                 "拿到产品目标后，应另加一条 Block 级绝对阈值。",
        "default": {"rules": []},
        "scenes": scenes,
    }


def main():
    runs = load_runs()
    total = write_csv(runs)
    thresholds = build_thresholds(runs)

    THRESHOLDS_FILE.write_text(
        json.dumps(thresholds, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n已写入 {CSV_PATH.name}（{total} 行）和 {THRESHOLDS_FILE.name}\n")
    print(f"{'场景':<7}{'轮次':>3}  {'P95 区间':<15}{'P95 波动':>8}{'P95 阈值':>9}"
          f"  {'1%Low 基线':>10}{'1%Low 波动':>10}{'1%Low 阈值':>10}  备注")
    for scene_id, block in thresholds["scenes"].items():
        b = block["baseline"]
        notes = []
        if b["p95_delta_capped"]:
            notes.append("P95 δ 已封顶")
        if b["low1_delta_capped"]:
            notes.append("1%Low δ 已封顶")
        if b["unstable"]:
            notes.append("CV>8% 场景不稳")
        print(f"{scene_id:<7}{b['runs']:>3}  "
              f"{b['p95_range'][0]:.2f}~{b['p95_range'][1]:.2f}".ljust(20)
              + f"{b['p95_dispersion_pct']:>7.2f}%{block['rules'][0]['value']:>9.2f}"
              + f"  {b['low1_mean']:>10.2f}{b['low1_dispersion_pct']:>9.2f}%"
              + f"{block['rules'][1]['value']:>10.2f}  {'、'.join(notes) or '—'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
