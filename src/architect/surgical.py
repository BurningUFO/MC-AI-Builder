"""Take a player's local edit on an existing blueprint through the ordinary plan diff."""

from collections import deque
from fnmatch import fnmatchcase
from itertools import product

from src.architect.design import DesignError, VoxelDesign
from src.architect.geometry_expression import predicate
from src.architect.grammar import LIGHT_BLOCKS, ROOF_MATERIALS, roof_family
from src.circulation import AIR
from src.construction.plan import VANILLA_BLOCKS
from src.core.building import BlockState


def local_gaze(gaze, plan):
    if not gaze:
        return None
    x, y, z = (value - origin for value, origin in zip(gaze["position"], plan["origin"], strict=True))
    rotation = plan["rotation"] // 90
    x, z = ((x, z), (z, -x), (-x, -z), (-z, x))[rotation]
    face = gaze["face"]
    sides = ("north", "east", "south", "west")
    if face in sides:
        face = sides[(sides.index(face) - rotation) % 4]
    return {"position": [x, y, z], "face": face}


def _box(module):
    return tuple(map(min, module["from"], module["to"])), tuple(map(max, module["from"], module["to"]))


def _inside(pos, bounds):
    return all(low <= axis <= high for axis, low, high in zip(pos, *bounds))


def _resolve_mod_blocks(spec, edit=None, available_mod_blocks=None):
    merged = {}
    for source in (
        (spec or {}).get("available_mod_blocks"),
        ((spec or {}).get("terrain_design") or {}).get("available_mod_blocks"),
        (edit or {}).get("available_mod_blocks") if isinstance(edit, dict) else None,
        available_mod_blocks,
    ):
        if isinstance(source, dict):
            merged.update(source)
        elif isinstance(source, (set, list, tuple, frozenset)):
            for item in source:
                merged.setdefault(item, {})
    return merged


def match_block_pattern(state: BlockState, pattern) -> bool:
    """Match a BlockState against a wildcard ID or ID[prop=val,...] pattern (or list of patterns)."""
    if pattern is None or pattern == "*":
        return True
    if isinstance(pattern, (list, tuple, set, frozenset)):
        return any(match_block_pattern(state, item) for item in pattern)
    if not isinstance(pattern, str) or not pattern.strip():
        raise DesignError("方块匹配模式必须是非空字符串。")
    id_pat, bracket, suffix = pattern.strip().partition("[")
    if not fnmatchcase(state.block_id, id_pat):
        return False
    if not bracket:
        return True
    if not suffix.endswith("]"):
        raise DesignError(f"方块状态匹配语法无效：{pattern}")
    state_props = dict(state.properties)
    for pair in suffix[:-1].split(","):
        if not pair:
            continue
        k, sep, v = pair.partition("=")
        if not sep or not fnmatchcase(state_props.get(k, ""), v):
            return False
    return True


def resolve_replacement_state(
    old_state: BlockState,
    target_block: str,
    explicit_properties: dict | None,
    available_mod_blocks=(),
) -> dict[str, str]:
    """Compute valid state properties for target_block, preserving compatible orientation from old_state."""
    mod_defaults = (
        available_mod_blocks[target_block].get("properties", {})
        if isinstance(available_mod_blocks, dict) and target_block in available_mod_blocks
        else {}
    )
    supplied = dict(explicit_properties or {})
    # Carry over compatible state properties when swapping within stair/slab/log/door families
    old_props = dict(old_state.properties)
    carry_candidates = {}
    for key in ("facing", "half", "shape", "type", "axis", "hinge", "open", "powered", "hanging", "waterlogged"):
        if key in old_props and key not in supplied:
            carry_candidates[key] = old_props[key]
    for key, val in carry_candidates.items():
        try:
            VoxelDesign.block_properties(target_block, {**supplied, key: val}, available_mod_blocks=available_mod_blocks)
            supplied[key] = val
        except DesignError:
            pass
    validated = VoxelDesign.block_properties(target_block, supplied, available_mod_blocks=available_mod_blocks)
    return {**mod_defaults, **validated}


def replace_blocks(
    building,
    selector: dict | list[dict],
    *,
    owners: dict | None = None,
    available_mod_blocks=(),
):
    """In-place selector/predicate block or state replacement without rewriting full module geometry.

    Supports filtering by:
    - section: str or list[str] (requires owners mapping pos -> section_id)
    - box: {"from": [x0,y0,z0], "to": [x1,y1,z1]} or top-level from/to
    - match / from_block: exact ID, fnmatch wildcard (e.g. "*light_blue*glass*"), or ID[k=v]
    - where: safe integer coordinate predicate expression
    """
    rules = selector if isinstance(selector, (list, tuple)) else [selector]
    if not rules:
        raise DesignError("replace_blocks 需要至少一条替换规则。")
    materials = VANILLA_BLOCKS | set(available_mod_blocks)
    total_changed: set[tuple[int, int, int]] = set()

    for rule in rules:
        if not isinstance(rule, dict):
            raise DesignError("replace_blocks 规则必须是对象。")
        target_block = rule.get("block") or rule.get("to_block") or rule.get("material")
        if not isinstance(target_block, str) or (target_block not in AIR and target_block not in materials):
            raise DesignError(f"替换目标材料 {target_block} 不在当前可用材料表中。")
        explicit_props = rule.get("properties")
        if explicit_props is not None and not isinstance(explicit_props, dict):
            raise DesignError("替换状态属性 properties 必须是键值对象。")

        sec_filter = rule.get("section")
        allowed_sections = None
        if sec_filter is not None:
            allowed_sections = {sec_filter} if isinstance(sec_filter, str) else set(sec_filter)
            if owners is None:
                raise DesignError("按建筑部分 section 过滤替换时需要提供部分归属映射。")

        box_raw = rule.get("box")
        if box_raw is None and "from" in rule and "to" in rule:
            box_raw = {"from": rule["from"], "to": rule["to"]}
        region_bounds = None
        if box_raw is not None:
            if (
                not isinstance(box_raw, dict)
                or any(
                    not isinstance(box_raw.get(k), (list, tuple))
                    or len(box_raw[k]) != 3
                    or any(type(v) is not int or abs(v) > 128 for v in box_raw[k])
                    for k in ("from", "to")
                )
            ):
                raise DesignError("replace_blocks 的 box 需要合法的三维整数 from/to 坐标。")
            region_bounds = _box(box_raw)

        pattern = rule.get("match", rule.get("from_block"))
        where_expr = rule.get("where")
        try:
            where_fn = predicate(where_expr) if where_expr is not None else None
        except ValueError as err:
            raise DesignError(str(err)) from err

        matched_updates = {}
        for pos, blk in list(building.blocks.items()):
            if allowed_sections is not None and owners.get(pos) not in allowed_sections:
                continue
            if region_bounds is not None and not _inside(pos, region_bounds):
                continue
            if not match_block_pattern(blk.state, pattern):
                continue
            if where_fn is not None and not where_fn(pos):
                continue
            if target_block in AIR:
                matched_updates[pos] = None
            else:
                new_props = resolve_replacement_state(
                    blk.state, target_block, explicit_props, available_mod_blocks=available_mod_blocks
                )
                new_state = BlockState(target_block, tuple(new_props.items()))
                if new_state != blk.state:
                    matched_updates[pos] = (target_block, new_props)

        for pos, update in matched_updates.items():
            if update is None:
                building.blocks.pop(pos, None)
            else:
                building.place(pos, update[0], **update[1])
            total_changed.add(pos)

    if not total_changed:
        raise DesignError("replace_blocks 未匹配到任何可替换的变化方块。")
    return building, sorted(total_changed)


def roof_cells(spec, building):
    if spec["kind"] == "cottage":
        return {pos for pos in building.blocks if pos[1] == 3}
    if spec["kind"] == "window_wall":
        height = spec["parameters"]["height"] - 1
        return {pos for pos in building.blocks if pos[1] == height}
    modules = list(spec.get("parameters", {}).get("modules", ()))
    if not modules and isinstance(spec.get("terrain_design"), dict):
        for section in spec["terrain_design"].get("sections", ()):
            modules.extend(section.get("modules", ()))
    cells = set()
    for module in modules:
        mode = module.get("mode")
        if module.get("from") is None or module.get("to") is None:
            continue
        bounds = _box(module)
        if mode == "roof":
            overhang = module.get("overhang")
            hollow = module.get("hollow")
            cells.update(
                VoxelDesign.generate_roof(
                    module["style"],
                    bounds,
                    1 if overhang is None else overhang,
                    "minecraft:oak_planks",
                    module.get("ridge_axis"),
                    hollow=False if hollow is None else bool(hollow),
                )
            )
        elif mode == "roof_courses":
            connect_steps = module.get("connect_steps")
            cells.update(
                VoxelDesign.generate_roof_courses(
                    module.get("style"),
                    bounds,
                    0 if module.get("overhang") is None else module["overhang"],
                    "minecraft:oak_planks",
                    module.get("ridge_axis"),
                    pitch=module.get("pitch"),
                    facing=module.get("facing") or "north",
                    connect_steps=True if connect_steps is None else connect_steps,
                    height_expr=module.get("height_expr"),
                )
            )
        elif mode == "framing":
            cells.difference_update(VoxelDesign.generate_framing(bounds, "minecraft:oak_log", module.get("spacing") or 4))
        elif cells and mode != "replace_blocks":
            cells = {pos for pos in cells if not _inside(pos, bounds) or mode == "shell"
                     and all(lo < v < hi for v, lo, hi in zip(pos, *bounds))}
    if cells:
        return cells & building.blocks.keys()

    # Legacy voxel roofs can have plain layers instead of a roof module. Look for a solid
    # interior patch above the walls, and keep only the roof material above that patch.
    mod_blocks = _resolve_mod_blocks(spec)
    for module in reversed(modules):
        if module.get("mode") == "fill" and "from" in module and "to" in module:
            lo, hi = _box(module)
            if lo[1] == hi[1] and lo[1] >= 3 and hi[0] - lo[0] >= 2 and hi[2] - lo[2] >= 2:
                base = module.get("block")
                layers = [_box(row) for row in modules if row.get("mode") == "fill" and row.get("block") == base]
                compatible = {base}
                prefix = roof_family(base, VANILLA_BLOCKS | set(mod_blocks))
                if prefix:
                    compatible.update(prefix + suffix for suffix in ("_stairs", "_slab"))
                bottom = min(a[1] for a, b in layers if a[1] == b[1] and a[1] >= 3
                             and b[2] - a[2] >= 2 and b[0] - a[0] >= 2)
                return {pos for pos, block in building.blocks.items() if pos[1] >= bottom
                        and any(_inside(pos, layer) for layer in layers) and block.state.block_id in compatible}
    return set()


def _wall_material(block):
    if block is None or block.block_entity is not None:
        return False
    kind = block.state.block_id
    return kind not in LIGHT_BLOCKS and not kind.endswith(("_stairs", "_slab", "_door"))


def _wall(building, gaze, roof, spec):
    if not gaze or gaze["face"] not in ("north", "south", "east", "west"):
        raise DesignError("请用准心对着要改的那面墙，再跟我说一声。")
    start = tuple(gaze["position"])
    axis = 0 if gaze["face"] in ("east", "west") else 2
    along = 2 - axis
    offset = 1 if gaze["face"] in ("east", "south") else -1
    if start[1] <= 0:
        raise DesignError("请把准心稍微抬高，对准地板上方的墙体。")

    def allowed(pos):
        front = list(pos)
        front[axis] += offset
        return (pos[1] > 0 and pos not in roof and _wall_material(building.blocks.get(pos))
                and not _wall_material(building.blocks.get(tuple(front))))

    if not allowed(start):
        raise DesignError("准心里的位置不属于当前方案的可改墙面。")
    found = {start}
    pending = deque(found)
    while pending:
        pos = pending.popleft()
        for dimension, direction in product((along, 1), (-1, 1)):
            neighbor = list(pos)
            neighbor[dimension] += direction
            neighbor = tuple(neighbor)
            if neighbor not in found and allowed(neighbor):
                found.add(neighbor)
                pending.append(neighbor)
    # Keep shared corner columns whenever the adjoining wall returns into the building.
    border = (min(pos[along] for pos in found), max(pos[along] for pos in found))
    if border[1] - border[0] >= 2 and spec["kind"] != "window_wall":
        shared = set()
        for pos in found:
            inward = list(pos)
            inward[axis] -= offset
            if pos[along] in border and allowed(pos) and _wall_material(building.blocks.get(tuple(inward))):
                shared.add(pos)
        found -= shared
    return found, along


def apply_edit(building, spec, edit, gaze, *, available_mod_blocks=None, owners=None):
    mod_blocks = _resolve_mod_blocks(spec, edit, available_mod_blocks)
    allowed_materials = VANILLA_BLOCKS | set(mod_blocks)

    if isinstance(edit, dict) and ("replace_blocks" in edit or edit.get("surface") == "replace_blocks"):
        selector = edit.get("replace_blocks", edit)
        replace_blocks(building, selector, owners=owners, available_mod_blocks=mod_blocks)
        return building

    roof = roof_cells(spec, building)
    surface, material = edit["surface"], edit["material"]
    if material not in allowed_materials:
        raise DesignError(f"材料 {material} 不在当前世界可用的原版或已注册模组材料列表中。")
    explicit_props = edit.get("properties") or {}
    mod_defaults = mod_blocks[material].get("properties", {}) if material in mod_blocks and isinstance(mod_blocks[material], dict) else {}

    if surface == "roof":
        prefix = roof_family(material, allowed_materials)
        if prefix is None or not roof:
            raise DesignError("我需要能辨认出原屋顶的范围，并用带配套楼梯/半砖的木板、石材或瓦材保留它的坡面。")
        changes = {}
        full_props = {**mod_defaults, **VoxelDesign.block_properties(material, explicit_props, available_mod_blocks=mod_blocks)}
        for pos in roof:
            block = building.blocks[pos]
            old = block.state.block_id
            if old in LIGHT_BLOCKS or block.block_entity is not None:
                continue
            suffix = next((form for form in ("_stairs", "_slab") if old.endswith(form)), "")
            if suffix:
                companion = prefix + suffix
                comp_defaults = (
                    mod_blocks[companion].get("properties", {})
                    if companion in mod_blocks and isinstance(mod_blocks[companion], dict)
                    else {}
                )
                changes[pos] = (companion, {**comp_defaults, **dict(block.state.properties)})
            else:
                changes[pos] = (material, full_props)
    else:
        wall, along = _wall(building, gaze, roof, spec)
        if surface == "wall":
            if material in LIGHT_BLOCKS or material.endswith(("_stairs", "_slab", "_door")) or "glass" in material:
                raise DesignError("整面墙需要整块墙材。想加玻璃时，告诉我窗户的位置和大小。")
            default_axis = {"axis": "y"} if material.endswith(("_log", "_stem", "_beam")) and "axis" not in explicit_props else {}
            props = {
                **mod_defaults,
                **VoxelDesign.block_properties(material, {**default_axis, **explicit_props}, available_mod_blocks=mod_blocks),
            }
            changes = {pos: (material, props) for pos in wall
                       if "glass" not in building.blocks[pos].state.block_id}
        else:
            if "glass" not in material and not material.endswith("_pane"):
                raise DesignError("窗洞可用玻璃类材料，请告诉我想要的颜色或样式。")
            props = {
                **mod_defaults,
                **VoxelDesign.block_properties(material, explicit_props, available_mod_blocks=mod_blocks),
            }
            width, height = edit.get("width", 2), edit.get("height", 2)
            x, y, z = gaze["position"]
            position = [x, y, z]
            floor = min(pos[1] for pos in wall)
            top = max(pos[1] for pos in wall)
            height = min(height, top - floor + 1) if edit.get("floor_to_ceiling") else height
            bottom = floor if edit.get("floor_to_ceiling") else min(y, top - height + 1)
            changes = {}
            anchor = position[along]
            for left in dict.fromkeys((anchor - (width - 1) // 2, anchor - width // 2, anchor - width + 1)):
                window = set()
                for column, row in product(range(left, left + width), range(bottom, bottom + height)):
                    position[along], position[1] = column, row
                    window.add(tuple(position))
                if window and window <= wall:
                    changes = {pos: (material, props) for pos in window}
                    break
            if not changes:
                raise DesignError("这里放不下这组窗户。请对准一段宽一点的墙，或告诉我缩小尺寸。")
    if not changes:
        raise DesignError("这处方案里没有需要替换的方块。")
    for pos, (block, properties) in changes.items():
        building.place(pos, block, **properties)
    return building
