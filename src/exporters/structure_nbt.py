"""Vanilla Java Structure Block blueprints."""

from dataclasses import dataclass
from pathlib import Path

from src.core.building import Block, BlockState, Building, Position

from . import BlueprintExporter, _AIR, _absolute, _coordinates, _dimensions, _local_position, _relative
from .nbt_codec import NbtCompound, NbtInt, NbtIntArray, NbtList, NbtString, from_nbt, read_nbt, to_nbt, write_nbt


def _int_list(values: Position) -> NbtList:
    return NbtList(map(NbtInt, values), element_type=3)


def _palette_entry(state: BlockState) -> NbtCompound:
    entry = NbtCompound({"Name": NbtString(state.block_id)})
    if state.properties:
        entry["Properties"] = NbtCompound({name: NbtString(value) for name, value in state.properties})
    return entry


def write_structure_nbt(
    building: Building, destination: Path, *, include_air: bool = False, compress: bool = True,
) -> Path:
    """Write a structure with local positions and optional explicit air."""
    origin, maximum = building.bounds()
    size = _dimensions(origin, maximum)
    if include_air:
        positions = (
            (x, y, z)
            for y in range(origin[1], maximum[1] + 1)
            for z in range(origin[2], maximum[2] + 1)
            for x in range(origin[0], maximum[0] + 1)
        )
    else:
        positions = sorted(building.blocks, key=lambda pos: (pos[1], pos[2], pos[0]))

    palette = {}
    blocks = NbtList(element_type=10)
    for position in positions:
        block = building.blocks.get(position)
        state = block.state if block is not None else _AIR
        if not include_air and state.block_id == _AIR.block_id:
            continue
        index = palette.setdefault(state, len(palette))
        entry = NbtCompound({
            "pos": _int_list(_relative(position, origin)),
            "state": NbtInt(index),
        })
        if block is not None and block.block_entity is not None:
            entry["nbt"] = to_nbt(block.block_entity)
        blocks.append(entry)

    root = NbtCompound({
        "DataVersion": NbtInt(building.data_version),
        "size": _int_list(size),
        "palette": NbtList(map(_palette_entry, palette), element_type=10),
        "blocks": blocks,
        "entities": NbtList(),
        "mcaibuilder_origin": NbtIntArray(origin),
        "mcaibuilder_name": NbtString(building.name),
        "mcaibuilder_mc_version": NbtString(building.minecraft_version),
    })
    return write_nbt(root, destination, compression="gzip" if compress else "none")


def read_structure_nbt(source: Path, *, name: str | None = None) -> Building:
    """Read a vanilla structure, restoring the origin and name when recorded."""
    _, root = read_nbt(source)
    size = _coordinates(root["size"], "size")
    origin = _coordinates(root.get("mcaibuilder_origin", (0, 0, 0)), "mcaibuilder_origin")
    building = Building(
        name if name is not None else str(root.get("mcaibuilder_name", source.stem)),
        minecraft_version=str(root.get("mcaibuilder_mc_version", "1.20.1")),
        data_version=int(root.get("DataVersion", 3465)),
    )
    entries = root["palette"] if "palette" in root else root["palettes"][0]
    palette = [
        BlockState(str(entry["Name"]), tuple(entry.get("Properties", {}).items()))
        for entry in entries
    ]
    for entry in root["blocks"]:
        local = _local_position(entry["pos"], size, "block position")
        position = _absolute(local, origin)
        index = entry["state"]
        if not isinstance(index, int) or not 0 <= index < len(palette):
            raise ValueError(f"Invalid structure palette index {index!r} at {local}")
        if position in building.blocks:
            raise ValueError(f"Duplicate structure block at {local}")
        entity = entry.get("nbt")
        if entity is not None and not isinstance(entity, NbtCompound):
            raise ValueError(f"Expected block entity compound at {local}")
        building.blocks[position] = Block(palette[index], from_nbt(entity, preserve_types=True))
    return building


@dataclass(frozen=True)
class StructureNbtExporter(BlueprintExporter):
    include_air: bool = False
    compress: bool = True

    def write(self, building: Building, destination: Path) -> None:
        write_structure_nbt(building, destination, include_air=self.include_air, compress=self.compress)
