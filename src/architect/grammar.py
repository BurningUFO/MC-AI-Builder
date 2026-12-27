"""Procedural building pieces and a conservative lighting layout for voxel designs."""

from collections import deque
from itertools import product

from src.architect.geometry_expression import integer_expression
from src.circulation import AIR
from src.construction.plan import VANILLA_BLOCKS, WOOD_FAMILIES
from src.core.roof import COURSE_STYLES, roof_courses, sample_roof_heights

ROOF_STYLES = ("gable", "hip", "parapet")
LIGHTING = ("torch", "lantern", "none")
ROOF_MATERIALS = {f"minecraft:{family}_planks": f"minecraft:{family}" for family in WOOD_FAMILIES}
ROOF_MATERIALS.update({f"minecraft:{base}": f"minecraft:{piece}" for base, piece in (
    ("stone", "stone"), ("cobblestone", "cobblestone"), ("stone_bricks", "stone_brick"), ("bricks", "brick"),
)})
HORIZONTAL = {"west": (-1, 0), "east": (1, 0), "north": (0, -1), "south": (0, 1)}
OPPOSITE = {"west": "east", "east": "west", "north": "south", "south": "north"}
LIGHT_BLOCKS = {"minecraft:torch", "minecraft:wall_torch", "minecraft:lantern"}

GRAMMAR_PROMPT = """For a house, prefer high-level architectural modules over hand-writing fragile block coordinates:
- Basic volume modes: "fill" (solid cuboid), "shell" (hollow 6-face cuboid), and "erase" (cut openings with block=null).
- A roof module has mode "roof", style "gable", "hip", or "parapet", from/to the two corners of the
  wall footprint at the roof's eave Y, block a plank, masonry, or shingle block, optional overhang (0-2, default 1),
  optional hollow (bool), and optional ridge_axis "x" or "z".
- A roof_courses module has mode "roof_courses", style "gable", "hip", "shed", "arch", or "cone" (or height_expr),
  from/to bounds, block a roof family material, optional overhang (0-2), pitch (1-4 half-blocks), ridge_axis,
  facing (for shed), backing_block, and connect_steps (default true) for smooth half-block slab/stair discretization with seam backing.
- A drop_to_ground module (or drop_to_ground=true on fill/shell/framing/field) automatically extends piers or
  retaining walls downward to rest on surveyed terrain surface_y+1 when terrain heightmap data is present, or down to y=0 on flatland sites.
- A door module has mode "door", from/to of a 1-wide single or 2-wide double doorway (bottom cell or 2-high box),
  block "*_door", facing ("north"/"east"/"south"/"west"), and optional hinge ("left"/"right"), automatically placing
  matching lower+upper halves with open=false and powered=false.
- A window_group module has mode "window_group", from/to along a wall plane or 4-wall perimeter, block glazing,
  optional width (1-8), height (1-8), spacing, vertical_spacing (2-16), margin (0-8), sill_block, and lintel_block.
- A framing module has mode "framing", from/to the diagonal corners of the frame, block an overworld
  log, optional spacing (2-8, default 4). It creates corner posts, repeated bays, and overhead beams.
- Parametric & edit modes: "curve" (coplanar Bezier with from, control_a, control_b, to), "field" (integer coordinate predicate where),
  and "replace_blocks" (in-place wildcard/state match with optional from/to, section, where, block, properties).
Set changes.lighting to "torch" (default for roof modules), "lantern", or "none"."""


def roof_family(material, available_mod_blocks=()):
    if material in ROOF_MATERIALS:
        return ROOF_MATERIALS[material]
    if material in available_mod_blocks:
        for prefix in dict.fromkeys((material.removesuffix("_planks"), material, material.removesuffix("s"))):
            if {prefix + "_stairs", prefix + "_slab"} <= set(available_mod_blocks):
                return prefix
    return None


def _spaced_posts(low, high, spacing):
    distance = high - low
    if distance <= 0:
        return {low}
    bays = max(1, (distance + spacing - 1) // spacing)
    if distance % 2 and bays % 2 == 0:
        bays += 1
    return {low + round(index * distance / bays) for index in range(bays + 1)}


def generate_roof(style, bounds, overhang=1, material="minecraft:spruce_planks", ridge_axis=None, *,
                  available_mod_blocks=(), hollow=False):
    """Return block states for a sealed roof with one continuous ceiling deck."""
    prefix = roof_family(material, available_mod_blocks)
    if style not in ROOF_STYLES or prefix is None or type(overhang) is not int or not 0 <= overhang <= 2 or type(hollow) is not bool:
        raise ValueError("屋顶需要人字顶、四面坡或女儿墙，以及一种受支持的木板或石材。")
    (x0, y, z0), (x1, upper, z1) = bounds
    if y != upper or x1 - x0 < 2 or z1 - z0 < 2:
        raise ValueError("屋顶范围需要同高且宽深至少 3 格。")
    ridge_axis = ridge_axis or ("x" if x1 - x0 >= z1 - z0 else "z")
    if ridge_axis not in ("x", "z"):
        raise ValueError("屋脊只能沿 x 或 z。")
    x0, x1, z0, z1 = x0 - overhang, x1 + overhang, z0 - overhang, z1 + overhang
    full, slab = (material, {}), (prefix + "_slab", {"type": "top", "waterlogged": "false"})
    cells = {}
    for x, z in product(range(x0, x1 + 1), range(z0, z1 + 1)):
        edges = {"east": x - x0, "west": x1 - x, "south": z - z0, "north": z1 - z}
        perimeter = min(edges.values()) == 0
        if style == "parapet":
            cells[x, y, z] = full
            if perimeter:
                cells[x, y + 1, z] = full
                corner = x in (x0, x1) and z in (z0, z1)
                cells[x, y + 2, z] = full if corner else slab
            continue
        cells[x, y - 1, z] = full
        cross = ("south", "north") if ridge_axis == "x" else ("east", "west")
        slope = tuple(edges) if style == "hip" else cross
        rise = min(edges[direction] for direction in slope)
        faces = [direction for direction in slope if edges[direction] == rise]
        along = ("east", "west") if ridge_axis == "x" else ("south", "north")
        gable_end = style == "gable" and min(edges[direction] for direction in along) <= overhang
        start = max(0, rise - 1) if hollow and not gable_end else 0
        for step in range(start, rise):
            cells[x, y + step, z] = full
        peak = (edges[cross[0]] + edges[cross[1]]) // 2 if style == "gable" else min(x1 - x0, z1 - z0) // 2
        if rise == peak:
            if style == "hip":
                along = ("east", "west") if x1 - x0 >= z1 - z0 else ("south", "north")
            end = min(edges[direction] for direction in along) == (peak if style == "hip" else 0)
            # A top slab needs a same-level face to click. The two solid verge caps seed the row.
            cells[x, y + rise, z] = full if end else slab
        elif len(faces) == 1:
            cells[x, y + rise, z] = (prefix + "_stairs", {
                "facing": faces[0], "half": "bottom", "shape": "straight", "waterlogged": "false",
            })
        else:
            cells[x, y + rise, z] = full
    return cells


def generate_roof_courses(
    style,
    bounds,
    overhang=0,
    material="minecraft:spruce_planks",
    ridge_axis=None,
    *,
    pitch=None,
    facing="north",
    connect_steps=True,
    backing_block=None,
    height_expr=None,
    available_mod_blocks=(),
):
    """Discretize a half-block roof surface into block, slab, stair, and seam-backing cells."""
    prefix = roof_family(material, available_mod_blocks)
    if prefix is None or type(connect_steps) is not bool:
        raise ValueError("渐进半格屋顶需要具备配套楼梯与半砖的木板、石材或已注册瓦材。")
    backing = backing_block or material
    allowed_backing = VANILLA_BLOCKS | set(ROOF_MATERIALS) | set(available_mod_blocks)
    if not isinstance(backing, str) or backing not in allowed_backing:
        raise ValueError(f"屋面衬底材料 {backing} 不在当前可用材料表中。")
    height_fn = integer_expression(height_expr) if height_expr is not None else None
    eff_style = style or ("gable" if height_fn is None else None)
    if height_fn is None and eff_style not in COURSE_STYLES:
        raise ValueError("roof_courses 需要 gable、hip、shed、arch、cone 样式或合法的 height_expr。")
    heights = sample_roof_heights(
        eff_style,
        bounds,
        overhang=0 if overhang is None else overhang,
        ridge_axis=ridge_axis,
        pitch=pitch,
        facing=facing or "north",
        height_fn=height_fn,
    )
    form_materials = {
        "block": material,
        "slab": prefix + "_slab",
        "stairs": prefix + "_stairs",
        "backing": backing,
    }
    cells = {}
    for pos, form, state in roof_courses(heights, connect_steps=connect_steps):
        cells[pos] = (form_materials[form], state)
    return cells


def generate_door(bounds, block_id="minecraft:spruce_door", *, facing="north", hinge=None):
    """Place a paired lower+upper single or double door with consistent state properties."""
    if not isinstance(block_id, str) or not block_id.endswith("_door"):
        raise ValueError("door 模块必须使用 *_door 门类方块。")
    if facing not in HORIZONTAL:
        raise ValueError("门朝向 facing 必须为 north、east、south 或 west。")
    if hinge is not None and hinge not in ("left", "right"):
        raise ValueError("门合页 hinge 只能为 left 或 right。")
    (x0, y0, z0), (x1, y1, z1) = bounds
    if y1 - y0 not in (0, 1):
        raise ValueError("门洞高度需指定底部单格或上下两格。")
    dx_span, dz_span = x1 - x0, z1 - z0
    cells = {}
    if dx_span == 0 and dz_span == 0:
        eff_hinge = hinge or "left"
        leaves = [((x0, z0), eff_hinge)]
    elif facing in ("north", "south") and dz_span == 0 and dx_span == 1:
        leaves = (
            [((x0, z0), "left"), ((x1, z0), "right")]
            if facing == "north"
            else [((x0, z0), "right"), ((x1, z0), "left")]
        )
    elif facing in ("east", "west") and dx_span == 0 and dz_span == 1:
        leaves = (
            [((x0, z0), "left"), ((x0, z1), "right")]
            if facing == "east"
            else [((x0, z0), "right"), ((x0, z1), "left")]
        )
    else:
        raise ValueError("door 模块支持宽 1 格单门或沿墙面宽 2 格双扇对开门。")

    for (lx, lz), leaf_hinge in leaves:
        cells[(lx, y0, lz)] = (
            block_id,
            {"facing": facing, "half": "lower", "hinge": leaf_hinge, "open": "false", "powered": "false"},
        )
        cells[(lx, y0 + 1, lz)] = (
            block_id,
            {"facing": facing, "half": "upper", "hinge": leaf_hinge, "open": "false", "powered": "false"},
        )
    return cells


def generate_window_group(
    bounds,
    block_id="minecraft:glass",
    *,
    width=2,
    height=2,
    spacing=None,
    vertical_spacing=None,
    margin=1,
    sill_block=None,
    lintel_block=None,
    facing=None,
    properties=None,
    sill_properties=None,
    lintel_properties=None,
):
    """Carve repeated symmetric window openings along a wall plane or 4-wall box, placing glazing & optional sill/lintel."""
    (x0, y0, z0), (x1, y1, z1) = bounds
    if type(width) is not int or not 1 <= width <= 8 or type(height) is not int or not 1 <= height <= 8:
        raise ValueError("窗组宽高需在 1–8 格之间。")
    if type(margin) is not int or not 0 <= margin <= 8:
        raise ValueError("窗组端距 margin 需在 0–8 格之间。")
    step = (width + 2) if spacing is None else spacing
    if type(step) is not int or not width + 1 <= step <= 24:
        raise ValueError("窗组水平间距 spacing 需至少为窗宽加 1 且不超过 24 格。")
    if vertical_spacing is not None and (type(vertical_spacing) is not int or not height + 1 <= vertical_spacing <= 16):
        raise ValueError("多层窗组层高间距 vertical_spacing 需至少为窗高加 1。")
    if facing is not None and facing not in HORIZONTAL:
        raise ValueError("窗组朝向 facing 必须为 north、east、south 或 west。")

    # Collect 1D wall runs: list of (coord_fn(u) -> (x, z), a0, a1, wall_normal)
    runs = []
    if z0 == z1:
        wall_normal = facing if facing in ("north", "south") else "north"
        runs.append((lambda u, z=z0: (u, z), x0, x1, wall_normal))
    elif x0 == x1:
        wall_normal = facing if facing in ("east", "west") else "west"
        runs.append((lambda u, x=x0: (x, u), z0, z1, wall_normal))
    elif x1 - x0 >= 2 and z1 - z0 >= 2:
        runs.extend((
            (lambda u, z=z0: (u, z), x0, x1, "north"),
            (lambda u, z=z1: (u, z), x0, x1, "south"),
            (lambda u, x=x0: (x, u), z0, z1, "west"),
            (lambda u, x=x1: (x, u), z0, z1, "east"),
        ))
    else:
        raise ValueError("window_group 需要位于单面墙平面或至少 3×3 的围合外墙范围。")

    total_h = y1 - y0 + 1
    if vertical_spacing is not None:
        if total_h < height:
            raise ValueError("墙面高度不足以放置指定高度的窗组。")
        y_starts = list(range(y0, y1 - height + 2, vertical_spacing))
        win_h = height
    else:
        win_h = min(height, total_h)
        y_starts = [y0]

    glaze_props = dict(properties or {})
    base_sill_props = dict(sill_properties or {})
    base_lintel_props = dict(lintel_properties or {})
    placements = {}
    erased = set()

    def _trim_props(trim_block: str, base_props: dict, wall_normal: str, *, is_sill: bool) -> dict:
        props = dict(base_props)
        if trim_block.endswith("_slab"):
            props.setdefault("type", "top" if is_sill else "bottom")
        elif trim_block.endswith("_stairs"):
            props.setdefault("facing", OPPOSITE[wall_normal])
            props.setdefault("half", "top" if is_sill else "bottom")
        elif trim_block.endswith(("_log", "_wood", "_beam", "_stem", "_hyphae")):
            props.setdefault("axis", "x" if wall_normal in ("north", "south") else "z")
        return props

    for coord_fn, a0, a1, wall_normal in runs:
        usable = (a1 - margin) - (a0 + margin) + 1
        if usable < width:
            continue
        run_sill_props = _trim_props(sill_block, base_sill_props, wall_normal, is_sill=True) if sill_block is not None else None
        run_lintel_props = _trim_props(lintel_block, base_lintel_props, wall_normal, is_sill=False) if lintel_block is not None else None
        count = 1 + (usable - width) // step
        used = (count - 1) * step + width
        offset = a0 + margin + (usable - used) // 2
        for idx in range(count):
            u_start = offset + idx * step
            cols = [coord_fn(u) for u in range(u_start, u_start + width)]
            for wy0 in y_starts:
                if sill_block is not None:
                    for wx, wz in cols:
                        placements[(wx, wy0 - 1, wz)] = (sill_block, dict(run_sill_props))
                if lintel_block is not None:
                    for wx, wz in cols:
                        placements[(wx, wy0 + win_h, wz)] = (lintel_block, dict(run_lintel_props))
                for wy in range(wy0, wy0 + win_h):
                    for wx, wz in cols:
                        pos = (wx, wy, wz)
                        if block_id in AIR:
                            erased.add(pos)
                            placements.pop(pos, None)
                        else:
                            placements[pos] = (block_id, dict(glaze_props))
                            erased.discard(pos)

    if not placements and not erased:
        raise ValueError("墙面可用宽度不足以容纳该尺寸与边距的窗组。")
    return placements, erased


def extend_columns_to_ground(
    seed_cells,
    *,
    terrain_surface=None,
    default_ground_y=0,
    max_depth=32,
):
    """Extend seeded foundation/pier cells downward so every active (x, z) column contacts surveyed terrain."""
    if not seed_cells:
        return {}
    by_col = {}
    for (x, y, z), spec in seed_cells.items():
        entry = by_col.get((x, z))
        if entry is None:
            by_col[(x, z)] = [y, y, spec, {y: spec}]
        else:
            if y < entry[0]:
                entry[0] = y
                entry[2] = spec
            if y > entry[1]:
                entry[1] = y
            entry[3][y] = spec

    out = {}
    for (x, z), (col_min_y, col_max_y, bottom_spec, explicit_ys) in by_col.items():
        if terrain_surface:
            surf_y = terrain_surface.get((x, z))
            if surf_y is not None:
                if col_max_y <= surf_y:
                    # Entire column is already below unexcavated natural ground
                    continue
                contact_y = max(col_min_y - max_depth, surf_y + 1)
            else:
                contact_y = col_min_y
        else:
            contact_y = max(col_min_y - max_depth, min(col_min_y, default_ground_y))

        start_y = contact_y if contact_y <= col_min_y else contact_y
        for y in range(start_y, col_max_y + 1):
            out[(x, y, z)] = explicit_ys.get(y, bottom_spec)
    return out


def generate_drop_to_ground(
    bounds,
    block_id,
    *,
    properties=None,
    terrain_surface=None,
    spacing=None,
    where_fn=None,
    hollow=False,
    default_ground_y=0,
    max_depth=32,
):
    """Generate pier columns or retaining foundation walls extending downward to contact natural terrain."""
    (x0, y0, z0), (x1, y1, z1) = bounds
    if spacing is not None and (type(spacing) is not int or not 1 <= spacing <= 16):
        raise ValueError("落地桥墩/基柱间距 spacing 需为 1–16 的整数。")
    if type(hollow) is not bool:
        raise ValueError("hollow 需为布尔值。")
    props = dict(properties or {})
    seed_cells = {}
    if where_fn is not None:
        for x, y, z in product(range(x0, x1 + 1), range(y0, y1 + 1), range(z0, z1 + 1)):
            if where_fn((x, y, z)):
                seed_cells[(x, y, z)] = (block_id, props)
    elif spacing is not None and spacing >= 2:
        if x0 == x1:
            cols = {(x0, z) for z in _spaced_posts(z0, z1, spacing)}
        elif z0 == z1:
            cols = {(x, z0) for x in _spaced_posts(x0, x1, spacing)}
        else:
            xs = _spaced_posts(x0, x1, spacing)
            zs = _spaced_posts(z0, z1, spacing)
            cols = {(x, z) for x in xs for z in (z0, z1)} | {(x, z) for x in (x0, x1) for z in zs}
        for x, z in cols:
            for y in range(y0, y1 + 1):
                seed_cells[(x, y, z)] = (block_id, props)
    else:
        for x, z in product(range(x0, x1 + 1), range(z0, z1 + 1)):
            if hollow and x1 - x0 >= 2 and z1 - z0 >= 2 and not (x in (x0, x1) or z in (z0, z1)):
                continue
            for y in range(y0, y1 + 1):
                seed_cells[(x, y, z)] = (block_id, props)

    return extend_columns_to_ground(
        seed_cells,
        terrain_surface=terrain_surface,
        default_ground_y=default_ground_y,
        max_depth=max_depth,
    )


def generate_framing(bounds, log_type, spacing=4, *, available_mod_blocks=()):
    supported = log_type in {f"minecraft:{wood}_log" for wood in WOOD_FAMILIES}
    supported |= log_type in available_mod_blocks and log_type.endswith(("_log", "_beam", "_stem"))
    if not supported or type(spacing) is not int or not 2 <= spacing <= 8:
        raise ValueError("立柱需要原木，柱距可设为 2–8 格。")
    (x0, y0, z0), (x1, y1, z1) = bounds
    if x1 - x0 < 2 or z1 - z0 < 2 or y1 <= y0:
        raise ValueError("框架需要立柱高度和至少 3×3 的跨度。")

    cells = {(x, y1, z): (log_type, {"axis": "x"})
             for x, z in product(range(x0, x1 + 1), (z0, z1))}
    cells.update({(x, y1, z): (log_type, {"axis": "z"})
                  for x, z in product((x0, x1), range(z0 + 1, z1))})
    columns = {(x, z) for x, z in product(_spaced_posts(x0, x1, spacing), (z0, z1))}
    columns.update(product((x0, x1), _spaced_posts(z0, z1, spacing)))
    for x, z in columns:
        for y in range(y0, y1 + 1):
            cells[x, y, z] = log_type, {"axis": "y"}
    return cells


def walkable_cells(building):
    for (x, y, z), support in building.blocks.items():
        kind = support.state.block_id
        if (y < 0 or kind in LIGHT_BLOCKS or kind.endswith("_stairs") or "glass" in kind
                or kind.endswith("_slab") and dict(support.state.properties).get("type") != "top"):
            continue
        feet = x, y + 1, z
        head = x, y + 2, z
        if all(cell not in building.blocks or building.blocks[cell].state.block_id in LIGHT_BLOCKS for cell in (feet, head)):
            yield feet


def illuminate(building, light="torch"):
    """Space lamps along walkable surfaces, with a lamp on each side of an open entry."""
    if light == "none":
        return
    floors = set(walkable_cells(building))
    if not floors:
        return
    blocks = building.blocks

    def solid(pos):
        block = blocks.get(pos)
        return (block is not None and block.state.block_id not in LIGHT_BLOCKS
                and "glass" not in block.state.block_id and not block.state.block_id.endswith(("_stairs", "_slab")))

    baseline = [(x, z) for x, y, z in blocks if y == 0]
    if baseline:
        x0, z0 = tuple(map(min, zip(*baseline)))
        x1, z1 = tuple(map(max, zip(*baseline)))
        edges = (
            ("north", range(x0 + 1, x1), lambda n, y: (n, y, z0)),
            ("south", range(x0 + 1, x1), lambda n, y: (n, y, z1)),
            ("west", range(z0 + 1, z1), lambda n, y: (x0, y, n)),
            ("east", range(z0 + 1, z1), lambda n, y: (x1, y, n)),
        )
        for face, columns, wall_point in edges:
            dx, dz = HORIZONTAL[face]
            for column in columns:
                x, y, z = wall_point(column, 1)
                if (x, y, z) not in floors or (x - dx, y, z - dz) not in floors:
                    continue
                pair = []
                for direction in (-1, 1):
                    support = next((wall_point(column + direction * distance, height)
                                    for distance, height in product((1, 2), (2, 1))
                                    if solid(wall_point(column + direction * distance, height))), None)
                    if support is not None:
                        sx, sy, sz = support
                        pair.append((sx + dx, sy, sz + dz))
                if len(pair) == 2:
                    for point in pair:
                        if point not in blocks:
                            building.place(point, "minecraft:wall_torch", facing=face)

    covered = set()

    def cover(start):
        pending = deque([(start, 0)])
        seen = {start}
        while pending:
            point, distance = pending.popleft()
            covered.add(point)
            if distance == 5:
                continue
            x, y, z = point
            for dx, dz in HORIZONTAL.values():
                other = x + dx, y, z + dz
                if other in floors and other not in seen:
                    pending.append((other, distance + 1))
                    seen.add(other)

    for pos in sorted(floors):
        if pos in covered:
            continue
        x, y, z = pos
        if pos not in blocks:
            wall = next((direction for direction, (dx, dz) in HORIZONTAL.items()
                         if solid((x + dx, y + 1, z + dz))), None)
            if wall and light == "torch" and (x, y + 1, z) not in blocks:
                building.place((x, y + 1, z), "minecraft:wall_torch", facing=OPPOSITE[wall])
            elif light == "lantern":
                hanger = x, y + 1, z
                if solid((x, y + 2, z)) and hanger not in blocks:
                    building.place(hanger, "minecraft:lantern", hanging="true", waterlogged="false")
                else:
                    building.place(pos, "minecraft:lantern", hanging="false", waterlogged="false")
            else:
                building.place(pos, "minecraft:torch")
        cover(pos)
