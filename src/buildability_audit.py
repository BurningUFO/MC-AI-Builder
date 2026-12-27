"""Unified Offline Buildability, Pedestrian Circulation & Survival Logistics Auditor."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any

from src.architect.spatial_linter import SpatialLintReport, SpatialLinter
from src.circulation import AIR, is_passable_block, online_floor_edges
from src.construction.plan import infer_step_contracts
from src.core.building import Building, Position, write_json
from src.core.contracts import BuildPhase


_CARDINAL_DIRS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))

_INTERACTIVE_EXACT_PATHS: frozenset[str] = frozenset({
    "chest",
    "trapped_chest",
    "ender_chest",
    "barrel",
    "furnace",
    "blast_furnace",
    "smoker",
    "crafting_table",
    "cartography_table",
    "fletching_table",
    "smithing_table",
    "enchanting_table",
    "loom",
    "grindstone",
    "stonecutter",
    "anvil",
    "chipped_anvil",
    "damaged_anvil",
    "lectern",
    "brewing_stand",
    "beacon",
    "hopper",
    "dropper",
    "dispenser",
    "shulker_box",
    "jukebox",
    "note_block",
    "bell",
    "composter",
    "beehive",
    "bee_nest",
    "chiseled_bookshelf",
    "decorated_pot",
    "campfire",
    "soul_campfire",
    "cauldron",
    "lever",
    "comparator",
    "repeater",
    "daylight_detector",
})

_INTERACTIVE_SUFFIXES: tuple[str, ...] = (
    "_table",
    "_chest",
    "_barrel",
    "_cabinet",
    "_drawer",
    "_cupboard",
    "_counter",
    "_desk",
    "_shelf",
    "_chair",
    "_bench",
    "_stool",
    "_couch",
    "_sofa",
    "_bed",
    "_shulker_box",
    "_door",
    "_trapdoor",
    "_fence_gate",
    "_button",
    "_sign",
    "_hanging_sign",
    "_crate",
    "_safe",
    "_sack",
    "_jar",
)

_WALL_ITEM_EXACT: dict[str, str] = {
    "minecraft:wall_torch": "minecraft:torch",
    "minecraft:soul_wall_torch": "minecraft:soul_torch",
    "minecraft:redstone_wall_torch": "minecraft:redstone_torch",
}

_DIRECTIONAL_PROPERTY_KEYS: frozenset[str] = frozenset({"facing", "axis", "orientation"})
_FLAT_GROUND_PAD = 4
_FLOOR_BAND_MIN_STANCES = 4
_BACKPACK_WINDOW_THRESHOLD = 24
_PASS_REACHABILITY_THRESHOLD = 0.90
_HIGH_ALTITUDE_REACH = 4


def _block_path(block_id: str) -> str:
    return block_id.split(":", 1)[-1]


def _block_namespace(block_id: str) -> str:
    return block_id.split(":", 1)[0] if ":" in block_id else "minecraft"


def _normalize_item_id(block_id: str) -> str:
    if block_id in _WALL_ITEM_EXACT:
        return _WALL_ITEM_EXACT[block_id]
    ns, _, path = block_id.partition(":")
    if not path:
        return block_id
    for suffix, replacement in (
        ("_wall_hanging_sign", "_hanging_sign"),
        ("_wall_sign", "_sign"),
        ("_wall_banner", "_banner"),
        ("_wall_torch", "_torch"),
    ):
        if path.endswith(suffix):
            return f"{ns}:{path[: -len(suffix)]}{replacement}"
    return block_id


def _is_interactive_block(block_id: str) -> bool:
    path = _block_path(block_id)
    return path in _INTERACTIVE_EXACT_PATHS or path.endswith(_INTERACTIVE_SUFFIXES)


def _edge_compatible(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] - b[1] <= 1 and b[0] - a[1] <= 1


def _build_synthetic_flat_terrain(
    bounds_min: Position,
    bounds_max: Position,
    ground_y: int,
    *,
    pad: int = _FLAT_GROUND_PAD,
) -> dict[str, Any]:
    tx0 = bounds_min[0] - pad
    tz0 = bounds_min[2] - pad
    width = (bounds_max[0] - bounds_min[0] + 1) + 2 * pad
    depth = (bounds_max[2] - bounds_min[2] + 1) + 2 * pad
    return {
        "min": [tx0, ground_y, tz0],
        "surface_y": [[ground_y] * width for _ in range(depth)],
    }


def _roof_modules_from_positions(roof_positions: set[Position]) -> list[dict[str, Any]]:
    """Compress inferred BuildPhase.ROOF cells into minimal roof_courses boxes for SpatialLinter."""
    if not roof_positions:
        return []
    min_y_by_xz: dict[tuple[int, int], int] = {}
    for x, y, z in roof_positions:
        prev = min_y_by_xz.get((x, z))
        if prev is None or y < prev:
            min_y_by_xz[(x, z)] = y

    by_y_x: dict[tuple[int, int], list[int]] = defaultdict(list)
    for (x, z), ry in min_y_by_xz.items():
        by_y_x[(ry, x)].append(z)

    z_runs: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for (ry, x), zs in by_y_x.items():
        zs.sort()
        z0 = z1 = zs[0]
        for z in zs[1:]:
            if z == z1 + 1:
                z1 = z
            else:
                z_runs[(ry, z0, z1)].append(x)
                z0 = z1 = z
        z_runs[(ry, z0, z1)].append(x)

    modules: list[dict[str, Any]] = []
    for (ry, z0, z1), xs in sorted(z_runs.items()):
        xs.sort()
        x0 = x1 = xs[0]
        for x in xs[1:]:
            if x == x1 + 1:
                x1 = x
            else:
                modules.append({
                    "mode": "roof_courses",
                    "from": [x0, ry, z0],
                    "to": [x1, ry, z1],
                    "overhang": 0,
                })
                x0 = x1 = x
        modules.append({
            "mode": "roof_courses",
            "from": [x0, ry, z0],
            "to": [x1, ry, z1],
            "overhang": 0,
        })
    return modules


def _is_paired_secondary_block(building: Building, pos: Position) -> bool:
    """Return True if this block is the secondary half of a 2-block item (e.g. door upper half, bed head)."""
    blk = building.blocks[pos]
    bid = blk.state.block_id
    props = dict(blk.state.properties)
    x, y, z = pos
    if bid.endswith("_door") and props.get("half") == "upper":
        return True
    if props.get("half") == "upper":
        below = building.blocks.get((x, y - 1, z))
        if below is not None and below.state.block_id == bid and dict(below.state.properties).get("half") == "lower":
            return True
    if bid.endswith("_bed") and props.get("part") == "head":
        for dx, dz in _CARDINAL_DIRS:
            nb = building.blocks.get((x + dx, y, z + dz))
            if nb is not None and nb.state.block_id == bid and dict(nb.state.properties).get("part") == "foot":
                return True
    return False


@dataclass(frozen=True, slots=True)
class CirculationSummary:
    """Pedestrian and doorway-aware circulation metrics."""

    exterior_ground_count: int
    doorway_thresholds: tuple[Position, ...]
    fence_gate_thresholds: tuple[Position, ...]
    walkable_building_stances: int
    reachable_building_stances: int
    unreachable_building_stances: int
    reachability_ratio: float
    connected_components: int
    floor_elevation_bands: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    unreachable_islands: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def floor_band_ys(self) -> list[int]:
        return [int(band["y"]) for band in self.floor_elevation_bands]

    def to_dict(self) -> dict[str, Any]:
        return {
            "exterior_ground_count": self.exterior_ground_count,
            "doorway_thresholds": [list(p) for p in self.doorway_thresholds],
            "fence_gate_thresholds": [list(p) for p in self.fence_gate_thresholds],
            "walkable_building_stances": self.walkable_building_stances,
            "reachable_building_stances": self.reachable_building_stances,
            "unreachable_building_stances": self.unreachable_building_stances,
            "reachability_ratio": round(self.reachability_ratio, 6),
            "connected_components": self.connected_components,
            "floor_band_ys": self.floor_band_ys,
            "floor_elevation_bands": [dict(band) for band in self.floor_elevation_bands],
            "unreachable_islands": [dict(island) for island in self.unreachable_islands],
        }


@dataclass(frozen=True, slots=True)
class LogisticsSummary:
    """Survival bill-of-materials, chest staging, and inventory windowing metrics."""

    total_item_units: int
    distinct_items: int
    total_stacks: int
    supply_chest_count: int
    chest_slots: int
    stack_size: int
    requires_backpack_windowing: bool
    bom_by_namespace: dict[str, dict[str, int]] = field(default_factory=dict)
    namespace_totals: dict[str, int] = field(default_factory=dict)
    bom_by_item: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_item_units": self.total_item_units,
            "distinct_items": self.distinct_items,
            "total_stacks": self.total_stacks,
            "supply_chest_count": self.supply_chest_count,
            "chest_slots": self.chest_slots,
            "stack_size": self.stack_size,
            "requires_backpack_windowing": self.requires_backpack_windowing,
            "namespace_totals": dict(self.namespace_totals),
            "bom_by_namespace": {ns: dict(items) for ns, items in self.bom_by_namespace.items()},
            "bom_by_item": dict(self.bom_by_item),
        }


@dataclass(frozen=True, slots=True)
class EmbodimentSummary:
    """Embodied survival-builder complexity profile."""

    high_altitude_placements: int
    estimated_scaffold_blocks: int
    directional_blocks: int
    sneak_placement_candidates: int
    max_build_height: int
    sneak_placement_sample_coords: tuple[Position, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "high_altitude_placements": self.high_altitude_placements,
            "estimated_scaffold_blocks": self.estimated_scaffold_blocks,
            "directional_blocks": self.directional_blocks,
            "sneak_placement_candidates": self.sneak_placement_candidates,
            "max_build_height": self.max_build_height,
            "sneak_placement_sample_coords": [list(p) for p in self.sneak_placement_sample_coords],
        }


@dataclass(frozen=True, slots=True)
class BuildabilityReport:
    """Unified offline audit report spanning spatial linting, circulation, logistics, and embodiment."""

    building_name: str
    bounds_min: Position | None
    bounds_max: Position | None
    flat_ground_y: int
    total_blocks: int
    passed: bool
    spatial_lint_passed: bool
    spatial_lint_elapsed_ms: float
    spatial_error_count: int
    spatial_warning_count: int
    defect_counts_by_code: dict[str, int]
    top_actionable_defects: tuple[dict[str, Any], ...]
    circulation: CirculationSummary
    logistics: LogisticsSummary
    embodiment: EmbodimentSummary

    def to_dict(self) -> dict[str, Any]:
        return {
            "building_name": self.building_name,
            "bounds": (
                {"min": list(self.bounds_min), "max": list(self.bounds_max)}
                if self.bounds_min is not None and self.bounds_max is not None
                else None
            ),
            "flat_ground_y": self.flat_ground_y,
            "total_blocks": self.total_blocks,
            "passed": self.passed,
            "spatial_lint": {
                "passed": self.spatial_lint_passed,
                "elapsed_ms": round(self.spatial_lint_elapsed_ms, 3),
                "error_count": self.spatial_error_count,
                "warning_count": self.spatial_warning_count,
                "defect_counts_by_code": dict(self.defect_counts_by_code),
                "top_actionable_defects": [dict(d) for d in self.top_actionable_defects],
            },
            "circulation": self.circulation.to_dict(),
            "logistics": self.logistics.to_dict(),
            "embodiment": self.embodiment.to_dict(),
        }

    def to_markdown(self) -> str:
        status_badge = "PASS" if self.passed else "FAIL"
        lint_badge = "PASS" if self.spatial_lint_passed else "FAIL"
        bounds_str = (
            f"`{list(self.bounds_min)}` .. `{list(self.bounds_max)}`"
            if self.bounds_min is not None and self.bounds_max is not None
            else "*(empty)*"
        )
        lines: list[str] = [
            f"# Buildability Audit: {self.building_name}",
            "",
            f"- **Overall Verdict**: **{status_badge}**",
            f"- **Blocks**: {self.total_blocks} | **Bounds**: {bounds_str} | **Synthetic Ground Y**: `{self.flat_ground_y}`",
            "",
            "## Module A — Spatial & Structural Linting",
            "",
            f"- **Status**: **{lint_badge}** ({self.spatial_error_count} errors, {self.spatial_warning_count} warnings, {self.spatial_lint_elapsed_ms:.2f} ms)",
        ]
        if self.defect_counts_by_code:
            lines.extend([
                "",
                "| Rule Code | Count |",
                "| --- | ---: |",
            ])
            for code, count in sorted(self.defect_counts_by_code.items()):
                lines.append(f"| `{code}` | {count} |")
        if self.top_actionable_defects:
            lines.extend(["", "**Top Actionable Coordinates:**", ""])
            for item in self.top_actionable_defects[:8]:
                lines.append(
                    f"- `[{item['severity']}]` `{item['code']}` at `{item['position']}`: {item['message']}"
                )

        circ = self.circulation
        lines.extend([
            "",
            "## Module B — Pedestrian & Doorway Circulation",
            "",
            f"- **Reachability**: **{circ.reachability_ratio * 100:.1f}%** ({circ.reachable_building_stances}/{circ.walkable_building_stances} non-roof building stances reachable)",
            f"- **Exterior Ground Seeds**: {circ.exterior_ground_count} | **Doorway Thresholds**: {len(circ.doorway_thresholds)} | **Fence Gate Thresholds**: {len(circ.fence_gate_thresholds)} | **Connected Components**: {circ.connected_components}",
        ])
        if circ.floor_elevation_bands:
            lines.extend([
                "",
                "| Floor Block Y | Feet Y | Stances | Reachable | Shortest Path (steps) |",
                "| ---: | ---: | ---: | ---: | ---: |",
            ])
            for band in circ.floor_elevation_bands:
                path_len = "unreachable" if band["shortest_path_length"] is None else str(band["shortest_path_length"])
                lines.append(
                    f"| `{band['y']}` | `{band['feet_y']}` | {band['stance_count']} | {band['reachable_count']} | {path_len} |"
                )
        if circ.unreachable_islands:
            lines.extend(["", "**Unreachable Walkable Islands:**", ""])
            for idx, island in enumerate(circ.unreachable_islands[:5], start=1):
                lines.append(
                    f"- Island #{idx}: {island['size']} stances (`y={island['min_y']}..{island['max_y']}`), sample `{island['sample_coords'][:3]}`"
                )

        log = self.logistics
        emb = self.embodiment
        lines.extend([
            "",
            "## Module C — Survival Logistics & Embodiment Profile",
            "",
            f"- **Bill of Materials**: {log.total_item_units} items across {log.distinct_items} distinct types",
            f"- **Supply Staging**: {log.total_stacks} stacks (stack size {log.stack_size}) -> **{log.supply_chest_count}** supply chest(s) ({log.chest_slots} slots/chest)",
            f"- **Backpack Windowing Required (`distinct_items > {_BACKPACK_WINDOW_THRESHOLD}`)**: `{log.requires_backpack_windowing}`",
        ])
        if log.namespace_totals:
            lines.extend([
                "",
                "| Mod Namespace | Distinct Items | Item Units |",
                "| --- | ---: | ---: |",
            ])
            for ns, total in sorted(log.namespace_totals.items(), key=lambda kv: (-kv[1], kv[0])):
                distinct_ns = len(log.bom_by_namespace.get(ns, {}))
                lines.append(f"| `{ns}` | {distinct_ns} | {total} |")
        lines.extend([
            "",
            "### Embodiment Complexity",
            "",
            f"- **High-Altitude Placements (`> {_HIGH_ALTITUDE_REACH}` above nearest floor/ground)**: {emb.high_altitude_placements} (estimated temporary scaffold: {emb.estimated_scaffold_blocks} blocks)",
            f"- **Directional Blocks (`facing`/`axis`)**: {emb.directional_blocks}",
            f"- **Sneak-Placement Candidates**: {emb.sneak_placement_candidates}",
            f"- **Max Build Height Above Ground**: {emb.max_build_height} blocks",
            "",
        ])
        return "\n".join(lines)


def _audit_circulation(
    building: Building,
    bounds_min: Position,
    bounds_max: Position,
    ground_y: int,
    roof_positions: set[Position],
) -> tuple[CirculationSummary, set[Position]]:
    """Build doorway-aware pedestrian surface graph and return (CirculationSummary, all_walkable_surfaces)."""
    blocks = building.blocks
    min_x, _, min_z = bounds_min
    max_x, _, max_z = bounds_max

    def _has_walkable_support(support_pos: Position) -> bool:
        blk = blocks.get(support_pos)
        if blk is not None:
            return online_floor_edges(blk.state, support_pos[1]) is not None
        return support_pos[1] == ground_y

    # 1. Identify valid passable 2-high doors and fence gates
    door_passable: set[Position] = set()
    doorway_thresholds: list[Position] = []
    fence_gate_thresholds: list[Position] = []

    for pos, blk in blocks.items():
        bid = blk.state.block_id
        props = dict(blk.state.properties)
        x, y, z = pos
        if bid.endswith("_door") and props.get("half", "lower") == "lower":
            upper_pos = (x, y + 1, z)
            upper = blocks.get(upper_pos)
            if upper is None:
                continue
            u_props = dict(upper.state.properties)
            if (
                upper.state.block_id == bid
                and u_props.get("half") == "upper"
                and u_props.get("facing", "north") == props.get("facing", "north")
                and u_props.get("hinge", "left") == props.get("hinge", "left")
                and _has_walkable_support((x, y - 1, z))
            ):
                door_passable.add(pos)
                door_passable.add(upper_pos)
                doorway_thresholds.append((x, y - 1, z))
        elif bid.endswith("_fence_gate"):
            above_blk = blocks.get((x, y + 1, z))
            above_clear = above_blk is None or is_passable_block(above_blk.state.block_id)
            if above_clear and _has_walkable_support((x, y - 1, z)):
                door_passable.add(pos)
                fence_gate_thresholds.append((x, y - 1, z))

    doorway_thresholds.sort()
    fence_gate_thresholds.sort()

    occupied: set[Position] = {
        pos
        for pos, blk in blocks.items()
        if not is_passable_block(blk.state.block_id) and pos not in door_passable
    }

    # 2. Collect walkable stances on the building and synthetic ground skirt
    surfaces: dict[Position, dict[tuple[int, int], tuple[int, int]]] = {}
    building_walkable: set[Position] = set()
    bottom_stairs: set[Position] = set()

    for pos, blk in blocks.items():
        if pos in roof_positions:
            continue
        x, y, z = pos
        if (x, y + 1, z) in occupied or (x, y + 2, z) in occupied:
            continue
        edges = online_floor_edges(blk.state, y)
        if edges is None:
            continue
        surfaces[pos] = edges
        building_walkable.add(pos)
        if blk.state.block_id.endswith("_stairs") and dict(blk.state.properties).get("half", "bottom") == "bottom":
            bottom_stairs.add(pos)

    ground_h = 2 * ground_y + 2
    ground_edges: dict[tuple[int, int], tuple[int, int]] = {
        d: (ground_h, ground_h) for d in _CARDINAL_DIRS
    }
    exterior_seeds: list[Position] = []
    for x in range(min_x - 1, max_x + 2):
        is_border_x = x == min_x - 1 or x == max_x + 1
        for z in range(min_z - 1, max_z + 2):
            gpos = (x, ground_y, z)
            if gpos in blocks:
                continue
            if (x, ground_y + 1, z) in occupied or (x, ground_y + 2, z) in occupied:
                continue
            surfaces[gpos] = ground_edges
            if is_border_x or z == min_z - 1 or z == max_z + 1:
                exterior_seeds.append(gpos)

    exterior_seeds.sort()

    def _neighbors(pos: Position) -> list[Position]:
        x, y, z = pos
        cur_edges = surfaces[pos]
        out: list[Position] = []
        pos_is_stair = pos in bottom_stairs
        for dx, dz in _CARDINAL_DIRS:
            u_edge = cur_edges[(dx, dz)]
            opp = (-dx, -dz)
            nx, nz = x + dx, z + dz
            for ny in (y, y + 1, y - 1):
                nb = (nx, ny, nz)
                nb_edges = surfaces.get(nb)
                if nb_edges is None:
                    continue
                if not _edge_compatible(u_edge, nb_edges[opp]):
                    continue
                # Respect stair flight head-bonk when ascending/descending between consecutive stairs
                if pos_is_stair and nb in bottom_stairs:
                    if ny == y + 1 and (x, y + 3, z) in occupied:
                        continue
                    if ny == y - 1 and (nx, ny + 3, nz) in occupied:
                        continue
                out.append(nb)
        return out

    # 3. Multi-source BFS from exterior perimeter ground for shortest paths & reachability
    dist: dict[Position, int] = {}
    parent: dict[Position, Position | None] = {}
    queue: deque[Position] = deque()
    for seed in exterior_seeds:
        dist[seed] = 0
        parent[seed] = None
        queue.append(seed)

    while queue:
        cur = queue.popleft()
        next_d = dist[cur] + 1
        for nb in _neighbors(cur):
            if nb not in dist:
                dist[nb] = next_d
                parent[nb] = cur
                queue.append(nb)

    def _trace_path(target: Position) -> list[list[int]]:
        chain: list[Position] = []
        cur: Position | None = target
        while cur is not None:
            chain.append(cur)
            cur = parent[cur]
        chain.reverse()
        return [list(p) for p in chain]

    reachable_building = {p for p in building_walkable if p in dist}
    unreachable_building = building_walkable - reachable_building

    total_walkable = len(building_walkable)
    reachable_count = len(reachable_building)
    reachability_ratio = (reachable_count / total_walkable) if total_walkable > 0 else 1.0

    # 4. Connected walkable components (grouping building walkable stances via the full surface graph)
    remaining_all = set(building_walkable)
    connected_components = 0
    visited_comp: set[Position] = set()
    for start in sorted(building_walkable):
        if start not in remaining_all:
            continue
        connected_components += 1
        comp_q: deque[Position] = deque([start])
        visited_comp.add(start)
        remaining_all.discard(start)
        while comp_q:
            cur = comp_q.popleft()
            for nb in _neighbors(cur):
                if nb not in visited_comp:
                    visited_comp.add(nb)
                    remaining_all.discard(nb)
                    comp_q.append(nb)

    # 5. Distinct floor elevation bands (y levels with >= 4 building walkable stances)
    by_y: dict[int, list[Position]] = defaultdict(list)
    for pos in building_walkable:
        by_y[pos[1]].append(pos)

    floor_bands: list[dict[str, Any]] = []
    for y in sorted(by_y):
        stances = sorted(by_y[y])
        if len(stances) < _FLOOR_BAND_MIN_STANCES:
            continue
        reach_here = [p for p in stances if p in dist]
        if reach_here:
            best_target = min(reach_here, key=lambda p: (dist[p], p))
            trace = _trace_path(best_target)
            shortest_len: int | None = dist[best_target]
        else:
            trace = None
            shortest_len = None
        floor_bands.append({
            "y": y,
            "feet_y": y + 1,
            "stance_count": len(stances),
            "reachable_count": len(reach_here),
            "reachable": bool(reach_here),
            "shortest_path_length": shortest_len,
            "trace": trace,
        })

    # 6. Unreachable walkable islands (connected components within unreachable_building)
    unvisited_unreach = set(unreachable_building)
    islands: list[dict[str, Any]] = []
    while unvisited_unreach:
        seed = min(unvisited_unreach)
        unvisited_unreach.remove(seed)
        island_nodes: list[Position] = [seed]
        iq: deque[Position] = deque([seed])
        while iq:
            cur = iq.popleft()
            for nb in _neighbors(cur):
                if nb in unvisited_unreach:
                    unvisited_unreach.remove(nb)
                    island_nodes.append(nb)
                    iq.append(nb)
        island_nodes.sort(key=lambda p: (p[1], p[0], p[2]))
        ys = [p[1] for p in island_nodes]
        step = max(1, len(island_nodes) // 5)
        samples = [list(p) for p in island_nodes[::step][:5]]
        islands.append({
            "size": len(island_nodes),
            "min_y": min(ys),
            "max_y": max(ys),
            "sample_coords": samples,
        })
    islands.sort(key=lambda item: (-item["size"], item["min_y"]))

    summary = CirculationSummary(
        exterior_ground_count=len(exterior_seeds),
        doorway_thresholds=tuple(doorway_thresholds),
        fence_gate_thresholds=tuple(fence_gate_thresholds),
        walkable_building_stances=total_walkable,
        reachable_building_stances=reachable_count,
        unreachable_building_stances=total_walkable - reachable_count,
        reachability_ratio=reachability_ratio,
        connected_components=connected_components,
        floor_elevation_bands=tuple(floor_bands),
        unreachable_islands=tuple(islands),
    )
    return summary, set(surfaces)


def _audit_logistics(
    building: Building,
    *,
    chest_slots: int,
    stack_size: int,
) -> LogisticsSummary:
    """Compute survival bill-of-materials grouped by mod namespace, stack counts, and supply chest staging."""
    item_counts: Counter[str] = Counter()
    for pos, blk in building.blocks.items():
        bid = blk.state.block_id
        if bid in AIR:
            continue
        if _is_paired_secondary_block(building, pos):
            continue
        props = dict(blk.state.properties)
        units = 2 if bid.endswith("_slab") and props.get("type") == "double" else 1
        item_id = _normalize_item_id(bid)
        item_counts[item_id] += units

    bom_by_item = dict(sorted(item_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    bom_by_namespace_raw: dict[str, dict[str, int]] = defaultdict(dict)
    namespace_totals_raw: Counter[str] = Counter()
    for item_id, units in bom_by_item.items():
        ns = _block_namespace(item_id)
        bom_by_namespace_raw[ns][item_id] = units
        namespace_totals_raw[ns] += units

    bom_by_namespace = {
        ns: dict(sorted(items.items(), key=lambda kv: (-kv[1], kv[0])))
        for ns, items in sorted(bom_by_namespace_raw.items(), key=lambda kv: (-namespace_totals_raw[kv[0]], kv[0]))
    }
    namespace_totals = dict(sorted(namespace_totals_raw.items(), key=lambda kv: (-kv[1], kv[0])))

    total_item_units = sum(bom_by_item.values())
    distinct_items = len(bom_by_item)
    total_stacks = sum(math.ceil(units / stack_size) for units in bom_by_item.values())
    supply_chest_count = math.ceil(total_stacks / chest_slots) if total_stacks > 0 else 0
    requires_backpack_windowing = distinct_items > _BACKPACK_WINDOW_THRESHOLD

    return LogisticsSummary(
        total_item_units=total_item_units,
        distinct_items=distinct_items,
        total_stacks=total_stacks,
        supply_chest_count=supply_chest_count,
        chest_slots=chest_slots,
        stack_size=stack_size,
        requires_backpack_windowing=requires_backpack_windowing,
        bom_by_namespace=bom_by_namespace,
        namespace_totals=namespace_totals,
        bom_by_item=bom_by_item,
    )


def _audit_embodiment(
    building: Building,
    *,
    ground_y: int,
    walkable_surfaces: set[Position],
) -> EmbodimentSummary:
    """Estimate scaffolding demand, directional placement count, and sneak-placement candidates."""
    blocks = building.blocks
    walk_ys_by_xz: dict[tuple[int, int], list[int]] = defaultdict(list)
    for x, y, z in walkable_surfaces:
        walk_ys_by_xz[(x, z)].append(y)
    for ys in walk_ys_by_xz.values():
        ys.sort()

    def _nearest_walkable_below(x: int, y: int, z: int) -> int:
        best = ground_y
        for ox, oz in ((x, z), (x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
            ys = walk_ys_by_xz.get((ox, oz))
            if not ys:
                continue
            for fy in reversed(ys):
                if fy < y:
                    if fy > best:
                        best = fy
                    break
        return best

    high_altitude_placements = 0
    scaffold_cell_demand: dict[tuple[int, int], int] = {}
    directional_blocks = 0
    sneak_coords: list[Position] = []
    max_y = ground_y

    for pos, blk in blocks.items():
        bid = blk.state.block_id
        if bid in AIR:
            continue
        x, y, z = pos
        if y > max_y:
            max_y = y
        if _is_paired_secondary_block(building, pos):
            continue

        # 1. High-altitude placement & scaffold demand
        nearest_floor = _nearest_walkable_below(x, y, z)
        excess = y - nearest_floor - _HIGH_ALTITUDE_REACH
        if excess > 0:
            high_altitude_placements += 1
            cell = (x // 3, z // 3)
            prev_need = scaffold_cell_demand.get(cell, 0)
            if excess > prev_need:
                scaffold_cell_demand[cell] = excess

        # 2. Directional blocks (facing / axis / orientation)
        prop_keys = {k for k, _ in blk.state.properties}
        if prop_keys & _DIRECTIONAL_PROPERTY_KEYS:
            directional_blocks += 1

        # 3. Sneak-placement candidates (directly atop interactive furniture/containers)
        below = blocks.get((x, y - 1, z))
        if below is not None and _is_interactive_block(below.state.block_id):
            sneak_coords.append(pos)

    sneak_coords.sort(key=lambda p: (p[1], p[0], p[2]))
    estimated_scaffold_blocks = sum(scaffold_cell_demand.values())
    max_build_height = max(0, max_y - ground_y)

    return EmbodimentSummary(
        high_altitude_placements=high_altitude_placements,
        estimated_scaffold_blocks=estimated_scaffold_blocks,
        directional_blocks=directional_blocks,
        sneak_placement_candidates=len(sneak_coords),
        max_build_height=max_build_height,
        sneak_placement_sample_coords=tuple(sneak_coords[:10]),
    )


def audit_building(
    building: Building,
    *,
    flat_ground_y: int | None = None,
    chest_slots: int = 16,
    stack_size: int = 64,
) -> BuildabilityReport:
    """Run the unified offline spatial, circulation, logistics, and embodiment audit."""
    if chest_slots <= 0:
        raise ValueError(f"chest_slots must be positive, got {chest_slots}")
    if stack_size <= 0:
        raise ValueError(f"stack_size must be positive, got {stack_size}")

    if not building.blocks:
        gy = 0 if flat_ground_y is None else flat_ground_y
        return BuildabilityReport(
            building_name=building.name,
            bounds_min=None,
            bounds_max=None,
            flat_ground_y=gy,
            total_blocks=0,
            passed=True,
            spatial_lint_passed=True,
            spatial_lint_elapsed_ms=0.0,
            spatial_error_count=0,
            spatial_warning_count=0,
            defect_counts_by_code={},
            top_actionable_defects=(),
            circulation=CirculationSummary(
                exterior_ground_count=0,
                doorway_thresholds=(),
                fence_gate_thresholds=(),
                walkable_building_stances=0,
                reachable_building_stances=0,
                unreachable_building_stances=0,
                reachability_ratio=1.0,
                connected_components=0,
                floor_elevation_bands=(),
                unreachable_islands=(),
            ),
            logistics=LogisticsSummary(
                total_item_units=0,
                distinct_items=0,
                total_stacks=0,
                supply_chest_count=0,
                chest_slots=chest_slots,
                stack_size=stack_size,
                requires_backpack_windowing=False,
            ),
            embodiment=EmbodimentSummary(
                high_altitude_placements=0,
                estimated_scaffold_blocks=0,
                directional_blocks=0,
                sneak_placement_candidates=0,
                max_build_height=0,
            ),
        )

    bounds_min, bounds_max = building.bounds()
    ground_y = (bounds_min[1] - 1) if flat_ground_y is None else flat_ground_y

    # Identify roof cells via Plan Contract v2 phase inference so pitched roofs are recognized consistently
    step_contracts = infer_step_contracts(building)
    roof_positions = {pos for pos, contract in step_contracts.items() if contract.phase == BuildPhase.ROOF}
    roof_modules = _roof_modules_from_positions(roof_positions)

    # Module A — Spatial & Structural Linting with synthetic flat perimeter terrain
    synthetic_terrain = _build_synthetic_flat_terrain(bounds_min, bounds_max, ground_y)
    lint_report: SpatialLintReport = SpatialLinter.lint(
        building,
        terrain=synthetic_terrain,
        ground_y=ground_y,
        modules=roof_modules or None,
    )
    defect_counts = dict(sorted(Counter(d.code for d in lint_report.defects).items()))
    ordered_defects = sorted(
        lint_report.defects,
        key=lambda d: (0 if d.severity == "error" else 1, d.code, d.position),
    )
    top_actionable = tuple(d.to_dict() for d in ordered_defects[:10])

    # Module B — Pedestrian & Doorway Circulation Matrix
    circulation, walkable_surfaces = _audit_circulation(
        building,
        bounds_min,
        bounds_max,
        ground_y,
        roof_positions,
    )

    # Module C — Survival Logistics & Embodiment Profile
    logistics = _audit_logistics(building, chest_slots=chest_slots, stack_size=stack_size)
    embodiment = _audit_embodiment(building, ground_y=ground_y, walkable_surfaces=walkable_surfaces)

    circulation_ok = (
        circulation.walkable_building_stances == 0
        or circulation.reachability_ratio >= _PASS_REACHABILITY_THRESHOLD
    )
    passed = lint_report.ok and circulation_ok

    return BuildabilityReport(
        building_name=building.name,
        bounds_min=bounds_min,
        bounds_max=bounds_max,
        flat_ground_y=ground_y,
        total_blocks=len(building.blocks),
        passed=passed,
        spatial_lint_passed=lint_report.ok,
        spatial_lint_elapsed_ms=lint_report.elapsed_ms,
        spatial_error_count=len(lint_report.errors),
        spatial_warning_count=len(lint_report.warnings),
        defect_counts_by_code=defect_counts,
        top_actionable_defects=top_actionable,
        circulation=circulation,
        logistics=logistics,
        embodiment=embodiment,
    )


def audit_project(project_dir: Path | str, **kwargs: Any) -> BuildabilityReport:
    """Load `building.json` from a project directory (or a direct JSON file path) and audit it."""
    path = Path(project_dir)
    blueprint_path = path if path.is_file() else (path / "building.json")
    building = Building.read(blueprint_path)
    return audit_building(building, **kwargs)


def write_audit_report(
    report: BuildabilityReport,
    json_path: Path | str,
    md_path: Path | str | None = None,
) -> None:
    """Persist the structured JSON report and optional human-readable Markdown scorecard."""
    write_json(Path(json_path), report.to_dict())
    if md_path is not None:
        md_target = Path(md_path)
        md_target.parent.mkdir(parents=True, exist_ok=True)
        md_target.write_text(report.to_markdown(), encoding="utf-8", newline="\n")
