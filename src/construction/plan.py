"""Versioned plan envelope for the existing sparse Minecraft building model."""

from collections.abc import Sequence
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Mapping
from uuid import uuid4

from src.core.building import BlockState, Building, Position, write_json
from src.core.contracts import BuildPhase, DEFAULT_STEP_CONTRACT, StepContract


SCHEMA_VERSION = 1
PLAN_SCHEMA_V2 = 2
SUPPORTED_SCHEMA_VERSIONS = (SCHEMA_VERSION, PLAN_SCHEMA_V2)
NON_MODEL_ACTION_KEYS = frozenset({"item_id", "phase", "cluster_id", "defer_on_shortage"})
WOOD_FAMILIES = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry")
VANILLA_BLOCKS = frozenset(f"minecraft:{name}" for name in (
    "stone", "cobblestone", "stone_bricks", "oak_planks", "spruce_planks", "dark_oak_planks",
    "dirt", "sandstone", "smooth_sandstone", "deepslate_bricks", "bricks", "mossy_cobblestone",
    "andesite", "polished_andesite", "terracotta", "white_terracotta", "red_terracotta", "mud_bricks",
    "birch_planks", "jungle_planks", "acacia_planks", "mangrove_planks", "cherry_planks",
    "oak_log", "spruce_log", "dark_oak_log", "stripped_oak_log", "stripped_spruce_log", "stripped_dark_oak_log",
    "spruce_stairs", "dark_oak_stairs", "brick_stairs", "spruce_slab", "dark_oak_slab", "brick_slab",
    "white_stained_glass", "green_stained_glass", "brown_stained_glass",
    "stone_stairs", "stone_slab", "cobblestone_stairs", "cobblestone_slab", "torch", "wall_torch", "lantern",
    *(f"{wood}_{piece}" for wood in WOOD_FAMILIES for piece in ("stairs", "slab", "log", "door")),
    "glass", "light_blue_stained_glass", "blue_stained_glass", "oak_stairs", "stone_brick_stairs", "oak_slab", "stone_brick_slab",
))


_CARDINAL_STEPS = {
    "north": (0, -1),
    "south": (0, 1),
    "west": (-1, 0),
    "east": (1, 0),
}
_LIGHT_PATHS = frozenset({"torch", "wall_torch", "soul_torch", "soul_wall_torch", "lantern", "soul_lantern"})
_FURNISHING_SUFFIXES = (
    "_table", "_chair", "_bench", "_couch", "_sofa", "_stool", "_desk",
    "_cabinet", "_drawer", "_counter", "_bed", "_carpet", "_banner",
)
_FURNISHING_EXACT = frozenset({
    "flower_pot", "crafting_table", "furnace", "barrel", "chest", "lectern", "enchanting_table",
    "jukebox", "note_block", "bell",
})
_DEFERRABLE_KEYWORDS = (
    "bookshelf", "chair", "table", "bench", "stool", "desk", "shelf", "shelves", "counter",
    "cupboard", "drawer", "cabinet", "couch", "sofa", "bed", "carpet", "rug", "banner",
    "painting", "item_frame", "flower_pot", "potted_", "candle", "chandelier", "cushion",
    "curtain", "trophy", "statue", "lectern", "enchanting_table", "jukebox", "note_block",
    "bell", "armor_stand", "hanging_sign",
)
_NON_DEFERRABLE_EXACT = frozenset({
    "glass", "iron_bars", "crafting_table", "furnace", "barrel", "chest",
})
_NON_DEFERRABLE_SUFFIXES = (
    "_door", "_trapdoor", "_fence", "_wall", "_gate", "_stained_glass", "_pane", "_bars",
)


def _block_path(block_id: str) -> str:
    return block_id.split(":", 1)[-1]


def _is_non_roof_bottom_stair(state: BlockState) -> bool:
    path = _block_path(state.block_id)
    if not path.endswith("_stairs") or "shingles" in path:
        return False
    return dict(state.properties).get("half") != "top"


def _is_deferrable_furnishing_state(state: BlockState, *, allow_decor_stair: bool = False) -> bool:
    path = _block_path(state.block_id)
    if path in _NON_DEFERRABLE_EXACT or path.endswith(_NON_DEFERRABLE_SUFFIXES):
        return False
    if path in _LIGHT_PATHS or (allow_decor_stair and _is_non_roof_bottom_stair(state)):
        return True
    return any(keyword in path for keyword in _DEFERRABLE_KEYWORDS)


def infer_step_contracts(
    building: Building,
    *,
    foundation: Sequence[Position] = (),
) -> dict[Position, StepContract]:
    """Infer Plan Contract v2 phase and defer_on_shortage annotations aligned with Java PhaseClusterScheduler."""
    if not building.blocks:
        return {}
    foundation_set = {(p[0], p[1], p[2]) for p in foundation}
    by_local = {pos: blk.state for pos, blk in building.blocks.items()}
    min_local_y = min(pos[1] for pos in by_local)

    circulation_stairs: set[Position] = set()
    for (x, y, z), state in by_local.items():
        if not _is_non_roof_bottom_stair(state):
            continue
        if y <= 1:
            circulation_stairs.add((x, y, z))
            continue
        facing = dict(state.properties).get("facing", "")
        step_xz = _CARDINAL_STEPS.get(facing)
        if step_xz is not None:
            dx, dz = step_xz
            up_state = by_local.get((x + dx, y + 1, z + dz))
            down_state = by_local.get((x - dx, y - 1, z - dz))
            if (up_state is not None and _is_non_roof_bottom_stair(up_state)) or (
                down_state is not None and _is_non_roof_bottom_stair(down_state)
            ):
                circulation_stairs.add((x, y, z))

    def is_furnishing(pos: Position, state: BlockState) -> bool:
        path = _block_path(state.block_id)
        if path in _LIGHT_PATHS or path.endswith(("_door", "_trapdoor", "_fence_gate")):
            return True
        if path in ("glass", "iron_bars") or path.endswith(("_stained_glass", "_pane")):
            return True
        if (
            "bookshelf" in path
            or path in _FURNISHING_EXACT
            or path.startswith("potted_")
            or path.endswith(_FURNISHING_SUFFIXES)
        ):
            return True
        if _is_non_roof_bottom_stair(state) and pos not in circulation_stairs and pos[1] > 1:
            if (pos[0], pos[1] + 1, pos[2]) not in by_local:
                return True
        return False

    max_wall_top_y = -(10**9)
    for pos, state in by_local.items():
        if "shingles" not in _block_path(state.block_id) and not is_furnishing(pos, state):
            if pos[1] > max_wall_top_y:
                max_wall_top_y = pos[1]

    contracts: dict[Position, StepContract] = {}
    for pos, state in by_local.items():
        path = _block_path(state.block_id)
        y = pos[1]
        if is_furnishing(pos, state) and pos not in circulation_stairs:
            contracts[pos] = StepContract(
                BuildPhase.FURNISHING,
                None,
                _is_deferrable_furnishing_state(state, allow_decor_stair=True),
            )
        elif (
            "shingles" in path
            or (path in ("bricks", "brick_slab", "brick_stairs") and y >= min_local_y + 8)
            or (max_wall_top_y > min_local_y + 2 and y > max_wall_top_y)
        ):
            contracts[pos] = StepContract(BuildPhase.ROOF, None, False)
        elif pos in foundation_set or y <= 0 or (pos in circulation_stairs and y <= 5):
            contracts[pos] = StepContract(BuildPhase.FOUNDATION_STAIRS, None, False)
    return contracts


def canonical_model_sha256(actions: list[dict[str, Any]]) -> str:
    """Compute pure geometric/state hash excluding item_id and v2 scheduling annotations."""
    ordered = sorted(actions, key=lambda entry: (entry["local"][1], entry["local"][2], entry["local"][0]))
    model = [{key: value for key, value in action.items() if key not in NON_MODEL_ACTION_KEYS} for action in ordered]
    canonical = json.dumps(model, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def make_plan(
    building: Building,
    *,
    building_id: str,
    version: int,
    origin: Position,
    rotation: int = 0,
    lighting: bool = False,
    localized: bool = False,
    source_project: str | None = None,
    schema_version: int | None = None,
    step_contracts: Mapping[Position, StepContract | Mapping[str, Any]] | None = None,
) -> dict:
    """Carry explicit states, optional block-entity data, and optional v2 step contracts to the backend."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", building_id):
        raise ValueError("Building ID must be 1–64 lowercase letters, digits, dots, underscores or hyphens.")
    if type(version) is not int or not 1 <= version <= 2_147_483_647:
        raise ValueError("Building version must be a positive 32-bit integer.")
    if len(origin) != 3 or any(type(axis) is not int or abs(axis) > 30_000_000 for axis in origin):
        raise ValueError("Origin must be three Minecraft coordinates.")
    if type(rotation) is not int or rotation not in (0, 90, 180, 270):
        raise ValueError("Rotation must be 0, 90, 180 or 270 degrees clockwise.")
    if (building.minecraft_version, building.data_version) != ("1.20.1", 3465):
        raise ValueError("The M1 backend expects Minecraft 1.20.1 data (3465).")
    if not building.blocks:
        raise ValueError("A construction plan needs at least one target block.")

    effective_schema = (
        (PLAN_SCHEMA_V2 if step_contracts is not None else SCHEMA_VERSION)
        if schema_version is None else schema_version
    )
    if type(effective_schema) is not int or effective_schema not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(f"Unsupported plan schema_version: {effective_schema!r}")
    if effective_schema == SCHEMA_VERSION and step_contracts:
        raise ValueError("step_contracts require schema_version=2.")

    normalized_contracts: dict[Position, StepContract] = {}
    if step_contracts is not None:
        for pos, meta in step_contracts.items():
            coord = (pos[0], pos[1], pos[2])
            if coord not in building.blocks:
                raise ValueError(f"step_contracts position {coord} is not present in building blocks.")
            normalized_contracts[coord] = StepContract.from_dict(meta)

    minimum, maximum = building.bounds()
    actions = []
    # Place lower layers first so foundations and support faces are available.
    for (x, y, z), block in sorted(building.blocks.items(), key=lambda entry: (entry[0][1], entry[0][2], entry[0][0])):
        block_id = block.state.block_id
        action: dict[str, Any] = {
            "local": [x, y, z],
            "id": block_id,
            "properties": dict(block.state.properties),
            "item_id": "minecraft:torch" if block_id == "minecraft:wall_torch"
            else block_id if block_id in VANILLA_BLOCKS else None,
        }
        if block.block_entity is not None:
            if source_project is not None:
                raise ValueError("工程包含容器内容或其他方块实体数据，施工只支持空的原版或模组设施。")
            action["block_entity"] = block.block_entity
        if effective_schema >= PLAN_SCHEMA_V2:
            contract = normalized_contracts.get((x, y, z), DEFAULT_STEP_CONTRACT)
            action.update(contract.to_dict(omit_defaults=True))
        actions.append(action)

    return {
        "schema_version": effective_schema,
        "model_sha256": canonical_model_sha256(actions),
        "plan_id": str(uuid4()),
        "building_id": building_id,
        "building_version": version,
        "minecraft_version": building.minecraft_version,
        "data_version": building.data_version,
        "origin": list(origin),
        "rotation": rotation,
        **({"lighting": True} if lighting else {}),
        **({"localized": True} if localized else {}),
        **({"source_project": source_project} if source_project is not None else {}),
        "local_bounds": {"min": list(minimum), "max": list(maximum)},
        "actions": actions,
    }


def read_action_contracts(plan: Mapping[str, Any]) -> dict[Position, StepContract]:
    """Validate plan schema (v1 or v2) and return resolved StepContract per local position."""
    schema = plan.get("schema_version")
    if type(schema) is not int or schema not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(f"Expected plan schema 1 or 2, got {schema!r}")
    actions = plan.get("actions")
    if not isinstance(actions, list) or not actions:
        raise ValueError("Plan actions must be a non-empty list.")
    resolved: dict[Position, StepContract] = {}
    for row in actions:
        local = row["local"]
        pos = (local[0], local[1], local[2])
        if pos in resolved:
            raise ValueError(f"Duplicate local position in plan: {pos}")
        resolved[pos] = StepContract.from_dict(row) if schema >= PLAN_SCHEMA_V2 else DEFAULT_STEP_CONTRACT
    if "model_sha256" in plan and plan["model_sha256"] != canonical_model_sha256(actions):
        raise ValueError("Model content hash does not match the supplied blocks.")
    return resolved


def demo_wall() -> Building:
    wall = Building("M1 window wall")
    for x in range(8):
        wall.place((x, 0, 0), "minecraft:stone_bricks")
        material = "spruce_planks" if x in (0, 3, 4, 7) else "glass"
        wall.place((x, 1, 0), f"minecraft:{material}")
        wall.place((x, 2, 0), "minecraft:stone_brick_slab", type="bottom", waterlogged="false")
    for x in range(2, 6):
        wall.place((x, 0, 1), "minecraft:stone_bricks")
    for x in (1, 6):
        wall.place((x, 0, 1), "minecraft:oak_stairs",
                   facing="north", half="bottom", shape="straight", waterlogged="false")
    return wall


def export_demo(directory: Path, origin: Position, rotation: int = 0) -> dict:
    building = demo_wall()
    model_path = directory / "building.json"
    building.write(model_path)
    plan = make_plan(Building.read(model_path), building_id="m1_wall", version=1, origin=origin, rotation=rotation)
    write_json(directory / "construction-plan.json", plan)
    return plan
