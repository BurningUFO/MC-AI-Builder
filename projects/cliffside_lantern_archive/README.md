# 栖霞山馆 · Cliffside Lantern Archive (V2 Refined)

## 建筑意图与体量主次

**《栖霞山馆 · Cliffside Lantern Archive》** 是一座依托崖坪高差展开的不对称双体量书阁与挑崖灯亭建筑，整体占地 `22 × 16` 格（`X=-9..12, Z=-9..6`）、檐顶总高 `18` 格（`Y=0..17`，室外平地 `ground_y=-1`），完全兼容 `30×30` 生存工地范围与 BMC4 1.20.1 常规方块放置。

1. **主体建筑 — 双檐藏书主阁（东侧/中部，`X=0..11, Z=-5..5`）**
   - **台基与入口序列（`01 Cliff Plinth`）**：中空式凝灰岩与安山岩砌筑台基（`Y=0..2`），外圈做半格收分石脚（`polished_andesite_stairs` 朝内斜切，保证相对 `Y=-1` 地面仅 `0.5` 格平滑落差），北侧四格宽石阶（`X=4..7, Z=-9..-6`）由底层踏步坪逐级升至主厅廊台（`entry_step_gap == 0`），两侧设石柱挑灯引导视线。
   - **立面进深与空间层次（`02 Archive Hall`）**：外圈深色橡木去皮立柱（`stripped_dark_oak_log`）突出于内退 1 格的暖灰泥/砂岩围护墙（`supplementaries:daub_frame` / `daub_cross_brace` / `smooth_sandstone`）之外；北入口开间（`X=3..8, Y=6, Z=-5`）保留连续水平深色橡木额枋与柱帽，上方承托退台青瓦雨披。北立面居中设成对云杉双开门（`minecraft:spruce_door` 上下半扇、左右合页配对），室内阅读桌设于南窗下（`X=5..6, Z=3`），留出贯通主厅直望西侧挑崖灯亭的开敞中轴景深；东跨设 `2` 格宽室内直跑木梯（`X=8..9, Z=-2..2`）直达 `Y=7` 二层藏珍夹层与西侧两格宽外挑观景廊（`X=2..3`）。
   - **歇山起翘双檐屋面（`04 Swept Roof`）**：由 `src/core/roof.py` 的 `roof_courses(..., connect_steps=True)` 统一生成下檐裙坡与上层歇山起翘主屋面，屋脊与四角微翘，山花退藏于屋坡之下，内部设抬梁式高脊檁与月梁以保留挑高木构天顶。
2. **副体量对位 — 挑崖灯亭与廊桥（西侧，`X=-9..0, Z=-4..4`）**
   - 以三格宽有顶窄腰廊桥（`X=-3..0, Z=-2..2`）与主阁西门洞无缝贯通，檐口在 `X=-2..-1, Z=±3` 收分收窄，使「主阁下檐 → 廊桥窄顶 → 灯亭下檐」清晰读作三段独立体量。
   - 亭柱（`X=-7, Z=±2`）荷载在板底由同轴倒置深色橡木托臂（`(-7, 1, ±2)`）经倒置磨制安山岩托石（`(-6, 1, ±2)`）直接传回 `X=-5` 实心崖墩，同时保留 `Z=0` 中脊石托与 `X=-8` 底面净空悬挑（全建筑最大悬挑 `<= 4` 格，木亭台面悬挑 `<= 3` 格）；廊桥下方以 `cubic_cells` 拟合石木券拱（`X=-3..-1, Y=1, Z=±2`）。
   - 亭冠中央设两层通透灯笼藻井（`minecraft:shroomlight` 内核 + 四面旋转 180° 齐平外柱面的开启态 `minecraft:bamboo_trapdoor` 格栅），上覆轻盈青灰攒尖顶（仅顶点 `(-5, 11, 0)` 留炭黑刹顶），从斜视与二层观景廊均第一时间读作崖畔灯笼。

## V1 → V2 独立 Critic 审阅与定向修订（Rule 5 复验）

基于冻结基线 `versions/v1-baseline/` 的独立 Codex Critic（`W3-2`）盲审与坐标复核，本轮 V2 精准落地全部 5 项 P1 建筑深化并完成同机位对比（`previews/cliffside_lantern_archive/v1-vs-v2-comparison/`）：

| Critic 议题 | V1 现象 | V2 定向结构修改 | 同机位对比复验结论 |
| --- | --- | --- | --- |
| 1. 廊桥窄腰收分 | `lower_heights` 与 `belv_lower` 在 `(x=-2..-1, y=6, z=±3)` 的炭黑挑檐半砖连成一整条粗黑横带，吞没廊桥过渡 | 删去 `(x=-2..-1, z=±3)` 四格衔接半砖，将 `belv_lower` 收束至 `x=-3`，廊桥颈部 `x=-2..-1` 改用青瓦楼梯与半砖 | `overview` / `north-approach` 明确呈现三段体量关系，无漏雨或断裂 |
| 2. 亭冠灯笼可读性 | 活板门朝向内贴菌光体，斜视被四角柱遮挡；攒尖顶四角与内环炭黑块过重 | 4 面竹活板门 `facing` 旋转 180° 齐平外柱面；亭顶四角降为 `Y=9` 青瓦半砖、内环改青瓦，仅留顶点 `(-5, 11, 0)` 炭黑刹顶 | `lantern-belvedere` / `overview` / `upper-veranda-eye` 双面暖光清晰通透，顶盖轻盈 |
| 3. 亭下托臂与柱位对轴 | 原倒置木托臂偏在 `z=±1` 且延伸至 `x=-8`，与 `(-7, 3, ±2)` 亭柱错位 1 格 | 移去 `z=±1` 偏心木托与 `x=-8` 底块，在 `z=±2` 柱底正下方设 `(-6, 1, ±2)` 安山岩倒阶 + `(-7, 1, ±2)` 深橡木倒阶直传 `x=-5` 崖墩，保留 `z=0` 中托与廊桥券拱 | `cliff-underframe` 清晰呈现「柱 → 倒置木托 → 石托 → 崖墩」传力路径与 `x=-8` 净挑空 |
| 4. 北入口连续木额枋 | `build_swept_roofs` 在 `(x=3..8, y=6, z=-5)` 覆盖了 `build_archive_hall` 的水平木额枋与柱帽 | 下檐在 `(x=3..8, z=-5)` 抬至 `h=15`（`Y=7` 青瓦半砖）并启用 `preserve_existing_backing`，完整保留 `Y=6` 连续深橡木额枋与下方悬灯/雀替 | `eave-corbel-detail` / `north-approach` 恢复清晰水平木额枋与入口檐口层次 |
| 5. 主厅西向景深贯通 | 居中阅读桌 `(4..5, 3, 1)` 与竹盆遮挡主厅望向西门洞与挑崖灯亭的视线 | 将双人阅读桌移至南窗下 `(5..6, 3, 3)`、座椅 `(5..6, 3, 2)` 朝南，灯笼与竹盆归位窗侧，并将 `reading-hall-eye` 机位定于主厅开敞中轴 `[7.1, 4.45, 0.35]` | `reading-hall-eye` 前后对比显示西向景深彻底打通，阅读区与轴线互不干扰 |

- **V1 → V2 蓝图精确差异（`diff`）**：新增 `103` 格（含 `Y=0` 实心台基底垫防自困与 `(-5, 9, 0)` 亭顶中心承重竖柱）、移除 `15` 格、替换 `41` 格（净变化 `+88` 格），全部改动严格收敛在 `[-8, 0, -5] .. [10, 10, 4]`（明细存至 `previews/cliffside_lantern_archive/v1-vs-v2-diff.json`）。

## 具身施工模拟器（`CpuConstructionSimulator`）复验记录

- **结构支承预检（`SimPhysics`）**：在 `(-5, 9, 0)` 增设竖向 `stripped_dark_oak_log` 中心承重柱直撑 `(-5, 10, 0)` 与亭冠刹顶 `(-5, 11, 0)` 后，**0 项结构支承违例**（完全消除 V1 在世界坐标 `[-5, 70, 0]` 的 `terrain_unsupported`）。
- **具身施工缺陷修复**：同步将台基底层 `Y=0`（`X=1..10, Z=-4..4`）填平为 1 格高浅腔以杜绝 NPC 在封闭地基中自困，按 `DoorBlock.getHinge` 修正北侧 `facing=south` 双开门合页（`X=5 right` / `X=6 left`，双环门把手居中对齐），并将二层观景廊门楣换为 `dark_oak_slab[type=top]`；具身仿真顺利完成 `870 / 1,581` 格（`FOUNDATION_STAIRS=234`, `STRUCTURE=636`）。
- **模拟器已知边界**：当前暂停于 `[-6, 7, 0]`（`minecraft:bamboo_trapdoor[open=true]`），原因为 `forge/.../VoxelReach.java:355` 尚不支持放置 `open=true` 活板门（`if ("true".equals(desired.properties().get("open"))) return false;`），而 Critic P1 #2 明确要求保留 `open=true` 竹活板门灯笼格栅；另测若无 `open=true` 活板门，高处外挑倒置檐托 `[10, 10, -5]` 亦受 `STRUCTURE` 阶段下檐屋面未铺设导致脚手架落脚点受限（均属 `forge/` 模拟器规则范畴，未越权修改）。

## 选材策略（BMC4 1.20.1 生存可建 · 0 渲染替身）

| 结构部位 | 主材与辅材 | 选用理由 |
| --- | --- | --- |
| 崖壁台基与石阶 | `twigs:polished_tuff_bricks`、`quark:limestone_bricks`、`quark:polished_limestone`、`minecraft:polished_andesite`（含楼梯/半砖）、`minecraft:chiseled_stone_bricks` | 深灰凝灰岩砌基、浅灰石灰岩转角与安山岩踏面形成清晰基座明暗分层，无重力块风险 |
| 木构梁柱与室内地板 | `minecraft:stripped_dark_oak_log`、`minecraft:stripped_spruce_log`、`minecraft:dark_oak_planks/stairs/fence`、`minecraft:spruce_planks/stairs`、`quark:vertical_spruce_planks` | 深色橡木限定在承重柱、额枋、托臂与栏杆，云杉用于地板与楼梯，建立明确主次对比 |
| 内退墙面与灯笼格栅 | `supplementaries:daub_frame`、`supplementaries:daub_cross_brace`、`minecraft:smooth_sandstone`、`minecraft:light_blue_stained_glass_pane`、`minecraft:bamboo_trapdoor` | 暖白灰泥与淡青薄玻璃窗在深色柱廊阴影中保持高可读性，外齐竹活板门透出菌光体暖光 |
| 歇山与攒尖瓦面 | `quark:cyan_shingles`（主坡、廊桥窄顶与亭冠攒尖）、`quark:black_shingles`（主檐口、垂脊、正脊与亭冠刹顶） | 青灰主瓦与炭黑脊檐形成克制的双色山岳瓦面语言，且 100% 自动归入 `BuildPhase.ROOF` |
| 藏书与茶室陈设 | `quark:spruce_bookshelf`、`quark:dark_oak_bookshelf`、`handcrafted:spruce_table/chair/bench`、`twigs:spruce_table`、`minecraft:lantern`、`minecraft:shroomlight`、`minecraft:potted_bamboo` | 真实 BMC4 静态模型零替身，兼顾藏书主阁与观崖茶席的功能辨识度 |

## V2 实测指标、工程验收与无损导出

- **总方块数**：`1,581` 格（蓝图 BOM `1,579` 件，成对门上半扇不重复计料）
- **方块种类 / 贴图**：`38` 种 BMC4 + 原版方块 ID、`39` 张真实提取贴图、**`0` 项视觉替身（`render_fallbacks = {}`）**
- **边界范围**：`[-9, 0, -9]` .. `[12, 17, 6]`（宽 `22` × 深 `16` × 高 `18`）
- **离线生存体检（`audit --strict --ground-y -1`）**：
  - **Overall Verdict**：**`PASS`**（退出码 `0`）
  - **SpatialLinter**：**`0` errors / `0` warnings**（`4.13 ms`；零 `entry_step_gap`、`stair_headroom`、`obstructed_doorway`、`isolated_floor`、`floating_structure` 或 `excessive_cantilever`）
  - **Pedestrian Reachability**：**`96.6%`**（`173 / 179` 非屋面站立格可达；所有主要楼层 `Y=0` 47/47、`Y=1` 4/4、`Y=2` 76/76、`Y=7` 38/38 均为 **100% 可达**）
  - **后勤预估**：`50` 组材料 -> `4` 个 16 格供料箱
- **无损蓝图导出（`--verify-roundtrip` 通过）**：
  - Vanilla Structure `.nbt`：`previews/cliffside_lantern_archive/cliffside_lantern_archive.nbt`（`1,581` 格无损回读校验通过）
  - Sponge Schematic `.schem` v2：`previews/cliffside_lantern_archive/cliffside_lantern_archive.schem`（`1,581` 格无损回读校验通过）

## 四条公共动线 `walk` 验证结果（含楼梯出口复核）

所有起止点与途经点均以脚下方块坐标验证通过：

1. **室外入口踏步坪 → 主阅读厅中心**：`(5, 0, -9) -> (5, 2, -1)` — **`8` 步（PASS）**
2. **室外入口踏步坪 → 西侧挑崖灯亭观景边缘**（经廊桥 `(-2, 2, 0)`）：`(5, 0, -9) -> (-2, 2, 0) -> (-7, 2, 0)` — **`16 + 7 = 23` 步（PASS）**
3. **室外入口踏步坪 → 二层藏珍夹层**（经室内双宽楼梯 `(8, 5, 0)` 与楼梯顶落脚平台 `(8, 7, 3)`）：`(5, 0, -9) -> (8, 5, 0) -> (8, 7, 3) -> (6, 7, 0)` — **`12 + 3 + 5 = 20` 步（PASS）**
4. **二层藏珍夹层 → 二层室外观景廊**（经西廊门洞 `(4, 7, 0)`）：`(6, 7, 0) -> (4, 7, 0) -> (2, 7, 0)` — **`2 + 2 = 4` 步（PASS）**

## 审阅视角、对比图与冻结基线

- **V2 Cycles CPU 审阅图（`previews/cliffside_lantern_archive/review/`）**：`overview.png`、`north-approach.png`、`lantern-belvedere.png`、`cliff-underframe.png`、`eave-corbel-detail.png`、`reading-hall-eye.png`、`upper-veranda-eye.png`、`stair-section.png`、`hall-plan.png` 及内嵌贴图工程 `cliffside_lantern_archive.blend`。
- **V1 vs V2 同机位并排对比（`previews/cliffside_lantern_archive/v1-vs-v2-comparison/`）**：涵盖 `overview`、`north-approach`、`lantern-belvedere`、`cliff-underframe`、`eave-corbel-detail`、`reading-hall-eye`、`upper-veranda-eye` 共 7 组同光照/同机位并排对比图与 `comparison.json`。
- **冻结 V1 基线快照（保持未改）**：`projects/cliffside_lantern_archive/versions/v1-baseline/`。
