# MC-AI-Builder V1.2–V1.3 极限压榨工程白皮书与多层定量基准报告

> **工程语境与方法论声明**：本报告系统记录 `MC-AI-Builder` 在**真实生存规则**（Minecraft 1.20.1 + Forge 47.4.20 + **387 个 BMC4 模组** + `FakePlayerEntity` 真实碰撞/背包/射线右键交互，**零瞬移、零创造模式、零直接 `setBlock` 作弊**）下，从 V1 基线演进至 V1.3 极限压榨引擎及双脑（`GPT + Gemini`）分层反射智能体的完整机理推导、算法实现、Sim-to-Real 几何拓扑不变量及全链路定量基准。
>
> **评估口径严格区分**：
> 1. **离线仿真（Layer 2 JUnit 微基准 / Layer 3 `CpuConstructionSimulator` 纯 CPU 仿真）** vs **真实 387-Mod BMC4 生存实机（Layer 4/5 + Anvil `.mca` 磁盘核验）**；
> 2. **步行距离压缩（Travel Distance Reduction）**（衡量空间调度与物流路径效率）vs **端到端墙钟吞吐率（Wall-Clock Throughput, `blk/s`）**（综合反映运动学速度、同 Tick 连放、工具加速挖掘、多箱补给与服务端 Tick 开销）。

---

## 1. 执行摘要与核心定量指标（Executive Summary & Headline Metrics）

在 V1 基线中，5,973 格山地建筑《折岚庄园》（M11）在真实 BMC4 生存实机上耗时 **`9,242.65 s`（`2h 34m 02.6s`）** 仍于 `5,952 / 5,973`（`99.65%`）处因高位书架站位不可达暂停，单箱往返高达 **`83` 趟**，均块步行距离 `3.372` 格。通过将 22 篇机器人学/体素寻路/具身智能文献的核心机理（详见 [embodied-construction-optimization-research.md](embodied-construction-optimization-research.md)）与 Minecraft 1.20.1 底层物理和 `BuildPerformance` 实机遥测闭环结合，V1.2–V1.3 完成了三项决定性突破：

1. **揭示并攻克 `Mob.setSpeed()` 二次方运动学衰减与 `WatchOwnerGoal` 转头劫持**：定位 V1.2 悬崖实测中 `navigating` 占总耗时 `78.7%`（均速仅 `2.41 m/s`）的根因，在严格满足离散制动包络（$R_{\text{brake}} = 2.0\text{ m}$）与脚手架/窄檐禁跑约束下，实机有效导航速度提升 **`1.50×–1.57×`**，配合机会主义预装 `iron_shovel` 将纯拆架挖掘耗时压降 **`15.6×`**。
2. **微秒级三维搜索剪枝、多箱近邻扫掠与同 Tick 2 块连放**：`ThreadLocal<SearchScratch>` 纪元时间戳 $O(1)$ 清零、`LocalDistanceField` 测地势场缓存、解析背面剔除 + 3D DDA 射线、`detourLimit` 封顶中心站位集合覆盖、多箱近邻 TSP 扫掠与 `canAttemptStationaryBurst()` 协同落地，使 5,973 格 M11 实机 `stance_search` 均值降至 **`6.6 µs`**（`710,862` 次采样仅耗时 `4.706 s`），供料往返从 **`83` 趟锐减至 `7` 趟（`-91.6%` / `11.86×`）**。
3. **补齐 7 条 Sim-to-Real 拓扑几何不变量 + 双脑四阶确定性接地反射闭环**：实现 M11 **5,973 / 5,973（`100.00%`）单次无中断零暂停生存完工**，Anvil `.mca` 磁盘 7 区块 **0 错位**核验通过；端到端墙钟时间缩短至 **`5,224.50 s`（`1h 27m 04.5s`）**，节省 **`4,018.1 s`（`1h 06m 58.1s`，`-43.5%`）**；悬崖档案馆（`1,581` 格）审查加固终版进一步突破 20 分钟大关至 **`1,178.32 s`（`19m 38.3s`，`-40.1%`，`1.342 blk/s` / `80.5 blk/min`，为 V1 基线吞吐的 `2.08×`）**；全工程库 **7 栋接地正式建筑实现 `7 / 7`（`100%`）无头生存一次完建（累计落位 `8,695` 格，0 残留脚手架）**。

### 核心里程碑对比总表（真实 387-Mod BMC4 生存实机）

| 基准场景与版本 | 完工进度 / Anvil `.mca` 核验 | 端到端墙钟耗时 | 吞吐率 (`blk/s`) | 相对提速 / 墙钟缩减 | 补给往返趟数 | NPC 累计步行（均步/块） | 脚手架回收 / 门复位 | 实机 `observed_tps` |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **V1 M11 基线**（5,973 格） | `5,952 / 5,973` (`99.65%`, 暂停于 `[-12,11,5]`) | `9,242.65 s` (`2h 34m 02.6s`) | `0.644` | 基线 (`1.00×`) | `83` 趟（单箱） | `20,072.60` (`3.372`) | `0` 残留 / `44/44` | 未开启 Profiler |
| **V1.1 Cliffside 基线**（1,581 格） | `1,581 / 1,581` (`100%`, `.mca` 6 区块 0 错位) | `1,968.38 s` (`32m 48.4s`) | `0.803` (`0.802` 净置) | `1.25×` vs V1 M11 | `3` 趟（多箱） | `3,223.94` (`2.042`) | `0` 残留 / `11/11` | 未开启 Profiler |
| **V1.2 Cliffside 遥测探针**（1,581 格） | `1,581 / 1,581` (`100%`, `.mca` 6 区块 0 错位) | `1,965.04 s` (`32m 45.0s`) | `0.805` | 暴露导航/拆架瓶颈 | `3` 趟（多箱） | `3,707.00` (`2.345`) | `190/190` / `11/11` | `20.005` |
| **V1.3 Cliffside Turbo 初版**（1,581 格） | `1,581 / 1,581` (`100%`, `.mca` 6 区块 0 错位) | `1,209.92 s` (`20m 09.9s`) | `1.307` (`78.4 blk/min`) | `-38.5%` vs V1.1 / `2.03×` vs V1 | `3` 趟（多箱） | `3,384.90` (`2.141`) | `164/164` / `11/11` | `20.013` |
| **V1.3-Final Cliffside 审查加固终版**（1,581 格） | **`1,581 / 1,581` (`100%`, `.mca` 6 区块 0 错位)** | **`1,178.32 s` (`19m 38.3s`)** | **`1.342` (`80.5 blk/min`)** | **`-40.1%`（省 `790.1s`） / `2.08×` vs V1** | `3` 趟（多箱） | **`3,278.88` (`2.074`)** | **`149/149` / `11/11`** | **`20.008`** |
| **V1.3-Final Medieval 微创治愈实机**（1,472 格） | **`1,472 / 1,472` (`100%`, `.mca` 磁盘 0 错位)** | **`1,091.36 s` (`18m 11.4s`)** | **`1.349` (`80.9 blk/min`)** | **历史死锁蓝图治愈 $\to$ `2.09×` vs V1** | `3` 趟（多箱） | **`3,212.23` (`2.182`)** | **`233/233` / `4/4`** | **`19.86`** |
| **V1.3 M11 单 pass 终版**（5,973 格） | **`5,973 / 5,973` (`100.00%`, `.mca` 7 区块 0 错位)** | **`5,224.50 s` (`1h 27m 04.5s`)** | **`1.143`** (`1.158` 含重封) | **`-43.5%`（省 `4,018.1s`） / `1.77×` vs V1** | **`7` 趟 (`-91.6%`)** | **`15,462.86` (`2.589`, `-23.0%`)** | **`533/533`（最高 23 格） / `30/30`** | **`19.92`** |

> **注**：V1.3 M11 单 pass 实机中 `BuildPerformance.execution_wall_ms = 5,224,502.19 ms`（`5,224.50 s`），测试脚手架外层轮询总计 `final_wall_seconds = 5,225.61 s`；因中途自动执行局部封檐开窗与复原（`reopenAccess` / `RECLOSE_CLUSTER_ID`），总落位动作 `placed = 6,052`、总挖掘 `removed = 129`，最终世界状态与蓝图 5,973 目标格 100% 匹配（含 `2` 处 `ConnectedStateMatcher` 允许的地形连接态自适应，`mismatch_count = 0`）。

---

## 2. 瓶颈解剖与 `Mob.setSpeed()` 二次方运动学推导（Bottleneck Anatomy & Kinematic Derivation）

### 2.1 V1.2 遥测探针揭示的“算法提速 ≠ 墙钟提速”悖论

在 V1.2 悬崖档案馆实机探针（`20261227-0516_v1-2-cliffside-speed_2371210f`）中，引擎已经落地了 `ThreadLocal<SearchScratch>` 剪枝、`LocalDistanceField`、解析背面剔除 + 3D DDA 以及 `canAttemptStationaryBurst()` 同 Tick 2 块连放（实测触发 **`483` 次同 Tick 2 块爆发** + **`649` 次 1-tick 连续落位**，`stance_search` 均耗时压缩至 **`0.0322 ms`**，全周期 `82,530` 次调用总计仅 `2.66 s`）。然而墙钟总耗时却仅从 V1.1 的 `1,968.38 s` 降至 `1,965.04 s`（仅省 `3.34 s`）。

开启 `BuildPerformance`（`-Dmcaibuilder.profile=true`）后的服务端活动墙钟分解彻底打破了“继续压榨搜索 CPU”的错觉：

| 活动分项 (`wall_ms_by_activity`) | V1.2 Cliffside 实测耗时 | 占比 | 根因诊断 |
| :--- | :---: | :---: | :--- |
| **`navigating`**（工地内站位转移） | **`1,544.55 s`** | **78.7%** | 步行 `3,723.73` 格耗时 `1,544.55 s`，等效均速仅 **`2.41 m/s`**（远低于正常玩家步行 `4.317 m/s` 与冲刺 `5.612 m/s`） |
| **`cleaning_scaffolds` + `mining`** | **`154.46 s`** (`121.83 + 32.63 s`) | **7.9%** | `190` 格泥土脚手架全程**徒手挖掘**（单块泥土徒手耗时 ~`0.75 s` / `15 ticks`，铁锹仅需 `0.15 s` / `3 ticks`） |
| `scheduled_wait` + `scaffolding` + `warehouse_return` + `working` | `263.94 s` | 13.4% | 正常施工冷却、搭架、回箱与落位交互 |

### 2.2 Minecraft 1.20.1 `Mob.setSpeed()` 二次方缩放定律严格推导

为何在 V1.2 中调用了 `moveTo(path, 1.15)` 甚至开启了部分冲刺，NPC 的实测平均速度仍被锁死在 **`2.41 m/s`**？源码级排查 `dev.duzo.players.entities.FakePlayerEntity`（`PlayersConfig.movementSpeed = 0.20`）与原版 `MoveControl.tick()` / `Mob.setSpeed()` / `LivingEntity.travel()` 揭示了一个隐蔽的**二次方速度塌缩机制**：

1. **属性基准差异**：普通玩家默认 `Attributes.MOVEMENT_SPEED = 0.10` 并直接由键盘输入单位向量 `zza = 0.98` 驱动；而 `FakePlayerEntity` 继承自 `PathfinderMob`，其默认基础属性为 **`PlayersConfig.movementSpeed = 0.20`**，通过 `MoveControl.tick()` 驱动：
   $$f_1 = m \cdot v_{\text{attr}}$$
   其中 $m$ 为传入 `setWantedPosition(..., m)` 或 `setSpeedModifier(m)` 的速度倍率，$v_{\text{attr}} = 0.20$（步行）或 $0.20 \times 1.30 = 0.26$（`setSprinting(true)` 注入 `+30%` 乘法修正器）。
2. **`Mob.setSpeed(f_1)` 的双重写入**：原版 `Mob.setSpeed(float speed)` 同时执行 `super.setSpeed(speed)` 与 `this.setZza(speed)`，导致输入向量为 $\vec{u} = (0, 0, f_1)$，其模长平方 $\|\vec{u}\|^2 = f_1^2$。
3. **`Entity.getInputVector()` 的未归一化二次方乘积**：在 `LivingEntity.travel()` 调用 `moveRelative(getFrictionInfluencedSpeed(0.6), u)` 时，对于普通实心方块（滑度 $s = 0.6$，地面阻尼因子 $\gamma_{\text{ground}} = 0.91 \times 0.6 = 0.546$），有：
   $$v_{\text{fric}} = f_1 \cdot \frac{0.21600002}{s^3} = f_1 \cdot \frac{0.21600002}{0.216} \approx f_1$$
   而 `Entity.getInputVector(u, speed, yRot)` 仅在 $\|\vec{u}\|^2 > 1.0$ 时归一化 $\vec{u}$；由于 $f_1 \in [0.15, 0.45] < 1.0$，输入向量**不被归一化**，直接按标量 $v_{\text{fric}}$ 缩放！于是每 Tick 注入的水平加速度冲量严格与 $f_1$ 成**二次方关系**：
   $$a_{\text{tick}} = \|\vec{u}\| \cdot v_{\text{fric}} = f_1^2 = (m \cdot v_{\text{attr}})^2$$
4. **稳态速度与离散滑行制动距离解析解**：在 20 TPS 离散时间步（`moveRelative` 注入 $a_{\text{tick}}$ $\to$ `move` 产生本 Tick 位移 $d_{\text{tick}}$ $\to$ 乘以阻尼 $\gamma_{\text{ground}} = 0.546$）下，稳态单 Tick 位移与等效米每秒速度为：
   $$d_{\text{tick}} = \frac{a_{\text{tick}}}{1 - \gamma_{\text{ground}}} = \frac{(m \cdot v_{\text{attr}})^2}{0.454}, \qquad v_{\text{ss}} = 20 \cdot d_{\text{tick}} \approx 44.053 \cdot (m \cdot v_{\text{attr}})^2 \;\text{m/s}$$
   切断推进力后的地面纯摩擦滑行距离为：
   $$D_{\text{slide}} = \frac{\gamma_{\text{ground}}}{1 - \gamma_{\text{ground}}}\, d_{\text{tick}} \approx 1.203\, d_{\text{tick}}$$

### 2.3 `WatchOwnerGoal` 转头劫持与 V1.3 标定速度档位表

除二次方缩放外，`FakePlayerEntity` 默认注册的 AI 目标池中包含 `WatchOwnerGoal` / `LookAtPlayerGoal` 与闲逛注视目标，导致行进期间每 Tick 持续覆写 NPC 头部与身体偏航角朝向附近玩家，直接破坏了 `FakePlayersWorker.alignedForSprint(pt)`（要求 $|\Delta \psi| \le 55^\circ$）的航向对准判定，反复打断冲刺态。

V1.3 在 `FakePlayersWorker.bind()` 中执行 **`npc.removeAllGoals(goal -> !(goal instanceof FloatGoal))`**（仅保留落水上浮 `FloatGoal`，空闲迎宾注视改由 `tickLife(true)` 显式接管），并依据上述二次方公式重新标定全套地面运动档位（`FakePlayersWorker.java`）：

| 运动工况（`FakePlayersWorker`） | 冲刺态 (`setSprinting`) | `v_attr` | 速度系数 `m` | `f_1 = m·v_attr` | 理论稳态速度 `v_ss` | 地面滑行 `D_slide` | 工程语义与安全边界 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **V1/V1.2 旧步行** (`voxelSpeed = 1.15`) | `false` | `0.20` | `1.15` | `0.2300` | **`2.33 m/s`** | `0.14 m` | 与 V1.2 实测均值 **`2.41 m/s`** 高度吻合（塌缩根因） |
| **V1.3 终端精准制动** (`remaining <= 0.60m` / `endDistance <= 0.55m`) | `false` | `0.20` | `1.12` | `0.2240` | **`2.21 m/s`** | `0.13 m` | 零超调进站与精准对中（`centeringGoal` `0.85` 兜底） |
| **V1.3 标定平坦快步** (`updateNativeSprint` / `dispatchNextVoxelSegment`) | `false` | `0.20` | `1.54–1.56` | `0.308–0.312` | **`4.18–4.29 m/s`** | `0.25–0.26 m` | 精准对齐原版生存玩家满速步行（`4.317 m/s`） |
| **V1.3 认证走廊冲刺巡航** (`flatRemaining > 1.75m` + `safeSprintAhead`) | `true` (`+30%`) | `0.26` | `1.42` | `0.3692` | **`6.00 m/s`** | `0.36 m` | 对齐原版玩家冲刺（`5.612 m/s`），留足 `R_brake = 2.0m` 安全裕度 |
| **脚手架 / 跳落边缘 / 空中微控** | 强制 `false` | `0.20` | `0.75 / 0.35` | `0.15 / 0.07` | 速度钳位 `±0.08 m/tick` | — | 满足不变量 I2–I3，窄檐与 1×1 脚手架零坠落 |

> **实机印证**：V1.3 落地后，Cliffside 导航总耗时从 `1,544.55 s` 骤降至 **`951.69 s`（`-38.4%`）**，含拐弯、上下楼梯与脚手架停顿的综合平均导航速度从 `2.41 m/s` 跃升至 **`3.61 m/s`（`1.50×`）**；5,973 格 M11 实机综合平均导航速度进一步达到 **`3.78 m/s`（`1.57×`）**。

---

## 3. 算法剪枝、空间调度与多箱物流架构（Algorithmic Pruning, Spatial Scheduling & Multi-Chest Logistics）

本节所有生产组件均直接映射自 [embodied-construction-optimization-research.md](embodied-construction-optimization-research.md) 调研的四大支柱 22 篇文献，并严格限定在真实生存物理约束之内：

### 3.1 `ThreadLocal<SearchScratch>` 纪元时间戳与 `LocalDistanceField` 测地势场（`VoxelPathfinder`）
- **理论来源**：*D\* Lite*（Koenig & Likhachev, 2002）、*RTSP Survey*（Alatartsev et al., 2015）中“真实无碰撞测地代价取代穿墙欧氏距离”的原则。
- **生产实现**（`forge/src/main/java/dev/mcaibuilder/bridge/sim/VoxelPathfinder.java`）：
  - **`ThreadLocal<SearchScratch>` + `PositionIndex` 纪元时间戳**：使用原始类型扁平数组（`long[] keys`, `int[] stamps`, `int[] values`, `double[] gScore`, `int[] heapSlots`）与重入安全守卫（`scratch.inUse` 冲突时降级临时分配）。每次搜索重置 `PositionIndex.clear()` 仅自增 `epoch++`，将原本每次寻路的 $O(V)$ 内存清零压缩为 **$O(1)$ 零分配重置**。
  - **可采纳破平局 3D A\* 与孤岛剪枝**：`SearchScratch.comesBefore()` 在相同 `f` 值下优先展开 `gScore` 更大的节点（向目标收敛），在 `48×48` 平坦高原将遍历探测数从 `11,376` 剪枝至 `383`（**`29.70×`** 探针削减）；多目标搜索前执行有界反向 BFS `isIsolatedTargetIsland()`（`ISLAND_BUDGET = 64`）快速拒绝不可达封闭岛屿。
  - **世界变更纪元 `LocalDistanceField` 缓存**：`FakePlayersWorker.localDistanceField(LiveVoxelView, origin)` 以 `(worldMutationEpoch, cachedFieldOrigin, cachedFieldPlayerBoxes)` 为键缓存半径 `24` 格的单源有界 Dijkstra 势场（每次放块/拆块/脚手架/开关门触发 `bumpWorldMutationEpoch()`）；单次势场构建替代 64 次独立 A\* 查询提速 **`17.25×`**（`24.175 ms -> 1.401 ms`），彻底消除穿墙欧氏距离误排导致的绕远路。

### 3.2 Swept-AABB 任意角走廊拉直与安全冲刺包络（`VoxelPathfinder.buildSprintCorridor`）
- **理论来源**：*Theta\**（Daniel et al., 2010）、*Lazy Theta\**（Nash et al., 2010）、*3D JPS + Safe Flight Corridors*（Liu et al., 2017）、*DWA / ICS / 梯形速度规划*（Fox et al., 1997; Fraichard & Asama, 2004; Bouraine et al., 2012; Biagiotti & Melchiorri, 2008）。
- **生产实现**（`VoxelPathfinder.buildSprintCorridor()` + `FakePlayersWorker.updateNativeSprint()` / `dispatchNextVoxelSegment()`）：
  - `CorridorFloor.isClear()` 以半宽 **`CORRIDOR_HALF_WIDTH = 0.38 m`**（含玩家碰撞半径 `0.30 m` + `0.08 m` 漂移裕量）在 $O(|\Delta x| + |\Delta z|)$ 内完成 2D 扫掠包围盒超覆盖检测，前瞻 `CORRIDOR_LOOKAHEAD = 64` 格将 `20×20` 庭院对角 `31` 节点阶梯折线压缩为 **`3` 个走廊航点**（起点 $\to$ 提前 `2.0 m` 的 `brakingPoint` 冲刺巡航点 $\to$ 精密进站终点）。
  - **门廊台阶 vs 悬崖区分**：`CorridorFloor.isUnguardedLedge()` 与 `FakePlayersWorker.guardedSprintCell()` 允许旁侧存在 `1` 格安全门廊台阶继续冲刺，但在旁侧出现 `> 1.5` 格（实机 `> 3` 格）无护栏跌落、楼梯、半砖、门洞（`1.85 m` 内）或临时泥土脚手架时强制降速为 `sprintSafe = false`。
  - **航向与通穿门限**：`COS_MAX_SPRINT_TURN_SQ`（$50^\circ$）校验连续段转角平滑度；中间通穿航点放宽至 `radius = 0.56 m`（冲刺）/ `0.42 m`（步行），终点前满足 `aimReady` 时直接触发早停并同步双实体 `npc`/`actor` 姿态锁（`lookAndSwing()`），消除冗余的 `20-tick` `centeringGoal` 蠕行。

### 3.3 解析背面剔除 + 3D DDA 射线与封顶中心站位集合覆盖（`VoxelReach` & `FakePlayersWorker.navigate`）
- **理论来源**：*Capability Maps*（Zacharias et al., 2007）、*Reachability Inversion / IRM*（Vahrenkamp et al., 2013）、*TSPN*（Gentilini et al., 2013）、*Mobile Robotic Brickwork*（Dörfler et al., 2016）。
- **生产实现**：
  - **解析背面剔除 + 3D DDA**（`VoxelReach.choosePlacementAim()` + `raycastFirstBlock()`）：在读取邻格方块状态前先通过 `isCoarseBackFaceCulled()` / `isBackFaceCulled()` 以点积 `< -0.05` 剔除背向眼睛的点击面，仅对正面支撑位掩码执行 Amanatides-Woo 3D DDA 射线步进（含体素棱/角精确平局枚举与 `OutlineBox` 门/活板门/半砖/灯笼精确亚体素碰撞框）。JUnit `1,000 / 1,000` 逐例等价核验零偏差，批量吞吐达 **`389,111 – 1,012,879 queries/s`**。
  - **绕路封顶中心站位集合覆盖（Detour-Capped Hub-Stance Set-Cover）**：在 `FakePlayersWorker.navigate()` 中，仅对测地距离满足 `dist <= minDist + 3.0`（`detourLimit`）的局部候选站位叠加共可达奖励 `score = dist - 0.75 * countQuickCoReachable(candidate, airUpcoming)`（扫描未来 `20` 个同阶段空气目标，半径 `4.25 m`）；在 `CpuConstructionSimulator` 中采用 `CO_REACH_MAX_DETOUR = 1.25`、`CO_REACH_BONUS_PER_TARGET = 0.80`。既吸收了 TSPN 一站多放收益，又从数学上防止为了多盖一两块远砖而绕大弯。

### 3.4 多箱近邻 TSP 扫掠、工具槽机会主义预装与同 Tick 2 块爆发（`Warehouse` & `ConstructionService`）
- **理论来源**：*CVRP*（Laporte, 1992）、*Long-Horizon Construction Assembly*（Hartmann et al., 2023）。
- **生产实现**：
  - **32 槽动态多箱扫掠**（`Warehouse.java` & `FakePlayersWorker.resupply()`）：将前瞻窗口扩至 **`FETCH_LOOKAHEAD_STEPS = 1,400`**、单品单趟上限提至 **`MAX_ITEM_PER_TRIP = 640`**（10 组）、单趟总搬运上限 **`TRIP_ITEMS = 1,792`**、跨阶段预装 **`NEXT_PHASE_ITEMS = 192`**，并固定保留 `RESERVED_UTILITY_SLOTS = 4`（垫脚泥土、镐、斧、锹/剪刀，空余 32 槽满载建筑主材）。下山到箱区后经 `nearbySweepStock()` 按最近邻距离（`CpuConstructionSimulator.orderChestsNearestNeighbor()`）连续扫掠 `16 m`（`distSqr <= 256.0`）内最多 **`8`** 个箱子并清理背包非当前窗口杂物（`evictToChestForSpace()`），将 M11 往返次数从 **`83` 趟骤降至 `7` 趟**。
  - **机会主义工具槽预装**：`FakePlayersWorker.resupply()` 在非拆建补给中自动检测若背包尚无铲子且箱区有 `IRON_SHOVEL` / `STONE_SHOVEL`（或泥土 `< 32`），将其顺带写入 `wanted` 预装；拆架 `mine()` 时由 `optionalToolSlot()` 自动切换铁锹，使 Cliffside 拆架纯挖掘耗时从 **`32.63 s` 降至 `2.09 s`（`15.6×`）**，`cleaning_scaffolds + mining` 合计从 **`154.46 s` 降至 `44.71 s`（`3.46×`）**。
  - **1-Tick 节拍、跨簇排空与同 Tick 2 块爆发**（`ConstructionService.java`）：将 `ACTION_INTERVAL_TICKS`、`NEARBY_PLACEMENT_INTERVAL_TICKS`、`CO_REACHABLE_INTERVAL_TICKS` 统一压至 **`1` tick**；`preferReachablePlacement()` 以 `128` 步前瞻跨簇排空当前站位就绪方块并引入 `directDeckDistance` 优先落位无需搭架的同层块；`canAttemptStationaryBurst()` 在前一步为静止合法放置且下一步满足同阶段、非双格门/花盆/重力块、非 `RECLOSE_CLUSTER_ID`、不遮挡脚手架列、不触发 `wouldSealOrBuryPending()` 时，**在同一个服务端 Tick 内连续执行第 2 次合法生存右键放置**（M11 实机触发 **`1,712` 次同 Tick 爆发** + **`2,537` 次 1-tick 落位**，占全部 6,052 次落位的 **`70.2%`**！）。

---

## 4. Sim-to-Real 拓扑与几何不变量（The 7 Real Failure Modes Caught & Solved）

离线仿真、全工程库多原型扫描与大规模 387-Mod 真实生存实机（尤其是 5,973 格《折岚庄园》复杂坡屋顶、1 格高阁楼封檐书架、23 格高空脚手架与 1,913 格《青穗塔》铜玻穹顶）的交叉验证，暴露并根治了 **7 类高隐蔽性几何/拓扑边界失效模式**（另配套 `escapeQuota = 4,096` 失败闭合密闭室逃生校验与楼梯双/三子盒面向精确 DDA 射线裁剪）。全部不变量均已固化为生产代码守卫与 JUnit 15 项永久回归测试：

| 编号 | 失效场景与真实症状 | 根因剖析 | 形式化不变量与生产代码落点 |
| :---: | :--- | :--- | :--- |
| **I-1** | **封檐开窗复原自阻断**（`reopenAccess` 拆开封檐放完书架后，复原块被误判为“封死未放目标”而死锁） | `ConstructionService.syncPendingPlacementCounts()` 将临时插入的复原步骤（`clusterId = "__reclose_access__"`）一并计入 `cachedPendingCounts`，导致 `wouldSealOrBuryPending()` 误以为内侧或外侧复原瓦片会封死彼此。 | **`RECLOSE_CLUSTER_ID` 计数隔离不变量**：`syncPendingPlacementCounts()` 与 `wouldSealOrBuryPending()` 严格排除 `RECLOSE_CLUSTER_ID`，使内部目标落位后按由内向外逆序（`outwardReplacements`）无阻塞复原（`ConstructionService.java`）。 |
| **I-2** | **深井/高位檐下站位漏检**（V1 M11 在 `[-12, 11, 5]` `quark:dark_oak_bookshelf` 处因 `no_reachable_placement_stance` 暂停于 `99.65%`） | `FakePlayersWorker.stances()` 局部枚举上界曾局限于 `above = 1`，当目标深藏于低矮壁龛或下沉井口、仅有高出目标 `+2..+3` 格的俯视站位（眼高 `+1.62 m`，斜距仍 $\le 4.5\text{ m}$）具备无遮挡射线时，合法俯视站位被直接漏剪。 | **`stances(..., above = 3)` 垂向完备性不变量**：将默认 `stances()`、悬挑脚手架 `findScaffold()` 及拆架导航 `cleanScaffolds()` 的上方枚举范围统一拓展至 `[target.y - 6, target.y + 3]`（`FakePlayersWorker.java`）。 |
| **I-3** | **开窗共位批量拼接引入跨阶段或不可达软装**（阁楼封檐打开后，顺手插入的跨阶段或被梁柱遮挡目标破坏顺序或中断复原） | 仅凭曼哈顿距离 $\le 2$ 将后续步骤并入 `reopenAccess` 窗口，未限制同阶段、未在 `RECLOSE_CLUSTER_ID` 屏障处截断，也未校验已开窗视图下的真实存活与瞄准。 | **`colocated` 同阶段屏障截断与双检准入不变量**：扫描遇 `RECLOSE_CLUSTER_ID` 立即终止，强制同 `BuildPhase` 与同 `(X,Z)` 列低位优先，并在 `openedCorridorView` 下通过 `canSurviveAt` + `choosePlacementAim != null` 双检；延长递延回退探针失败时严格回滚 `current.steps`（`ConstructionService.java`）。 |
| **I-4** | **同列高块抢先封盖递延低块**（某低位结构块因短暂遮挡被 `deferStep()` 后移，同 `(X, Z)` 列上方一格方块趁机先放，导致下方空洞彻底无法仰射补齐） | 原 `deferStep()` 仅按阶段和宽 `Y` 窗切分 `early / above`，在允许 `+1` 层错位并发的 `STRUCTURE` 阶段，同一 `(X, Z)` 垂直柱内的 `y+1` 方块仍留在 `early` 中先于被递延的 `y` 方块执行。 | **同 `(X, Z)` 列 Y 单调性不变量**：非顶挂件（`!topHungPendant`）执行 `deferStep()` 时，所有满足 `pending.x == step.x && pending.z == step.z && pending.y > step.y` 的同列上位块一律强制划入 `above` 晚于当前步执行（`ConstructionService.java`）。 |
| **I-5** | **孤立底半砖屋檐拆架自断退路**（NPC 站在孤立半砖檐口或高屋脊旁，从侧面挖掉唯一脚手架柱顶，瞬间切断通往 `site.spawn()` 的下山梯路并高空受困） | 拆架逻辑只判断目标泥土本身是否安全，未在**虚拟清除该脚手架体素**后的世界视图中反演当前站位 `cleanupFeet` 是否仍具备通往地面的失败闭合（`escapeQuota = 4,096`）合法退路。 | **`wouldSeverRoofEscape()` 虚拟清块失败闭合退路保全不变量**：经 `SimConstructionSafety.withHypotheticalPlacement(view, removingSim, AIR)` 清除待拆块后执行失败闭合 `canEscapeChamber`；一旦断路，严禁原地远挖，必须先登顶逐格拆降、切换安全站位或拒绝封盖（`FakePlayersWorker.java`、`SimConstructionSafety.java`）。 |
| **I-6** | **屋面簇内先壳后芯自封死**（外挑屋檐瓦片或上层屋脊瓦片先于内侧承重屋面芯块或下层瓦片落位，遮断射线或锁死 1 格高阁楼空腔） | 仅靠全局阶段排序不足以约束同一 `ROOF` 簇内与跨簇顺手放置的先后关系，尤其在紧凑穹顶/屋脊收口层易出现四周先合围、中间空心格无法触达。 | **严格屋面由芯及壳与逐层单调不变量**：`PhaseClusterScheduler.scheduleRoof()` 按层由檐向脊推进（`ROOF` `exceedsDeferredYWindow` 严格禁止 `candY > baseY`），簇内按 `eaveDist` 与非顶半砖优先排序，且 $\le 32$ 格顶脊收口层保持单线性扫描簇 `roof_cap_*`（`PhaseClusterScheduler.java`）。 |
| **I-7** | **悬挑雨棚/顶挂件与承重玻璃穹顶跨阶段倒置**（`medieval_house` 悬挑门廊底阶楼梯被误判为座椅滞留 `FURNISHING` 导致下方吊灯提前于 `STRUCTURE` 无锚暂停；`grain_tower` 铜质 `ROOF` 穹顶肋因下方 180 块 `glass` 滞留 `FURNISHING` 而悬空暂停） | 底阶楼梯未校验下方是否有实心楼板支撑即归入座椅；`promoteCrawlspaceFurnishings` 仅看 `below` 未看 `VoxelReach.requiredSupportBlock`（顶挂 `above`/壁挂）；`glass` 一律归入 `FURNISHING` 未识别其承重传力角色。 | **附属挂件支撑单调性（I-7a）与承重玻璃 0-1 BFS 闭合（I-7b）不变量**：仅楼板支撑的底阶楼梯归为家具；全局强制 `phase(target) >= phase(requiredSupport)` 且同阶段先置锚点；`promoteLoadBearingFurnishings()` 通过垂向传力与 0-1 BFS 自动将承重玻璃面板提至 `STRUCTURE/ROOF`，使 `grain_tower` `1,913/1,913` 一次完建（`PhaseClusterScheduler.java`、`plan.py`）。 |

---

## 5. 双脑协同（`GPT + Gemini`）与 System-1/System-2 分层反射智能

参考 *SayCan*（Ahn et al., 2022）、*Inner Monologue*（Huang et al., 2022）与 *DEPS*（Wang et al., 2023），V1.1–V1.3 将大模型深度接入建筑全生命周期，同时以确定性反射层消除例行事件的大模型 API 延迟税：

### 5.1 双脑热备架构与 Schema 跨端归一（`src/architect/gemini_provider.py`）
- **两级模型分工（`GeminiProvider`）**：常规意图、现场观察与快速规划默认路由至快速档 **`gemini-helium-low`**（`DEFAULT_GEMINI_FAST_MODEL`），复杂坡地建筑设计、视觉反思与局部修补路由至深度档 **`gemini-4-neon-low`**（`DEFAULT_GEMINI_DEEP_MODEL`），并同时支持 Antigravity CLI（`agy`）与直连 Gemini REST API 双后端。
- **零组合爆炸 Schema 归一化**：`_gemini_normalize_schema()` 与 `_gemini_terrain_schema()` 将 OpenAI 严格 JSON Schema 中的类型数组与可空 `anyOf` 扁平化为 Gemini 原生 `nullable` 扁平结构，`_normalize_gemini_intent_raw()` / `_normalize_gemini_terrain_raw()` 在进入严格 `decode_intent` / `terrain_design.decode` 前清洗非语义冗余字段。
- **粘性热切换（`DualBrainProvider`）**：在 `--provider auto` 模式下成对绑定主/备脑（`--primary-brain gemini|codex`）。当主脑命中 `_is_failover_error()`（`429` 限流、`ModelRateLimited`、`ModelBudgetExhausted`、认证或连接故障）时，首次失败即原子置位 `failed_over = True` 并无缝粘性切换至备脑继续当前回合；而对 `InvalidOutput` 或用户主动取消 `ModelCancelled` 绝不误触发切换。

### 5.2 四大确定性可供性接地 + System-1/System-2 分层反射（`src/architect/planning.py`）
1. **开工前地形与后勤简报（`src/architect/terrain_brief.py`）**：纯 CPU 确定性计算 `[TERRAIN & LOGISTICS INTELLIGENCE BRIEF]`，输出坡向向量（`slope_vector` / `slope_aspect`）、高差 `relief`、候选台地标高挖填方与按结构角色（`wall` / `timber` / `roof/steps` / `openings` / `furnishing`）归类的箱区现货预算。
2. **库存感知同构换料顾问（`src/architect/shortage_advisor.py`）**：严守几何碰撞与 BlockState 同构硬约束（楼梯换楼梯、半砖换半砖、排除重力块与工具/容器），从附近箱区未占用富余库存中检索最优替代方案，经 `replace_blocks` 热替换 100% 继承现场已落位方块。
3. **具身受阻几何自诊断与微创自愈顾问（`src/architect/obstacle_advisor.py`）**：在非缺料暂停（`paused_obstacle` / `failure:*`）时确定性判别 5 类几何与交互阻断根因（受保护容器顶挂件 `managed_container_support`、5–6 面封闭空腔 `enclosed_cavity_or_sealed_sightline`、悬空缺支座 `missing_support_anchor`、越界/保护设施 `protected_or_out_of_bounds`、高空悬挑/拆架受阻 `scaffold_or_high_overhang_blocked`），向大模型注入 `<= 900` 字符精确坐标级微创改图简报及聊天快捷操作按钮。
4. **System-1（~2 ms 确定性反射）与 System-2（LLM 深度规划）双环协同**（`src/architect/construction_intel.py` + `src/architect/planning.py`）：
   - 对每次 `ConstructionPlanning` 候选组（含 `offer["supply"]["npc_items"]` 实时背包现货透传），`score_planning_offer_groups()` 计算效用分：
     $$U(g) = 3.0 \cdot r_{\text{hand}}(g) + 1.5 \cdot r_{\text{stock}}(g) + \frac{1.0}{1 + d_{\text{npc}}(g) / 8.0} + \frac{b_{\text{batch}}}{1 + \text{span}(g) / 6.0}$$
   - **System-1 快环（`try_reflex_continuation()`）**：当触发事件为无用户新提示的例行 `action_completed@x,y,z` 且工作组满足 **`100%` 满覆盖**时，直接于 `~2 ms` 内按单租约单动作协议零折返派发下一个背包现货工作组（`execute_group`）或重排/补齐有完整库存的工作组（`reorder_work` $\to$ 下一租约 `prepare_materials(strategy="collect")`），**无需发起任何 LLM 回合**。
   - **System-2 慢环**：在开工设计、视觉反思、部分缺料赤字（`< 100%` 覆盖）、现场受阻（自动携带 `obstacle_advice`）或玩家发出 `@Builder` 语义改图指令时唤醒大模型深度推理。

### 5.3 真实双脑生存实机验证对比（V1.1 `127a33cf` vs V1.3 终版 `f31e9a38`）

在补齐 `offer["supply"]["npc_items"]` 透传、单租约严格 `100%` 满覆盖反射守卫、Gemini REST `NoRedirect` 安全打开器与 Windows Job Object 进程树清理后，复跑真实 387-Mod BMC4 双脑实机套件（`20261227-1329_v1-1-llm-intel_f31e9a38`）：

| 测试用例 | 验证目标 | V1.1 实机结果 (`127a33cf`) | V1.3 终版实机结果 (`f31e9a38`) |
| :--- | :--- | :--- | :--- |
| **粘性 429 热切换** | 主脑遭遇 `429` 限流后无缝切换 Gemini | `attempts = 1` 即原子粘性切至 `gemini-helium-low` / `gemini-4-neon-low`，零中断。 | `attempts = 1` 原子粘性切换，且取消/超预算 `InvalidOutput` 竞态绝不误触发切换。 |
| **Case 1：施工中缺料热换料**（`ShortageAdvisor`） | 建至中途缺 `minecraft:oak_stairs ×24` 时不拆不重来，热替换续建 | `38 / 72` 暂停 $\to$ `2` 轮换料（`keep=38, add=34, conflict=0`）$\to$ **`72 / 72`** 完建。 | **`51 / 85`** 暂停 $\to$ **`2` 轮换料**（`keep=51, add=34, conflict=0`，100% 继承已建块）$\to$ **`85 / 85`** 验收通过。 |
| **Case 2：4 格陡坡自设计 + 分层反射施工** | `TerrainIntelligenceBrief` 陡坡建模 + `try_reflex_continuation` 单租约满覆盖反射控车 | `height_span = 4`，`271` 步消耗 `4` 轮 Gemini，施工耗时 `327.68 s`（**`0.656 blk/s`**）。 | `height_span = 4`，`194` 格（共 **`238` 步**，`6/6` 门复位）全流程含视觉反思仅 **`6` 轮 Gemini**，施工耗时压降至 **`165.99 s`**，实机吞吐跃升至 **`1.163 blk/s`（提速 `1.77×`）**！ |
| **Case 3：施工中途现场受阻微创自愈**（`ObstacleAdvisor`） | 玩家中途在场内放置私人箱子触发安全停工后，自动诊断并微创避让完建 | —（V1.3 新增能力） | 建至 **`67` 格**遇私人箱子安全暂停（`terrain_clearance_changed`）$\to$ `ObstacleAdvisor` 判定 `protected_or_out_of_bounds` $\to$ Gemini **`3` 轮**微创避让改图（**`keep = 67`, `conflict = 0`**）$\to$ **`68` 格**完建且玩家私人箱子完好无损（`f1171310`）。 |

---

## 6. 多层定量基准总表（Multi-Layer Quantitative Benchmark Tables）

### 6.1 Layer 2：JUnit 算法微基准与等价性验证（纯 CPU，无 Minecraft 启动）

数据直接取自 `forge/build/test-results/test/TEST-dev.mcaibuilder.bridge.sim.ExtremeSqueezeBenchmarkTest.xml` 与 `TEST-dev.mcaibuilder.bridge.sim.SearchPruningAndCorridorTest.xml`：

| 微基准项目（JUnit 类与测试方法） | 样本规模 / 场景 | 基线表现 | 优化后表现 | 加速比 / 剪枝率 | 正确性等价门禁 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **3D 寻路等价与提速**（`SearchPruningAndCorridorTest.pathParityAcrossComplex3DMultiStoryObstacleCourse`） | 3 层含门/楼梯/半砖/跌落复杂障碍 `100` 组查询（`94` 可达） | 参考 Dijkstra：`138.716 ms` | 原始类型 A\*：**`36.086 ms`** | **`3.84×`** | `100 / 100` 可达性与最优代价 $10^{-6}$ 零误差 |
| **平坦高原破平局剪枝**（`SearchPruningAndCorridorTest.flatPlateauTieBreakingPrunesTraversalProbes`） | `48×48` 开阔平地 `(0,1,0) -> (48,1,48)` | Dijkstra 探针：`11,376` 次 | 破平局 A\* 探针：**`383` 次** | **`29.70×`** (`-96.6%`) | 路径长度严格等于 `96.0` |
| **测地势场隔墙排序**（`SearchPruningAndCorridorTest.localDistanceFieldPrunesWallTrapsAndMatchesExactPaths`） | 隔墙 `64` 个候选站位测地距离评估 | 64 次独立 A\*：`24.175 ms` | 单遍 `LocalDistanceField` + 查表：**`1.401 ms`** | **`17.25×`** | 64/64 步距与最优路径逐位一致 |
| **批量 A\* 与势场吞吐**（`ExtremeSqueezeBenchmarkTest.stampResetPathfinderAndDistanceFieldThroughputParityAndReentrancy`） | `500` 次 3D A\* + `200` 次 `LocalDistanceField`（`43,296` 节点） | — | A\*：**`245.096 ms` (`2,040 q/s`)**；势场：**`182.251 ms` (`1,097 fields/s`)** | 重入安全 + O(1) 重置 | 前 `100` 组独立 Dijkstra 100% 等价 + 嵌套重入零污染 |
| **对角走廊拉直压缩**（`ExtremeSqueezeBenchmarkTest.diagonalAnyAngleCorridorPorchStepVsCliffAndMultiYStairs`） | `20×20` 庭院 `(2,1,2) -> (18,1,16)` + 1 格门廊 vs 4 格悬崖 | 原始 4 邻域：`31` 节点 | 压缩走廊：**`3` 航点**（`[2,1,2] -> [16,1,15](1.46) -> [18,1,16](1.0)`） | **`-90.3%` 航点数** | 1 格门廊允许冲刺；4 格悬崖与下楼梯前强制制动 |
| **背面剔除 + 3D DDA 射线**（`SearchPruningAndCorridorTest.voxelReachPruningMatchesExhaustiveAndSpeedsUpBatchQueries`） | `40,000` 次站位瞄准查询（含门/楼梯/半砖/灯笼/受保护块） | 穷举扫描：`73.631 ms` | 剪枝 + 3D DDA：**`39.491 ms`**（**`1,012,879 q/s`**） | **`1.86×`** | `1,000 / 1,000` 与穷举逐例完全一致 |
| **极压 50k 瞄准吞吐**（`ExtremeSqueezeBenchmarkTest.voxelReachBackFaceCullingParityThroughputAndHubStanceScoring`） | `50,000` 次异构材质瞄准 + 中心站位打分 | — | **`128.498 ms` (`389,111 q/s`)** | 中心站位 $\ge 7$ 目标胜出 | `1,000 / 1,000` 独立三重循环射线 100% 一致 |
| **多箱近邻 TSP 仿真**（`ExtremeSqueezeBenchmarkTest.multiChestNearestNeighborTspAndHubStanceEndToEndSimulation`） | `60` 格大厅 + `4` 个乱序注册供料箱 | 原始箱序往返折线 | 近邻箱序单趟全扫：`supplyTrips = 1`, `travel = 31.41`, **`40 ms`** | 箱间回路缩减 `> 50%` | `60 / 60` 完工，0 残留脚手架，0 救援 |

### 6.2 Layer 3：离线纯 CPU 施工仿真器 A/B/C 对比（`CpuConstructionSimulator` — M11 5,973 格）

数据取自合入楼梯面向多包围盒 DDA 射线裁剪与 4,096 格失败闭合逃生校验后的最新 `TrackAConstructionSimTest` `M11_SIM_REPORT`（离线几何+物流仿真，不含实体 20 TPS 物理帧耗时）：

| 仿真配置（M11 5,973 格山地庄园） | 终态与核验 | 落位 / 清障 | 脚手架搭/拆（残留） | 供料往返 | 累计仿真步行距离 | 相对步行距离缩减 | 离线仿真 CPU 耗时 | LLM 救援 / 吞家具 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **A：Legacy Y-Layer 全库存基线**（`full_stock_legacy_ylayer`） | `COMPLETED` (`verified=true`) | `5,973` / `49` | `1,353 / 1,353` (`0`) | `9` 趟 | `26,495.19` 格 | 基线 | `32,119 ms` | `0` / `0` (`17` 潜行) |
| **B：4-Phase 簇调度全库存**（`full_stock_4phase`） | `COMPLETED` (`verified=true`) | `5,973` (`782+2910+1813+468`) / `49` | **`1,036 / 1,036` (`0`, `-23.4%`)** | `7` 趟 | **`14,317.18` 格** | **`-45.96%`** | **`16,498 ms`** | `0` / `0` (`6` 潜行) |
| **C1：真实缺料封顶阶段**（`shortage_stage`，缺 142 书架） | `PAUSED` (`awaiting_materials`, `topped_out=true`) | `5,831` (`782+2910+1813+326`) / `49` | `900 / 900` (`0`) | `7` 趟 | `12,428.03` 格 | 暂缓 `142` 软装先封顶 | `11,996 ms` | `0` / `0` |
| **C2：补料后开窗复原完建**（`restocked_stage`） | `COMPLETED` (`verified=true`) | `5,973` (`0` 暂缓) / `49` | **`923 / 923` (`0`)** | `8` 趟 | **`13,760.49` 格** | 续建补齐 142 书架 | `29,702 ms` (累计) | `0` / `0` |

> **关键方法论区分**：离线仿真中 4-Phase 调度 + 楼梯亚体素 DDA 裁剪带来了 **`-45.96%` 的纯步行距离缩减**（`26,495 -> 14,317` 格）与 **`-23.4%` 的脚手架削减**；而在真实 387-Mod BMC4 实机上（下表），V1 基线本就具备早期 4-Phase 调度，V1.3 实机端到端 **`-43.5%` 墙钟缩减（`1.77×`）** 则是 **步行距离压缩（`-23.0%`）× 运动学均速提速（`1.50×–1.57×`）× 多箱扫掠砍掉 91.6% 往返 × 铁锹 15.6× 拆架 × 70.2% 0–1 Tick 极速连放** 五重因素在真实物理引擎中耦合叠加的结果。

### 6.3 Layer 4/5：真实 387-Mod BMC4 生存实机对比（Cliffside 1,581 & M11 5,973）

| 指标维度 | Cliffside V1.1 基线 | Cliffside V1.2 探针 | Cliffside V1.3 Turbo | M11 V1 基线 | M11 V1.3 Single-Pass |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **运行目录短 ID** | `5c1bf734` | `2371210f` | `f614307c` | `cf3925fb` | `85c7f199` |
| **目标方块数 / 最终状态** | `1,581` / `completed` | `1,581` / `completed` | `1,581` / `completed` | `5,973` / `paused` (`5,952`) | **`5,973` / `completed` (`100%`)** |
| **Anvil `.mca` 磁盘核验** | `1,581/1,581` (6 区块, 0 错位) | `1,581/1,581` (6 区块, 0 错位) | **`1,581/1,581` (6 区块, 0 错位)** | 未完工 | **`5,973/5,973` (7 区块, 0 错位)** |
| **墙钟总耗时** | `1,968.38 s` (`32m 48.4s`) | `1,965.04 s` (`32m 45.0s`) | **`1,209.92 s` (`20m 09.9s`)** | `9,242.65 s` (`2h 34m 02.6s`) | **`5,224.50 s` (`1h 27m 04.5s`)** |
| **目标吞吐率 (`blk/s`)** | `0.803` (`0.802` 净置) | `0.805` | **`1.307` (`+62.8%` vs V1.1)** | `0.644` | **`1.143` (`1.77×` vs V1)** |
| **补给往返趟数** | `3` (4 箱) | `3` (4 箱) | `3` (4 箱) | `83` (单箱) | **`7` (8 箱, `-91.6%`)** |
| **NPC 步行距离 (`walked_blocks`)** | `3,223.94` (`2.042/块`) | `3,707.00` (`2.345/块`) | `3,384.90` (`2.141/块`) | `20,072.60` (`3.372/块`) | **`15,462.86` (`2.589/块`, `-23.0%`)** |
| **同 Tick 2 块爆发 / 1-Tick 落位** | `0` / `708` | `483` / `649` | `466` / `672` (`72.1%` 0–1t) | `0` / `0` (`3,662` 2-tick) | **`1,712` / `2,537` (`70.2%` 0–1t)** |
| **脚手架搭拆（残留）/ 门复位** | — (`0`) / `11/11` | `190/190` (`0`) / `11/11` | `164/164` (`0`) / `11/11` | — (`0`) / `44/44` | **`533/533` (`0`, 最高 23 格) / `30/30`** |

### 6.4 `BuildPerformance` 服务端线程 Span 与活动墙钟分解

| 遥测指标 (`BuildPerformance`) | Cliffside V1.2 探针 (`2371210f`) | Cliffside V1.3 Turbo (`f614307c`) | V1.3 vs V1.2 变化 | M11 V1.3 Single-Pass (`85c7f199`) |
| :--- | :---: | :---: | :---: | :---: |
| **`execution_wall_ms`** | `1,962.95 s` | **`1,208.32 s`** | **`-38.4%`** | **`5,224.50 s`** |
| **活动：`navigating`** | `1,544.55 s` (`78.7%`) | **`951.69 s` (`78.8%`)** | **`-38.4%`**（均速 `2.41 -> 3.61 m/s`） | `4,124.51 s` (`78.9%`, 均速 `3.78 m/s`) |
| **活动：`cleaning_scaffolds`** | `121.83 s` (`6.2%`) | **`42.61 s` (`3.5%`)** | **`-65.0%`**（`2.86×`） | `184.98 s` (`3.5%`) |
| **活动：`mining`** | `32.63 s` (`1.7%`) | **`2.09 s` (`0.17%`)** | **`-93.6%` (`15.6×` 铁锹加速)** | `29.79 s` (`0.6%`) |
| **活动：`scheduled_wait`** | `117.50 s` (`6.0%`) | `98.62 s` (`8.2%`) | `-16.1%` | `505.70 s` (`9.7%`) |
| **活动：`scaffolding`** | `67.78 s` (`3.5%`) | `55.26 s` (`4.6%`) | `-18.5%` | `210.57 s` (`4.0%`) |
| **活动：`warehouse_return`** | `48.76 s` (`2.5%`) | `33.15 s` (`2.7%`) | `-32.0%` | `78.38 s` (`1.5%`) |
| **活动：`working`** | `29.85 s` (`1.5%`) | `24.79 s` (`2.1%`) | `-17.0%` | `90.49 s` (`1.7%`) |
| **Span：`stance_search`** | `82,530` 次, `2,659.4 ms` (**`0.0322 ms/次`**) | `97,103` 次, `943.2 ms` (**`0.0097 ms/次`**) | **`3.32×` 单次提速** | **`710,862` 次, `4,705.8 ms` (`0.0066 ms` / `6.6 µs`)** |
| **Span：`path_search`** | `114` 次, `2,828.8 ms` (`24.81 ms/次`) | `132` 次, `2,298.3 ms` (`17.41 ms/次`) | `-29.8%` 单次耗时 | `848` 次, `27,276.4 ms` (`32.17 ms/次`) |
| **Span：`place` / `break` 均值** | `1.16 ms` / `2.95 ms` | `1.12 ms` / `2.91 ms` | 稳定亚毫秒–3ms | `0.73 ms` / `2.18 ms` |
| **Span：`action_wall` (`mean / p50 / p95`)** | `1,241.1 / 67.1 / 8,589.9 ms` | **`763.8 / 67.1 / 4,295.0 ms`** | **`p95` 严格减半 (`-50.0%`)** | `845.0 / 67.1 / 4,295.0 ms` |
| **Span：`server_tick` (`mean / p95`)** | `3.79 / 8.39 ms` (`39,269` ticks) | `3.97 / 8.39 ms` (`24,182` ticks) | 远低于 `50 ms` 预算 | `6.64 / 16.78 ms` (`104,053` ticks) |
| **`observed_tps` / `observed_fps_mean`** | `20.005` / `39.97` | **`20.013` / `39.98`** | 满帧 20 TPS 零掉帧 | **`19.92` / `39.99`** |

### 6.5 全工程库多建筑原型生存可建造性与微创修复矩阵（`python -m src health --simulate`）

对仓库 `projects/` 下全部 **9 个可访问正式建筑工程**（涵盖悬崖楼阁、铜玻高塔、城门、附魔书院、三拱石桥、半木中世纪住宅等异构原型）执行 Sponge `.schem` v2 往返序列化、非破坏性微创修复（含 `detach_managed_container_prop` 剥离受保护容器顶悬置灯笼）与无头 Java 生存施工全流程验证——**全部 7 栋接地建筑实现 `7 / 7`（`100%`）零残留完建，合计落位 `8,695` 格**：

| 工程 ID (`projects/*`) | 建筑原型与规模 | `.schem` v2 | 空间缺陷（修前 $\to$ 修后） | 生存仿真终态（修前 $\to$ 修后） | 落位 / 目标 | 补给趟数 / 步行距离 | 脚手架搭/留 | 微创修复与物理校验说明 |
| :--- | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :--- |
| **`cliffside_lantern_archive`** | 栖霞山馆（1,581 格） | `2,199 B` | `0 -> 0` (`96.6%`) | **`COMPLETED`** (`verified=true`) | **`1,581 / 1,581`** | `3` / `3,641.12` | `428 / 0` | 原生零缺陷完建 |
| **`grain_tower`** | 青穗塔·铜玻穹顶（1,913 格） | `1,145 B` | `2 -> 2` | **`COMPLETED`** (`verified=true`, 经 I-7b 治愈) | **`1,913 / 1,913`** | `4` / `5,269.16` | `726 / 0` | 承重玻璃穹顶 0-1 BFS 自动提至 `ROOF` |
| **`enchanting_library`** | 附魔书院（1,819 $\to$ 1,821 格） | `1,919 B` | **`14 -> 0`** (`66.3% -> 76.8%`) | `PAUSED` $\to$ **`COMPLETED`** (`verified=true`) | **`1,821 / 1,821`** | `3` / `1,938.28` | `124 / 0` | 10 项微创清障+补阶直接治愈生存完建 |
| **`medieval_house`** | 半木住宅（1,478 $\to$ 1,472 格） | `1,623 B` | **`4 -> 0`** (`43.5% -> 83.6%`) | `PAUSED` $\to$ **`COMPLETED`** (`verified=true`) | **`1,472 / 1,472`** | `3` / `3,627.33` | `304 / 0` | I-7a 雨棚正序 + 4 处梯口净空 + 2 处木桶顶灯笼微创剥离治愈完建 |
| **`warehouse_bridge`** | 三拱石桥（1,023 格） | `679 B` | `1 -> 1` | **`COMPLETED`** (`verified=true`) | **`1,023 / 1,023`** | `2` / `1,228.10` | `222 / 0` | 原生完建 |
| **`ember_gate`** | 余烬门（855 格） | `886 B` | `0 -> 0` (`86.4%`) | **`COMPLETED`** (`verified=true`) | **`855 / 855`** | `3` / `1,186.23` | `196 / 0` | 原生完建 |
| **`m1_wall`** | M1 窗墙基线（30 格） | `357 B` | `0 -> 0` | **`COMPLETED`** (`verified=true`) | **`30 / 30`** | `2` / `42.83` | `0 / 0` | 原生完建 |
| `crystal_tower` | 霞晶塔（1,913 格） | `1,206 B` | `2 -> 2` | `BLOCKED`（物理预检拦截） | `0 / 1,913` | — | — | `[4,69,4]` 悬浮水晶缺结构接地支撑（`terrain_unsupported`） |
| `warehouse_flat_bridge` | 水下墩平桥（345 格） | `541 B` | `2 -> 2` | `BLOCKED`（物理预检拦截） | `0 / 345` | — | — | `[0,64,8]` 预设水下桥墩超平地仿真基准（`terrain_unsupported`） |

---

## 7. 可复现命令与实证台账（Reproducibility Commands & Evidence Ledger）

### 7.1 离线纯 CPU 回归与微基准复现（无 GPU / 不启动 Minecraft）

```powershell
# 1. 全局离线编译、全部 JUnit（含 ExtremeSqueezeBenchmarkTest、SearchPruningAndCorridorTest、SimToRealRegressionTest、TrackAConstructionSimTest）与 Python 回归
$env:MC_AI_BUILDER_RENDER_MODE = 'skip'
.\tools\m1.ps1 Build -Offline
.\tools\m1.ps1 Test
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p "test_*.py"

# 2. 对任意工程执行静态可建造性审计 + 无头 Java CpuConstructionSimulator 生存仿真
.\.venv\Scripts\python.exe -B -m src audit projects/cliffside_lantern_archive --simulate --strict

# 3. 单独运行 M11 离线 A/B/C 仿真基准报告（M11SimReportMain）
java -cp forge/build/classes/java/main dev.mcaibuilder.bridge.sim.M11SimReportMain tests/fixtures/m11_manor
```

### 7.2 真实 387-Mod BMC4 生存实机基准命令

```powershell
# Cliffside Lantern Archive (1,581 格) V1.3 Turbo 生存基准 + Anvil .mca 磁盘核验
.\.venv\Scripts\python.exe -B tests/live/v1_cliffside_speed_live.py

# M11《折岚庄园》(5,973 格) V1.3 Single-Pass 生存基准 + Anvil .mca 磁盘核验
.\.venv\Scripts\python.exe -B tests/live/v1_r4_m11_live.py

# 3. 历史缺陷工程内存微创治愈 -> Sponge .schem v2 -> 387-Mod 生存实机完建 + Anvil .mca 核验
.\.venv\Scripts\python.exe -B tests/live/v1_portfolio_healed_live.py

# 4. Stage 2 Dual-Brain (GPT -> Gemini 429 粘性热切换) + ShortageAdvisor + System-1/2 反射 + ObstacleAdvisor 实机验证
.\.venv\Scripts\python.exe -B tests/live/v1_llm_intelligence_live.py
.\.venv\Scripts\python.exe -B tests/live/v1_obstacle_self_heal_live.py
```

### 7.3 磁盘实证文件完整台账（Evidence Ledger）

| 实证编号 | 基准阶段与描述 | 磁盘实证 JSON 绝对路径（仓库相对路径） | 关键可追溯哈希 / 校验结论 |
| :---: | :--- | :--- | :--- |
| **E1** | V1 M11 预优化生存基线（5,973 格） | `mc-test/runs/20261226-2252_v1-m11-live_cf3925fb/v1-m11-live-evidence.json` | `5,952 / 5,973` 暂停于 `[-12, 11, 5]`，`9,242.65 s`，`83` 趟，`20,072.60` 步行格 |
| **E2** | V1.1 Cliffside 生存基线（1,581 格） | `mc-test/runs/20261227-0435_v1-1-cliffside-speed_5c1bf734/v1-1-cliffside-speed-evidence.json` | `1,581 / 1,581`，`.mca` 6 区块 0 错位，`1,968.38 s`，`0.803 blk/s`，`3` 趟 |
| **E3** | V1.2 Cliffside 遥测探针（1,581 格） | `mc-test/runs/20261227-0516_v1-2-cliffside-speed_2371210f/v1-2-cliffside-speed-evidence.json` | `1,581 / 1,581`，`483` 同 Tick 爆发，`navigating = 1,544.55 s` (`2.41 m/s`)，`mining = 32.63 s` |
| **E4** | V1.3 Cliffside Turbo 终版（1,581 格） | `mc-test/runs/20261227-0720_v1-3-cliffside-turbo_f614307c/v1-3-cliffside-turbo-evidence.json` | `1,581 / 1,581`，`.mca` 0 错位，`1,209.92 s` (`-38.5%`)，`1.307 blk/s`，`stance_search 0.0097 ms`，`TPS 20.013` |
| **E4b** | V1.3-Final Cliffside 审查加固终版（1,581 格） | `mc-test/runs/20261227-1422_v1-2-cliffside-speed_934ca0df/v1-2-cliffside-speed-evidence.json` | **`1,581 / 1,581`（`.mca` 6 区块 0 错位），`1,178.32 s`（`19m 38.3s`, `-40.1%`），`1.342 blk/s`（`2.08×` V1），`149/149` 脚手架，`TPS 20.008`** |
| **E5** | V1.3 M11 Single-Pass 终版（5,973 格） | `mc-test/runs/20261227-0944_v1-3-m11-singlepass_85c7f199/v1-m11-live-evidence.json` | `5,973 / 5,973` (`100%`)，`.mca` 7 区块 0 错位，`5,224.50 s` (`-43.5%`)，`7` 趟，`533/533` 脚手架，`stance_search 6.6 µs`，`TPS 19.92` |
| **E6** | V1.1 Stage 2 Gemini 双脑与分层反射初版 | `mc-test/runs/20261227-0349_v1-1-llm-intel_127a33cf/v1-1-llm-intel-evidence.json` | 429 粘性热切换 Gemini；热换料 `72/72` (`keep=38`)；陡坡 271 步 `4` 轮 Gemini / `327.68 s` (`0.656 blk/s`) |
| **E7** | V1.3 审查清零后针对性生存与改图回归 | `mc-test/runs/20261227-1220_v1-r4-targeted_a88c217b/v1-r4-targeted-evidence.json` | 合入 14 项审查修复：缺料封顶+补料完建 `84/84`、铁锹预装、V2 几何增删改 `keep=82, add=2, remove=1, replace=1` 全绿 |
| **E8** | V1.3 终版双脑 + `npc_items` 单租约反射实机 | `mc-test/runs/20261227-1329_v1-1-llm-intel_f31e9a38/v1-1-llm-intel-evidence.json` | 热换料 `85/85` (`keep=51`, `2` 轮)；4 格陡坡 `194` 格/`238` 步仅 `6` 轮 Gemini，**`165.99 s` (`1.163 blk/s`, `1.77×` 提速)** |
| **E9** | V1.3 `ObstacleAdvisor` 现场受阻微创自愈实机 | `mc-test/runs/20261227-1511_v1-3-obstacle-heal_f1171310/v1-3-obstacle-heal-evidence.json` | 玩家中途安放私人箱子触发安全停工，`ObstacleAdvisor` 识别 `protected_or_out_of_bounds`，`keep=67, conflict=0` 仅 `3` 轮微创避让完建 |
| **E10** | V1.3-Final 微创治愈 `medieval_house` `.schem` 生存实机 | `mc-test/runs/20261227-1538_v1-3-healed-medieval_8ac3944f/v1-3-healed-medieval-evidence.json` | **原盘零改动内存微创治愈（错误 `4->0`）$\to$ `.schem` v2 往返 $\to$ `1,472/1,472` 实机完建（`1,091.36 s`, `1.349 blk/s`, `.mca` 0 错位，`stance_search 8.5 µs`）** |
| **E11** | Layer 2 & 3 JUnit 54 项微基准与 298 项 Python 回归 | `forge/build/test-results/test/TEST-dev.mcaibuilder.bridge.sim.{ExtremeSqueezeBenchmarkTest,SearchPruningAndCorridorTest,SimToRealRegressionTest,TrackAConstructionSimTest}.xml` | 3D A\* `3.68×–4.58×`、高原 `29.70×`、势场 `14.86×–17.25×`、DDA `1.06M–1.12M q/s`、M11 离线步行 **`-45.96%`** |

---

## 8. 理论文献索引（References）

本报告算法与系统设计建立在 [embodied-construction-optimization-research.md](embodied-construction-optimization-research.md) 验证收录的 **22 篇**学术文献之上：
- **三维体素寻路与任意角安全走廊（5 篇）**：Harabor & Grastien (AAAI 2011, JPS); Liu et al. (IEEE RA-L 2017, 3D JPS + SFC); Daniel et al. (JAIR 2010, Theta\*); Nash, Koenig & Tovey (AAAI 2010, Lazy Theta\*); Koenig & Likhachev (AAAI 2002, D\* Lite).
- **逆可达性站位、多目标邻域序列与装配/物流规划（8 篇）**：Zacharias et al. (IROS 2007, Capability Maps); Vahrenkamp et al. (ICRA 2013, Reachability Inversion / IRM); Gentilini et al. (OMS 2013, TSPN); Alatartsev et al. (JIRS 2015, RTSP Survey); Dörfler et al. (Rob\|Arch 2016, Mobile Robotic Brickwork); Hartmann et al. (IEEE T-RO 2023); Tian et al. (SIGGRAPH Asia 2022, Assembly by Disassembly); Laporte (EJOR 1992, CVRP).
- **运动学速度规划与被动运动安全（4 篇）**：Fox, Burgard & Thrun (IEEE RAM 1997, DWA); Fraichard & Asama (Adv. Robot. 2004, ICS); Bouraine et al. (Auton. Robots 2012); Biagiotti & Melchiorri (Springer 2008).
- **具身大模型闭环可供性接地与规划（5 篇）**：Ahn et al. (CoRL 2022, SayCan); Huang et al. (CoRL 2022, Inner Monologue); Wang et al. (TMLR 2024 / arXiv 2023, Voyager); Wang et al. (NeurIPS 2023, DEPS); Wang et al. (arXiv 2023, JARVIS-1).
