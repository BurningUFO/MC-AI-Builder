"""Check pedestrian connections on the generated Minecraft blueprint."""

from collections import deque
from itertools import pairwise

from src.core.building import BlockState, Building
from src.design import digest, read_json


DIRECTIONS = {"east": (1, 0), "west": (-1, 0), "south": (0, 1), "north": (0, -1)}
OPPOSITE_DIR = {(1, 0): (-1, 0), (-1, 0): (1, 0), (0, 1): (0, -1), (0, -1): (0, 1)}
AIR = {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}
NON_FLOORS = AIR | {
    "minecraft:water", "minecraft:lava", "minecraft:powder_snow",
    "minecraft:bubble_column", "minecraft:fire", "minecraft:soul_fire",
    "minecraft:campfire", "minecraft:soul_campfire",
}
PASSABLE_EXACT = AIR | {
    "minecraft:torch", "minecraft:wall_torch", "minecraft:soul_torch", "minecraft:soul_wall_torch",
    "minecraft:redstone_torch", "minecraft:redstone_wall_torch",
    "minecraft:lantern", "minecraft:soul_lantern",
    "minecraft:grass", "minecraft:tall_grass", "minecraft:fern", "minecraft:large_fern",
    "minecraft:dead_bush", "minecraft:dandelion", "minecraft:poppy", "minecraft:cornflower",
    "minecraft:vine", "minecraft:glow_lichen",
}
PASSABLE_SUFFIXES = (
    "_torch", "_sign", "_hanging_sign", "_banner", "_button", "_pressure_plate", "_carpet", "_rail",
)
GRAVITY_EXACT = {
    "minecraft:sand", "minecraft:red_sand", "minecraft:gravel",
    "minecraft:suspicious_sand", "minecraft:suspicious_gravel",
    "minecraft:anvil", "minecraft:chipped_anvil", "minecraft:damaged_anvil", "minecraft:dragon_egg",
}
NON_WALKABLE_FURNITURE_MARKERS = ("_table", "_chair", "_bench", "_stool", "_desk", "_counter")
NON_WALKABLE_SUFFIXES = ("_door", "_trapdoor", "_fence", "_fence_gate", "_wall", "_pane", "_bars")


def is_passable_block(block_id: str) -> bool:
    """Return True if a block does not obstruct a walking player's 2-block body volume."""
    return block_id in PASSABLE_EXACT or block_id.endswith(PASSABLE_SUFFIXES)


def is_gravity_block(block_id: str) -> bool:
    """Return True if a block falls under gravity in Minecraft when unsupported below."""
    return block_id in GRAVITY_EXACT or block_id.endswith("_concrete_powder")


def online_floor_intervals(state: BlockState, y: int) -> tuple[tuple[int, int], ...] | None:
    """Return half-block height intervals ((lo, hi) for E, W, S, N) without needing an asset index."""
    bid = state.block_id
    if bid in NON_FLOORS or is_passable_block(bid) or bid.endswith(NON_WALKABLE_SUFFIXES):
        return None
    if any(marker in bid for marker in NON_WALKABLE_FURNITURE_MARKERS):
        return None
    props = dict(state.properties)
    base = 2 * y
    if bid.endswith("_slab"):
        kind = props.get("type", "bottom")
        if kind not in {"bottom", "top", "double"}:
            return None
        h = base + (1 if kind == "bottom" else 2)
        pt = (h, h)
        return (pt, pt, pt, pt)
    if bid.endswith("_stairs"):
        half = props.get("half", "bottom")
        if half == "top":
            pt = (base + 2, base + 2)
            return (pt, pt, pt, pt)
        if half == "bottom":
            facing = props.get("facing", "north")
            hi = (base + 2, base + 2)
            lo = (base + 1, base + 1)
            side = (base + 1, base + 2)
            if facing == "east":
                return (hi, lo, side, side)
            if facing == "west":
                return (lo, hi, side, side)
            if facing == "south":
                return (side, side, hi, lo)
            if facing == "north":
                return (side, side, lo, hi)
        return None
    pt = (base + 2, base + 2)
    return (pt, pt, pt, pt)


def online_floor_edges(state: BlockState, y: int) -> dict[tuple[int, int], tuple[int, int]] | None:
    """Dictionary form of online_floor_intervals keyed by (dx, dz) for external callers."""
    intervals = online_floor_intervals(state, y)
    if intervals is None:
        return None
    return {
        (1, 0): intervals[0],
        (-1, 0): intervals[1],
        (0, 1): intervals[2],
        (0, -1): intervals[3],
    }


def _edge_compatible(a, b) -> bool:
    a_lo, a_hi = a if isinstance(a, tuple) else (a, a)
    b_lo, b_hi = b if isinstance(b, tuple) else (b, b)
    return a_lo - b_hi <= 1 and b_lo - a_hi <= 1


def floor_edges(state, assets, y):
    """Height in half blocks at each edge of a supported floor block."""
    if state.block_id in NON_FLOORS:
        return None
    if assets[state.key]["full_cube"]:
        return dict.fromkeys(DIRECTIONS.values(), 2 * y + 2)
    props = dict(state.properties)
    if state.block_id.endswith("_slab") and props.get("type") in {"bottom", "top", "double"}:
        return dict.fromkeys(DIRECTIONS.values(), 2 * y + (1 if props["type"] == "bottom" else 2))
    if state.block_id.endswith("_stairs") and props.get("shape") == "straight":
        if props.get("half") == "top":
            return dict.fromkeys(DIRECTIONS.values(), 2 * y + 2)
        if props.get("half") == "bottom" and props.get("facing") in DIRECTIONS:
            dx, dz = DIRECTIONS[props["facing"]]
            edges = dict.fromkeys(DIRECTIONS.values(), 2 * y + 2)
            edges[(-dx, -dz)] -= 1
            return edges
    return None


def shortest_walk(surfaces, start, goal):
    previous = {start: None}
    queue = deque([start])
    while queue and goal not in previous:
        pos = queue.popleft()
        x, y, z = pos
        for (dx, dz), height in surfaces[pos].items():
            for ny in (y, y + 1, y - 1):
                neighbor = x + dx, ny, z + dz
                if neighbor in surfaces and neighbor not in previous:
                    entry = surfaces[neighbor][(-dx, -dz)]
                    if _edge_compatible(height, entry):
                        previous[neighbor] = pos
                        queue.append(neighbor)
    if goal not in previous:
        return None
    path = [goal]
    while path[-1] != start:
        path.append(previous[path[-1]])
    return path[::-1]


def trace_walk(project, stops):
    blueprint = project / "building.json"
    before = digest(blueprint)
    building = Building.read(blueprint)
    index = read_json(project / "material-index.json")
    if before != index["building_sha256"] or before != digest(blueprint):
        raise ValueError("The blueprint and material index differ. Generate them again.")
    assets = index["states"]
    fallbacks = index.get("render_fallbacks", {})
    doors = {pos for pos, block in building.blocks.items() if block.state.block_id.endswith("_door")}
    occupied = {
        pos for pos, block in building.blocks.items()
        if not is_passable_block(block.state.block_id) and pos not in doors
    }
    floors = {}
    for (x, y, z), block in building.blocks.items():
        if block.state.key not in assets or block.state.key in fallbacks:
            continue
        if (x, y + 1, z) in occupied or (x, y + 2, z) in occupied:
            continue
        if edges := floor_edges(block.state, assets, y):
            floors[(x, y, z)] = edges

    segments = []
    for start, end in pairwise(stops):
        missing = [p for p in (start, end) if p not in floors]
        path = None if missing else shortest_walk(floors, start, end)
        blocked = [{"stop": p, "blockers": [(p[0], p[1] + dy, p[2]) for dy in (1, 2)
                                           if (p[0], p[1] + dy, p[2]) in occupied]} for p in missing]
        segments.append({"from": start, "to": end, "invalid_stops": blocked, "path": path})
    return {"building_sha256": before, "segments": segments}
