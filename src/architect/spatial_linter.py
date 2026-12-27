"""Sub-20ms online spatial, circulation, and structural linter for voxel blueprints."""

from collections import deque
from dataclasses import dataclass, field
import gc
from itertools import product
from time import perf_counter
from typing import Any, Mapping, Sequence

from src.circulation import (
    AIR,
    DIRECTIONS,
    NON_FLOORS,
    is_gravity_block,
    is_passable_block,
)
from src.core.building import BlockState, Building, Position


# Packed coordinate layout: k = ((x + 512) << 20) | ((z + 512) << 10) | (y + 512)
# Then xz_k = k >> 10 packs (x, z) into a single int, and +1 / +2 steps along +Y!
_BIAS = 512
_DX = 1 << 20
_DZ = 1 << 10
_DY = 1
_XZ_DX = 1 << 10
_XZ_DZ = 1

# Cardinal neighbor table ordered (E, W, S, N):
# (dx, dz, packed_delta_3d, packed_delta_xz, cur_idx, nb_idx)
_NEIGHBOR_PACKED: tuple[tuple[int, int, int, int, int, int], ...] = (
    (1, 0, _DX, _XZ_DX, 0, 2),     # East: cur[0..1] vs nb[2..3]
    (-1, 0, -_DX, -_XZ_DX, 2, 0),  # West: cur[2..3] vs nb[0..1]
    (0, 1, _DZ, _XZ_DZ, 4, 6),     # South: cur[4..5] vs nb[6..7]
    (0, -1, -_DZ, -_XZ_DZ, 6, 4),  # North: cur[6..7] vs nb[4..5]
)
_BFS_DIRS: tuple[tuple[int, int, int], ...] = (
    (_DX, 0, 2),
    (-_DX, 2, 0),
    (_DZ, 4, 6),
    (-_DZ, 6, 4),
)
_XZ_NEIGHBOR_DELTAS: tuple[int, ...] = (_XZ_DX, -_XZ_DX, _XZ_DZ, -_XZ_DZ)
_CARDINAL_XZ: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))

# Pure C-hashable caches avoiding dataclass BlockState.__hash__ overhead:
# Entry format: (kind_code, props_dict, rel_flat8, is_shingle_like)
# kind_code ints: 0=air, 1=passable, 2=solid, 3=slab_top, 4=slab_bottom, 5=stair_top,
#                 6=stair_bottom, 7=door, 8=gravity, 9=furniture, 10=hazard
_K_AIR = 0
_K_PASSABLE = 1
_K_SOLID = 2
_K_SLAB_TOP = 3
_K_SLAB_BOT = 4
_K_STAIR_TOP = 5
_K_STAIR_BOT = 6
_K_DOOR = 7
_K_GRAVITY = 8
_K_FURNITURE = 9
_K_HAZARD = 10
_NON_SUPPORT_KINDS = (_K_AIR, _K_PASSABLE, _K_DOOR, _K_HAZARD)

_SIMPLE_ID_CACHE: dict[str, tuple[int, dict[str, str], tuple[int, ...] | None, bool]] = {}
_PROPS_CACHE: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[int, dict[str, str], tuple[int, ...] | None, bool]] = {}
_FULL_REL = (2, 2, 2, 2, 2, 2, 2, 2)
_SLAB_BOT_REL = (1, 1, 1, 1, 1, 1, 1, 1)
_EMPTY_PROPS: dict[str, str] = {}


def _pack(x: int, y: int, z: int) -> int:
    return ((x + 512) << 20) | ((z + 512) << 10) | (y + 512)


def _unpack(key: int) -> Position:
    return (
        ((key >> 20) & 0x3FF) - 512,
        (key & 0x3FF) - 512,
        ((key >> 10) & 0x3FF) - 512,
    )


def _classify_fast(bid: str, raw_props: tuple[tuple[str, str], ...]):
    if not raw_props:
        cached = _SIMPLE_ID_CACHE.get(bid)
        if cached is not None:
            return cached
        props = _EMPTY_PROPS
    else:
        ckey = (bid, raw_props)
        cached = _PROPS_CACHE.get(ckey)
        if cached is not None:
            return cached
        props = dict(raw_props)

    is_roof_mat = "_shingles" in bid or bid.endswith(("_tile", "_tile_stairs", "_tile_slab"))
    if bid in AIR:
        res = (_K_AIR, props, None, is_roof_mat)
    elif is_passable_block(bid):
        res = (_K_PASSABLE, props, None, is_roof_mat)
    elif bid.endswith("_door"):
        res = (_K_DOOR, props, None, is_roof_mat)
    elif bid in NON_FLOORS:
        res = (_K_HAZARD, props, None, is_roof_mat)
    elif is_gravity_block(bid):
        res = (_K_GRAVITY, props, _FULL_REL, is_roof_mat)
    elif any(tag in bid for tag in ("_table", "_chair", "_bench", "_stool", "_desk", "_counter")) or bid.endswith(
        ("_trapdoor", "_fence", "_fence_gate", "_wall", "_pane", "_bars")
    ):
        res = (_K_FURNITURE, props, None, is_roof_mat)
    elif bid.endswith("_slab"):
        slab_type = props.get("type", "bottom")
        if slab_type == "bottom":
            res = (_K_SLAB_BOT, props, _SLAB_BOT_REL, is_roof_mat)
        elif slab_type in ("top", "double"):
            res = (_K_SLAB_TOP, props, _FULL_REL, is_roof_mat)
        else:
            res = (_K_FURNITURE, props, None, is_roof_mat)
    elif bid.endswith("_stairs"):
        half = props.get("half", "bottom")
        if half == "top":
            res = (_K_STAIR_TOP, props, _FULL_REL, is_roof_mat)
        elif half == "bottom":
            facing = props.get("facing", "north")
            if facing == "east":
                rel = (2, 2, 1, 1, 1, 2, 1, 2)
            elif facing == "west":
                rel = (1, 1, 2, 2, 1, 2, 1, 2)
            elif facing == "south":
                rel = (1, 2, 1, 2, 2, 2, 1, 1)
            else:
                rel = (1, 2, 1, 2, 1, 1, 2, 2)
            res = (_K_STAIR_BOT, props, rel, is_roof_mat)
        else:
            res = (_K_FURNITURE, props, None, is_roof_mat)
    else:
        res = (_K_SOLID, props, _FULL_REL, is_roof_mat)

    if not raw_props:
        if len(_SIMPLE_ID_CACHE) < 4096:
            _SIMPLE_ID_CACHE[bid] = res
    elif len(_PROPS_CACHE) < 4096:
        _PROPS_CACHE[(bid, raw_props)] = res
    return res


def inverse_xz(x: int, z: int, rotation: int) -> tuple[int, int]:
    return ((x, z), (z, -x), (-x, -z), (-z, x))[(rotation // 90) % 4]


def normalize_excavation(excavation: Sequence[Any] | None) -> set[Position]:
    if not excavation:
        return set()
    first = excavation[0]
    if isinstance(first, (list, tuple)) and len(first) == 3:
        return {(p[0], p[1], p[2]) for p in excavation}
    cells: set[Position] = set()
    for item in excavation:
        if isinstance(item, Mapping) and "from" in item and "to" in item:
            a, b = item["from"], item["to"]
            low = (min(a[0], b[0]), min(a[1], b[1]), min(a[2], b[2]))
            high = (max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2]))
            cells.update(product(range(low[0], high[0] + 1), range(low[1], high[1] + 1), range(low[2], high[2] + 1)))
        elif isinstance(item, (list, tuple)) and len(item) == 3:
            cells.add((item[0], item[1], item[2]))
    return cells


def _normalize_excavation_packed(excavation: Sequence[Any] | None) -> set[int]:
    if not excavation:
        return set()
    first = excavation[0]
    if isinstance(first, (list, tuple)) and len(first) == 3:
        return {((p[0] + 512) << 20) | ((p[2] + 512) << 10) | (p[1] + 512) for p in excavation}
    out: set[int] = set()
    for item in excavation:
        if isinstance(item, Mapping) and "from" in item and "to" in item:
            a, b = item["from"], item["to"]
            x0, x1 = min(a[0], b[0]), max(a[0], b[0])
            y0, y1 = min(a[1], b[1]), max(a[1], b[1])
            z0, z1 = min(a[2], b[2]), max(a[2], b[2])
            for x in range(x0, x1 + 1):
                xb = (x + 512) << 20
                for z in range(z0, z1 + 1):
                    xzb = xb | ((z + 512) << 10)
                    for y in range(y0, y1 + 1):
                        out.add(xzb | (y + 512))
        elif isinstance(item, (list, tuple)) and len(item) == 3:
            out.add(((item[0] + 512) << 20) | ((item[2] + 512) << 10) | (item[1] + 512))
    return out


def _project_terrain_packed(
    terrain: Mapping[str, Any] | None,
    origin: Sequence[int] | None,
    mark: Sequence[int] | None,
    rotation: int,
    exc_k: set[int],
) -> dict[int, int]:
    """Project surveyed terrain surface_y into packed xz_k -> local surface Y."""
    if not terrain or "surface_y" not in terrain or "min" not in terrain:
        return {}
    if mark is None and origin is not None:
        site_origin = (terrain.get("site") or {}).get("origin")
        if site_origin is not None:
            mark = site_origin
        elif abs(origin[0]) <= 64 and abs(origin[2]) <= 64:
            mark = (0, 0, 0)
        else:
            mark = origin
    if origin is not None and mark is not None:
        dx, dy, dz = origin[0] - mark[0], origin[1] - mark[1], origin[2] - mark[2]
    else:
        dx = dy = dz = 0
    has_exc = bool(exc_k)
    t_min = terrain["min"]
    min_x, min_z = t_min[0] - dx, t_min[2] - dz
    rot_idx = (rotation // 90) % 4
    surface: dict[int, int] = {}
    if rot_idx == 0:
        for j, row in enumerate(terrain["surface_y"]):
            lz = min_z + j
            zb = lz + 512
            for i, raw_y in enumerate(row):
                if raw_y is None:
                    continue
                lx = min_x + i
                xz_k = ((lx + 512) << 10) | zb
                ly = raw_y - dy
                if has_exc:
                    base_3d = xz_k << 10
                    while (base_3d | (ly + 512)) in exc_k:
                        ly -= 1
                surface[xz_k] = ly
    else:
        for j, row in enumerate(terrain["surface_y"]):
            mz = min_z + j
            for i, raw_y in enumerate(row):
                if raw_y is None:
                    continue
                mx = min_x + i
                if rot_idx == 1:
                    lx, lz = mz, -mx
                elif rot_idx == 2:
                    lx, lz = -mx, -mz
                else:
                    lx, lz = -mz, mx
                xz_k = ((lx + 512) << 10) | (lz + 512)
                ly = raw_y - dy
                if has_exc:
                    base_3d = xz_k << 10
                    while (base_3d | (ly + 512)) in exc_k:
                        ly -= 1
                surface[xz_k] = ly
    return surface


def local_terrain_surface(
    terrain: Mapping[str, Any] | None,
    *,
    origin: Sequence[int] | None = None,
    mark: Sequence[int] | None = None,
    rotation: int = 0,
    excavation: set[Position] | None = None,
) -> dict[tuple[int, int], int]:
    """Project surveyed terrain surface_y into building-local (x, z) -> solid surface Y."""
    exc_k = {((x + 512) << 20) | ((z + 512) << 10) | (y + 512) for x, y, z in excavation} if excavation else set()
    packed = _project_terrain_packed(terrain, origin, mark, rotation, exc_k)
    return {(((xz_k >> 10) & 0x3FF) - 512, (xz_k & 0x3FF) - 512): ly for xz_k, ly in packed.items()}


def _extract_roof_boxes(
    sections: Sequence[Mapping[str, Any]] | None,
    modules: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[tuple[int, int, int, int, int]], int]:
    roof_boxes: list[tuple[int, int, int, int, int]] = []
    min_roof_y = 10**9
    sources = []
    if sections:
        for sec in sections:
            sources.extend(sec.get("modules", ()))
    if modules:
        sources.extend(modules)
    for m in sources:
        if isinstance(m, Mapping):
            mode = m.get("mode")
            if mode in ("roof", "roof_courses") and "from" in m and "to" in m:
                a, b = m["from"], m["to"]
                default_ov = 1 if mode == "roof" else 0
                ov = default_ov if m.get("overhang") is None else int(m["overhang"])
                ry0 = min(a[1], b[1]) - (1 if mode == "roof" else 0)
                if ry0 < min_roof_y:
                    min_roof_y = ry0
                roof_boxes.append((
                    min(a[0], b[0]) - ov, max(a[0], b[0]) + ov,
                    ry0,
                    min(a[2], b[2]) - ov, max(a[2], b[2]) + ov,
                ))
    return roof_boxes, min_roof_y


@dataclass(frozen=True, slots=True)
class SpatialDefect:
    code: str
    position: Position
    message: str
    hint: str
    severity: str = "error"
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "position": list(self.position),
            "severity": self.severity,
            "message": self.message,
            "hint": self.hint,
            **({"details": self.details} if self.details else {}),
        }


@dataclass(frozen=True, slots=True)
class SpatialLintReport:
    ok: bool
    defects: tuple[SpatialDefect, ...]
    elapsed_ms: float
    reachable_surfaces: int = 0
    total_surfaces: int = 0

    @property
    def errors(self) -> tuple[SpatialDefect, ...]:
        return tuple(d for d in self.defects if d.severity == "error")

    @property
    def warnings(self) -> tuple[SpatialDefect, ...]:
        return tuple(d for d in self.defects if d.severity == "warning")

    def codes(self) -> set[str]:
        return {d.code for d in self.defects}

    def format_feedback(self, *, max_items: int = 6) -> str:
        items = self.errors or self.defects
        if not items:
            return "空间与通行检查通过。"
        lines = [f"空间与结构预检未通过（共 {len(items)} 项问题）："]
        for item in items[:max_items]:
            x, y, z = item.position
            lines.append(f"- [{item.code}] 局部坐标 [{x}, {y}, {z}]：{item.message} 修复建议：{item.hint}")
        if len(items) > max_items:
            lines.append(f"（其余 {len(items) - max_items} 项同类问题已省略）")
        return "\n".join(lines)


class SpatialLinter:
    """Fast (<20ms) pre-render and pre-stage spatial/circulation/structural linter."""

    DEFAULT_MAX_CANTILEVER = 4

    @classmethod
    def lint(
        cls,
        building: Building,
        *,
        terrain: Mapping[str, Any] | None = None,
        origin: Sequence[int] | None = None,
        mark: Sequence[int] | None = None,
        rotation: int = 0,
        landings: Sequence[Sequence[int]] | None = None,
        excavation: Sequence[Any] | None = None,
        sections: Sequence[Mapping[str, Any]] | None = None,
        modules: Sequence[Mapping[str, Any]] | None = None,
        max_cantilever: int = DEFAULT_MAX_CANTILEVER,
        ground_y: int = 0,
    ) -> SpatialLintReport:
        was_gc = gc.isenabled()
        if was_gc:
            gc.disable()
        try:
            return cls._lint_impl(
                building,
                terrain=terrain,
                origin=origin,
                mark=mark,
                rotation=rotation,
                landings=landings,
                excavation=excavation,
                sections=sections,
                modules=modules,
                max_cantilever=max_cantilever,
                ground_y=ground_y,
            )
        finally:
            if was_gc:
                gc.enable()

    @classmethod
    def _lint_impl(
        cls,
        building: Building,
        *,
        terrain: Mapping[str, Any] | None = None,
        origin: Sequence[int] | None = None,
        mark: Sequence[int] | None = None,
        rotation: int = 0,
        landings: Sequence[Sequence[int]] | None = None,
        excavation: Sequence[Any] | None = None,
        sections: Sequence[Mapping[str, Any]] | None = None,
        modules: Sequence[Mapping[str, Any]] | None = None,
        max_cantilever: int = DEFAULT_MAX_CANTILEVER,
        ground_y: int = 0,
    ) -> SpatialLintReport:
        t0 = perf_counter()
        blocks = building.blocks
        if not blocks:
            return SpatialLintReport(True, (), (perf_counter() - t0) * 1000.0, 0, 0)

        exc_k = _normalize_excavation_packed(excavation)
        surf_xz = _project_terrain_packed(terrain, origin, mark, rotation, exc_k)
        has_terrain = bool(surf_xz)
        roof_boxes, min_roof_y = _extract_roof_boxes(sections, modules)
        has_roof_boxes = bool(roof_boxes)

        defects: list[SpatialDefect] = []
        # Keyed by packed int k = ((x+512)<<20) | ((z+512)<<10) | (y+512); xz_k = k >> 10
        kind_by_k: dict[int, int] = {}
        blocking_k: set[int] = set()
        shingle_k: set[int] = set()
        walkable_candidates: list[tuple[int, int, tuple[int, ...]]] = []
        doors_raw: list[tuple[Position, int, str, dict[str, str]]] = []
        gravity_positions: list[tuple[Position, int, str]] = []
        bottom_stairs: list[tuple[Position, int, str, dict[str, str]]] = []
        col_ys: dict[int, list[int]] = {}

        min_x = min_y = min_z = 10**9
        max_x = max_z = -(10**9)

        simple_cache = _SIMPLE_ID_CACHE
        simple_get = simple_cache.get
        props_get = _PROPS_CACHE.get
        col_ys_get = col_ys.get
        blocking_add = blocking_k.add
        shingle_add = shingle_k.add
        walk_append = walkable_candidates.append

        # Single fast linear pass over all blocks
        for pos, blk in blocks.items():
            x, y, z = pos
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if z < min_z:
                min_z = z
            if z > max_z:
                max_z = z

            xz_k = ((x + 512) << 10) | (z + 512)
            ys_list = col_ys_get(xz_k)
            if ys_list is None:
                col_ys[xz_k] = [y]
            else:
                ys_list.append(y)

            k = (xz_k << 10) | (y + 512)
            st = blk.state
            bid = st.block_id
            raw_pr = st.properties
            meta = simple_get(bid) if not raw_pr else props_get((bid, raw_pr))
            if meta is None:
                meta = _classify_fast(bid, raw_pr)

            kind, props, rel, is_shingle = meta
            kind_by_k[k] = kind

            if is_shingle:
                shingle_add(k)

            if kind > _K_PASSABLE:
                blocking_add(k)
                if rel is not None:
                    walk_append((k, y, rel))
                    if kind == _K_STAIR_BOT:
                        bottom_stairs.append((pos, k, bid, props))
                    elif kind == _K_GRAVITY:
                        gravity_positions.append((pos, k, bid))
                elif kind == _K_DOOR:
                    doors_raw.append((pos, k, bid, props))

        def is_roof_k(pk: int) -> bool:
            if pk in shingle_k:
                return True
            if not has_roof_boxes:
                return False
            py = (pk & 0x3FF) - 512
            if py < min_roof_y:
                return False
            px = ((pk >> 20) & 0x3FF) - 512
            pz = ((pk >> 10) & 0x3FF) - 512
            for rx0, rx1, ry0, rz0, rz1 in roof_boxes:
                if py >= ry0 and rx0 <= px <= rx1 and rz0 <= pz <= rz1:
                    shingle_add(pk)
                    return True
            return False

        # 1. Door pairing & support validation
        valid_door_k: set[int] = set()
        valid_lower_doors: list[tuple[Position, int, str, dict[str, str]]] = []
        reported_door_k: set[int] = set()
        door_props_by_k = {k: (bid, props) for _, k, bid, props in doors_raw}

        def has_solid_support_k(pk: int, py: int) -> bool:
            kd = kind_by_k.get(pk)
            if kd is not None:
                return kd not in _NON_SUPPORT_KINDS
            if has_terrain:
                ty = surf_xz.get(pk >> 10)
                return ty is not None and py <= ty
            return py < ground_y

        for pos, k, bid, props in doors_raw:
            x, y, z = pos
            half = props.get("half", "lower")
            facing = props.get("facing", "north")
            hinge = props.get("hinge", "left")
            if half == "lower":
                uk = k + 1
                upper_info = door_props_by_k.get(uk)
                if (
                    upper_info is None
                    or upper_info[0] != bid
                    or upper_info[1].get("half") != "upper"
                    or upper_info[1].get("facing", "north") != facing
                    or upper_info[1].get("hinge", "left") != hinge
                ):
                    reported_door_k.add(k)
                    defects.append(
                        SpatialDefect(
                            code="mismatched_door",
                            position=pos,
                            message=f"门体下半格 {bid} 在 [{x}, {y}, {z}] 缺少匹配的 upper 上半格或朝向/合页不一致。",
                            hint=f"请在 [{x}, {y + 1}, {z}] 放置同材质 half=upper、相同 facing={facing} 与 hinge={hinge} 的门方块，或改用 door 原语。",
                        )
                    )
                    continue
                if not has_solid_support_k(k - 1, y - 1):
                    reported_door_k.add(k)
                    defects.append(
                        SpatialDefect(
                            code="mismatched_door",
                            position=pos,
                            message=f"门体 {bid} 在 [{x}, {y}, {z}] 下方 [{x}, {y - 1}, {z}] 悬空无门槛承托。",
                            hint=f"请在 [{x}, {y - 1}, {z}] 放置实心门槛或楼板方块承托门体。",
                        )
                    )
                    continue
                valid_door_k.add(k)
                valid_door_k.add(uk)
                blocking_k.discard(k)
                blocking_k.discard(uk)
                valid_lower_doors.append((pos, k, bid, props))
            elif half == "upper":
                lk = k - 1
                lower_info = door_props_by_k.get(lk)
                if (lower_info is None or lower_info[0] != bid or lower_info[1].get("half") != "lower") and lk not in reported_door_k:
                    defects.append(
                        SpatialDefect(
                            code="mismatched_door",
                            position=pos,
                            message=f"门体上半格 {bid} 在 [{x}, {y}, {z}] 下方缺少配对的 half=lower 下半格。",
                            hint=f"请在 [{x}, {y - 1}, {z}] 补齐配对的 half=lower 门方块，或改用 door 原语。",
                        )
                    )

        def is_clear_k(pk: int, py: int) -> bool:
            if pk in blocking_k:
                return False
            if has_terrain and pk not in kind_by_k:
                ty = surf_xz.get(pk >> 10)
                if ty is not None and py <= ty:
                    return False
            return True

        # 2. Unsupported gravity blocks check
        for pos, k, bid in gravity_positions:
            x, y, z = pos
            if not has_solid_support_k(k - 1, y - 1):
                below = [x, y - 1, z]
                defects.append(
                    SpatialDefect(
                        code="floating_gravity_block",
                        position=pos,
                        message=f"受重力影响的方块 {bid} 在 {list(pos)} 下方 {below} 无实体支撑，落地后会直接坠落。",
                        hint=f"请在 {below} 补充实心托底方块，或将 {bid} 替换为砂岩、石砖等非重力材料。",
                        details={"block": bid, "unsupported_below": below},
                    )
                )

        # 3. Build walkable surface graph (keyed by packed integer k)
        surfaces: dict[int, tuple[int, ...]] = {}
        flat_h: dict[int, int] = {}
        full_height_cache: dict[int, tuple[int, ...]] = {}
        surf_xz_get = surf_xz.get

        for k, y, rel in walkable_candidates:
            k1 = k + 1
            k2 = k + 2
            if k1 in blocking_k or k2 in blocking_k:
                continue
            if has_terrain:
                ty = surf_xz_get(k >> 10)
                if ty is not None and ty >= y + 1 and ((k1 not in kind_by_k) or (ty >= y + 2 and k2 not in kind_by_k)):
                    continue
            if rel is _FULL_REL:
                h = 2 * y + 2
                flat_h[k] = h
                edges = full_height_cache.get(h)
                if edges is None:
                    edges = (h, h, h, h, h, h, h, h)
                    full_height_cache[h] = edges
            elif rel is _SLAB_BOT_REL:
                h = 2 * y + 1
                flat_h[k] = h
                edges = full_height_cache.get(h)
                if edges is None:
                    edges = (h, h, h, h, h, h, h, h)
                    full_height_cache[h] = edges
            else:
                b2 = 2 * y
                edges = (
                    b2 + rel[0], b2 + rel[1], b2 + rel[2], b2 + rel[3],
                    b2 + rel[4], b2 + rel[5], b2 + rel[6], b2 + rel[7],
                )
            surfaces[k] = edges

        exterior_seeds: list[int] = []
        if has_terrain:
            pad_x0, pad_x1 = min_x - 4, max_x + 4
            pad_z0, pad_z1 = min_z - 4, max_z + 4
            if landings:
                for pt in landings:
                    px, pz = pt[0], pt[2]
                    if px - 2 < pad_x0:
                        pad_x0 = px - 2
                    if px + 2 > pad_x1:
                        pad_x1 = px + 2
                    if pz - 2 < pad_z0:
                        pad_z0 = pz - 2
                    if pz + 2 > pad_z1:
                        pad_z1 = pz + 2
            bx0, bx1 = pad_x0 + 512, pad_x1 + 512
            bz0, bz1 = pad_z0 + 512, pad_z1 + 512
            in_x0, in_x1 = min_x + 512, max_x + 512
            in_z0, in_z1 = min_z + 512, max_z + 512
            for xz_k, ly in surf_xz.items():
                xb = xz_k >> 10
                zb = xz_k & 0x3FF
                if not (bx0 <= xb <= bx1 and bz0 <= zb <= bz1):
                    continue
                gk = (xz_k << 10) | (ly + 512)
                if gk in kind_by_k or (gk + 1) in blocking_k or (gk + 2) in blocking_k:
                    continue
                h = 2 * ly + 2
                flat_h[gk] = h
                edges = full_height_cache.get(h)
                if edges is None:
                    edges = (h, h, h, h, h, h, h, h)
                    full_height_cache[h] = edges
                surfaces[gk] = edges
                if xb <= in_x0 or xb >= in_x1 or zb <= in_z0 or zb >= in_z1:
                    exterior_seeds.append(gk)
        else:
            gy = ground_y
            h = 2 * gy + 2
            edges = (h, h, h, h, h, h, h, h)
            gy_b = gy + 512
            for x in range(min_x - 2, max_x + 3):
                x_bits = (x + 512) << 20
                is_edge_x = x <= min_x - 1 or x >= max_x + 1
                for z in range(min_z - 2, max_z + 3):
                    gk = x_bits | ((z + 512) << 10) | gy_b
                    if gk in kind_by_k:
                        continue
                    if (gk + 1) not in blocking_k and (gk + 2) not in blocking_k:
                        flat_h[gk] = h
                        surfaces[gk] = edges
                        if is_edge_x or z <= min_z - 1 or z >= max_z + 1:
                            exterior_seeds.append(gk)

        # 4. Stair headroom check (head-bonk on circulation stairs)
        blocked_stair_transitions: set[tuple[int, int]] = set()
        bottom_stair_k: dict[int, dict[str, str]] = {k: props for _, k, _, props in bottom_stairs}

        for pos, k, bid, props in bottom_stairs:
            if is_roof_k(k):
                continue
            facing = props.get("facing", "north")
            if facing not in DIRECTIONS:
                continue
            dx, dz = DIRECTIONS[facing]
            step_dk = dx * _DX + dz * _DZ
            x, y, z = pos
            above_stair = bottom_stair_k.get(k + 1)
            if above_stair is not None and above_stair.get("facing", "north") == facing:
                continue
            up_k = k + step_dk + 1
            down_k = k - step_dk - 1
            has_stair_neighbor = (
                (up_k in bottom_stair_k and bottom_stair_k[up_k].get("facing", "north") == facing)
                or (down_k in bottom_stair_k and bottom_stair_k[down_k].get("facing", "north") == facing)
            )
            ahead_k = k + step_dk
            behind_k = k - step_dk - 1
            ahead_kd = kind_by_k.get(ahead_k)
            bridges_levels = (
                ahead_kd is not None
                and ahead_kd in (_K_SOLID, _K_SLAB_TOP, _K_SLAB_BOT, _K_STAIR_TOP, _K_STAIR_BOT, _K_GRAVITY)
                and (behind_k in surfaces or has_solid_support_k(behind_k, y - 1))
                and is_clear_k(ahead_k + 1, y + 1)
            )
            if not has_stair_neighbor and not bridges_levels:
                continue

            top_k = k
            while (
                (nxt_k := top_k + step_dk + 1) in bottom_stair_k
                and bottom_stair_k[nxt_k].get("facing", "north") == facing
            ):
                top_k = nxt_k
            flight_exit_k = top_k + step_dk

            check_dys = (1, 2, 3) if up_k in bottom_stair_k else (1, 2)
            for dy in check_dys:
                chk_k = k + dy
                if not is_clear_k(chk_k, y + dy):
                    check_pos = (x, y + dy, z)
                    blocker = blocks.get(check_pos)
                    blocker_id = blocker.state.block_id if blocker is not None else "terrain"
                    is_roof_attic_cap = (
                        dy >= 2
                        and is_roof_k(chk_k)
                        and flight_exit_k not in surfaces
                        and is_roof_k(flight_exit_k + 2)
                    )
                    if dy == 3 and up_k in surfaces:
                        blocked_stair_transitions.add((k, up_k))
                        blocked_stair_transitions.add((up_k, k))
                    if is_roof_attic_cap:
                        defects.append(
                            SpatialDefect(
                                code="attic_headroom_warning",
                                position=pos,
                                severity="warning",
                                message=f"顶层楼梯 {list(pos)} 上方 {list(check_pos)} 紧贴屋面瓦层 {blocker_id}，阁楼净高不足 2 格。",
                                hint=f"如需作为可进入阁楼，请抬高屋檐标高或在 {list(check_pos)} 打开天窗。",
                            )
                        )
                    else:
                        defects.append(
                            SpatialDefect(
                                code="stair_headroom",
                                position=pos,
                                message=f"楼梯 {list(pos)} 上方净高不足，{list(check_pos)} 被 {blocker_id} 阻挡导致上下楼碰头。",
                                hint=f"请清除或打通 {list(check_pos)} 处的 {blocker_id}，保证楼梯踏步及爬升交界处至少预留 2–3 格净空。",
                                details={"blocker": blocker_id, "blocker_position": list(check_pos)},
                            )
                        )
                    break

        # 5. Doorway obstruction check
        for pos, k, bid, props in valid_lower_doors:
            facing = props.get("facing", "north")
            if facing not in DIRECTIONS:
                continue
            dx, dz = DIRECTIONS[facing]
            x, y, z = pos
            th_edges = surfaces.get(k - 1)
            for side in (1, -1):
                sdx, sdz = side * dx, side * dz
                sx, sz = x + sdx, z + sdz
                s_dk = sdx * _DX + sdz * _DZ
                if (sdx, sdz) == (1, 0):
                    c_i, n_i = 0, 2
                elif (sdx, sdz) == (-1, 0):
                    c_i, n_i = 2, 0
                elif (sdx, sdz) == (0, 1):
                    c_i, n_i = 4, 6
                else:
                    c_i, n_i = 6, 4
                side_walkable = False
                if th_edges is not None:
                    c_lo, c_hi = th_edges[c_i], th_edges[c_i + 1]
                    for ky_off in (-1, 0, -2):
                        nb = surfaces.get(k + s_dk + ky_off)
                        if nb is not None and c_lo - nb[n_i + 1] <= 1 and nb[n_i] - c_hi <= 1:
                            side_walkable = True
                            break
                if not side_walkable:
                    for check_dy in (0, 1):
                        cand_k = k + s_dk + check_dy
                        if not is_clear_k(cand_k, y + check_dy):
                            blocker_pos = (sx, y + check_dy, sz)
                            blk = blocks.get(blocker_pos)
                            blocker_id = blk.state.block_id if blk is not None else "terrain"
                            defects.append(
                                SpatialDefect(
                                    code="obstructed_doorway",
                                    position=pos,
                                    message=f"门洞 {list(pos)} 前后通道在 {list(blocker_pos)} 被 {blocker_id} 堵死，无法正常进出。",
                                    hint=f"请移开门口 {list(blocker_pos)} 处的家具或墙体（{blocker_id}），保持门洞两侧至少 1×2 格畅通。",
                                    details={"blocker": blocker_id, "blocker_position": list(blocker_pos)},
                                )
                            )
                            break
                    else:
                        continue
                    break

        # 6. Landing validity & Exterior-to-Interior Walkability BFS
        parsed_landings: list[tuple[Position, int | None]] = []
        if landings:
            for raw_pt in landings:
                fx, fy, fz = int(raw_pt[0]), int(raw_pt[1]), int(raw_pt[2])
                feet = (fx, fy, fz)
                fk = _pack(fx, fy, fz)
                sk = fk - 1
                if sk in surfaces and sk not in bottom_stair_k:
                    parsed_landings.append((feet, sk))
                else:
                    if not is_clear_k(fk, fy) or not is_clear_k(fk + 1, fy + 1):
                        blk = blocks.get(feet) or blocks.get((fx, fy + 1, fz))
                        bid = blk.state.block_id if blk is not None else "terrain"
                        defects.append(
                            SpatialDefect(
                                code="invalid_landing",
                                position=feet,
                                message=f"落脚点 {list(feet)} 被 {bid} 占据或净高不足 2 格（落脚点须为可站立空气格且不可设在楼梯上）。",
                                hint=f"请将落脚点 {list(feet)} 移至平坦实心楼板或自然地面上方的 2 格净空处。",
                            )
                        )
                    elif sk in bottom_stair_k:
                        defects.append(
                            SpatialDefect(
                                code="invalid_landing",
                                position=feet,
                                message=f"落脚点 {list(feet)} 直接设在了楼梯踏步 [{fx}, {fy - 1}, {fz}] 上方。",
                                hint=f"请将落脚点改设在楼梯起止两端的平坦楼板或自然地面上方。",
                            )
                        )
                    else:
                        defects.append(
                            SpatialDefect(
                                code="landing_over_void",
                                position=feet,
                                message=f"落脚点 {list(feet)} 下方 [{fx}, {fy - 1}, {fz}] 悬空无地面或楼板承托。",
                                hint=f"请下移落脚点至真实地表高度，或在 [{fx}, {fy - 1}, {fz}] 补充实心承托平台。",
                            )
                        )
                    parsed_landings.append((feet, None))

        bfs_seeds: list[int] = []
        if parsed_landings and parsed_landings[0][1] is not None:
            bfs_seeds.append(parsed_landings[0][1])
        if exterior_seeds:
            bfs_seeds.extend(exterior_seeds)

        visited: set[int] = set(bfs_seeds)
        remaining_surf: set[int] = set(surfaces)
        remaining_surf.difference_update(visited)
        rem_remove = remaining_surf.remove
        surf_get = surfaces.get
        vis_add = visited.add
        bfs_stack: list[int] = list(visited)
        bfs_push = bfs_stack.append
        bfs_pop = bfs_stack.pop

        if not blocked_stair_transitions:
            flat_get = flat_h.get
            d_pos_x, d_neg_x, d_pos_z, d_neg_z = _DX, -_DX, _DZ, -_DZ
            flat_deltas = (d_pos_x, d_neg_x, d_pos_z, d_neg_z)
            while bfs_stack:
                ck = bfs_pop()
                ch = flat_get(ck)
                if ch is not None:
                    for d_3d in flat_deltas:
                        base_nk = ck + d_3d
                        nk = base_nk
                        if nk in remaining_surf:
                            nh = flat_get(nk)
                            if nh is not None:
                                if -1 <= ch - nh <= 1:
                                    rem_remove(nk)
                                    vis_add(nk)
                                    bfs_push(nk)
                            else:
                                nb_edges = surfaces[nk]
                                n_idx = 2 if d_3d == d_pos_x else (0 if d_3d == d_neg_x else (6 if d_3d == d_pos_z else 4))
                                if ch - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - ch <= 1:
                                    rem_remove(nk)
                                    vis_add(nk)
                                    bfs_push(nk)
                        nk = base_nk + 1
                        if nk in remaining_surf:
                            nh = flat_get(nk)
                            if nh is not None:
                                if -1 <= ch - nh <= 1:
                                    rem_remove(nk)
                                    vis_add(nk)
                                    bfs_push(nk)
                            else:
                                nb_edges = surfaces[nk]
                                n_idx = 2 if d_3d == d_pos_x else (0 if d_3d == d_neg_x else (6 if d_3d == d_pos_z else 4))
                                if ch - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - ch <= 1:
                                    rem_remove(nk)
                                    vis_add(nk)
                                    bfs_push(nk)
                        nk = base_nk - 1
                        if nk in remaining_surf:
                            nh = flat_get(nk)
                            if nh is not None:
                                if -1 <= ch - nh <= 1:
                                    rem_remove(nk)
                                    vis_add(nk)
                                    bfs_push(nk)
                            else:
                                nb_edges = surfaces[nk]
                                n_idx = 2 if d_3d == d_pos_x else (0 if d_3d == d_neg_x else (6 if d_3d == d_pos_z else 4))
                                if ch - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - ch <= 1:
                                    rem_remove(nk)
                                    vis_add(nk)
                                    bfs_push(nk)
                else:
                    cur_edges = surfaces[ck]
                    for d_3d, c_idx, n_idx in _BFS_DIRS:
                        c_lo = cur_edges[c_idx]
                        c_hi = cur_edges[c_idx + 1]
                        base_nk = ck + d_3d
                        nk = base_nk
                        if nk in remaining_surf:
                            nb_edges = surfaces[nk]
                            if c_lo - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - c_hi <= 1:
                                rem_remove(nk)
                                vis_add(nk)
                                bfs_push(nk)
                        nk = base_nk + 1
                        if nk in remaining_surf:
                            nb_edges = surfaces[nk]
                            if c_lo - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - c_hi <= 1:
                                rem_remove(nk)
                                vis_add(nk)
                                bfs_push(nk)
                        nk = base_nk - 1
                        if nk in remaining_surf:
                            nb_edges = surfaces[nk]
                            if c_lo - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - c_hi <= 1:
                                rem_remove(nk)
                                vis_add(nk)
                                bfs_push(nk)
        else:
            while bfs_stack:
                ck = bfs_pop()
                cur_edges = surfaces[ck]
                for d_3d, c_idx, n_idx in _BFS_DIRS:
                    c_lo = cur_edges[c_idx]
                    c_hi = cur_edges[c_idx + 1]
                    base_nk = ck + d_3d
                    for nk in (base_nk, base_nk + 1, base_nk - 1):
                        if nk in remaining_surf and (ck, nk) not in blocked_stair_transitions:
                            nb_edges = surfaces[nk]
                            if c_lo - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - c_hi <= 1:
                                rem_remove(nk)
                                vis_add(nk)
                                bfs_push(nk)

        def find_frontier_step_gaps(target_set: set[int] | None = None) -> list[tuple[Position, Position, int, int, int]]:
            gaps: list[tuple[Position, Position, int, int, int]] = []
            for uk in visited:
                u_edges = surfaces[uk]
                for d_3d, c_idx, n_idx in _BFS_DIRS:
                    u_lo, u_hi = u_edges[c_idx], u_edges[c_idx + 1]
                    base_vk = uk + d_3d
                    for vk in (base_vk, base_vk + 1, base_vk - 1, base_vk + 2, base_vk - 2):
                        if vk in visited or is_roof_k(vk):
                            continue
                        if target_set is not None and vk not in target_set:
                            continue
                        v_edges = surf_get(vk)
                        if v_edges is None:
                            continue
                        gap = max(u_lo - v_edges[n_idx + 1], v_edges[n_idx] - u_hi)
                        if 2 <= gap <= 3:
                            gaps.append((_unpack(uk), _unpack(vk), gap, uk, vk))
            gaps.sort(
                key=lambda item: (
                    0 if (item[4] + 1) in valid_door_k or (item[3] + 1) in valid_door_k else 1,
                    0 if item[3] in bottom_stair_k or item[4] in bottom_stair_k else 1,
                    item[2],
                    item[0][2],
                    item[0][0],
                )
            )
            return gaps

        reported_gap_edges: set[tuple[int, int]] = set()
        if any(sk is not None and sk not in visited for _, sk in parsed_landings):
            frontier_gaps = find_frontier_step_gaps()
            if frontier_gaps:
                u, v, gap_hb, uk, vk = frontier_gaps[0]
                reported_gap_edges.add((uk, vk))
                gap_blocks = gap_hb * 0.5
                defects.append(
                    SpatialDefect(
                        code="entry_step_gap",
                        position=u,
                        message=(
                            f"踏步/地面 {list(u)} 与相邻门槛/楼面 {list(v)} 之间存在 {gap_blocks:.1f} 格高差"
                            f"（超过 0.5 格步行踏步上限），进出需跳跃。"
                        ),
                        hint=f"请将 {list(u)} 处的台阶/半砖抬高或增设过渡踏步，使之与 {list(v)} 顶面高差不超过 0.5 格。",
                        details={"from": list(u), "to": list(v), "gap_blocks": gap_blocks},
                    )
                )
            for feet, sk in parsed_landings:
                if sk is not None and sk not in visited:
                    defects.append(
                        SpatialDefect(
                            code="unreachable_landing",
                            position=feet,
                            message=f"声明的落脚点 {list(feet)} 无法从外部自然地面步行到达。",
                            hint=f"请检查通往 {list(feet)} 的入口踏步高差、门洞净空及楼梯连通性。",
                        )
                    )

        # 7. Enclosed / Upper-floor room reachability (sealed_room & isolated_floor)
        unvisited_set = {
            k for k in remaining_surf
            if k in kind_by_k and not is_roof_k(k)
        }
        if unvisited_set:
            base_floor_y = min_y if min_y < 10**8 else ground_y
            unv_remove = unvisited_set.remove
            while unvisited_set:
                seed_k = unvisited_set.pop()
                comp: set[int] = {seed_k}
                c_stack: list[int] = [seed_k]
                c_push = c_stack.append
                c_pop = c_stack.pop
                while c_stack:
                    ck = c_pop()
                    cur_edges = surfaces[ck]
                    for d_3d, c_idx, n_idx in _BFS_DIRS:
                        c_lo, c_hi = cur_edges[c_idx], cur_edges[c_idx + 1]
                        base_nk = ck + d_3d
                        for nk in (base_nk, base_nk + 1, base_nk - 1):
                            if nk in unvisited_set:
                                nb_edges = surfaces[nk]
                                if c_lo - nb_edges[n_idx + 1] <= 1 and nb_edges[n_idx] - c_hi <= 1:
                                    unv_remove(nk)
                                    comp.add(nk)
                                    c_push(nk)

                if len(comp) < 4:
                    continue
                pts = [_unpack(k) for k in comp]
                comp_xs = {p[0] for p in pts}
                comp_zs = {p[2] for p in pts}
                if max(comp_xs) - min(comp_xs) < 1 or max(comp_zs) - min(comp_zs) < 1:
                    continue

                pts.sort()
                sheltered = 0
                for sx, sy, sz in pts[:16]:
                    col = col_ys_get(((sx + 512) << 10) | (sz + 512))
                    if col is not None:
                        lo_y, hi_y = sy + 3, sy + 14
                        for cy in col:
                            if lo_y <= cy <= hi_y:
                                sheltered += 1
                                break
                comp_min_y = min(p[1] for p in pts)
                sample_n = min(len(pts), 16)
                is_enclosed_room = sheltered * 2 >= sample_n
                is_upper_floor = comp_min_y >= base_floor_y + 2 and sheltered * 3 >= sample_n
                if not is_enclosed_room and not is_upper_floor:
                    comp_pts_set = set(pts)
                    walled = 0
                    perimeter = 0
                    for sx, sy, sz in pts:
                        for dx, dz in _CARDINAL_XZ:
                            if (sx + dx, sy, sz + dz) not in comp_pts_set:
                                perimeter += 1
                                if not is_clear_k(_pack(sx + dx, sy + 1, sz + dz), sy + 1):
                                    walled += 1
                    wall_ratio = (walled / perimeter) if perimeter > 0 else 0.0
                    if wall_ratio >= 0.75:
                        is_enclosed_room = True
                    if comp_min_y >= base_floor_y + 2 and wall_ratio >= 0.35:
                        is_upper_floor = True

                if not is_enclosed_room and not is_upper_floor:
                    continue

                comp_gaps = [g for g in find_frontier_step_gaps(comp) if (g[3], g[4]) not in reported_gap_edges]
                if comp_gaps:
                    u, v, gap_hb, uk, vk = comp_gaps[0]
                    reported_gap_edges.add((uk, vk))
                    gap_blocks = gap_hb * 0.5
                    defects.append(
                        SpatialDefect(
                            code="entry_step_gap",
                            position=u,
                            message=(
                                f"入口踏步/地面 {list(u)} 与室内楼面 {list(v)} 之间存在 {gap_blocks:.1f} 格高差"
                                f"（超过 0.5 格踏步上限），导致室内无法步行进入。"
                            ),
                            hint=f"请在 {list(u)} 与 {list(v)} 之间增设半砖或楼梯过渡，将单步高差控制在 0.5 格以内。",
                            details={"from": list(u), "to": list(v), "gap_blocks": gap_blocks},
                        )
                    )

                rep = pts[len(pts) // 2]
                feet_rep = (rep[0], rep[1] + 1, rep[2])
                if is_upper_floor:
                    defects.append(
                        SpatialDefect(
                            code="isolated_floor",
                            position=feet_rep,
                            message=f"上层楼面/房间 {list(feet_rep)}（共 {len(comp)} 格可站立面积）与下层无可行走楼梯连通。",
                            hint=f"请增设通往 y={rep[1] + 1} 层的连续楼梯，并在上层楼板开出至少 2 格净高的楼梯井洞口。",
                            details={"floor_cells": len(comp)},
                        )
                    )
                else:
                    defects.append(
                        SpatialDefect(
                            code="sealed_room",
                            position=feet_rep,
                            message=f"封闭房间 {list(feet_rep)}（共 {len(comp)} 格可站立面积）被墙体或障碍完全封死，无法从外部进入。",
                            hint=f"请在 {list(feet_rep)} 所在房间的围墙上开出 1×2 门洞或使用 door 原语安装门扇。",
                            details={"room_cells": len(comp)},
                        )
                    )

        # 8. Structural grounding & excessive overhang cantilever check via packed xz_k column runs
        runs_by_col: dict[int, list[tuple[int, int]]] = {}
        grounded_runs: list[tuple[int, int, int]] = []
        supported_cols: set[int] = set()
        total_runs = 0

        for xz_k, ys in col_ys.items():
            if len(ys) > 1:
                ys.sort()
            col_runs: list[tuple[int, int]] = []
            r_lo = r_hi = ys[0]
            for y in ys[1:]:
                if y == r_hi + 1:
                    r_hi = y
                else:
                    col_runs.append((r_lo, r_hi))
                    r_lo = r_hi = y
            col_runs.append((r_lo, r_hi))
            runs_by_col[xz_k] = col_runs
            total_runs += len(col_runs)

            if has_terrain:
                ty = surf_xz_get(xz_k)
                adj_max = None
                if ty is None:
                    for d_xz in _XZ_NEIGHBOR_DELTAS:
                        ay = surf_xz_get(xz_k + d_xz)
                        if ay is not None and (adj_max is None or ay > adj_max):
                            adj_max = ay
                for r0, r1 in col_runs:
                    if (ty is not None and r0 <= ty + 1) or (ty is None and adj_max is not None and r0 <= adj_max):
                        grounded_runs.append((xz_k, r0, r1))
                        supported_cols.add(xz_k)
            else:
                for r0, r1 in col_runs:
                    if r0 <= ground_y:
                        grounded_runs.append((xz_k, r0, r1))
                        supported_cols.add(xz_k)

        connected_runs: set[tuple[int, int, int]] = set(grounded_runs)
        rq: deque[tuple[int, int, int]] = deque(grounded_runs)
        runs_get = runs_by_col.get
        conn_add = connected_runs.add
        rq_append = rq.append
        rq_pop = rq.popleft

        while rq:
            cxz, r0, r1 = rq_pop()
            for d_xz in _XZ_NEIGHBOR_DELTAS:
                nxz = cxz + d_xz
                nb_runs = runs_get(nxz)
                if nb_runs is not None:
                    for nr0, nr1 in nb_runs:
                        if nr0 <= r1 and r0 <= nr1:
                            node = (nxz, nr0, nr1)
                            if node not in connected_runs:
                                conn_add(node)
                                rq_append(node)

        if len(connected_runs) < total_runs:
            floating_rem: list[Position] = []
            for cxz, col_runs in runs_by_col.items():
                cx = ((cxz >> 10) & 0x3FF) - 512
                cz = (cxz & 0x3FF) - 512
                for r0, r1 in col_runs:
                    if (cxz, r0, r1) not in connected_runs:
                        for fy in range(r0, r1 + 1):
                            fk = (cxz << 10) | (fy + 512)
                            if kind_by_k[fk] != _K_GRAVITY:
                                floating_rem.append((cx, fy, cz))
            if floating_rem:
                floating_rem.sort(key=lambda p: (p[1], p[0], p[2]))
                fpos = floating_rem[0]
                fbid = blocks[fpos].state.block_id
                defects.append(
                    SpatialDefect(
                        code="floating_structure",
                        position=fpos,
                        message=f"建筑构件 {fbid} 在 {list(fpos)} 等 {len(floating_rem)} 格处与地面完全脱节悬空。",
                        hint=f"请在 {list(fpos)} 下方增设 drop_to_ground 落地墩柱或连接至承重墙体。",
                        details={"floating_cells": len(floating_rem)},
                    )
                )

        if supported_cols and max_cantilever >= 0 and len(supported_cols) < len(col_ys):
            col_dist: dict[int, int] = {col: 0 for col in supported_cols}
            cq2: deque[int] = deque(supported_cols)
            max_span = 0
            while cq2:
                cxz = cq2.popleft()
                nd = col_dist[cxz] + 1
                for d_xz in _XZ_NEIGHBOR_DELTAS:
                    nxz = cxz + d_xz
                    if nxz in col_ys and nxz not in col_dist:
                        col_dist[nxz] = nd
                        if nd > max_span:
                            max_span = nd
                        cq2.append(nxz)

            overhang_cols = []
            if max_span > max_cantilever:
                sup_by_z: dict[int, tuple[int, int]] = {}
                sup_by_x: dict[int, tuple[int, int]] = {}
                for sxz in supported_cols:
                    sx = sxz >> 10
                    sz = sxz & 0x3FF
                    cur_z = sup_by_z.get(sz)
                    sup_by_z[sz] = (sx, sx) if cur_z is None else (min(cur_z[0], sx), max(cur_z[1], sx))
                    cur_x = sup_by_x.get(sx)
                    sup_by_x[sx] = (sz, sz) if cur_x is None else (min(cur_x[0], sz), max(cur_x[1], sz))

                for cxz, span in col_dist.items():
                    if span <= max_cantilever:
                        continue
                    cx = cxz >> 10
                    cz = cxz & 0x3FF
                    bridged = False
                    for z_chk in (cz, cz - 1, cz + 1):
                        zr = sup_by_z.get(z_chk)
                        if zr is not None and zr[0] < cx < zr[1]:
                            bridged = True
                            break
                    if not bridged:
                        for x_chk in (cx, cx - 1, cx + 1):
                            xr = sup_by_x.get(x_chk)
                            if xr is not None and xr[0] < cz < xr[1]:
                                bridged = True
                                break
                    if not bridged:
                        overhang_cols.append((span, cxz))

            if overhang_cols:
                overhang_cols.sort(reverse=True)
                worst_span, wxz = overhang_cols[0]
                wx = ((wxz >> 10) & 0x3FF) - 512
                wz = (wxz & 0x3FF) - 512
                wy = col_ys[wxz][-1]
                tip_pos = (wx, wy, wz)
                tip_id = blocks[tip_pos].state.block_id
                defects.append(
                    SpatialDefect(
                        code="excessive_cantilever",
                        position=tip_pos,
                        message=(
                            f"悬挑构件 {tip_id} 在 {list(tip_pos)} 向外无支撑悬挑达 {worst_span} 格"
                            f"（超过最大安全悬挑跨度 {max_cantilever} 格）。"
                        ),
                        hint=(
                            f"请在 [{wx}, {wy - 1}, {wz}] 下方增设 drop_to_ground 落地支柱/斜撑，"
                            f"或将悬挑外伸长度缩减至 {max_cantilever} 格以内。"
                        ),
                        details={"cantilever_span": worst_span, "max_cantilever": max_cantilever},
                    )
                )

        elapsed_ms = (perf_counter() - t0) * 1000.0
        has_errors = any(d.severity == "error" for d in defects)
        return SpatialLintReport(
            ok=not has_errors,
            defects=tuple(defects),
            elapsed_ms=elapsed_ms,
            reachable_surfaces=len(visited),
            total_surfaces=len(surfaces),
        )
