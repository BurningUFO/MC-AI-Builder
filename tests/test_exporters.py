import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable
import unittest

from src.core.building import Building
from src.exporters import (
    BlueprintExporter,
    SpongeSchemExporter,
    StructureNbtExporter,
    read_sponge_schem,
    read_structure_nbt,
    validate_building_registry_ids,
    write_sponge_schem,
    write_structure_nbt,
)
from src.exporters.nbt_codec import (
    NbtByte, NbtShort, NbtInt, NbtLong, NbtFloat, NbtDouble, NbtByteArray,
    NbtString, NbtList, NbtCompound, NbtIntArray, NbtLongArray,
    decode_nbt, encode_nbt, from_nbt, read_nbt, to_nbt, write_nbt,
)


ROOT = Path(__file__).resolve().parents[1]


class NbtCodecTests(unittest.TestCase):
    def test_all_tags_and_compression_modes(self):
        root = NbtCompound({
            "byte": NbtByte(-128),
            "short": NbtShort(32767),
            "int": NbtInt(-(1 << 31)),
            "long": NbtLong((1 << 63) - 1),
            "float": NbtFloat(1.25),
            "double": NbtDouble(-0.1),
            "bytes": NbtByteArray([-128, -1, 0, 127, 128, 255]),
            "string": NbtString("木\0🧱"),
            "list": NbtList([NbtInt(1), NbtInt(2)], element_type=3),
            "compound": NbtCompound({"nested": NbtByte(1)}),
            "ints": NbtIntArray([-(1 << 31), 0, (1 << 31) - 1]),
            "longs": NbtLongArray([-(1 << 63), (1 << 63) - 1]),
            "end_list": NbtList(),
            "empty_int_list": NbtList(element_type=3),
        })
        for compression, magic in (("gzip", b"\x1f\x8b"), ("zlib", b"\x78"), ("none", b"\x0a")):
            with self.subTest(compression=compression):
                encoded = encode_nbt(root, name="Root", compression=compression)
                self.assertTrue(encoded.startswith(magic))
                name, restored = decode_nbt(encoded)
                self.assertEqual(name, "Root")
                self.assertEqual(restored, root)
                self.assertIs(type(restored), NbtCompound)
                for key, value in root.items():
                    self.assertIs(type(restored[key]), type(value))
                self.assertEqual(restored["end_list"].element_type, 0)
                self.assertEqual(restored["empty_int_list"].element_type, 3)
                self.assertIs(type(restored["list"][0]), NbtInt)
                self.assertIs(type(restored["compound"]["nested"]), NbtByte)
                self.assertEqual(encode_nbt(restored, name=name, compression=compression), encoded)
        self.assertEqual(root["bytes"], bytes.fromhex("80 ff 00 7f 80 ff"))

    def test_vanilla_wire_bytes(self):
        # A hand-assembled fixture exercises Java's modified UTF-8 and TAG_End.
        encoded = bytes.fromhex("0a 00 00 08 00 01 73 00 08 c0 80 ed a0 be ed b7 b1 00")
        root = NbtCompound({"s": NbtString("\0🧱")})
        self.assertEqual(encode_nbt(root, compression="none"), encoded)
        self.assertEqual(decode_nbt(encoded), ("", root))
        with self.assertRaisesRegex(ValueError, "Truncated"):
            decode_nbt(encoded[:-1])
        with self.assertRaisesRegex(ValueError, "declared tag type"):
            encode_nbt(NbtCompound({"list": NbtList([NbtInt(1), NbtString("two")])}))

    def test_plain_python_conversion(self):
        payload = {
            "id": "minecraft:chest",
            "LootTableSeed": 1 << 40,
            "flags": [True, False],
            "amounts": [1, 1 << 40],
            "mixed": [True, 1, "two", {"p": 3.5, "n": -3}],
            "keys": {"mcaibuilder:nbt_list": [{"": "real value"}]},
        }
        _, decoded = decode_nbt(encode_nbt(to_nbt(payload)))
        restored = from_nbt(decoded)
        self.assertEqual(restored, payload)
        self.assertIs(restored["flags"][0], True)
        self.assertIs(type(restored["mixed"][1]), int)
        self.assertIs(type(decoded["LootTableSeed"]), NbtLong)
        self.assertIs(type(decoded["flags"][0]), NbtByte)


class BlueprintTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def _check_round_trips(self, building):
        formats: tuple[tuple[str, BlueprintExporter, Callable[[Path], Building]], ...] = (
            ("structure.nbt", StructureNbtExporter(), read_structure_nbt),
            ("sponge-v2.schem", SpongeSchemExporter(), read_sponge_schem),
            ("sponge-v3.schem", SpongeSchemExporter(version=3), read_sponge_schem),
        )
        for filename, exporter, reader in formats:
            with self.subTest(blueprint=building.name, format=filename):
                destination = self.directory / filename
                exporter.write(building, destination)
                restored = reader(destination)
                self.assertEqual(restored.blocks, building.blocks)
                self.assertEqual(restored.data_version, building.data_version)
                self.assertEqual(restored.minecraft_version, building.minecraft_version)
                self.assertEqual(restored.name, building.name)
                self.assertEqual(restored.bounds(), building.bounds())

    def _shifted_building(self):
        building = Building("多层🧱", minecraft_version="1.20.1-test", data_version=3500)
        building.place(
            (-12, -3, -8), "minecraft:chest", facing="south", type="single",
            block_entity={
                "id": "minecraft:chest",
                "CustomName": '{"text":"货物🧱"}',
                "Items": [{"Slot": NbtByte(0), "Count": NbtByte(1), "id": "minecraft:apple"}],
                "UUID": NbtIntArray([123, -456, 0, 5]),
                "Locked": True,
            },
        )
        building.place((-10, -2, -7), "quark:blue_shingles", waterlogged="false")
        return building

    def test_structure_air_origin_types_and_default_compatibility(self):
        building = self._shifted_building()
        destination = self.directory / "structure.nbt"
        self.assertEqual(write_structure_nbt(building, destination, compress=False), destination)
        name, root = read_nbt(destination)
        self.assertEqual(name, "")
        self.assertEqual(root["size"], [3, 2, 2])
        self.assertEqual(root["size"].element_type, 3)
        self.assertEqual(root["mcaibuilder_origin"], [-12, -3, -8])
        self.assertIs(type(root["mcaibuilder_origin"]), NbtIntArray)
        self.assertEqual(root["blocks"][0]["pos"], [0, 0, 0])
        self.assertEqual(root["blocks"][1]["pos"], [2, 1, 1])
        self.assertEqual(len(root["blocks"]), 2)
        self.assertEqual(root["entities"], [])
        restored = read_structure_nbt(destination, name="renamed")
        self.assertEqual(restored.name, "renamed")
        self.assertEqual(restored.blocks, building.blocks)
        self.assertIs(type(restored.blocks[(-12, -3, -8)].block_entity["Items"][0]["Slot"]), NbtByte)

        # The scope and wire representation of air differ between the two modes.
        building.place((-11, -3, -8), "minecraft:air")
        write_structure_nbt(building, destination)
        self.assertEqual(len(read_structure_nbt(destination).blocks), 2)
        write_structure_nbt(building, destination, include_air=True)
        _, filled = read_nbt(destination)
        self.assertEqual(len(filled["blocks"]), 12)
        restored = read_structure_nbt(destination)
        self.assertEqual(restored.bounds(), building.bounds())
        self.assertEqual(restored.blocks[(-11, -3, -8)].state.block_id, "minecraft:air")
        self.assertEqual(restored.blocks[(-10, -3, -8)].state.block_id, "minecraft:air")

        for key in ("mcaibuilder_origin", "mcaibuilder_name", "mcaibuilder_mc_version"):
            root.pop(key)
        write_nbt(root, destination)
        foreign = read_structure_nbt(destination)
        self.assertEqual(foreign.name, destination.stem)
        self.assertEqual(foreign.bounds(), ((0, 0, 0), (2, 1, 1)))

    def test_sponge_varints_ordering_and_v2_v3_block_entity_layout(self):
        building = self._shifted_building()
        building.place((-12, -3, -7), "minecraft:air")
        building.place((-11, -3, -8), "minecraft:barrel", block_entity={"Id": "minecraft:barrel", "Pos": [6, 7, 8]})
        building.place((-10, -3, -8), "minecraft:chest", block_entity={})
        for index in range(145):
            building.place((-12 + index, 0, -6), "test:variant", key=f"{index:03d}")
        destination = self.directory / "wide.schem"

        for version in (2, 3):
            with self.subTest(version=version):
                self.assertEqual(write_sponge_schem(building, destination, version=version, compress=False), destination)
                root_name, root = read_nbt(destination)
                if version == 2:
                    self.assertEqual(root_name, "Schematic")
                    schematic = blocks = root
                    data = blocks["BlockData"]
                    self.assertEqual(root["PaletteMax"], len(blocks["Palette"]))
                else:
                    self.assertEqual(root_name, "")
                    self.assertEqual(set(root), {"Schematic"})
                    schematic = root["Schematic"]
                    blocks = schematic["Blocks"]
                    data = blocks["Data"]
                self.assertEqual(schematic["Version"], version)
                self.assertEqual(schematic["Offset"], [-12, -3, -8])
                self.assertIs(type(schematic["Width"]), NbtShort)
                self.assertEqual(blocks["Palette"]["minecraft:air"], 0)
                entity = blocks["BlockEntities"][0]
                self.assertIs(type(entity["Pos"]), NbtIntArray)
                self.assertEqual(entity["Pos"], [0, 0, 0])
                self.assertEqual(entity["Id"], "minecraft:chest")
                payload = entity if version == 2 else entity["Data"]
                self.assertIs(type(payload["Items"][0]["Slot"]), NbtByte)
                self.assertIs(type(data), NbtByteArray)

                # Independently calculate the data for the final x-row.
                palette = blocks["Palette"]
                row_start = (3 * 3 + 2) * 145
                expected = bytearray()
                for index in range(145):
                    palette_index = palette[f"test:variant[key={index:03d}]"]
                    if palette_index < 128:
                        expected.append(palette_index)
                    else:
                        expected.extend(((palette_index & 127) | 128, palette_index >> 7))
                self.assertGreater(len(expected), 145)
                self.assertEqual(data[-len(expected):], expected)
                self.assertEqual(len(data), row_start + len(expected))
                restored = read_sponge_schem(destination, name="renamed")
                self.assertEqual(restored.name, "renamed")
                self.assertEqual(restored.blocks, building.blocks)
                self.assertEqual(restored.bounds(), building.bounds())
                self.assertEqual(restored.data_version, building.data_version)
                self.assertEqual(restored.minecraft_version, building.minecraft_version)

    def test_sponge_foreign_palette_and_malformed_varint(self):
        destination = self.directory / "third-party.schem"
        blocks = NbtCompound({
            "Palette": NbtCompound({"stone": NbtInt(128), "minecraft:air": NbtInt(0)}),
            "Data": NbtByteArray(b"\x80\x01\x00"),
        })
        schematic = NbtCompound({
            "Version": NbtInt(3),
            "Width": NbtShort(2), "Height": NbtShort(1), "Length": NbtShort(1),
            "Offset": NbtIntArray([10, -20, 30]),
            "Blocks": blocks,
        })
        root = NbtCompound({"Schematic": schematic})
        write_nbt(root, destination, compression="zlib")
        restored = read_sponge_schem(destination)
        self.assertEqual(restored.blocks[(10, -20, 30)].state.block_id, "minecraft:stone")
        self.assertEqual(restored.blocks[(11, -20, 30)].state.block_id, "minecraft:air")

        for data, message in (
            (b"\x00\x80", "Truncated Sponge"),
            (b"\x80\x80\x80\x80\x10", "32-bit"),
            (b"\x00\x01", "Unknown Sponge palette index"),
            (b"\x00\x00\x00", "more than"),
        ):
            with self.subTest(data=data):
                blocks["Data"] = NbtByteArray(data)
                write_nbt(root, destination)
                with self.assertRaisesRegex(ValueError, message):
                    read_sponge_schem(destination)

    def test_sponge_dimension_short_is_unsigned(self):
        building = Building("Long thin schematic")
        building.place((0, 0, 0), "minecraft:stone")
        building.place((32768, 0, 0), "minecraft:dirt")
        destination = self.directory / "long.schem"
        write_sponge_schem(building, destination)
        _, root = read_nbt(destination)
        self.assertEqual(root["Width"], struct.unpack(">h", bytes.fromhex("80 01"))[0])
        self.assertEqual(read_sponge_schem(destination).blocks, building.blocks)

    def test_registry_validation(self):
        building = self._shifted_building()
        building.place((-10, -2, -6), "quark:blue_shingles")
        self.assertEqual(validate_building_registry_ids(building), [])
        self.assertEqual(
            validate_building_registry_ids(building, {"minecraft:chest"}),
            ["Block ID absent from registry: quark:blue_shingles"],
        )
        state = building.blocks[(-12, -3, -8)].state
        object.__setattr__(state, "block_id", "Bad ID")
        self.assertEqual(validate_building_registry_ids(building), ["Invalid Minecraft resource ID: 'Bad ID'"])

    def test_workspace_projects(self):
        count = 0
        try:
            projects = sorted((ROOT / "projects").iterdir())
        except PermissionError:
            self.skipTest("Workspace projects directory is locked")
        for project in projects:
            try:
                if not project.is_dir():
                    continue
                building = Building.read(project / "building.json")
            except (FileNotFoundError, PermissionError):
                continue
            self._check_round_trips(building)
            count += 1
        self.assertGreater(count, 0, "No readable workspace building.json fixtures")

    def test_m11_manor_round_trip(self):
        building = Building.read(ROOT / "tests" / "fixtures" / "m11_manor" / "manor_blueprint.json")
        self.assertEqual(len(building.blocks), 5973)
        self._check_round_trips(building)


if __name__ == "__main__":
    unittest.main()
