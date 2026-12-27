# 独立 Blender 建筑工作流

在仓库根目录运行。准备本机的 BMC4 实例目录及 Blender。默认使用 `tools/blender/blender.exe`，也可以传 `--blender` 指定安装位置。方块资源从 BMC4 安装目录读取。

~~~powershell
$py = '.\.venv\Scripts\python.exe'
$env:MCBUILDER_INSTANCE = '<PCL 的 BMC4 版本目录>'
& $py -B -m src new --sample courtyard --title '庭院'
~~~

在 `projects/courtyard/design.py` 编写 `build()`。返回 `Building`，或返回 `(Building, {(x, y, z): "02 一楼/门窗"})`。部件路径用斜线组织，未分组的方块归入 Structure。项目使用原有的 Minecraft X 东、Y 上、Z 南坐标。

~~~powershell
& $py -B -m src build --sample courtyard --preset quick --view overview
& $py -B -m src render --sample courtyard --preset review --view overview --view top
& $py -B -m src open --sample courtyard
& $py -B -m src render --sample courtyard --preset final
& $py -B -m src verify --sample courtyard
~~~

`build` 运行设计源码、校验真实安装资源并渲染。`generate` 单独生成蓝图和材料索引。只调相机、光照或表现方式时使用 `render`。每档保留最新一次输出，位置为 `previews/<工程>/<档位>/`。

| 档位 | Cycles 设置 | 默认输出 |
| --- | --- | --- |
| `quick` 快速设计 | 720×600，最多 4 采样 | 首个视角。可重复传 `--view`，用 `--save-scene` 同时保存工程 |
| `review` 建筑审阅 | 1080×900，最多 16 采样 | 前四个视角及含全部机位的工程 |
| `final` 最终交付 | 1440×1200，最多 64 采样 | 全部视角、工程及复验。传 `--view` 可选代表图，工程仍包含其他机位 |

Cycles 优先探测 OptiX，再探测 CUDA，必要时使用 CPU。`render.json` 记录输入哈希和每张图耗时。`--look game` 使用中性日光、Standard 色彩和 JAR 模型贴图。`--look showcase` 使用带色温的日光和 AgX，适合表现建筑体量与室内外明暗。静态预览使用第一张动画帧和近似的植被染色，相关说明见材料索引或交付复验。

## 机位和剖面

省略 `views.json` 时，自动生成 `overview, front, rear, west, east, top`。顶部为正俯视，图像上方朝北。按需在项目目录加入 `views.json`。

~~~json
{
  "views": {
    "street": {"position": [-18, 8, 24], "target": [0, 4, 0], "scale": 29},
    "inside": {"position": [2.5, 2.65, 5.5], "target": [2, 2.6, 0], "lens": 20},
    "floor": {"position": [0, 36, 0], "target": [0, 1, 0], "scale": 24, "section": "Ground plan"}
  },
  "sections": {
    "Ground plan": {"min": [null, 0, null], "max": [null, 3, null]}
  },
  "stage": {"ground_y": -0.04, "sun": [-4, 6, 5]}
}
~~~

相机用 `scale` 指定正交宽度，或用毫米 `lens` 指定透视镜头。近距离可设置 `clip_start`。剖面 `min/max` 包含边界方块，用 `null` 代表该轴不限，`include/exclude` 可用部件路径挑选或隐藏整组。剖面按保留的方块重新合并网格。建筑和布景分别列在 Outliner。可用鼠标中键和滚轮自由观察，顶部 Scenes 菜单切换剖面。时间轴上每个标记绑定一个机位，选对应的帧后按小键盘 0 查看相机。要看地下室实景，也可从指定的室内相机直接切入。

## 选材和版本

材料索引用 Pillow 读取像素色并生成拼图。使用已装 Pillow 的 Python，或在当前虚拟环境运行 `& $py -m pip install Pillow`。目录索引和已查询的外观缓存写入 `.cache/material-library/`。

~~~powershell
& $py -B -m src materials '方解石' --kind stone --style classical --color '#cbc1ab' --limit 8 --sheet calcite.png
& $py -B -m src materials --id twigs:spruce_table --id quark:cyan_framed_glass --json
~~~

搜索支持中英文名称、方块 ID、模组、用途、风格标签和代表贴图平均色。中文取自本机语言文件和启用的资源包。拼图展示真实的代表贴图，有些家具贴图会展开成多个面。JSON 提供静态模型匹配的状态示例。特殊模型会标记原因，确有需要时用 `--approximate` 为已安装方块显式启用视觉替代，并查看报告。`building.json` 记录原始方块状态。

### 检查指定方块状态

先用 `--id … --json` 查本机模型使用的状态字段和一个可匹配的示例。用 `--state` 查询指定的状态，可以在一条命令里比较同一个 ID 的多种状态。

~~~powershell
& $py -B -m src materials --state 'minecraft:warped_trapdoor[facing=east,half=bottom,open=true]' --state 'minecraft:warped_trapdoor[facing=east,half=top,open=false]' --json
& $py -B -m src materials --state 'twigs:polished_calcite_brick_wall[east=tall,north=none,south=low,up=true,west=none]' --json
~~~

`geometry` 按所选模型部件列出父模型链、加权选项数及旋转后每个模型元素的可见面边界。边界以格内 Minecraft X、Y、Z 的 1/16 格为单位。例子里，开启的活板门占 X=0–3，顶半部闭合时占 Y=13–16。通过 `textures` 查模型的贴图，或用 `--sheet` 看代表贴图。查看开孔需结合贴图，格内边界适合检查厚度、连接及邻格位置。JSON 的 `unverified_properties` 标记模型条件无法核实的值，例如含水和供电。

墙、栅栏和玻璃板要给全模型所需的连接方向。隔离柱、断开的栏杆及特殊朝向都可以在 `Building` 中显式指定。检查几个方块的遮挡或接合时，用原有 `build --preset quick --view …` 渲染对应局部，必要时在 `views.json` 用 `include/exclude` 或坐标剖切。截面、换角度和模型查询共用同一份方块状态。

### 版本

~~~powershell
& $py -B -m src snapshot --sample courtyard --version before-window --preset review --view overview --view top
# 修改 design.py 后重跑 build，再检查定向修改的范围
& $py -B -m src diff projects/courtyard/versions/before-window projects/courtyard --bounds 3 2 6 7 4 6
& $py -B -m src restore --sample courtyard --version before-window --as courtyard-before-window
~~~

`snapshot` 保存设计源码、蓝图、分组、相机、材料和选中的关键图片。源码使用单个 `design.py` 并可复用仓库中的共享 Python 模块。`diff --bounds` 使用包含边界的最小和最大坐标，越界时返回非零。可用 `--out` 导出逐块差异。`restore` 把指定版本恢复为可继续生成和渲染的新工程。Git 中的快照保留原始文件哈希和图像。从公开快照恢复后，用本机 BMC4 运行 `generate` 补齐材料索引，再运行 `render`、`walk` 或 `compare-views`。经典建筑和仅存蓝图的历史稿可用原蓝图及 `render --instance <BMC4 目录>` 重建预览。 [公开效果与版本归档](previews/README.md)

## 设计比较和动线

先打开参考图，记下它解决的具体设计问题，例如哪一段屋脊应该压低、塔顶和侧台谁应成为焦点。体量有分歧时，用两份小型 Python 草案快速生成主要块面。几何确定后再查本机材质和构件状态。可从 [建筑参考与案例](architecture-intelligence.md) 按构件或空间问题查找线索。

复刻局部时，优先用合法取得的最高分辨率画面。已有视频可用 `ffmpeg -ss 00:03:12.400 -i reference.mp4 -frames:v 1 frame.png` 按施工节点提取原尺寸帧。用 Pillow 按原像素裁剪并保留时码或图集位置及裁框。放大显示用最近邻观察原像素。把同机位的施工阶段对应到 `views.json` 中的部件显隐，逐次核对托件、面层和遮挡。参考清晰度不足时，记录可辨的空间关系及采用的推断。

~~~powershell
& $py -B -m src walk projects/courtyard --from 0 0 6 --via 2 3 1 --to 4 6 2
& $py -B -m src compare-views projects/courtyard/versions/before-window projects/courtyard --view overview --view top --cpu --out previews/courtyard/window-comparison
~~~

`walk` 的端点和途经点是**脚下方块**的 X、Y、Z。检查读取蓝图和同版材料索引，沿四邻格搜索全块、台阶与直楼梯的步行路径，要求支撑方块上面两格为空且相接边缘高差至多半格。可以重复传 `--via` 指定落脚平台。路线不通时返回非零，`--out` 可存路径坐标。门、转角楼梯、攀爬和模组特殊碰撞需结合剖面另验。桥宽、护栏和内部视线也要单独看图。

`compare-views` 接受已生成的工程或快照目录，需要 `materials` 同样使用的 Pillow。默认使用首个工程的机位和布景，`--views-file` 可指定给两边共用的新机位。默认以 quick 渲染，灯笼方块在画面中，随方块位置生成的补光在两边均关闭。命令把独立图、原尺寸并排图和蓝图增删替换统计写入新目录，工程和快照可直接继续使用。剖切视角用于对比时优先按坐标定义切面，组名过滤也适用于两边的部件。

若主体偏离原图光轴，可以给 `views.json` 的机位加镜头平移，如 `"shift": [0.787879, -0.209794]`。两个分量的正方向分别向右、向上，默认均为零。当前横幅档位使用方形像素，两个分量都按**取景宽度**计。已知原图焦距为 `f` 像素、主点为 `(cx,cy)`，裁框为从左上起的 `(x,y,w,h)`，且 `w/h` 与渲染相同，保持原来的位置和朝向，设 `lens = 36*f/w`，`shift = [(x+w/2-cx)/w, (cy-y-h/2)/w]`。重开工程时会核对保存的镜头平移。[东花亭相机与留出点](../projects/sky_limit_pavilion/references/align.py)

复刻时先在 `views.json` 调整方位、俯仰、投影和取景。给每个有对应画面的选定机位传 `--reference VIEW IMAGE`。例如在上方命令中加入 `--reference overview references/oblique.jpg --reference top references/roof.png`，得到原作、前版、后版三栏，两个 Blender 画面仍共用相机和光照。原图按比例缩放并留边，`comparison.json` 记录原图路径、像素尺寸和 SHA-256。未指定参考的机位仍生成两栏。近似匹配的视角适合检查轮廓、结构数量和留白，尺寸估计另记拍摄角度和清晰度限制。

跨楼层、跨庭院或跨轨道的建筑，分别对每个公共目的地执行 `walk`。平面相邻的两块铺面也要查高差及连接。为判断路径是否经过预期设施，可用 `--via` 指定桥面、平台或门口，并查看输出路径。鸢坡站的远侧站台在基线外观和平面中均存在，独立审阅后加测该路线才证实断开。[站台剖面和路线记录](../projects/art_nouveau_hillside_station/README.md#复验)

复杂建筑需要独立判断时，用 `snapshot` 冻结作品，请未参与设计的 Codex 子 Agent 先打开原需求、参考图和真实渲染图。先请它记录少数问题的部位、现象、优先级、可能成因和复验时应看到的变化。观察角度不足时，请它提出一个能判定疑点的新机位或剖面，使用 `--views-file` 给两版共用相机。设计者的自评留到初判之后。

复验提供同机位的前后图、差异范围及对应的路线证据。沿用原问题逐项判定已解决、部分改善、未解决或引入退化。构图、空间可读性和公共连接各有相应的图像或蓝图证据。简单改色和小修可以直接定向检查。

现有 `--sample medieval_house` 等样例支持原命令和 `--quality draft`。也可加 `--preset quick --view 01-front` 使用新版单视角设计模式。

## 本机验收

[折岸植物标本馆](../projects/oxbow_herbarium/design.py)由椭圆展厅、斜向阅读翼、夹层露台和地下档案室组成。首稿和改窗前版本保存在项目的 `versions/`。南窗由透明玻璃换成 Quark 青色镶框玻璃，[方块差异](../projects/oxbow_herbarium/south-window-diff.json)记录了 12 格替换，窗外零改动。另将改窗前版本恢复到测试工程并重生成，蓝图 SHA-256 一致。

同一份中世纪住宅的八格窗户改色蓝图，在本机 Blender 5.2.4 中也测了两次命令。旧 draft 输出四张 720×600 图、保存并重开工程，用时 **9.54 秒**。新版 quick 输出一张同分辨率的正面图，用时 **3.52 秒**，包括这次修改的索引刷新。另用原有命令重新生成经典住宅并重开验证，四张图均可解码。此次会话的 GPU 探测未返回可用设备，测量使用 Cycles CPU。

标本馆门廊改前的工程覆盖 3546 格、32 个合并部件、5 个场景、13 个机位和 35 张嵌入贴图。实际切换了相机标记和屋顶部件可见性，当时的 7 张 1440×1200 成图用时约 4 分 46 秒。门廊改后复验覆盖 3568 格，沿用 `previews/oxbow_herbarium/final/`。 [前后效果与重开记录](previews/fine-detail/README.md)

## 蓝图导出、离线可建造性审计与双脑 Architect CLI

除独立 Blender 建模与渲染外，`python -m src` 现提供面向跨工具互操作、纯 CPU 生存仿真验收与工作区健康巡检的四组子命令，均可在不启动 Minecraft 与无 GPU 环境（`$env:MC_AI_BUILDER_RENDER_MODE = 'skip'`）下直接运行：

~~~powershell
# 1. 导出为 Sponge .schem（v2/v3）或原版 Structure .nbt，并可选做无损往返校验
& $py -B -m src export projects/cliffside_lantern_archive --format schem --schem-version 2 --verify-roundtrip --out out/cliffside.schem
& $py -B -m src export projects/cliffside_lantern_archive --format nbt --include-air --verify-roundtrip --out out/cliffside.nbt

# 2. 静态 SpatialLinter + 动线与后勤审计；加 --simulate 同时运行纯 Java CpuConstructionSimulator 生存仿真，加 --strict 在失败时返回非零退出码
& $py -B -m src audit projects/cliffside_lantern_archive --ground-y 0 --simulate --strict --out out/audit.json --markdown out/audit.md

# 3. 将外部 .json / .nbt / .schem 蓝图编译为 Plan Contract v2 生存施工包（building.json + construction-plan.json）
& $py -B -m src import-plan out/cliffside.schem --building-id cliffside_imported --origin 0 0 0 --rotation 0 --out-dir out/imported-bundle

# 4. 扫描工作区全部正式工程的 SpatialLinter、可达性与定点修复建议（--include-custom 可纳入临时 custom_* 工程；加 --simulate 联动无头 Java CpuConstructionSimulator 对比修复前后生存建造完成度）
& $py -B -m src health --workspace . --out out/workspace-health.json
& $py -B -m src health --workspace . --simulate --out out/workspace-health-sim.json
~~~

| 子命令 | 关键参数与默认行为 | 用途说明 |
| --- | --- | --- |
| `export <project>` | `--format {nbt,schem}`（默认 `schem`）、`--schem-version {2,3}`（默认 `2`）、`--include-air`、`--verify-roundtrip`、`--out <path>` | 无损导出方块与属性至主流蓝图格式 |
| `audit <project>` | `--ground-y <int>`、`--out <json>`、`--markdown <md>`、`--simulate`、`--strict` | 静态空间/门洞/后勤检查，可选联动无头 Java 生存仿真器验收 |
| `import-plan <source>` | `--building-id <id>`、`--origin X Y Z`、`--rotation {0,90,180,270}`、`--out-dir <dir>` | 外部蓝图规范化导入与 Plan Contract v2 分阶段打包 |
| `health` | `--workspace <root>`、`--include-custom`、`--simulate`、`--out <json>` | 批量巡检 `projects/` 工程健康度与定向修复建议，加 `--simulate` 可对比修复前后的纯 Java 生存建造完成度 |

### Dual-Brain Architect 服务启动参数（`python -m src.architect`）

独立 Architect 编排服务支持 `http`、`fixture`、`codex`、`gemini` 与双脑自动热切换 `auto`（默认主脑由 `--primary-brain` 或环境变量 `MC_AI_BUILDER_PRIMARY_BRAIN` 指定，缺省为 `gemini`，遇 `429`/配额/连接错误自动粘性切换至备脑）：

~~~powershell
# 自动双脑模式（Gemini 主脑 + Codex 备脑热切换，带现场视觉观察与后台规划）
& $py -B -m src.architect --config <mcaibuilder-architect.json> --instance <BMC4 目录> `
  --provider auto --primary-brain gemini `
  --gemini-fast-model gemini-helium-low --gemini-deep-model gemini-4-neon-low --gemini-effort high `
  --share-observations --planning

# 仅使用 Gemini 或仅使用 Codex 单脑模式
& $py -B -m src.architect --config <mcaibuilder-architect.json> --instance <BMC4 目录> --provider gemini
& $py -B -m src.architect --config <mcaibuilder-architect.json> --instance <BMC4 目录> --provider codex --codex-model <model> --codex-effort <effort>
~~~

核心标志速查：`--provider {http,fixture,codex,gemini,auto}`、`--primary-brain {gemini,codex}`、`--gemini-fast-model`（默认 `gemini-helium-low`）、`--gemini-deep-model`（默认 `gemini-4-neon-low`）、`--gemini-effort {low,medium,high,xhigh,max}`（默认 `high`）、`--codex-model`、`--codex-effort`、`--codex-budget-log`、`--codex-max-tokens`、`--codex-max-turns`、`--share-observations`、`--planning / --no-planning`。详细性能机理与多层实机基准见 [V1.2–V1.3 极限压榨工程白皮书](v1-2-extreme-squeeze-benchmark-report.md)。
