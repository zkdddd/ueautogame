# ueautogame

UE 5.8 的第三人称模板工程 + 一套自建的 **UE 性能自动化跑测工具链**。

跑测工具能从命令行拉起引擎、采帧、归档、判定、出报告，并按场景维护基线阈值。

## 目录结构

```
.
├─ Config/                     工程配置
├─ Content/                    关卡与资源
│  ├─ ThirdPerson/             主关卡 Lvl_ThirdPerson
│  ├─ Variant_Combat/          战斗变体 Lvl_Combat
│  ├─ Variant_Platforming/     平台跳跃变体 Lvl_Platforming
│  └─ Variant_SideScrolling/   横版变体 Lvl_SideScrolling
├─ Source/std1/                工程 C++
│  ├─ PerfAutoPilot.h/.cpp     ★ 自动巡航（性能跑测专用）
│  └─ ...                      模板自带的角色 / GameMode / 变体
├─ Tools/PerfAuto/             ★ 性能跑测工具链
│  ├─ run_case.py              单场景跑测：采 → 判 → 存 → 出报告
│  ├─ baseline_summary.py      基线汇总 + 生成分场景阈值
│  ├─ thresholds.json          门禁阈值（按场景分组）
│  ├─ 手工基线数据.csv          3 场景 × 3 轮原始记录
│  ├─ 性能场景规格书.md         场景定义与指标口径
│  ├─ progress.md              当前进度与结论
│  └─ data/                    跑测产物（不入库）
└─ std1.uproject
```

## 自动巡航（PerfAutoPilot）

`Source/std1/PerfAutoPilot.*` 里是一个 `UPerfAutoPilotSubsystem`（WorldSubsystem，不需要改关卡）：

- 进入关卡后接管玩家 Pawn，让角色沿半径约 23m 的圆周持续行走
- 转向 15°/s（24 秒一圈），行走速度由角色自身 `MaxWalkSpeed` 决定
- 目标朝向 = 起始朝向 + 角速度 × 时间，**由时间驱动而非帧率驱动**，保证各轮路线一致
- 控制台 `t.PerfAutoPilot 0` 可关闭

它解决的问题：没有输入设备时，场景会一直停在出生点，测出来的是「某个视角」而不是场景负载。
实测同一关卡站着不动是 GPU-bound（GPU 29ms / Game 11ms），走动起来变成 CPU-bound（Game 25ms / GPU 13ms）。

## 编译

```bash
"G:\UE_5.8\Engine\Build\BatchFiles\Build.bat" std1Editor Win64 Development \
  -Project="G:\Unreal Projects\std1\std1.uproject" -WaitMutex
```

## 跑测

```bash
cd Tools/PerfAuto

# 单场景一次
python run_case.py --frames 2400 --map /Game/ThirdPerson/Lvl_ThirdPerson --scene TP-01 --tag r1

# 3 场景 × 3 轮基线
python run_case.py --frames 2400 --map /Game/Variant_Combat/Lvl_Combat --scene CB-01 --tag cbm1

# 汇总基线、重算阈值
python baseline_summary.py
```

产物在 `Tools/PerfAuto/data/run_<时间>_<tag>/`：`profile.csv`、`engine.log`、`report.json`、`report.md`、`report.html`。

退出码：`0` 成功 / `2` 采集失败 / `3` 数据无效 / `4` 配置失败，可直接接 CI。

## 当前状态

- 3 个场景（TP-01 / CB-01 / PF-01），自动巡航，3 轮基线
- 阈值按场景分组、按指标单独算 δ（上限 10%），9 次基线零误报
- 下一步：数据入库（SQLite）+ 趋势看板

细节见 `Tools/PerfAuto/性能场景规格书.md` 与 `progress.md`。
