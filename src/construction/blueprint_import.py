"""Import external blueprints and compile offline survival construction plans."""

from dataclasses import dataclass, replace
from pathlib import Path
import re

from src.buildability_audit import BuildabilityReport, audit_building
from src.construction.plan import PLAN_SCHEMA_V2, VANILLA_BLOCKS, infer_step_contracts, make_plan
from src.core.building import Block, BlockState, Building, resource_id, write_json
from src.exporters import read_sponge_schem, read_structure_nbt
from src.exporters.nbt_codec import read_nbt


@dataclass
class ImportedPlanBundle:
    building: Building
    plan: dict
    audit_report: BuildabilityReport
    applied_offset: tuple[int, int, int]
    substitutions: dict[str, str]


def load_any_blueprint(source: Path | str, *, name: str | None = None) -> Building:
    """Load by known extension, or identify the root of an unlabeled blueprint."""
    path = Path(source)
    suffix = path.suffix.lower()
    if suffix not in {".json", ".nbt", ".schem"}:
        with path.open("rb") as stream:
            header = stream.read(4096)
        if header.lstrip().startswith(b"{"):
            suffix = ".json"
        elif header.startswith((b"\x0a", b"\x1f\x8b", b"\x78")):
            _, root = read_nbt(path)
            if "Schematic" in root or {"Version", "Width", "Height", "Length"} <= root.keys():
                suffix = ".schem"
            elif {"size", "blocks"} <= root.keys() and ("palette" in root or "palettes" in root):
                suffix = ".nbt"

    if suffix == ".json":
        building = Building.read(path)
        return building if name is None else replace(building, name=name)
    if suffix == ".nbt":
        return read_structure_nbt(path, name=name)
    if suffix == ".schem":
        return read_sponge_schem(path, name=name)
    raise ValueError(f"Unrecognized blueprint format: {path}")


def normalize_blueprint_coordinates(
    building: Building,
    *,
    ground_align: bool = True,
    center_xz: bool = True,
    strip_block_entities: bool = True,
) -> tuple[Building, tuple[int, int, int]]:
    """Translate the blueprint and remove block-entity data for survival placement."""
    if not building.blocks:
        return replace(building, blocks={}), (0, 0, 0)
    (min_x, min_y, min_z), (max_x, _, max_z) = building.bounds()
    dx = -((min_x + max_x) // 2) if center_xz else 0
    dy = -min_y if ground_align else 0
    dz = -((min_z + max_z) // 2) if center_xz else 0
    blocks = {
        (x + dx, y + dy, z + dz): Block(block.state, None if strip_block_entities else block.block_entity)
        for (x, y, z), block in building.blocks.items()
    }
    return replace(building, blocks=blocks), (dx, dy, dz)


_FIXED_FALLBACKS = {
    "fence_gate": "spruce_fence_gate",
    "trapdoor": "spruce_trapdoor",
    "door": "spruce_door",
    "fence": "spruce_fence",
    "wall": "stone_brick_wall",
    "log": "stripped_spruce_log",
    "wood": "stripped_spruce_log",
    "pillar": "stripped_spruce_log",
    "beam": "stripped_spruce_log",
    "post": "stripped_spruce_log",
    "pane": "glass_pane",
    "glass": "glass",
    "bookshelf": "bookshelf",
    "lantern": "lantern",
    "lamp": "lantern",
    "planks": "spruce_planks",
}
_WOOD_MEMBERS = {"log", "wood", "pillar", "beam", "post"}
_AIR_IDS = {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}
_CARDINAL = frozenset({"north", "east", "south", "west"})
_BOOLEAN = frozenset({"true", "false"})
_TOP_BOTTOM = frozenset({"top", "bottom"})
_WATERLOGGED = {"waterlogged": _BOOLEAN}
_CONNECTIONS = dict.fromkeys(sorted(_CARDINAL), _BOOLEAN)
_DIRECTIONAL_OPEN = {"facing": _CARDINAL, "open": _BOOLEAN, "powered": _BOOLEAN}
_STATE_VALUES = {
    "stairs": {
        "facing": _CARDINAL,
        "half": _TOP_BOTTOM,
        "shape": {"straight", "inner_left", "inner_right", "outer_left", "outer_right"},
        **_WATERLOGGED,
    },
    "slab": {"type": {"top", "bottom", "double"}, **_WATERLOGGED},
    "door": {**_DIRECTIONAL_OPEN, "half": {"lower", "upper"}, "hinge": {"left", "right"}},
    "trapdoor": {**_DIRECTIONAL_OPEN, "half": _TOP_BOTTOM, **_WATERLOGGED},
    "fence_gate": {**_DIRECTIONAL_OPEN, "in_wall": _BOOLEAN},
    "fence": {**_CONNECTIONS, **_WATERLOGGED},
    "wall": {**dict.fromkeys(sorted(_CARDINAL), {"none", "low", "tall"}), "up": _BOOLEAN, **_WATERLOGGED},
    "log": {"axis": {"x", "y", "z"}},
    "wood": {"axis": {"x", "y", "z"}},
    "pane": {**_CONNECTIONS, **_WATERLOGGED},
    "lantern": {"hanging": _BOOLEAN, **_WATERLOGGED},
}


def _block_name(block_id: str) -> str:
    return block_id.split(":", 1)[1].rsplit("/", 1)[-1]


def _family(name: str) -> str:
    return next(
        (family for family in ("stairs", "slab", *_FIXED_FALLBACKS)
         if name == family or name.endswith(f"_{family}")),
        "",
    )


def _fallback_candidates(block_id: str) -> tuple[str, ...]:
    name = _block_name(block_id)
    family = _family(name)
    if family in {"stairs", "slab"}:
        words = set(re.split(r"[_-]", name))
        if words & {"slate", "deepslate", "tile", "tiles", "shingle", "shingles"}:
            preferred = "deepslate_tile"
        elif words & {"stone", "brick", "bricks", "cobblestone", "granite", "diorite", "andesite"}:
            preferred = "stone_brick"
        elif "dark_oak" in name or words & {"mahogany", "redwood", "willow"}:
            preferred = "dark_oak"
        elif words & {"oak", "maple", "palm", "baobab"}:
            preferred = "oak"
        else:
            preferred = "spruce"
        stone = ("stone_brick", "deepslate_tile", "stone")
        wood = ("spruce", "dark_oak", "oak")
        materials = (*stone, *wood) if preferred in stone else (*wood, *stone)
        candidates = [f"minecraft:{material}_{family}" for material in (preferred, *materials)]
        candidates.extend(sorted(block for block in VANILLA_BLOCKS if block.endswith(f"_{family}")))
        return tuple(candidates)
    if family in _WOOD_MEMBERS:
        return ("minecraft:stripped_spruce_log", "minecraft:spruce_log")
    return (f"minecraft:{_FIXED_FALLBACKS.get(family, 'stone_bricks')}",)


def remap_unregistered_blocks(
    building: Building,
    *,
    allowed_ids: set[str] | None = None,
    custom_mapping: dict[str, str] | None = None,
) -> tuple[Building, dict[str, str]]:
    """Replace unsupported IDs, preferring explicit overrides and compatible states.

    Without a registry, Minecraft IDs are presumed registered. With a registry,
    every replacement must be available in it.
    """
    mapping = custom_mapping or {}
    replacements = {}
    for block_id in dict.fromkeys(block.state.block_id for block in building.blocks.values()):
        if block_id in mapping:
            replacement = resource_id(mapping[block_id])
            if allowed_ids is not None and replacement not in allowed_ids:
                raise ValueError(f"Custom replacement for {block_id} is absent from the registry: {replacement}")
        elif (block_id.startswith("minecraft:") if allowed_ids is None else block_id in allowed_ids):
            continue
        else:
            replacement = next(
                (candidate for candidate in _fallback_candidates(block_id)
                 if allowed_ids is None or candidate in allowed_ids),
                None,
            )
            if replacement is None:
                raise ValueError(f"No compatible registry fallback for {block_id}; supply a custom mapping.")
        if replacement != block_id:
            replacements[block_id] = replacement

    blocks = {}
    for position, block in building.blocks.items():
        state = block.state
        if state.block_id in replacements:
            replacement = replacements[state.block_id]
            valid_values = _STATE_VALUES.get(_family(_block_name(replacement)), {})
            properties = tuple(
                (key, value) for key, value in state.properties if value in valid_values.get(key, ())
            )
            state = BlockState(replacement, properties)
        blocks[position] = Block(state, block.block_entity)
    return replace(building, blocks=blocks), replacements


def compile_imported_survival_plan(
    source: Path | str,
    *,
    building_id: str | None = None,
    source_project: str | None = None,
    origin: tuple[int, int, int] = (0, 0, 0),
    rotation: int = 0,
    allowed_ids: set[str] | None = None,
    custom_mapping: dict[str, str] | None = None,
    ground_align: bool = True,
    center_xz: bool = True,
    out_dir: Path | None = None,
) -> ImportedPlanBundle:
    """Prepare occupied blueprint cells for Plan Contract v2 and audit the result."""
    path = Path(source)
    building = load_any_blueprint(path)
    # Foreign schematics may include air as padding throughout their bounding box.
    building.blocks = {pos: block for pos, block in building.blocks.items() if block.state.block_id not in _AIR_IDS}
    building, offset = normalize_blueprint_coordinates(
        building, ground_align=ground_align, center_xz=center_xz,
    )
    substitutions = {}
    if allowed_ids is not None or custom_mapping is not None:
        building, substitutions = remap_unregistered_blocks(
            building, allowed_ids=allowed_ids, custom_mapping=custom_mapping,
        )
    if building_id is None:
        source_name = path.parent.name if path.name.lower() == "building.json" else path.stem
        building_id = re.sub(r"[^a-z0-9_.-]+", "_", source_name.lower()).lstrip("_.-")[:64]
        building_id = building_id or "imported_blueprint"
    resolved_source_project = building_id if source_project is None else source_project
    plan = make_plan(
        building, building_id=building_id, version=1, origin=origin, rotation=rotation,
        lighting=True, source_project=resolved_source_project or None,
        schema_version=PLAN_SCHEMA_V2, step_contracts=infer_step_contracts(building),
    )
    audit_report = audit_building(building, flat_ground_y=-1)
    if out_dir is not None:
        building.write(out_dir / "building.json")
        write_json(out_dir / "construction-plan.json", plan)
        write_json(out_dir / "import-manifest.json", {
            "source": str(path),
            "building_id": building_id,
            "applied_offset": list(offset),
            "substitutions": substitutions,
            "model_sha256": plan["model_sha256"],
            "audit_passed": audit_report.passed,
        })
        (out_dir / "audit.md").write_text(audit_report.to_markdown(), encoding="utf-8", newline="\n")
    return ImportedPlanBundle(building, plan, audit_report, offset, substitutions)
