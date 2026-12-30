# 单目标回放与伤害核对

以下命令在模拟器仓库根目录执行。自定义面板需要提供 profile.json，跨版本对比需要提供可信的调度器 ZIP。

```powershell
uv run --locked ap-sim replay --damage
uv run --locked ap-sim replay --scenario shalle_abby_luruka_multiphase --report reports/shalle.json
uv run --locked ap-sim replay --profile profile.json --report reports/all.json
uv run --locked ap-sim replay --verify
uv run --locked ap-sim bench --suite all
uv run --locked ap-sim bench --suite all --save reports/before.json
uv run --locked ap-sim bench --suite all --compare reports/before.json
uv run --locked ap-sim bench --suite base --compare-zip reports/scheduler.zip
```

`ap-sim bench` 支持 `base` / `long`（60s 双破防、90s 三破防）/ `stress`（空印记、0 能量、切人 CD 1.5s、每 7s 闪光抢占）/ `break`（45s 破防时机扫描）/ `matrix`（55 主流配队 60s 实战面板）/ `all`，可配合 `--filter`、`--dps-char`、`--real-panel`、`--max-empty`、`--max-regression-pct` 快速迭代调轴；`--compare-zip` 在带超时的独立子进程中运行，并会自动拒绝 `BEHAVIOR_REGISTRY` 为空的空白模板包（如 `event_scheduler_pure`）。

默认是零弦、技能等级 10、攻击力 100、基础暴击率 0、额外暴伤 50% 的对照面板。目标默认无防御、抗性和额外破防乘数，减防和穿透有状态记录，在该目标上没有数值收益。横向比较要使用同一面板、同一目标、同一时间窗，先检查 excluded。不能把默认 DPS 解释成游戏跳字。

## 输入示例

以下数值仅演示格式，按实际面板修改。比例以 1 表示 100%，q_pct 和 overload_pct 用攻击力百分数，100 表示一倍攻击。未配置时这两项单列，不计入总量。interval 是同一角色相邻有效普攻的最短秒数，默认 0.20。level 为当前角色所有主动技能统一等级，取 1 到 12。overload 为基础超限强度，供兰香子被动使用。目标 defense_ratio 是有效防御与防御常数之比，需通过相同条件下的伤害校准。

```json
{
  "panels": {
    "Shalle": {"atk": 1000, "crit": 0.5, "crit_bonus": 1, "level": 10, "bonus": 0.2, "penetration": 0.1, "frame_limited_normals": true},
    "Luruka": {"base_hp": 16000}
  },
  "target": {
    "defense_ratio": 1, "resistance": 0.1, "broken_multiplier": 1, "unit": 0, "collision": 0,
    "element_multipliers": {"风": 1.2, "雷": 0.85}
  }
}
```

`target.element_multipliers` 可选，按每一段实际伤害的属性指定目标承伤倍率。键为雷、暗、水、冰、木、风、光、地、火，值为非负有限数。示例中风伤乘 1.2，雷伤乘 0.85，未列属性乘 1。超限按实际消耗的属性结算，真实伤害不受影响。倍率独立于 `unit` 和 `collision` 的弱点系数，需自行给出合并后的属性倍率，避免重复计入克制。可从 `hits[].factors.element` 复核。

对比连点节奏时，可在角色面板开启 `frame_limited_normals`。每次有效普攻后，下一击至少要等该段的 `step_secs` 与面板 `interval` 中较长的一项。过早的输入照常占用时间，但不推进连段、伤害、能量或资源。换人后重新计算。默认关闭，缺少分段数据时只用 `interval`。这是保守估算，未模拟特殊连击、提前取消或动作加速对可命中时间的影响。

在 `dynamic_boss_break` 场景，可用角色面板的 `stagger_multiplier` 比较不同装备的削韧效率。默认值为 1，设为 1.15 表示该角色的有效普攻、重击和技能各多累计 15% 的架势伤害。奇波技能按施放者计算，切人时退场技和入场技各用对应角色的倍率。破防期间不累积下一次破防进度。倍率须为非负有限数，0 可模拟没有削韧贡献的角色。此项直接作用于模拟器的基础削韧估值，未代入实际装备叠加公式，也不直接改变伤害数值或脚本指定的破防事件。

## 结算约定

- 只对确认成功的技能结算。E、R、星携技在确认时，重击在松开时，普攻按有效输入结算。按键过滤同时约束连段、弹药与伤害。整套普攻总倍率按段均分。明确给出周期的法阵、闪电球、木棺和活力之灵按时间队列处理。未取得独立命中帧的多段技能按总倍率聚合，默认单目标全中。按描述估计蓄力档位，长按阈值只用于识别输入。
- 伤害区间为 [0, 场景时长)，动作可能晚于结算终点结束。同一时刻先处理已排入的周期事件，再处理场景脚本，最后处理新动作。覆盖窗口左闭右开，同名效果整组刷新并限制层数。破防由场景脚本指定，趁胜追击仅在破防期对非超限伤害生效，恢复清层。星携技按独立冷却处理。默认未推断受击、种子拾取、奇波搭配、武器或装备被动。
- 普通期望伤害按攻击力 × 描述倍率 × 攻击加成区 × 伤害加成区 × 易伤区 × 防御系数 × 抗性系数 × 弱点倍率 × 破防系数 × 暴击期望。防御系数为 1 / (1 + defense_ratio × 剩余防御比例 × 剩余未穿透比例)。暴击期望为 1 + 封顶暴击率 × 额外暴伤。同区相加、异区相乘及生效顺序均属估算。真实伤害只取攻击区。自定义超限按消耗触发次数计算，不暴击，不吃非超限易伤。部分强度加成只记录状态。
- coverage.seconds 统计有效窗口并集，破防限定效果截取破防交集。events 为带有该效果的结算笔数。damage_share 代表这些笔数的伤害占比，不能相加，也不是移除 Buff 后的损失。state 只跟踪时间。hits 可核对技能 ID、倍率、各乘区及 Buff 层数。overloads 保留消耗记录。excluded 给出未计入项，未包含所有未知机制。

## 数据版本和重建

### 从 OK-AP 资源重建

回放、基准测试、故障注入和 Python 仿真都会在首次读取时自动生成战斗数据，无需预先执行同步命令。仓库和发布包均不携带解包数据。默认复用当前 OK-AP 子模块及其资源工具，可用 `--repo-root` 或 `AP_REPO_ROOT` 指定已有工作区。

模拟器源码仓库使用 `cache/combat/`，独立安装时使用 `%LOCALAPPDATA%\ok-ap-combat-simulator\combat`。环境变量 `AP_SIM_CACHE_DIR` 可指定其他位置。战斗表按国服主表版本、Unity 版本、缓存格式隔离，读入前校验文件摘要。程序先读内存，再读本地战斗表。只有缓存不可用时才调用 OK-AP，普通仿真不会生成 ZIP 或额外的解包目录。

1. 复用 OK-AP 国服版本选择与 `GameResources` 的清单、下载、校验和缓存机制。首次运行需要能访问游戏 CDN，当前版本的冷缓存约 378 MB。默认缓存位于 OK-AP 的 `cache/game_cdn/`，`--cache` 可指定独立目录。
2. 从 `hero_battle_info.skillSystem` 取得技能集合，按 `skill_level.skillId` 读取各级倍率和消耗，再用 `subSkillId` 关联 `skillsub_logic.skillId` 取得冷却与充能。星临者使用 199001。通过 Unity 配置核对全局战斗参数、弱点倍率和公式 ID。国服主表 36013498 与 Unity 清单 35950337 对应 23 个角色和 266 条公式。第 4 条公式的攻击倍率表达式必须与模拟器一致。
3. 从 `AzurConfig` 的技能控制表读取默认分支，解析动作轨道、取消窗口、镜头、命中、入场和退场事件。当前支持 v6 布局和每秒 60 帧。普攻读取连续的 01 至 05 槽位，动作间隔限制在 8 至 54 帧之间。命中时点按同帧合并，弹道飞行与召唤物实际伤害时间可能不同。
4. 手动运行 `sync-data` 时，使用候选数据和 OK-AP 内置默认调度器运行全部基准场景，生成 `golden_behavior_traces.json`。`AP_SCHEDULER` 不参与录制。资源缺失、结构不符、公式校验失败或回放异常都会中止更新。两份输出先在目标目录暂存，替换文件失败时恢复已经替换的文件。

### 切换版本

默认使用 OK-AP 的 `RELEASES["cn"]`。可指定 `--version 主表版本:Unity版本`。只给主表编号时，已锁定的主表使用 OK-AP 配套的 Unity 编号，其他主表默认两包同号。`--install` 从国服 PC 安装目录的清单识别两套版本号，资源仍由 OK-AP 的缓存与 CDN 提供。两个选项互斥。配合 `--write` 使用时，将选择保存到本地 `active.json`，后续仿真沿用此版本。直接运行 `sync-data --write` 恢复跟随 OK-AP。

```powershell
# 先生成候选文件，查看差异。换版本时将示例编号替换为目标版本
uv run --locked ap-sim sync-data --version 36013498:35950337 --output-dir reports/candidate
git diff --no-index -- cache/combat/cn/36013498-35950337/v1/replay_data.json reports/candidate/replay_data.json

# 审核后更新技能表和基线，再按同一版本复核
uv run --locked ap-sim sync-data --version 36013498:35950337 --write
uv run --locked ap-sim sync-data --version 36013498:35950337 --check
uv run --locked python -m unittest discover -s tests
```

`sync-data` 默认复用对应版本的战斗缓存，并将候选文件写到 `reports/`。`--refresh` 强制重新提取，`--write` 才会更新并启用缓存。`--check` 从 OK-AP 资源重新提取并与战斗缓存和基线对比，返回 0 表示一致，1 表示有差异或缺少缓存，2 表示输入或提取错误。`--check` 和 `--raw-dir` 也会复用 OK-AP 的资源缓存。首次运行集成测试可能需要联网。

**版本兼容范围**取决于资源结构和仿真规则。36013498 沿用历史基线的轨道选择与估算，例如源千代与夏儿的大招取消帧、兰香子的召唤物命中帧、芃芃的大招演出时间。详见 `combat_frames.py`。其他表版本按自身默认分支的事件和时长计算。升级后需复核特殊角色的倍率索引、触发条件和时间轴。新增角色的技能表可自动提取，角色专属伤害逻辑仍需单独实现。生成黄金基线可以记录新版本的行为，不能证明新估算与实机一致。

### 可选的离线转换

通常只需运行仿真。需要在其他环境复查提取结果时，可以用 `--raw-dir` 将精简输入导出到空目录，再将 ZIP 和配置目录传给 `build-data`。导出的 ZIP 记录主表和 Unity 版本以及配置文件校验值，混用不同批次的配置会报错。

```powershell
uv run --locked ap-sim sync-data --version 36013498:35950337 --raw-dir reports/exports/36013498
uv run --locked ap-sim build-data reports/exports/36013498/combat_36013498.zip reports/exports/36013498/configs --check
```

省略 `--check` 时，`build-data` 默认将转换结果写到 `reports/replay_data.json`，可用 `--output` 更换位置。加 `--check` 会与当前运行数据比较，缺少缓存时会自动生成。
