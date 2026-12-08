# -*- coding: utf-8 -*-
"""
run_case.py —— UE 性能单次跑测自动化（采集 -> 解析 -> 判定 -> 归档 -> 出报告）

用法：
    python run_case.py                                    # 默认场景跑一次
    python run_case.py --frames 2400 --tag r1             # 采集 2400 帧并打标签
    python run_case.py --map /Game/Variant_Combat/Lvl_Combat --scene CB-01 --tag cb1
    python run_case.py --retries 2                        # 启动失败多试几次
    python run_case.py --no-zen                           # Zen 服务起不来时
    python run_case.py --log-window                       # 需要看引擎控制台时（默认关闭，见配置区）
    python run_case.py --parse-only <csv路径>              # 不启动 UE，只解析已有 CSV

退出码（给 CI 用，语义必须区分）：
    0 = 成功
    2 = 采集失败（没拿到本次新生成的 CSV，或归档不可信）
    3 = 数据无效（帧数太少、引擎异常退出等，环境不可信，不等于性能超标）
    4 = 配置或前置检查失败

设计要点：
    * 每次运行一个独立目录，永不覆盖，保证可追溯、可重复对比
    * 只认本次运行新生成的 CSV，绝不回退到旧文件；要解析历史 CSV 走 --parse-only
    * 归档必须校验：拿不到可解码且回读一致的副本，就不出结论
    * 分析用的是归档的那份字节，保证「报告里的数字能从证据复现」
    * 引擎非零退出码 = 本次数据不可信，判 invalid，而不是报一个漂亮的结果
    * 预热帧必须剔除，否则启动时的巨型帧会毁掉 P95
    * 所有进程参数用列表传递，绝不拼 shell 字符串（路径含空格/正斜杠地图名都会被 shell 搞坏）
"""

import argparse
import csv
import glob
import hashlib
import html
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# ============================================================================
# 配置区：只需要改这里
# ============================================================================

ENGINE_EXE = r"G:\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe"
UPROJECT = r"G:\Unreal Projects\std1\std1.uproject"
MAP_NAME = "/Game/ThirdPerson/Lvl_ThirdPerson"   # 必须以 /Game/ 或 /Engine/ 开头，不要写磁盘路径

RES_X, RES_Y = 1920, 1080        # 分辨率，改动会影响所有帧时间数据，定下来就别变
FRAMES = 2400                    # 采集多少帧
WARMUP_RATIO = 0.2               # 剔除前 20% 作为预热（加载/spawn/shader 编译都在这段）
TIMEOUT_SEC = 300                # 超过这个时间引擎还没退出就强杀兜底
RETRY_DELAY_SEC = 8              # 启动失败后等多久重试（留时间给上一个引擎释放 DDC/显存）
USE_NO_ZEN = False               # ZenServer 起不来导致卡启动时改成 True
MIN_VALID_FRAMES = 300           # 剔除预热后少于此帧数，判定数据无效

# -log 默认关闭，原因：
#   带 -log 时引擎会 AttachConsole 到父进程的控制台。一旦终端被关掉、IDE 重载、
#   或有人在终端里按了 Ctrl+C，Windows 会给所有挂在该控制台上的进程发
#   CTRL_CLOSE / CTRL_C 事件，引擎据此请求退出，日志里表现为
#   "Engine exit requested (reason: ConsoleCtrl RequestExit)"，
#   典型症状就是「跑 10 秒就没了、也没生成 CSV」。
#   引擎日志本来就会写 Saved/Logs/<工程名>.log，脚本已自动归档，不需要 -log 窗口。
LOG_WINDOW = False

JANK_MULTIPLIER = 2.0            # 卡顿判定：帧时间 > 中位数 × 此倍数（自定义口径，不等于 PerfDog 的 Jank）
BOTTLENECK_RATIO = 1.1           # Game/GPU 谁比谁大 10% 以上，就判定谁是瓶颈

DATA_DIR = Path(__file__).parent / "data"        # 所有产物放这里，不要提交进 git
THRESHOLDS_FILE = Path(__file__).parent / "thresholds.json"   # 门禁阈值，缺省则只出数据不做判定
METRICS = ["FrameTime", "GameThreadTime", "RenderThreadTime", "GPUTime"]

EXIT_OK, EXIT_NO_CSV, EXIT_INVALID, EXIT_CONFIG = 0, 2, 3, 4


# ============================================================================
# 工具函数
# ============================================================================

def log(msg):
    """带时间戳的日志输出，方便排查一次跑测到底卡在哪一步。"""
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# Windows 上引擎崩溃或被强杀时，Python 拿到的是 NTSTATUS 形式的退出码，
# 直接打印 3221225786 没人看得懂，这里翻译成原因。
NTSTATUS_NAMES = {
    0xC000013A: "STATUS_CONTROL_C_EXIT（被控制台中断事件终止：Ctrl+C / 关闭终端）",
    0xC0000005: "STATUS_ACCESS_VIOLATION（访问违例，通常即崩溃）",
    0xC0000374: "STATUS_HEAP_CORRUPTION（堆损坏）",
    0xC0000409: "STATUS_STACK_BUFFER_OVERRUN（栈溢出保护触发）",
    0xC0000017: "STATUS_NO_MEMORY（内存不足）",
    0x80000003: "STATUS_BREAKPOINT（断点中断）",
}


def describe_returncode(code):
    """把退出码翻译成人能看懂的原因，排查时不用再翻表。"""
    if code is None:
        return "未知"
    if code == 0:
        return "0（正常退出）"
    unsigned = code & 0xFFFFFFFF
    name = NTSTATUS_NAMES.get(unsigned)
    return f"0x{unsigned:08X} {name}" if name else f"0x{unsigned:08X}"


def percentile(sorted_values, q):
    """最近秩分位数。sorted_values 必须已升序排序，q 取 0~1。"""
    if not sorted_values:
        return None
    idx = min(len(sorted_values) - 1, int(len(sorted_values) * q))
    return sorted_values[idx]


def summarize(values):
    """对一列帧数据计算常用统计量。"""
    if not values:
        return None
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "mean": sum(ordered) / len(ordered),
        "p50": percentile(ordered, 0.50),
        "p95": percentile(ordered, 0.95),
        "p99": percentile(ordered, 0.99),
        "max": ordered[-1],
    }


def normalize_map(raw):
    """
    把命令行传进来的关卡路径还原成资源路径（/Game/ 或 /Engine/）。

    Git Bash 会把 /Game/Variant_Combat/Lvl_Combat 当成 Linux 绝对路径，
    自动改写成 C:/Program Files/Git/Game/Variant_Combat/Lvl_Combat，
    这里按 "/Game/" 或 "/Engine/" 定位并截断，顺带允许直接写 Game/X/Y。
    """
    text = raw.replace("\\", "/")
    low = text.lower()
    for marker, root in (("/game/", "/Game/"), ("/engine/", "/Engine/")):
        idx = low.find(marker)
        if idx >= 0:
            return root + text[idx + len(marker):]
    if text.startswith("Game/"):
        return "/" + text
    return "/Game/" + text.lstrip("/")


def map_file_path(map_path):
    """把 /Game/... 或 /Engine/... 的资源路径解析成磁盘上的 .umap。"""
    if map_path.startswith("/Game/"):
        return Path(UPROJECT).parent / "Content" / f"{map_path[len('/Game/'):]}.umap"
    if map_path.startswith("/Engine/"):
        # UnrealEditor.exe 在 Engine/Binaries/Win64 下，往上三层就是 Engine
        return Path(ENGINE_EXE).parents[2] / "Content" / f"{map_path[len('/Engine/'):]}.umap"
    return None


def build_args(cfg):
    """
    组装 UE 启动参数（列表形式）。

    为什么不用字符串拼接：
      1) 项目路径含空格，拼字符串会被拆成多个参数
      2) Git Bash 会把 /Game/... 当成 Linux 路径改写成 C:/Program Files/Git/Game/...
      用列表交给 subprocess，由它负责转义，可以彻底绕开这两类问题。
    """
    args = [
        ENGINE_EXE,
        UPROJECT,
        cfg["map"],                 # 关卡决定「场景」，多场景靠 --map 切换
        "-game",                    # 以游戏模式运行，不带编辑器开销
        "-windowed",
        f"-ResX={cfg['res_x']}",
        f"-ResY={cfg['res_y']}",
        "-unattended",              # 无人值守，弹窗自动选默认项
        "-nosplash",
        "-skipcompile",             # 不要启动时触发 UBT 自动编译
        # CSV Profiler：采 N 帧后结束采集；配合下面的参数让引擎采完自动退出
        f'-ExecCmds=CSVPROFILE FRAMES={cfg["frames"]}',
        "-ExitAfterCsvProfiling",
    ]
    if cfg["log_window"]:
        args.append("-log")
    if cfg["no_zen"]:
        # ZenServer 在本机可能起不来（会一直卡在 Awaiting ZenServer readiness）
        args.append("-DDC=NoZenLocalFallback")
    return args


def check_prerequisites(cfg):
    """启动前的环境检查，尽量把错误暴露在跑之前，而不是跑完才发现。"""
    if not Path(ENGINE_EXE).is_file():
        log(f"找不到引擎：{ENGINE_EXE}")
        return False
    if not Path(UPROJECT).is_file():
        log(f"找不到项目：{UPROJECT}")
        return False

    # 关卡路径写错时引擎会启动后才报错，白等一分钟，这里先查一遍
    umap = map_file_path(cfg["map"])
    if umap is None or not umap.is_file():
        log(f"找不到关卡：{umap}（--map 必须是 /Game/ 或 /Engine/ 开头的资源路径）")
        return False

    # 有残留编辑器进程时，DLL 被占用、DDC 也可能被抢，提前提醒但不擅自杀用户的进程
    result = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq UnrealEditor.exe", "/NH"],
        capture_output=True, text=True, errors="ignore",
    )
    if "UnrealEditor.exe" in result.stdout:
        log("警告：检测到正在运行的 UnrealEditor，可能与本次采集争抢资源，建议先关闭")
    return True


def wait_and_collect(proc, timeout):
    """
    等待引擎退出，超时则整棵进程树强杀。

    返回 (timed_out, elapsed_sec)。无论是否超时都继续往下走：
    CSV Profiler 是连续写盘的，即使强杀，已采集的帧也还在文件里。
    """
    start = time.time()
    try:
        proc.wait(timeout=timeout)
        return False, time.time() - start
    except subprocess.TimeoutExpired:
        log(f"超过 {timeout}s 未退出，执行进程树清理（兜底）")
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True)
        return True, time.time() - start


def launch_engine(cmd, stdout_path, timeout):
    """
    启动引擎并等它退出，返回 (proc, timed_out, elapsed)。

    CREATE_NEW_PROCESS_GROUP：让 UE 及其子进程（ShaderCompileWorker 等）成为一组，
    后面 taskkill /T 才能整棵树清掉，否则残留进程会占用 DDC 和显存。
    """
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with open(stdout_path, "w", encoding="utf-8", errors="ignore") as out:
        proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=creationflags)
        timed_out, elapsed = wait_and_collect(proc, timeout)
    return proc, timed_out, elapsed


def find_csv(csv_dir, since_ts):
    """
    找到本次运行产生的 CSV。只认「新的」，找不到就返回 None。

    这里绝不回退到目录里最新的旧文件：那会把上一次（甚至前一天）的数据当成
    这次的结果，让一次采集失败伪装成一条「合法」性能数据，接上门禁就是污染源。
    需要复用历史 CSV 做解析，请走 --parse-only。
    """
    candidates = glob.glob(str(Path(csv_dir) / "*.csv"))
    if not candidates:
        return None
    fresh = [p for p in candidates if os.path.getmtime(p) >= since_ts - 2]
    if fresh:
        return max(fresh, key=os.path.getmtime)
    newest = max(candidates, key=os.path.getmtime)
    log(f"目录里最新的 CSV 是 {Path(newest).name}"
        f"（{datetime.fromtimestamp(os.path.getmtime(newest)):%Y-%m-%d %H:%M:%S}），"
        f"早于本次启动，属旧产物，不采用")
    return None


def read_column(rows, name):
    """从 DictReader 的行里取一列浮点数，脏行/空值直接跳过（强杀可能留下半行）。"""
    out = []
    for row in rows:
        try:
            out.append(float(row[name]))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def read_csv_bytes(path, attempts=3, delay=0.3):
    """
    读 CSV 字节，并确认能按 utf-8 解码。

    踩过的坑：磁盘异常时数据可能只写到一半，文件大小和源文件一致但内容是垃圾。
    所以「能不能解码」必须当成归档可信的第一道判据，读不稳就重试几次。
    """
    last_error = None
    for _ in range(attempts):
        raw = Path(path).read_bytes()
        try:
            raw.decode("utf-8-sig")
            return raw
        except UnicodeDecodeError as exc:
            last_error = exc
            time.sleep(delay)
    raise ValueError(f"{Path(path).name} 连续 {attempts} 次读取都无法解码（{last_error}）")


def archive_csv(src, dst, attempts=3):
    """
    归档采集 CSV：读源 -> 写盘 -> 回读逐字节比对，全程只用同一份字节。

    返回 (是否成功, 尝试次数, md5, 原始字节)。原始字节交给 analyze 用，
    保证「报告里的数字」和「归档的证据」是同一份数据。
    """
    for attempt in range(1, attempts + 1):
        raw = read_csv_bytes(src)
        Path(dst).write_bytes(raw)
        if Path(dst).read_bytes() == raw:
            shutil.copystat(src, dst)                    # 保留 mtime，便于和引擎侧对时
            return True, attempt, hashlib.md5(raw).hexdigest(), raw
        log(f"警告：CSV 归档回读不一致（第 {attempt} 次），重试")
        time.sleep(0.2)
    return False, attempts, None, None


def analyze(csv_path, warmup_ratio, raw=None):
    """
    解析 CSV -> 剔除预热 -> 计算指标 -> 判定瓶颈与数据有效性。

    raw 传进来时直接用这份字节解析，保证「分析对象」就是「归档的那份数据」。
    """
    if raw is None:
        raw = read_csv_bytes(csv_path)
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    # CSV 末尾有一行页脚（[HasHeaderRowAtEnd],...），不是数据，剔掉免得占一帧
    rows = [r for r in rows if not str(r.get("EVENTS", "")).startswith("[")]

    total = len(rows)
    warmup = int(total * warmup_ratio)
    valid_rows = rows[warmup:]

    result = {
        "csv_file": str(csv_path),
        "frames_total": total,
        "frames_warmup_dropped": warmup,
        "frames_used": len(valid_rows),
        "metrics": {},
    }

    # 原始序列留给 HTML 画曲线。各列脏值会各自跳过，统一截断到最短长度保证逐帧对齐。
    series = {name: read_column(rows, name) for name in METRICS}
    series = {k: v for k, v in series.items() if v}
    n_aligned = min((len(v) for v in series.values()), default=0)
    result["series"] = {k: v[:n_aligned] for k, v in series.items()}

    for name in METRICS:
        stats = summarize(read_column(valid_rows, name))
        if stats:
            result["metrics"][name] = stats

    frame = result["metrics"].get("FrameTime")
    if not frame:
        result["verdict"] = "invalid"
        result["reason"] = "CSV 中没有 FrameTime 列"
        return result

    # 平均 FPS 用帧时间均值换算，不要用每帧 FPS 的均值（两者不等价）
    result["avg_fps"] = 1000.0 / frame["mean"] if frame["mean"] else None

    # 1% Low：最慢的那 1% 帧的平均帧时间，再换算成 FPS
    ordered = sorted(read_column(valid_rows, "FrameTime"), reverse=True)
    worst = ordered[:max(1, len(ordered) // 100)]
    worst_mean = sum(worst) / len(worst)
    result["low_1pct_fps"] = 1000.0 / worst_mean if worst_mean else None

    # 卡顿率：帧时间超过中位数 N 倍的帧占比
    jank_limit = frame["p50"] * JANK_MULTIPLIER
    jank_count = sum(1 for v in ordered if v > jank_limit)
    result["jank_percent"] = jank_count * 100.0 / len(ordered)
    result["jank_threshold_ms"] = jank_limit

    # 瓶颈判定：谁大谁是瓶颈，差距太小就判均衡
    game = result["metrics"].get("GameThreadTime", {}).get("mean")
    gpu = result["metrics"].get("GPUTime", {}).get("mean")
    if game and gpu:
        if game > gpu * BOTTLENECK_RATIO:
            result["bottleneck"] = f"CPU-bound (Game {game:.2f}ms > GPU {gpu:.2f}ms)"
        elif gpu > game * BOTTLENECK_RATIO:
            result["bottleneck"] = f"GPU-bound (GPU {gpu:.2f}ms > Game {game:.2f}ms)"
        else:
            result["bottleneck"] = f"balanced (Game {game:.2f}ms, GPU {gpu:.2f}ms)"

    if len(valid_rows) < MIN_VALID_FRAMES:
        result["verdict"] = "invalid"
        result["reason"] = f"有效帧数 {len(valid_rows)} < {MIN_VALID_FRAMES}，数据不足以做结论"
    else:
        result["verdict"] = "valid"
    return result


def print_report(result):
    """控制台输出一张表，让人不用打开文件就能看到结论。"""
    print("\n" + "=" * 66)
    print(f"CSV: {result['csv_file']}")
    print(f"帧数: 总 {result['frames_total']}，剔除预热 {result['frames_warmup_dropped']}，"
          f"有效 {result['frames_used']}")
    print("-" * 66)
    print(f"{'指标':<20}{'mean':>9}{'p50':>9}{'p95':>9}{'p99':>9}{'max':>9}")
    for name, m in result["metrics"].items():
        print(f"{name:<20}{m['mean']:>9.2f}{m['p50']:>9.2f}"
              f"{m['p95']:>9.2f}{m['p99']:>9.2f}{m['max']:>9.2f}")
    print("-" * 66)
    if result.get("avg_fps"):
        print(f"平均 FPS: {result['avg_fps']:.1f}    "
              f"1% Low FPS: {result['low_1pct_fps']:.1f}    "
              f"Jank%: {result['jank_percent']:.2f}% (阈值 {result['jank_threshold_ms']:.1f}ms)")
    if result.get("bottleneck"):
        print(f"瓶颈判定: {result['bottleneck']}")
    print(f"verdict: {result['verdict']}" + (f"  ({result.get('reason')})" if result.get("reason") else ""))
    print("=" * 66 + "\n")


# ============================================================================
# HTML 报告：单文件、无外部依赖，双击就能看
# ============================================================================

CHART_COLORS = {"FrameTime": "#2563eb", "GameThreadTime": "#16a34a",
                "RenderThreadTime": "#7c3aed", "GPUTime": "#ea580c"}

STATUS_TEXT = {"green": "达标", "yellow": "超警戒", "red": "拦截", "grey": "无判据"}
OPS = {"<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b,
       "<": lambda a, b: a < b, ">": lambda a, b: a > b}

HTML_CSS = """
*{box-sizing:border-box}
body{margin:0;padding:28px 20px 60px;background:#f8fafc;color:#0f172a;
     font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
main{max-width:1140px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}
h2{font-size:14px;margin:0 0 10px;color:#334155;font-weight:600}
.sub{color:#64748b;font-size:12px;margin-bottom:20px}
.banner{padding:12px 16px;border-radius:8px;margin-bottom:18px;font-weight:600}
.banner.ok{background:#dcfce7;color:#15803d;border:1px solid #bbf7d0}
.banner.bad{background:#fee2e2;color:#b91c1c;border:1px solid #fecaca}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}
.kpi{background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:14px}
.kpi .v{font-size:26px;font-weight:700;font-variant-numeric:tabular-nums}
.kpi .v span{font-size:13px;color:#94a3b8;margin-left:3px;font-weight:500}
.kpi .l{color:#64748b;font-size:12px;margin-top:2px}
section{background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:16px;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 10px;text-align:left;border-bottom:1px solid #eef2f7}
th{color:#64748b;font-weight:600;font-size:12px}
td.num{font-variant-numeric:tabular-nums;text-align:right}
tr:last-child td{border-bottom:0}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;vertical-align:middle}
.dot.green{background:#16a34a}.dot.yellow{background:#d97706}
.dot.red{background:#dc2626}.dot.grey{background:#94a3b8}
.legend{display:flex;gap:16px;margin-bottom:6px;flex-wrap:wrap}
.lg{font-size:12px;color:#475569}
.lg i{display:inline-block;width:14px;height:3px;border-radius:2px;margin-right:5px;vertical-align:middle}
svg{width:100%;height:auto;display:block}
.ax{font-size:11px;fill:#94a3b8}
.empty{color:#94a3b8;font-size:13px;margin:8px 0}
pre{background:#0f172a;color:#e2e8f0;padding:12px;border-radius:6px;overflow-x:auto;
    font-size:12px;line-height:1.5;margin:0}
.note{color:#64748b;font-size:12px;margin:10px 0 0}
"""


def load_thresholds(scene=""):
    """
    按场景取阈值规则。thresholds.json 里 scenes[场景ID] 优先，其次 default。

    不同场景的帧时间水位差一倍以上（TP 26ms / CB 12ms），共用一套阈值
    必然一边永远绿、一边永远红，所以判据必须跟着场景走。
    """
    if not THRESHOLDS_FILE.is_file():
        return []
    try:
        data = json.loads(THRESHOLDS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log(f"警告：thresholds.json 读取失败（{exc}），本次不做门禁判定")
        return []
    block = (data.get("scenes") or {}).get(scene) if scene else None
    if block is None:
        block = data.get("default", {})
    return block.get("rules", [])


def resolve_metric(result, path):
    """
    按点路径取值，如 'FrameTime.p95'（自动落到 metrics 下）或 'avg_fps'。
    取不到或不是数字时返回 None，交给判灯逻辑标成「无判据」。
    """
    parts = path.split(".")
    if parts[0] not in result and isinstance(result.get("metrics"), dict) \
            and parts[0] in result["metrics"]:
        parts.insert(0, "metrics")
    node = result
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, (int, float)) else None


def evaluate_gates(result, rules):
    """逐条判灯：Block 不达标 -> 红，Warn 不达标 -> 黄，达标 -> 绿，取不到值 -> 灰。"""
    gates = []
    for rule in rules:
        actual = resolve_metric(result, rule.get("metric", ""))
        op = rule.get("op", "<=")
        limit = rule.get("value")
        if actual is None or limit is None or op not in OPS:
            status = "grey"
        elif OPS[op](actual, limit):
            status = "green"
        else:
            status = "red" if rule.get("level") == "Block" else "yellow"
        gates.append({**rule, "actual": actual, "status": status})
    return gates


def _downsample(values, target=2000):
    """点数过多时按桶取最大值：平均值会把尖峰抹平，而尖峰正是要看的东西。"""
    n = len(values)
    if n <= target:
        return values
    step = n / target
    out = []
    for b in range(target):
        start, end = int(b * step), min(n, int((b + 1) * step))
        if end > start:
            out.append(max(values[start:end]))
    return out


def _svg_chart(title, series_list, ref_lines=(), unit="ms"):
    """折线图。series_list = [(名字, 数值列表, 颜色)]，ref_lines = [(值, 标签, 颜色)]。"""
    width, height = 1080, 300
    ml, mr, mt, mb = 62, 18, 34, 34
    pw, ph = width - ml - mr, height - mt - mb
    values = [v for _, vals, _ in series_list for v in vals]
    if not values:
        return (f'<section><h2>{html.escape(title)}</h2>'
                f'<p class="empty">无数据（CSV 中缺少对应列）</p></section>')

    top = max(values + [r[0] for r in ref_lines])
    # Y 轴取 4 等分后是整数的量程，避免出现 18 / 35 / 52 这种怪刻度
    step = next((s for s in (5, 10, 20, 25, 50, 100, 200, 500) if top <= s * 4), 1000)
    ymax = step * 4
    n = len(series_list[0][1])

    def px(i):
        return ml + (i * pw / (n - 1) if n > 1 else 0)

    def py(v):
        return mt + ph - (v / ymax) * ph

    out = [f'<svg viewBox="0 0 {width} {height}" aria-label="{html.escape(title)}">']
    for t in range(5):
        val = ymax * t / 4
        out.append(f'<line x1="{ml}" y1="{py(val):.1f}" x2="{ml + pw}" y2="{py(val):.1f}" '
                   f'stroke="#e2e8f0"/>')
        out.append(f'<text x="{ml - 8}" y="{py(val) + 4:.1f}" text-anchor="end" class="ax">'
                   f'{val:.0f}</text>')

    ref_labels = []
    for idx, (val, label, color) in enumerate(ref_lines):
        if val > ymax:
            continue
        out.append(f'<line x1="{ml}" y1="{py(val):.1f}" x2="{ml + pw}" y2="{py(val):.1f}" '
                   f'stroke="{color}" stroke-width="1.2" stroke-dasharray="6 4"/>')
        # 阈值和 P95 常常只差零点几毫秒，一个贴右上、一个贴左下，避免标签叠在一起；
        # 标签要等曲线画完再补，否则会被密密麻麻的折线盖住
        if idx % 2 == 0:
            ref_labels.append(f'<text x="{ml + pw - 4}" y="{py(val) - 6:.1f}" text-anchor="end" '
                              f'class="ax" style="fill:{color}">{html.escape(label)}</text>')
        else:
            ref_labels.append(f'<text x="{ml + 4}" y="{py(val) + 13:.1f}" text-anchor="start" '
                              f'class="ax" style="fill:{color}">{html.escape(label)}</text>')

    for _, vals, color in series_list:
        points = " ".join(f"{px(i):.1f},{py(v):.1f}" for i, v in enumerate(vals))
        out.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="1.1"/>')

    out.extend(ref_labels)
    out.append(f'<line x1="{ml}" y1="{mt + ph}" x2="{ml + pw}" y2="{mt + ph}" stroke="#94a3b8"/>')
    out.append(f'<text x="{ml}" y="{mt - 12}" class="ax">{unit}</text>')
    out.append("</svg>")

    legend = "".join(f'<span class="lg"><i style="background:{c}"></i>{html.escape(nm)}</span>'
                     for nm, _, c in series_list)
    return (f'<section><h2>{html.escape(title)}</h2><div class="legend">{legend}</div>'
            + "".join(out) + "</section>")


def render_html(run_dir, result, meta=None):
    """生成单文件 HTML：概览 -> 红绿灯 -> 曲线 -> 指标表 -> 运行元信息。"""
    meta = meta or {}
    scene = meta.get("config", {}).get("scene", "")
    gates = evaluate_gates(result, load_thresholds(scene))
    metrics = result.get("metrics", {})
    frame = metrics.get("FrameTime", {})
    verdict = result.get("verdict", "unknown")
    series = result.get("series", {})

    # 曲线只画剔除预热后的有效帧：预热里的几百毫秒巨帧会把 Y 轴拉到天上
    raw = series.get("FrameTime", [])
    skip = min(int(result.get("frames_warmup_dropped", 0)), len(raw))
    ft_series = _downsample(raw[skip:])

    ref_lines = []
    if frame.get("p95") is not None:
        ref_lines.append((frame["p95"], f"P95 {frame['p95']:.2f}ms", "#d97706"))
    for gate in gates:
        if gate.get("metric") == "FrameTime.p95" and isinstance(gate.get("value"), (int, float)):
            ref_lines.append((gate["value"], f"阈值 {gate['value']}ms", "#dc2626"))

    def kpi(label, value, unit=""):
        return (f'<div class="kpi"><div class="v">{value}<span>{unit}</span></div>'
                f'<div class="l">{label}</div></div>')

    kpis = "".join([
        kpi("平均 FPS", f"{result['avg_fps']:.1f}" if result.get("avg_fps") else "—"),
        kpi("P95 帧时间", f"{frame['p95']:.2f}" if frame else "—", "ms"),
        kpi("1% Low FPS", f"{result['low_1pct_fps']:.1f}"
            if result.get("low_1pct_fps") else "—"),
        kpi("卡顿率", f"{result['jank_percent']:.2f}"
            if result.get("jank_percent") is not None else "—", "%"),
    ])

    if gates:
        body = "".join(
            f'<tr><td><span class="dot {g["status"]}"></span>{STATUS_TEXT[g["status"]]}</td>'
            f'<td>{html.escape(str(g.get("desc", g.get("metric", ""))))}</td>'
            f'<td class="num">{"—" if g["actual"] is None else format(g["actual"], ".2f")}</td>'
            f'<td class="num">{html.escape(str(g.get("op", "")))} '
            f'{html.escape(str(g.get("value", "")))}</td>'
            f'<td>{html.escape(str(g.get("level", "")))}</td></tr>' for g in gates)
        gate_table = (f'<table><tr><th>结果</th><th>判据</th><th>实测</th><th>阈值</th>'
                      f'<th>级别</th></tr>{body}</table>')
    else:
        gate_table = '<p class="empty">未配置 thresholds.json，本次只出数据不做判定。</p>'

    rows = "".join(
        f'<tr><td>{html.escape(name)}</td><td class="num">{m["mean"]:.2f}</td>'
        f'<td class="num">{m["p50"]:.2f}</td><td class="num">{m["p95"]:.2f}</td>'
        f'<td class="num">{m["p99"]:.2f}</td><td class="num">{m["max"]:.2f}</td></tr>'
        for name, m in metrics.items())
    metric_table = (f'<table><tr><th>指标</th><th>mean</th><th>p50</th><th>p95</th>'
                    f'<th>p99</th><th>max</th></tr>{rows}</table>')

    threads = [(name, _downsample(series[name][skip:]), CHART_COLORS[name])
               for name in ("GameThreadTime", "RenderThreadTime", "GPUTime")
               if series.get(name)]

    banner_cls = "ok" if verdict == "valid" else "bad"
    banner_txt = f"判定 {verdict}" + (f"：{result['reason']}" if result.get("reason") else "")
    cmd = " ".join(meta.get("command", []) or [])
    meta_rows = [
        ("run_id", run_dir.name),
        ("场景", scene or "—（未指定 --scene，按 default 判据）"),
        ("关卡", meta.get("config", {}).get("map", "—")),
        ("帧数", f"总 {result.get('frames_total', 0)} / 剔除预热 "
                 f"{result.get('frames_warmup_dropped', 0)} / 有效 {result.get('frames_used', 0)}"),
        ("瓶颈", result.get("bottleneck", "未知")),
        ("CSV", Path(result.get("csv_file", "")).name),
    ]
    meta_table = "".join(f'<tr><td>{html.escape(k)}</td><td>{html.escape(str(v))}</td></tr>'
                         for k, v in meta_rows)

    elapsed = meta.get("elapsed_sec", result.get("elapsed_sec", "—"))
    rc_desc = meta.get("returncode_desc", meta.get("returncode", "—"))
    run_note = (f"耗时 {elapsed}s · 退出码 {rc_desc} · 超时强杀 {meta.get('timed_out')}"
                f" · 异常退出 {meta.get('abnormal_exit', result.get('abnormal_exit', False))}")

    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>性能报告 {html.escape(run_dir.name)}</title><style>{HTML_CSS}</style></head>
<body><main>
<h1>UE 性能跑测报告</h1>
<div class="sub">{html.escape(run_dir.name)}</div>
<div class="banner {banner_cls}">{html.escape(banner_txt)}</div>
<div class="cards">{kpis}</div>
<section><h2>门禁判定</h2>{gate_table}
<p class="note">阈值来源：thresholds.json，按场景分组。未配置时只出数据不判定。</p></section>
{_svg_chart("帧时间曲线（已剔除预热）", [("FrameTime", ft_series, CHART_COLORS["FrameTime"])], ref_lines)}
{_svg_chart("线程耗时拆分（已剔除预热）", threads)}
<section><h2>指标统计（已剔除预热帧，单位 ms）</h2>{metric_table}</section>
<section><h2>运行信息</h2><table>{meta_table}</table>
<p class="note">{html.escape(run_note)}</p>
{f'<pre>{html.escape(cmd)}</pre>' if cmd else ''}</section>
</main></body></html>"""

    path = run_dir / "report.html"
    path.write_text(doc, encoding="utf-8")
    return path


def write_reports(run_dir, result, meta=None):
    """落三份产物：JSON（给程序读）、Markdown（纯文本存档）、HTML（给人看）。"""
    # 原始序列有上千个点，只喂给图，不写进 JSON
    payload = {k: v for k, v in result.items() if k != "series"}
    (run_dir / "report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [f"# 性能跑测报告 {run_dir.name}", "",
             f"- CSV: `{result['csv_file']}`",
             f"- 帧数: 总 {result['frames_total']} / 有效 {result['frames_used']}",
             f"- 瓶颈: {result.get('bottleneck', '未知')}",
             f"- 判定: **{result['verdict']}**", "",
             "| 指标 | mean | p50 | p95 | p99 | max |", "|---|---|---|---|---|---|"]
    for name, m in result["metrics"].items():
        lines.append(f"| {name} | {m['mean']:.2f} | {m['p50']:.2f} | "
                     f"{m['p95']:.2f} | {m['p99']:.2f} | {m['max']:.2f} |")
    (run_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
    log(f"HTML 报告：{render_html(run_dir, result, meta)}")


# ============================================================================
# 主流程
# ============================================================================

def main():
    parser = argparse.ArgumentParser(description="UE 性能单次跑测自动化")
    parser.add_argument("--frames", type=int, default=FRAMES, help="采集帧数")
    parser.add_argument("--map", default=MAP_NAME, help="关卡资源路径，如 /Game/ThirdPerson/Lvl_ThirdPerson")
    parser.add_argument("--scene", default="", help="场景 ID（如 TP-01），决定用哪组阈值")
    parser.add_argument("--timeout", type=int, default=TIMEOUT_SEC, help="超时秒数")
    parser.add_argument("--retries", type=int, default=1, help="引擎启动失败时自动重试的次数")
    parser.add_argument("--tag", default="", help="本次运行的标签，会写进目录名")
    parser.add_argument("--no-zen", action="store_true", help="跳过 ZenServer，用本地 DDC")
    parser.add_argument("--log-window", action="store_true",
                        help="给引擎加 -log，弹出控制台日志窗口（默认关闭）")
    parser.add_argument("--parse-only", metavar="CSV", help="只解析已有 CSV，不启动 UE")
    args = parser.parse_args()

    # 只解析模式：不碰引擎，用来验证解析逻辑和调试指标口径
    if args.parse_only:
        result = analyze(args.parse_only, WARMUP_RATIO)
        print_report(result)
        return EXIT_OK if result["verdict"] == "valid" else EXIT_INVALID

    cfg = {"map": normalize_map(args.map), "scene": args.scene, "frames": args.frames,
           "res_x": RES_X, "res_y": RES_Y,
           "no_zen": args.no_zen or USE_NO_ZEN,
           "log_window": args.log_window or LOG_WINDOW}
    if cfg["map"] != args.map:
        log(f"关卡路径已归一化：{args.map} -> {cfg['map']}")

    if not check_prerequisites(cfg):
        return EXIT_CONFIG

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = DATA_DIR / (f"run_{stamp}" + (f"_{args.tag}" if args.tag else ""))
    run_dir.mkdir(parents=True, exist_ok=True)

    cmd = build_args(cfg)

    meta = {
        "run_id": run_dir.name,
        "start_time": stamp,
        "command": cmd,
        "config": cfg,
        "host": {"machine": platform.node(), "os": platform.platform(),
                 "python": sys.version.split()[0]},
    }

    log(f"启动 UE，采集 {args.frames} 帧，运行目录 {run_dir}")
    csv_dir = Path(UPROJECT).parent / "Saved" / "Profiling" / "CSV"
    total_attempts = max(1, args.retries + 1)
    csv_path = None

    for attempt in range(1, total_attempts + 1):
        if attempt > 1:
            log(f"启动 UE（第 {attempt}/{total_attempts} 次）")
        attempt_ts = time.time()
        stdout_name = "stdout.log" if attempt == 1 else f"stdout_{attempt}.log"
        proc, timed_out, elapsed = launch_engine(cmd, run_dir / stdout_name, args.timeout)

        abnormal_exit = proc.returncode not in (0, None) and not timed_out
        log(f"引擎已结束，耗时 {elapsed:.1f}s，returncode={describe_returncode(proc.returncode)}，"
            f"超时强杀={timed_out}")
        if abnormal_exit:
            log("警告：引擎非正常退出，本次数据不可信")
        else:
            csv_path = find_csv(csv_dir, attempt_ts)
            if csv_path:
                break
            log("本次没有生成新的 CSV")

        # 连续拉起引擎时偶尔会撞上资源未释放（实测 returncode=3、无 CSV），给一次重试
        if attempt < total_attempts:
            log(f"{RETRY_DELAY_SEC}s 后重试")
            time.sleep(RETRY_DELAY_SEC)

    meta.update({"returncode": proc.returncode,
                 "returncode_desc": describe_returncode(proc.returncode),
                 "timed_out": timed_out,
                 "abnormal_exit": abnormal_exit,
                 "launch_attempts": attempt,
                 "elapsed_sec": round(elapsed, 1)})

    # 引擎日志先归档：采集失败时它是唯一能定位原因的物证
    engine_log = Path(UPROJECT).parent / "Saved" / "Logs" / "std1.log"
    if engine_log.is_file():
        shutil.copy2(engine_log, run_dir / "engine.log")

    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                       encoding="utf-8")

    if not csv_path:
        log(f"采集失败：{csv_dir} 下没有本次运行新生成的 CSV。"
            f"请检查引擎是否真正进入场景、CSVPROFILE 是否执行")
        return EXIT_NO_CSV

    archived, arch_attempts, csv_md5, raw = archive_csv(csv_path, run_dir / "profile.csv")
    meta.update({"source_csv": str(csv_path), "csv_md5": csv_md5,
                 "archive_attempts": arch_attempts})
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    if not archived:
        log("采集失败：CSV 归档不可信（没有拿到可解码且回读一致的副本），不采用本次数据")
        return EXIT_NO_CSV

    # 用归档的那份字节做分析：报告里的数字必须能从归档文件原样复现
    result = analyze(run_dir / "profile.csv", WARMUP_RATIO, raw)
    result["run_id"] = run_dir.name
    result["timed_out"] = timed_out
    result["abnormal_exit"] = abnormal_exit
    result["csv_md5"] = csv_md5
    result["csv_archived"] = archived

    if abnormal_exit:
        note = f"引擎异常退出（returncode={describe_returncode(proc.returncode)}）"
        if result["verdict"] == "valid":
            result["verdict"] = "invalid"
            result["reason"] = f"{note}，本次数据不可信，请重跑"
        else:
            result["reason"] = f"{result.get('reason', '')}；{note}"

    print_report(result)
    write_reports(run_dir, result, meta)
    log(f"报告已归档：{run_dir}")

    return EXIT_OK if result["verdict"] == "valid" else EXIT_INVALID


if __name__ == "__main__":
    sys.exit(main())
