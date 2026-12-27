"""Blueprint readers and writers for the shared Minecraft block model."""

from pathlib import Path
from typing import Protocol

from src.core.building import BlockState, Building, Position, resource_id


class BlueprintExporter(Protocol):
    def write(self, building: Building, destination: Path) -> None:
        """Serialize blocks and their states to a blueprint file."""
        ...


def validate_building_registry_ids(building: Building, allowed_ids: set[str] | None = None) -> list[str]:
    """Return one diagnostic per invalid or unregistered block ID."""
    errors = []
    ids = {block.state.block_id for block in building.blocks.values()}
    for block_id in sorted(ids, key=str):
        try:
            resource_id(block_id)
        except ValueError as error:
            errors.append(str(error))
            continue
        if allowed_ids is not None and block_id not in allowed_ids:
            errors.append(f"Block ID absent from registry: {block_id}")
    return errors


_AIR = BlockState("minecraft:air")


def _dimensions(minimum: Position, maximum: Position) -> Position:
    return tuple(high - low + 1 for low, high in zip(minimum, maximum))


def _relative(position: Position, origin: Position) -> Position:
    return tuple(axis - low for axis, low in zip(position, origin))


def _absolute(position: Position, origin: Position) -> Position:
    return tuple(axis + low for axis, low in zip(position, origin))


def _coordinates(value, field: str) -> Position:
    if not isinstance(value, (list, tuple)) or len(value) != 3 or not all(isinstance(axis, int) for axis in value):
        raise ValueError(f"{field} requires three integer coordinates")
    return tuple(map(int, value))


def _local_position(value, size: Position, field: str) -> Position:
    position = _coordinates(value, field)
    if any(not 0 <= axis < limit for axis, limit in zip(position, size)):
        raise ValueError(f"{field} {position} is outside blueprint size {size}")
    return position


from .structure_nbt import StructureNbtExporter, read_structure_nbt, write_structure_nbt
from .sponge_schem import SpongeSchemExporter, read_sponge_schem, write_sponge_schem


__all__ = [
    "BlueprintExporter",
    "StructureNbtExporter",
    "SpongeSchemExporter",
    "write_structure_nbt",
    "read_structure_nbt",
    "write_sponge_schem",
    "read_sponge_schem",
    "validate_building_registry_ids",
]
