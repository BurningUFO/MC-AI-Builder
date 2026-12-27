"""Permanent Sim-to-Real offline regression suite covering Java simulator and Python counterparts."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from src.architect.design import VoxelDesign
from src.architect.spatial_linter import SpatialLinter
from src.architect.surgical import apply_edit, replace_blocks
from src.architect.terrain_design import compile_sections
from src.construction.plan import make_plan
from src.core.building import Building
from tools.java_offline_test import (
    CACHE,
    ROOT,
    TEST_CLASSES,
    ensure_main_classes,
    find_java_home,
    offline_classpath_jars,
)

FIXTURES = ROOT / "tests" / "fixtures" / "m11_manor"


class SimToRealRegressionTests(unittest.TestCase):
    def test_java_offline_sim_to_real_8_case_regression_suite_passes(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "tools" / "java_offline_test.py"),
                "--class-filter",
                "SimToRealRegressionTest",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        combined = f"{proc.stdout}\n{proc.stderr}"
        compiled_class = (
            TEST_CLASSES / "dev" / "mcaibuilder" / "bridge" / "sim" / "SimToRealRegressionTest.class"
        )
        self.assertTrue(compiled_class.is_file(), f"Offline javac did not compile SimToRealRegressionTest:\n{combined}")
        self.assertEqual(proc.returncode, 0, f"SimToRealRegressionTest failed:\n{combined}")
        match = re.search(r"OK \((\d+) tests\)", proc.stdout)
        self.assertIsNotNone(match, combined)
        self.assertGreaterEqual(int(match.group(1)), 15, combined)

    def test_spatial_linter_ignores_sloped_gable_shingle_courses_but_flags_unlinked_upper_floor(self):
        mod_blocks = {
            "quark:blue_shingles": {},
            "quark:blue_shingles_stairs": {
                "properties": {"facing": "north", "half": "bottom", "shape": "straight", "waterlogged": "false"}
            },
            "quark:blue_shingles_slab": {
                "properties": {"type": "bottom", "waterlogged": "false"}
            },
        }
        gable_house_modules = [
            # Walkable ground floor at y=0 and exterior entry at (0, 1..2, -4)
            {"mode": "fill", "from": [-4, 0, -4], "to": [4, 0, 4], "block": "minecraft:stone_bricks"},
            {"mode": "shell", "from": [-4, 1, -4], "to": [4, 5, 4], "block": "minecraft:spruce_planks"},
            {"mode": "erase", "from": [-3, 1, -3], "to": [3, 5, 3]},
            {"mode": "door", "from": [0, 1, -4], "to": [0, 2, -4], "block": "minecraft:spruce_door", "facing": "north"},
            # Sloped multi-course gable roof using quark:blue_shingles family (+ ridge dormer canopy above)
            {"mode": "roof", "style": "gable", "from": [-4, 6, -4], "to": [4, 6, 4],
             "block": "quark:blue_shingles", "overhang": 1, "hollow": True},
        ]
        gable_design = VoxelDesign.edit({"name": "Gable shingle house", "modules": gable_house_modules, "lighting": "none"})
        gable_building = gable_design.building(mod_blocks)

        # Even without passing module roof-box metadata, shingle courses must NOT trigger false isolated_floor.
        raw_report = SpatialLinter.lint(gable_building, landings=[[0, 1, -5], [0, 1, 0]])
        self.assertTrue(raw_report.ok, raw_report.format_feedback())
        self.assertNotIn("isolated_floor", raw_report.codes())

        module_report = gable_design.lint(mod_blocks, landings=[[0, 1, -5], [0, 1, 0]])
        self.assertTrue(module_report.ok, module_report.format_feedback())
        self.assertNotIn("isolated_floor", module_report.codes())

        # Now add an unlinked elevated loft/mezzanine at y=3 (16 standable cells, x=-2..1, z=-2..1) with open
        # perimeter (wall_ratio < 0.35), sheltered overhead at y=8 on 6 of 16 cells (6*3=18 >= 16 while 6*2=12 < 16),
        # and verify SpatialLinter STILL catches isolated_floor!
        open_loft = Building("Open loft under canopy")
        for x in range(-4, 5):
            for z in range(-4, 5):
                open_loft.place((x, 0, z), "minecraft:stone_bricks")
        for py in (1, 2):
            open_loft.place((-2, py, -2), "minecraft:spruce_planks")
        for py in range(1, 9):
            open_loft.place((-3, py, -2), "minecraft:spruce_planks")
        for lx in range(-2, 2):
            for lz in range(-2, 2):
                open_loft.place((lx, 3, lz), "minecraft:spruce_planks")
        for cx, cz in ((-2, -2), (-2, -1), (-2, 0), (-2, 1), (-1, -2), (-1, -1)):
            open_loft.place((cx, 8, cz), "minecraft:spruce_planks")

        loft_report = SpatialLinter.lint(open_loft, landings=[[0, 1, -5]])
        self.assertFalse(loft_report.ok)
        self.assertIn("isolated_floor", loft_report.codes())
        isolated = [d for d in loft_report.errors if d.code == "isolated_floor"]
        self.assertEqual(len(isolated), 1)
        self.assertEqual(isolated[0].position[1], 4)
        self.assertEqual(isolated[0].details["floor_cells"], 16)

    def test_surgical_revision_preserves_all_unbuilt_target_blocks_without_dropping_untouched_cells(self):
        blueprint = json.loads((FIXTURES / "manor_blueprint.json").read_text(encoding="utf-8"))
        tower_ctx = json.loads(
            (FIXTURES / "revision_repros" / "round_tower_revision_context.json").read_text(encoding="utf-8")
        )
        materials = blueprint["available_mod_blocks"]
        before_building, owners, _ = compile_sections(blueprint["name"], blueprint["sections"], materials)
        self.assertEqual(len(before_building.blocks), 5973)

        # Simulate mid-construction state at 1,116 placed blocks (4,857 unbuilt upper/roof/furnishing target blocks).
        all_positions = list(before_building.blocks.keys())
        built_positions = set(all_positions[:1116])
        unbuilt_positions = set(all_positions[1116:])
        self.assertEqual(len(built_positions) + len(unbuilt_positions), 5973)

        revised_building = Building.read(FIXTURES / "manor_blueprint.json")
        _, changed_positions = replace_blocks(
            revised_building,
            {
                "section": "round_tower",
                "match": "minecraft:light_blue_stained_glass",
                "block": "minecraft:blue_stained_glass",
            },
            owners=owners,
            available_mod_blocks=materials,
        )
        changed_set = set(changed_positions)
        expected_changed = {tuple(pt) for pt in tower_ctx["changed_cells"]}
        self.assertEqual(changed_set, expected_changed)
        self.assertEqual(len(changed_set), 24)

        # Every single coordinate (both built and unbuilt) must remain present with zero dropped cells.
        self.assertEqual(set(revised_building.blocks.keys()), set(before_building.blocks.keys()))
        self.assertTrue(unbuilt_positions - changed_set)
        for pos in unbuilt_positions - changed_set:
            self.assertEqual(
                revised_building.blocks[pos].state,
                before_building.blocks[pos].state,
                f"Unbuilt untouched target cell {pos} was altered or dropped",
            )
        for pos in built_positions - changed_set:
            self.assertEqual(revised_building.blocks[pos].state, before_building.blocks[pos].state)
        for pos in changed_set:
            self.assertEqual(revised_building.blocks[pos].state.block_id, "minecraft:blue_stained_glass")

        revised_plan = make_plan(
            revised_building,
            building_id=blueprint["building_id"],
            version=2,
            origin=tuple(blueprint["origin"]),
            rotation=blueprint["rotation"],
        )
        self.assertEqual(len(revised_plan["actions"]), 5973)
        self.assertEqual(revised_plan["model_sha256"], tower_ctx["candidate_model_sha256"])

        # Also verify localized wall apply_edit preserves untouched unbuilt roof, stair orientation, and furnishing cells.
        cabin_design = VoxelDesign.edit({
            "name": "Partial cabin",
            "lighting": "none",
            "modules": [
                {"mode": "fill", "from": [-3, 0, -3], "to": [3, 0, 3], "block": "minecraft:stone_bricks"},
                {"mode": "shell", "from": [-3, 1, -3], "to": [3, 4, 3], "block": "minecraft:spruce_planks"},
                {"mode": "erase", "from": [-2, 1, -2], "to": [2, 4, 2]},
                {"mode": "door", "from": [0, 1, -3], "to": [0, 2, -3], "block": "minecraft:spruce_door", "facing": "north"},
                {"mode": "fill", "from": [1, 1, 1], "to": [1, 1, 1], "block": "quark:dark_oak_bookshelf"},
                {"mode": "roof", "style": "gable", "from": [-3, 5, -3], "to": [3, 5, 3],
                 "block": "quark:blue_shingles", "overhang": 1},
            ],
        })
        cabin_before = cabin_design.building(materials)
        cabin_after = cabin_design.building(materials)
        spec = {"kind": "voxel", "parameters": asdict(cabin_design), "available_mod_blocks": materials}
        apply_edit(
            cabin_after,
            spec,
            {"surface": "wall", "material": "quark:limestone_bricks"},
            {"position": [0, 2, 3], "face": "south"},
        )
        self.assertEqual(set(cabin_after.blocks.keys()), set(cabin_before.blocks.keys()))
        # Untouched unbuilt roof courses, north paired door, and interior bookshelf remain completely intact.
        self.assertEqual(cabin_after.blocks[(1, 1, 1)].state, cabin_before.blocks[(1, 1, 1)].state)
        self.assertEqual(cabin_after.blocks[(0, 1, -3)].state, cabin_before.blocks[(0, 1, -3)].state)
        for pos, blk in cabin_before.blocks.items():
            if pos[1] >= 5:
                self.assertEqual(cabin_after.blocks[pos].state, blk.state)


if __name__ == "__main__":
    unittest.main()
