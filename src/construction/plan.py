"""Versioned plan envelope for the existing sparse Minecraft building model."""

from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Mapping
from uuid import uuid4

from src.core.building import Building, Position, write_json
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
            action["phase"] = contract.phase.value
            if contract.cluster_id is not None:
                action["cluster_id"] = contract.cluster_id
            if contract.defer_on_shortage:
                action["defer_on_shortage"] = True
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
