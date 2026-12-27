import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.construction.blueprint_import import (
    compile_imported_survival_plan,
    load_any_blueprint,
    normalize_blueprint_coordinates,
    remap_unregistered_blocks,
)
from src.construction.plan import read_action_contracts
from src.core.building import BlockState, Building
from src.core.contracts import BuildPhase
from src.exporters import (
    SpongeSchemExporter,
    StructureNbtExporter,
    validate_building_registry_ids,
    write_sponge_schem,
)
from src.exporters.nbt_codec import read_nbt, write_nbt
from tests.test_buildability_auditor import _build_clean_two_story_cottage


PROJECTS = Path(__file__).resolve().parents[1] / "projects"
FORMATS = (
    ("structure.nbt", StructureNbtExporter()),
    ("sponge-v2.schem", SpongeSchemExporter(version=2)),
    ("sponge-v3.schem", SpongeSchemExporter(version=3)),
)


class BlueprintImportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def test_multistory_binary_roundtrips_compile_all_four_phases(self):
        cottage = _build_clean_two_story_cottage()
        cottage.place(
            (7, 1, 6), "minecraft:chest", facing="west", type="single", waterlogged="false",
            block_entity={"id": "minecraft:chest", "Items": [{"id": "minecraft:apple", "Count": 1, "Slot": 0}]},
        )
        cottage.place((6, 1, 6), "minecraft:barrel", facing="up", block_entity={})
        for y, half in ((1, "lower"), (2, "upper")):
            cottage.place(
                (5, y, 0), "minecraft:spruce_door", facing="north", half=half,
                hinge="right", open="false", powered="false",
            )
        shifted = Building(cottage.name, {
            (x - 12, y - 5, z - 9): block for (x, y, z), block in cottage.blocks.items()
        })
        expected_states = {(x - 4, y, z - 4): block.state for (x, y, z), block in cottage.blocks.items()}
        for filename, exporter in FORMATS:
            with self.subTest(format=filename):
                source = self.directory / filename
                exporter.write(shifted, source)
                imported = load_any_blueprint(source, name="Named blueprint")
                self.assertEqual(imported.name, "Named blueprint")
                self.assertEqual(imported.blocks, shifted.blocks)

                out_dir = self.directory / source.stem
                bundle = compile_imported_survival_plan(
                    str(source), building_id="two_story_cottage", origin=(100, 70, -25), rotation=90, out_dir=out_dir,
                )
                self.assertEqual(bundle.applied_offset, (8, 5, 5))
                self.assertEqual(bundle.building.bounds(), ((-5, 0, -5), (5, 12, 5)))
                self.assertEqual({pos: block.state for pos, block in bundle.building.blocks.items()}, expected_states)
                self.assertTrue(all(block.block_entity is None for block in bundle.building.blocks.values()))
                self.assertEqual(bundle.plan["building_id"], "two_story_cottage")
                self.assertEqual(bundle.plan["building_version"], 1)
                self.assertEqual(bundle.plan["origin"], [100, 70, -25])
                self.assertEqual(bundle.plan["rotation"], 90)
                self.assertEqual(bundle.plan["schema_version"], 2)
                self.assertRegex(bundle.plan["model_sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(all("block_entity" not in action for action in bundle.plan["actions"]))
                contracts = read_action_contracts(bundle.plan)
                self.assertEqual(contracts.keys(), bundle.building.blocks.keys())
                self.assertEqual({contract.phase for contract in contracts.values()}, set(BuildPhase))
                self.assertTrue(contracts[(2, 2, 2)].defer_on_shortage)
                self.assertEqual(bundle.audit_report.flat_ground_y, -1)
                self.assertTrue(bundle.audit_report.passed, bundle.audit_report.to_markdown())

                self.assertEqual(
                    {entry.name for entry in out_dir.iterdir()},
                    {"building.json", "construction-plan.json", "import-manifest.json", "audit.md"},
                )
                self.assertEqual(Building.read(out_dir / "building.json"), bundle.building)
                saved_plan = json.loads((out_dir / "construction-plan.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_plan, bundle.plan)
                manifest = json.loads((out_dir / "import-manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["applied_offset"], list(bundle.applied_offset))
                self.assertEqual(manifest["substitutions"], {})
                self.assertEqual(manifest["model_sha256"], saved_plan["model_sha256"])
                self.assertTrue(manifest["audit_passed"])
                self.assertIn("**Overall Verdict**: **PASS**", (out_dir / "audit.md").read_text(encoding="utf-8"))

    def test_material_fallback_preserves_only_compatible_properties(self):
        states = (
            "biomeswevegone:fir_stairs[facing=east,half=top,shape=inner_left,waterlogged=false,lit=true]",
            "create:framed_glass_pane[east=true,waterlogged=false]",
            "mod:ancient_lantern[lit=true]",
            "mod:slate_slab[type=top]",
            "mod:pine_door[facing=south,half=lower,hinge=right,open=false]",
            "mod:pine_door[facing=south,half=upper,hinge=right,open=false]",
            "mod:ancient_lantern[hanging=true,waterlogged=false,lit=true]",
        )
        expected = (
            "minecraft:spruce_stairs[facing=east,half=top,shape=inner_left,waterlogged=false]",
            "minecraft:glass_pane[east=true,waterlogged=false]",
            "minecraft:lantern",
            "minecraft:stone_brick_slab[type=top]",
            "minecraft:spruce_door[facing=south,half=lower,hinge=right,open=false]",
            "minecraft:spruce_door[facing=south,half=upper,hinge=right,open=false]",
            "minecraft:lantern[hanging=true,waterlogged=false]",
        )
        positions = [(x, 0, 0) for x in range(5)] + [(4, 1, 0), (3, 1, 0)]
        building = Building("Unknown materials")
        for position, key in zip(positions, states):
            state = BlockState.parse(key)
            building.place(position, state.block_id, **dict(state.properties))
        source = self.directory / "materials.schem"
        write_sponge_schem(building, source, version=3)
        allowed_ids = {BlockState.parse(key).block_id for key in expected}
        out_dir = self.directory / "remapped"
        bundle = compile_imported_survival_plan(source, allowed_ids=allowed_ids, out_dir=out_dir)
        self.assertEqual(bundle.applied_offset, (-2, 0, 0))
        self.assertEqual(validate_building_registry_ids(bundle.building, allowed_ids), [])
        self.assertEqual(len(bundle.substitutions), 5)
        for (x, y, z), original, replacement in zip(positions, states, expected):
            state = BlockState.parse(replacement)
            self.assertEqual(bundle.building.blocks[x - 2, y, z].state, state)
            self.assertEqual(bundle.substitutions[BlockState.parse(original).block_id], state.block_id)
        manifest = json.loads((out_dir / "import-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["substitutions"], bundle.substitutions)

    def test_default_fallback_covers_other_architectural_families(self):
        samples = {
            "mod:maple_stairs[facing=up,half=bottom]": "minecraft:oak_stairs[half=bottom]",
            "mod:redwood_slab[axis=z,type=double]": "minecraft:dark_oak_slab[type=double]",
            "mod:slate_stairs[facing=north]": "minecraft:deepslate_tile_stairs[facing=north]",
            "mod:pine_trapdoor[half=top,open=true,powered=false]": "minecraft:spruce_trapdoor[half=top,open=true,powered=false]",
            "mod:fir_fence[north=true,waterlogged=false]": "minecraft:spruce_fence[north=true,waterlogged=false]",
            "mod:fir_fence_gate[in_wall=true,facing=east]": "minecraft:spruce_fence_gate[in_wall=true,facing=east]",
            "mod:granite_wall[east=tall,up=true]": "minecraft:stone_brick_wall[east=tall,up=true]",
            "mod:fir_beam[axis=x]": "minecraft:stripped_spruce_log[axis=x]",
            "mod:fir_pillar[axis=z]": "minecraft:stripped_spruce_log[axis=z]",
            "mod:fir_post[axis=y]": "minecraft:stripped_spruce_log[axis=y]",
            "mod:fir_wood[axis=x]": "minecraft:stripped_spruce_log[axis=x]",
            "mod:fir_log[axis=z]": "minecraft:stripped_spruce_log[axis=z]",
            "mod:opal_glass[lit=true]": "minecraft:glass",
            "mod:fir_bookshelf[facing=north]": "minecraft:bookshelf",
            "mod:desk_lamp[hanging=true,lit=true]": "minecraft:lantern[hanging=true]",
            "mod:fir_planks[axis=x]": "minecraft:spruce_planks",
            "mod:strange_block[facing=south]": "minecraft:stone_bricks",
            "minecraft:chest[facing=north]": "minecraft:chest[facing=north]",
        }
        building = Building("Families")
        for x, key in enumerate(samples):
            state = BlockState.parse(key)
            building.place((x, 0, 0), state.block_id, **dict(state.properties))
        remapped, substitutions = remap_unregistered_blocks(building)
        self.assertEqual(len(substitutions), len(samples) - 1)
        for x, (original, expected) in enumerate(samples.items()):
            self.assertEqual(building.blocks[x, 0, 0].state, BlockState.parse(original))
            self.assertEqual(remapped.blocks[x, 0, 0].state, BlockState.parse(expected))

    def test_custom_mapping_overrides_registered_source_and_checks_target(self):
        building = Building("Custom mapping")
        building.place((0, 0, 0), "minecraft:spruce_stairs", facing="west", half="top")
        building.place((1, 0, 0), "mod:pine_stairs", facing="east")
        allowed = {"minecraft:spruce_stairs", "minecraft:oak_stairs"}
        mapping = {"minecraft:spruce_stairs": "minecraft:oak_stairs"}
        remapped, substitutions = remap_unregistered_blocks(building, allowed_ids=allowed, custom_mapping=mapping)
        self.assertEqual(substitutions, {**mapping, "mod:pine_stairs": "minecraft:spruce_stairs"})
        self.assertEqual(remapped.blocks[0, 0, 0].state.key, "minecraft:oak_stairs[facing=west,half=top]")
        self.assertEqual(remapped.blocks[1, 0, 0].state.key, "minecraft:spruce_stairs[facing=east]")
        self.assertEqual(validate_building_registry_ids(remapped, allowed), [])
        with self.assertRaisesRegex(ValueError, "Custom replacement .* absent from the registry"):
            remap_unregistered_blocks(building, allowed_ids={"minecraft:spruce_stairs"}, custom_mapping=mapping)
        with self.assertRaisesRegex(ValueError, "No compatible registry fallback for mod:pine_stairs"):
            remap_unregistered_blocks(
                building, allowed_ids={"minecraft:stone_bricks"},
                custom_mapping={"minecraft:spruce_stairs": "minecraft:stone_bricks"},
            )

    def test_normalization_flags_and_metadata(self):
        building = Building("Offset test", minecraft_version="example", data_version=9)
        building.place((2, -7, -4), "minecraft:chest", block_entity={"Items": []})
        building.place((5, -5, -1), "minecraft:stone")
        normalized, offset = normalize_blueprint_coordinates(
            building, ground_align=False, strip_block_entities=False,
        )
        self.assertEqual(offset, (-3, 0, 3))
        self.assertEqual(normalized.bounds(), ((-1, -7, -1), (2, -5, 2)))
        self.assertEqual(normalized.blocks[-1, -7, -1].block_entity, {"Items": []})
        self.assertEqual((normalized.name, normalized.minecraft_version, normalized.data_version), ("Offset test", "example", 9))
        grounded, offset = normalize_blueprint_coordinates(building, center_xz=False)
        self.assertEqual(offset, (0, 7, 0))
        self.assertIsNone(grounded.blocks[2, 0, -4].block_entity)
        self.assertEqual(building.blocks[2, -7, -4].block_entity, {"Items": []})

    def test_content_detection_without_a_known_extension(self):
        building = Building("Content detection")
        building.place((-1, -2, -3), "minecraft:stone")
        json_path = self.directory / "blueprint-json"
        building.write(json_path)
        self.assertEqual(load_any_blueprint(json_path, name="Renamed"), Building("Renamed", building.blocks))
        for filename, exporter in FORMATS:
            with self.subTest(format=filename):
                source = self.directory / (filename + ".download")
                exporter.write(building, source)
                self.assertEqual(load_any_blueprint(source), building)
        invalid = self.directory / "unknown"
        invalid.write_text("unsupported", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unrecognized blueprint format"):
            load_any_blueprint(invalid)

    def test_foreign_schematic_air_padding_is_not_a_survival_target(self):
        building = Building("Air padding")
        building.place((-2, -5, -2), "minecraft:air")
        building.place((0, -3, 0), "minecraft:stone")
        path = self.directory / "padded.schem"
        write_sponge_schem(building, path)
        name, root = read_nbt(path)
        del root["Metadata"]["mcaibuilder_explicit_air"]
        write_nbt(root, path, name=name)
        self.assertEqual(len(load_any_blueprint(path).blocks), 27)
        bundle = compile_imported_survival_plan(path, allowed_ids={"minecraft:stone"})
        self.assertEqual(bundle.applied_offset, (0, 3, 0))
        self.assertEqual(list(bundle.building.blocks), [(0, 0, 0)])
        self.assertEqual(len(bundle.plan["actions"]), 1)
        self.assertEqual(bundle.substitutions, {})

    def _check_project_round_trip(self, source):
        original = Building.read(source)
        json_bundle = compile_imported_survival_plan(source)
        self.assertEqual(json_bundle.plan["building_id"], source.parent.name)
        self.assertEqual(len(json_bundle.plan["actions"]), len(original.blocks))
        dx, dy, dz = json_bundle.applied_offset
        self.assertEqual(
            {(x + dx, y + dy, z + dz): block.state for (x, y, z), block in original.blocks.items()},
            {pos: block.state for pos, block in json_bundle.building.blocks.items()},
        )
        self.assertEqual(json_bundle.building.bounds()[0][1], 0)
        contracts = read_action_contracts(json_bundle.plan)
        for filename, exporter in FORMATS:
            with self.subTest(format=filename):
                path = self.directory / filename
                exporter.write(original, path)
                result = compile_imported_survival_plan(path)
                self.assertEqual(result.building, json_bundle.building)
                self.assertEqual(result.applied_offset, json_bundle.applied_offset)
                self.assertEqual(result.plan["model_sha256"], json_bundle.plan["model_sha256"])
                self.assertEqual(read_action_contracts(result.plan), contracts)
                self.assertEqual(result.audit_report.passed, json_bundle.audit_report.passed)
                self.assertEqual(result.audit_report.defect_counts_by_code, json_bundle.audit_report.defect_counts_by_code)
                self.assertEqual(result.audit_report.total_blocks, len(original.blocks))

    def test_medieval_house_round_trip(self):
        self._check_project_round_trip(PROJECTS / "medieval_house" / "building.json")

    def test_cliffside_lantern_archive_round_trip_when_available(self):
        source = PROJECTS / "cliffside_lantern_archive" / "building.json"
        try:
            with source.open("rb"):
                pass
        except (FileNotFoundError, PermissionError):
            self.skipTest("Cliffside Lantern Archive blueprint is unavailable")
        self._check_project_round_trip(source)


if __name__ == "__main__":
    unittest.main()
