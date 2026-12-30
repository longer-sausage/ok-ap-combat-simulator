# OK-AP Combat Simulator

离线运行 [OK-AP](https://github.com/longer-sausage/ok-ap) 的战斗调度器和角色逻辑。仿真器用虚拟时钟、预设事件和模拟输入生成动作时间轴，支持伤害估算、调度器对比、故障注入和帧序列回放。运行内置场景无需启动游戏。

## 快速开始

使用 Windows x64、CPython 3.12 和 uv。在模拟器仓库根目录运行。若 `vendor/ok-ap` 已经指向现有的 OK-AP 工作区，直接执行以下命令。首次仿真自动生成战斗数据。若本机没有缓存，需要联网从游戏 CDN 获取资源。

```powershell
uv sync --locked
uv run --locked ap-sim replay --verify
uv run --locked ap-sim bench --suite base
```

首次检出且没有本地 OK-AP 时，先运行 `git submodule update --init vendor/ok-ap`。Python 依赖由模拟器自己的 `pyproject.toml` 和 `uv.lock` 管理。`uv run --locked python -m ok_ap_combat_simulator` 与 `uv run --locked ap-sim` 使用同一个入口。

## 复用本机 OK-AP

Git 在 `vendor/ok-ap` 记录 OK-AP 的提交。当前开发机用 Windows 目录联接复用同级 `OK-AzurPromilia` 工作区。联接会反映该工作区的未提交修改和分支切换，`git submodule status` 可检查实际提交。此处的本地 Git 配置将 `submodule.ok-ap.update` 设为 `none`，常规子模块更新会跳过它。

**联接与原仓库共享同一份文件和 Git 目录。** 请在原仓库管理分支和版本。避免从模拟器执行 `git submodule absorbgitdirs`、`deinit`、强制检出或递归清理联接目录。子模块地址和提交可以随模拟器提交，联接及本机配置仅在本机生效。

要在另一台已有 OK-AP 的机器上复用工作区，可在初始化子模块前建立联接。以下命令适用于 `vendor/ok-ap` 尚不存在的情况。

```powershell
$repo = (Resolve-Path ..\OK-AzurPromilia).Path
git submodule init vendor/ok-ap
git config --local submodule.ok-ap.update none
New-Item -ItemType Directory -Path vendor -Force | Out-Null
New-Item -ItemType Junction -Path vendor\ok-ap -Target $repo
git submodule status
```

也可以用 `--repo-root` 临时指定工作区，或设置 `AP_REPO_ROOT`。命令行指定的目录优先，其次是环境变量，最后才查找子模块。显式路径无效时会直接报错。OK-AP 使用顶层 `src` 包，每个 Python 进程只加载一个工作区。

## 常用命令

```powershell
# 单场景动作、站场分布和决策追踪
uv run --locked ap-sim replay --scenario morwyn_mitty_starborn_quickswap --gantt --explain

# 逐笔伤害与增益覆盖
uv run --locked ap-sim replay --scenario shalle_abby_luruka_multiphase --report reports/shalle.json

# 保存快照，随后与修改后的调度器比较
uv run --locked ap-sim bench --suite all --save reports/before.json
uv run --locked ap-sim bench --suite all --compare reports/before.json --max-regression-pct 5

# 固定随机种子模拟吞键、冷却确认延迟和视觉抖动
uv run --locked ap-sim faults --suite base --runs 10 --seed 42

# 在多种配队下，额外模拟每次切人按键有 30% 概率被吞
uv run --locked ap-sim faults --suite matrix --runs 3 --seed 42 --switch-swallow 0.30

# 让每个槽位依次倒地、恢复，每种配队和倒地槽位组合各跑一场
uv run --locked ap-sim faults --suite matrix --knockout --runs 1 --seed 42
```

`--knockout` 保留原场景的破防和闪光事件。在仿真时长的 20% 处，下一名队员接替出战，指定槽位倒地，在 60% 处恢复。报告中的 `knockout_blocked` 统计切人时目标已倒地而被拦下的请求，包含确认途中才倒地的情况。若多次请求同一倒地队员，请检查调度器筛选逻辑。

倒地和恢复由时间轴指定。模拟器会阻止已倒地的角色入场，是否提前跳过该角色取决于当前加载的 OK-AP 调度器。对比两个版本时，保持配队、种子和事件时序一致，分别检查 `knockout_blocked`、轨迹违规和异常数。常规场景另用 `bench --suite all --compare` 核对每支队伍的输出、空切和空转。模拟结果无法预测实机的受击、治疗或通关概率。

`--switch-swallow` 默认为 0，取值范围为 0 到 1。切人途中出现外部换人或目标临时不可切时，模拟器会重新核对当前角色和目标。按键被吞会按间隔重试，只有实际换人时才结算入场效果。超过切人时限的试验会报告异常并保留吞键次数。报告中的 `switch_swallowed` 表示被吞的切人按键数，`switch_stiff_swallowed` 表示入场僵直期间被吞的动作数。

`replay`、`bench` 和 `faults` 接受 `--scheduler` 或 `AP_SCHEDULER`，默认加载 `src.combat.default_scheduler`。可以传入模块名、`模块名:类名`、目录或 ZIP。目录和 ZIP 支持相对导入，调度器需提供 `step()` 或 `step(frame=...)`。`bench --compare-target` 和 `--compare-zip` 在有超时限制的子进程中执行对比目标。所有调度器都能执行 Python 代码，请仅加载可信来源。

`bench` 提供 `base`、`long`、`stress`、`break`、`matrix` 和 `all`。用 `--filter` 按名称筛选，用 `--dps-char` 指定主输出角色。完整选项见各子命令的 `--help`。伤害面板、结算口径和数据重建见[单目标回放与伤害核对](docs/replay_damage.md)。

## Python 接口

```python
from ok_ap_combat_simulator import SimWorld, build_scenarios, load_scheduler

with load_scheduler("src.combat.default_scheduler") as scheduler:
    result = SimWorld(build_scenarios()[0], scheduler=scheduler).run()
    print(result["summary"]["digest"], result["damage"]["dps"])
```

每个 `SimWorld` 独立管理战斗状态和时钟。同一个 `LoadedScheduler` 可以用于多次仿真。Python 接口默认使用内置调度器，切换时显式传入 `scheduler`。`AP_SCHEDULER` 只影响命令行。用 `with` 加载外部目录或 ZIP 时，退出上下文会清理临时模块和解压文件。

可以用 `ScenarioSpec.timeline` 回放队员倒地和恢复。槽位从 0 开始。出战角色倒地时，先用同一时刻的 `external_switch` 指定画面中实际接替的队员。切人过程中若目标倒地，模拟器立即中断这次切换，不结算入场。恢复后仍由调度器决定是否切回。`rotation` 记录实际出场顺序，`switches` 仅统计调度器完成的切换。系统换人打断的回合和被动接替的回合均不计入空切。以下时间和槽位仅作示例。

```python
from ok_ap_combat_simulator import ScriptedEvent

timeline = (
    ScriptedEvent(8.0, "external_switch", {"slot": 1}),
    ScriptedEvent(8.0, "knockout", {"slot": 0}),
    ScriptedEvent(20.0, "revive", {"slot": 0}),
)
```

## 运行时缓存

直接运行回放、基准测试、故障注入或 Python 接口即可。首次用到战斗表时，模拟器会按以下顺序查找数据。

1. 同一进程优先复用内存中的数据。新进程先校验模拟器本地的技能表和版本信息，命中后直接读取。
2. 缓存缺失或校验失败时，复用 OK-AP 的 `cache/game_cdn/` 生成技能表和动作帧。多个进程同时首次运行时共用同一把版本锁。
3. 缺少对应的资源包时，OK-AP 才会从游戏 CDN 下载。当前版本从零开始约需 378 MB。有有效战斗缓存时可以离线运行。

源码仓库默认使用 `cache/combat/cn/<主表版本>-<Unity版本>/v<缓存格式>/`。独立安装后默认使用 `%LOCALAPPDATA%\ok-ap-combat-simulator\combat` 下的相同版本结构。设置 `AP_SIM_CACHE_DIR` 可更换战斗缓存根目录。CLI 和 Python 接口共用缓存。解包文件、运行表、回放轨迹和缓存都不进入 Git、源码包或 wheel。

### 切换版本和手动重建

默认跟随 OK-AP 锁定的国服版本。日常使用无需手动同步。以下命令可用于切换版本、复核结果或重新提取。

```powershell
# 从 OK-AP 重新提取，核对现有缓存，保留原文件
uv run --locked ap-sim sync-data --check

# 按主表和 Unity 版本启用本地缓存
uv run --locked ap-sim sync-data --version 36013498:35950337 --write

# 从国服安装目录识别版本，目录按本机实际位置替换
uv run --locked ap-sim sync-data --install 'D:\Games\AzurPromilia' --write

# 恢复跟随 OK-AP 的锁定版本，强制重新提取
uv run --locked ap-sim sync-data --refresh --write
```

**`--write` 会启用所选缓存，并用默认调度器重新录制该版本的回归基线。** 未指定 `--write` 或 `--check` 时，候选文件默认写入 `reports/`。可通过 `--cache` 选择 OK-AP 下载缓存目录。详细规则见[战斗数据更新说明](docs/replay_damage.md#数据版本和重建)。

## 回归与开发

`replay --verify` 优先比较本地完整基线。初次验证默认版本时，先比对来自 OK-AP `1fe88438` 默认调度器的 10 个场景摘要，通过后才缓存完整轨迹。摘要涵盖动作、指标和伤害，出现偏移会返回退出码 1。其他版本需通过 `sync-data --version ... --write` 录制基线，或用 `--golden` 指定已有参考文件。

自定义基线和可选导出文件可放在 `reports/`。使用 `--golden` 指定基线文件。集成测试沿用仿真的缓存策略。

```powershell
# 录制到独立文件，保留现有基线
uv run --locked ap-sim replay --record --golden reports/candidate.json
uv run --locked ap-sim replay --verify --golden reports/candidate.json

uv run --locked python -m unittest discover -s tests
uv run --locked ruff check .
uv run --locked ruff format --check .
uv build
uv run --locked python tools/check_dist.py
```

| 位置 | 职责 |
| --- | --- |
| `src/ok_ap_combat_simulator/host.py`、`scheduler_loader.py` | 选择宿主工作区，加载调度器及其元数据 |
| `engine.py`、`_runtime.py`、`scenarios.py` | 驱动虚拟时钟，适配宿主战斗、角色和任务，定义场景 |
| `game_data.py`、`resources.py`、`damage.py` | 读取技能表，更新战斗资源，结算伤害 |
| `golden.py`、`trace.py`、`invariants.py` | 比较基线、记录决策并检查不变量 |
| `suites.py`、`benchmark.py`、`fault_injection.py`、`frame_replay.py` | 构造测试套件、对比结果、注入故障、回放帧序列 |
| `cli.py`、`reporting.py` | 命令行和报告输出 |
| `extract_data.py`、`skill_archive.py`、`combat_frames.py` | 读取 OK-AP 资源，解析技能时间轴，提取动作帧 |
| `sync_data.py`、`build_data.py` | 校验并更新两份运行数据，支持离线导入与导出 |
| `data_cache.py` | 按版本定位缓存、校验完整性并协调并发生成 |
| `tests/` | 单元测试、临时样本和宿主集成测试 |
| `tools/check_dist.py` | 检查源码包和 wheel 中的数据文件 |

项目通过 `uv_build` 构建，默认安装提取依赖。安装 wheel 后请用 `--repo-root` 或 `AP_REPO_ROOT` 指定已有的 OK-AP 源码目录。
