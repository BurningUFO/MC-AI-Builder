"""Sponge Schematic v2 and v3 blueprints."""

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from src.core.building import Block, BlockState, Building, Position

from . import BlueprintExporter, _AIR, _absolute, _coordinates, _dimensions, _local_position, _relative
from .nbt_codec import (
    NbtByteArray, NbtCompound, NbtInt, NbtIntArray, NbtList, NbtShort, NbtString,
    from_nbt, read_nbt, to_nbt, write_nbt,
)


_EXPLICIT_AIR = "mcaibuilder_explicit_air"
_ENTITY_FIELDS = "mcaibuilder_block_entity_fields"


def _encode_varint(value: int) -> bytes:
    encoded = bytearray()
    while value >= 0x80:
        encoded.append((value & 0x7F) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _decode_varints(data: bytes) -> Iterator[int]:
    value = shift = 0
    for byte in data:
        if shift == 28 and byte > 0x0F:
            raise ValueError("Sponge palette index exceeds a 32-bit varint")
        value |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
        else:
            yield value
            value = shift = 0
    if shift:
        raise ValueError("Truncated Sponge palette varint")


def _index(position: Position, width: int, length: int) -> int:
    x, y, z = position
    return (y * length + z) * width + x


def _position(index: int, width: int, length: int) -> Position:
    row, x = divmod(index, width)
    y, z = divmod(row, length)
    return x, y, z


def _dimension_tag(value: int) -> NbtShort:
    if value > 0xFFFF:
        raise ValueError(f"Sponge dimension {value} exceeds the unsigned short maximum (65535)")
    return NbtShort(value if value < 0x8000 else value - 0x10000)


def _block_entity(block: Block, position: Position, version: int) -> tuple[NbtCompound, NbtCompound | None]:
    payload = NbtCompound(to_nbt(block.block_entity))
    id_tag = payload.get("id", payload.get("Id", NbtString(block.state.block_id)))
    if not isinstance(id_tag, str):
        raise ValueError(f"Expected a string block entity ID at {position}")
    fields = ("id", "Id", "Pos") if version == 2 else ("id", "Id")
    reserved = NbtCompound({key: payload.pop(key) for key in fields if key in payload})
    entry = NbtCompound({"Pos": NbtIntArray(position), "Id": id_tag})
    if version == 2:
        entry.update(payload)
    else:
        entry["Data"] = payload
    # The standard import adds a lowercase id. Record deviations from that
    # reconstruction, including originally absent ids and colliding v2 keys.
    return entry, reserved if reserved != {"id": id_tag} else None


def write_sponge_schem(
    building: Building, destination: Path, *, version: int = 2, compress: bool = True,
) -> Path:
    """Write the building as a Sponge v2 or v3 schematic."""
    if version not in (2, 3):
        raise ValueError(f"Unsupported Sponge schematic version {version}")
    origin, maximum = building.bounds()
    width, height, length = _dimensions(origin, maximum)
    width_tag, height_tag, length_tag = map(_dimension_tag, (width, height, length))
    volume = width * height * length
    if volume > 0x7FFFFFFF:
        raise ValueError("Sponge block data exceeds the maximum NBT byte array length")

    states = [_AIR.key, *sorted({block.state.key for block in building.blocks.values()} - {_AIR.key})]
    palette = NbtCompound({key: NbtInt(index) for index, key in enumerate(states)})
    varints = {key: _encode_varint(index) for key, index in palette.items()}

    data = bytearray()
    entities = NbtList(element_type=10)
    entity_fields = NbtCompound()
    explicit_air = NbtIntArray()
    placed = sorted(
        (_index(_relative(position, origin), width, length), block)
        for position, block in building.blocks.items()
    )
    next_index = 0
    for index, block in placed:
        data.extend(b"\0" * (index - next_index))
        data.extend(varints[block.state.key])
        next_index = index + 1
        if block.state == _AIR:
            explicit_air.extend(_position(index, width, length))
        if block.block_entity is not None:
            entity, preserved = _block_entity(block, _position(index, width, length), version)
            entities.append(entity)
            if preserved is not None:
                entity_fields[str(index)] = preserved
    data.extend(b"\0" * (volume - next_index))

    metadata = NbtCompound({
        "Name": NbtString(building.name),
        "MinecraftVersion": NbtString(building.minecraft_version),
        _EXPLICIT_AIR: explicit_air,
    })
    if entity_fields:
        metadata[_ENTITY_FIELDS] = entity_fields
    schematic = NbtCompound({
        "Version": NbtInt(version),
        "DataVersion": NbtInt(building.data_version),
        "Width": width_tag,
        "Height": height_tag,
        "Length": length_tag,
        "Offset": NbtIntArray(origin),
        "Metadata": metadata,
    })
    if version == 2:
        schematic.update({
            "PaletteMax": NbtInt(len(palette)),
            "Palette": palette,
            "BlockData": NbtByteArray(data),
            "BlockEntities": entities,
        })
        root, root_name = schematic, "Schematic"
    else:
        schematic["Blocks"] = NbtCompound({
            "Palette": palette, "Data": NbtByteArray(data), "BlockEntities": entities,
        })
        root, root_name = NbtCompound({"Schematic": schematic}), ""
    return write_nbt(root, destination, name=root_name, compression="gzip" if compress else "none")


def _read_palette(entries: NbtCompound) -> dict[int, BlockState]:
    palette = {}
    for key, index in entries.items():
        if not isinstance(index, int) or index < 0 or index in palette:
            raise ValueError(f"Invalid or duplicate Sponge palette index {index!r}")
        if ":" not in key.partition("[")[0]:
            key = "minecraft:" + key
        palette[index] = BlockState.parse(key)
    return palette


def _read_block_entities(rows, preserved_fields, version: int, size: Position) -> dict[int, dict]:
    width, _, length = size
    entities = {}
    for row in rows:
        position = _local_position(row["Pos"], size, "BlockEntities.Pos")
        index = _index(position, width, length)
        if index in entities:
            raise ValueError(f"Duplicate Sponge block entity at {position}")
        if version == 2:
            payload = NbtCompound({key: value for key, value in row.items() if key not in {"Pos", "Id"}})
        else:
            payload = NbtCompound(row.get("Data", {}))
        fields = preserved_fields.get(str(index), {"id": row["Id"]})
        payload.update(fields)
        entities[index] = from_nbt(payload, preserve_types=True)
    return entities


def read_sponge_schem(source: Path, *, name: str | None = None) -> Building:
    """Detect v2/v3 and restore states, origin, metadata and block entities."""
    _, root = read_nbt(source)
    schematic = root.get("Schematic", root)
    version = schematic["Version"]
    if version not in (2, 3):
        raise ValueError(f"Unsupported Sponge schematic version {version}")
    size = tuple(int(schematic[field]) & 0xFFFF for field in ("Width", "Height", "Length"))
    width, height, length = size
    if not width or not height or not length:
        raise ValueError(f"Sponge dimensions must be positive, got {size}")
    origin = _coordinates(schematic.get("Offset", (0, 0, 0)), "Offset")
    metadata = schematic.get("Metadata", {})
    building = Building(
        name if name is not None else str(metadata.get("Name", source.stem)),
        minecraft_version=str(metadata.get("MinecraftVersion", "1.20.1")),
        data_version=int(schematic.get("DataVersion", 3465)),
    )
    container = schematic if version == 2 else schematic.get("Blocks")
    if container is None:
        return building
    palette = _read_palette(container["Palette"])
    data = container["BlockData" if version == 2 else "Data"]
    if not isinstance(data, NbtByteArray):
        raise ValueError("Sponge block data must be an NBT byte array")
    volume = width * height * length
    if len(data) < volume:
        raise ValueError(f"Sponge block data has fewer than {volume} palette indices")
    entities = _read_block_entities(
        container.get("BlockEntities", []), metadata.get(_ENTITY_FIELDS, {}), version, size,
    )
    explicit_air = None
    if _EXPLICIT_AIR in metadata:
        raw_positions = metadata[_EXPLICIT_AIR]
        if len(raw_positions) % 3:
            raise ValueError("Sponge explicit air metadata must contain coordinate triples")
        explicit_air = {
            _index(_local_position(raw_positions[i:i + 3], size, _EXPLICIT_AIR), width, length)
            for i in range(0, len(raw_positions), 3)
        }

    count = 0
    for index, palette_index in enumerate(_decode_varints(data)):
        count = index + 1
        if index >= volume:
            raise ValueError(f"Sponge block data has more than {volume} palette indices")
        if palette_index not in palette:
            raise ValueError(f"Unknown Sponge palette index {palette_index} at cell {index}")
        state = palette[palette_index]
        entity = entities.pop(index, None)
        if state == _AIR and explicit_air is not None and index not in explicit_air and entity is None:
            continue
        position = _absolute(_position(index, width, length), origin)
        building.blocks[position] = Block(state, entity)
    if count != volume:
        raise ValueError(f"Sponge block data has {count} palette indices, expected {volume}")
    return building


@dataclass(frozen=True)
class SpongeSchemExporter(BlueprintExporter):
    version: int = 2
    compress: bool = True

    def write(self, building: Building, destination: Path) -> None:
        write_sponge_schem(building, destination, version=self.version, compress=self.compress)
