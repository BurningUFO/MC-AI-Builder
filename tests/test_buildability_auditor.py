"""Offline unit tests for the Unified Buildability, Circulation & Survival Logistics Auditor."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.buildability_audit import (
    BuildabilityReport,
    CirculationSummary,
    EmbodimentSummary,
    LogisticsSummary,
    audit_building,
    audit_project,
    write_audit_report,
)
from src.core.building import Building


ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = ROOT / "projects"


def _build_clean_two_story_cottage(
    name: str = "Clean Two-Story Cottage",
    *,
    include_stairs: bool = True,
    include_furnishing: bool = True,
) -> Building:
    """Construct a valid 2-story cottage with closed spruce door, interior stairs, and gable roof."""
    b = Building(name)

    # 1. Ground floor slab at y=0 (9x9 footprint: x=0..8, z=0..8)
    for x in range(9):
        for z in range(9):
            b.place((x, 0, z), "minecraft:stone_bricks")

    # Exterior entry stair at (4, 0, -1) bridging synthetic ground y=-1 -> floor y=0
    b.place(
        (4, 0, -1),
        "minecraft:stone_brick_stairs",
        facing="south",
        half="bottom",
        shape="straight",
    )

    # 2. Perimeter walls y=1..7 with corner logs and door opening at (4, 1..2, 0)
    for y in range(1, 8):
        for x in range(9):
            for z in range(9):
                if x not in (0, 8) and z not in (0, 8):
                    continue
                if x == 4 and z == 0 and y in (1, 2):
                    continue
                if x in (0, 8) and z in (0, 8):
                    b.place((x, y, z), "minecraft:spruce_log", axis="y")
                else:
                    b.place((x, y, z), "minecraft:spruce_planks")

    # Closed 2-high spruce door on solid threshold (4, 0, 0)
    b.place(
        (4, 1, 0),
        "minecraft:spruce_door",
        facing="north",
        half="lower",
        hinge="left",
        open="false",
        powered="false",
    )
    b.place(
        (4, 2, 0),
        "minecraft:spruce_door",
        facing="north",
        half="upper",
        hinge="left",
        open="false",
        powered="false",
    )

    # 3. Second-floor deck at y=4 (interior x=1..7, z=1..7)
    stairwell_cutout = {(1, 4, z) for z in range(2, 6)} if include_stairs else set()
    for x in range(1, 8):
        for z in range(1, 8):
            if (x, 4, z) in stairwell_cutout:
                continue
            b.place((x, 4, z), "minecraft:oak_planks")

    # Aligned interior stairs ascending from 1st floor (1, 0, 1) to 2nd floor (1, 4, 6)
    if include_stairs:
        for step in range(4):
            b.place(
                (1, 1 + step, 2 + step),
                "minecraft:oak_stairs",
                facing="south",
                half="bottom",
                shape="straight",
            )

    # 4. Pitched gable roof starting at eave y=7 (face-adjacent to walls at x=0,8, y=7) along X with overhang z=-1..9
    for step in range(5):
        ry = 7 + step
        wx = -1 + step
        ex = 9 - step
        for z in range(-1, 10):
            # Face-adjacent backing plank beneath upper courses so every roof course connects solidly
            if step >= 1:
                b.place((wx, ry - 1, z), "minecraft:spruce_planks")
                b.place((ex, ry - 1, z), "minecraft:spruce_planks")
            b.place(
                (wx, ry, z),
                "minecraft:spruce_stairs",
                facing="east",
                half="bottom",
                shape="straight",
            )
            b.place(
                (ex, ry, z),
                "minecraft:spruce_stairs",
                facing="west",
                half="bottom",
                shape="straight",
            )
        # Gable end infill beneath roof slopes (z=0 and z=8)
        if step >= 1:
            for gx in range(wx + 1, ex):
                b.place((gx, ry - 1, 0), "minecraft:spruce_planks")
                b.place((gx, ry - 1, 8), "minecraft:spruce_planks")

    # Ridge beam & cap at x=4, y=11..12 with gable apex infill
    for z in range(-1, 10):
        b.place((4, 11, z), "minecraft:spruce_planks")
        b.place((4, 12, z), "minecraft:spruce_slab", type="bottom")

    # Optional interior furnishing (sneak-placement candidate: lantern atop crafting_table)
    if include_furnishing:
        b.place((6, 1, 6), "minecraft:crafting_table")
        b.place((6, 2, 6), "minecraft:lantern")
        b.place((7, 1, 6), "minecraft:barrel", facing="up")
        b.place((7, 2, 6), "minecraft:flower_pot")

    return b


class BuildabilityAuditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ["MC_AI_BUILDER_RENDER_MODE"] = "skip"

    def test_clean_two_story_cottage_passes_with_full_reachability_and_accurate_bom(self) -> None:
        cottage = _build_clean_two_story_cottage()
        report = audit_building(cottage)

        self.assertIsInstance(report, BuildabilityReport)
        self.assertIsInstance(report.circulation, CirculationSummary)
        self.assertIsInstance(report.logistics, LogisticsSummary)
        self.assertIsInstance(report.embodiment, EmbodimentSummary)

        # Overall verdict & Module A
        self.assertTrue(report.spatial_lint_passed, f"Unexpected spatial defects: {report.top_actionable_defects}")
        self.assertEqual(report.spatial_error_count, 0)
        self.assertEqual(report.flat_ground_y, -1)
        self.assertTrue(report.passed)

        # Module B: closed door traversed, 100% reachability, 2 distinct floor bands traced
        circ = report.circulation
        self.assertEqual(circ.reachability_ratio, 1.0)
        self.assertEqual(circ.unreachable_building_stances, 0)
        self.assertEqual(circ.connected_components, 1)
        self.assertIn((4, 0, 0), circ.doorway_thresholds)
        self.assertEqual(circ.floor_band_ys, [0, 4])

        band_by_y = {band["y"]: band for band in circ.floor_elevation_bands}
        self.assertTrue(band_by_y[0]["reachable"])
        self.assertTrue(band_by_y[4]["reachable"])
        self.assertIsNotNone(band_by_y[0]["trace"])
        self.assertIsNotNone(band_by_y[4]["trace"])
        # 2nd-floor trace must start at exterior ground (y=-1), pass through door threshold (4, 0, 0), and reach y=4
        second_floor_trace = band_by_y[4]["trace"]
        self.assertEqual(second_floor_trace[0][1], -1)
        self.assertEqual(second_floor_trace[-1][1], 4)
        self.assertIn([4, 0, 0], second_floor_trace)
        self.assertGreater(band_by_y[4]["shortest_path_length"], band_by_y[0]["shortest_path_length"])

        # Module C: paired door upper half NOT double-counted in BOM
        log = report.logistics
        self.assertEqual(log.bom_by_item.get("minecraft:spruce_door"), 1)
        self.assertEqual(log.total_item_units, len(cottage.blocks) - 1)
        self.assertFalse(log.requires_backpack_windowing)
        expected_stacks = sum(math.ceil(units / 64) for units in log.bom_by_item.values())
        self.assertEqual(log.total_stacks, expected_stacks)
        self.assertEqual(log.supply_chest_count, math.ceil(expected_stacks / 16))
        self.assertIn("minecraft", log.bom_by_namespace)

        # Embodiment: high-altitude gable roof placements, directional blocks, and 3 sneak placements
        # (lantern atop crafting_table, flower_pot atop barrel, and wall lintel atop upper door half)
        emb = report.embodiment
        self.assertGreater(emb.high_altitude_placements, 0)
        self.assertGreater(emb.estimated_scaffold_blocks, 0)
        self.assertGreater(emb.directional_blocks, 0)
        self.assertEqual(emb.sneak_placement_candidates, 3)
        self.assertIn((6, 2, 6), emb.sneak_placement_sample_coords)
        self.assertIn((7, 2, 6), emb.sneak_placement_sample_coords)
        self.assertIn((4, 3, 0), emb.sneak_placement_sample_coords)

    def test_defect_isolated_second_floor_missing_stairs(self) -> None:
        cottage = _build_clean_two_story_cottage(name="Isolated Upper Floor", include_stairs=False)
        report = audit_building(cottage)

        self.assertFalse(report.passed)
        self.assertFalse(report.spatial_lint_passed)
        self.assertIn("isolated_floor", report.defect_counts_by_code)

        circ = report.circulation
        self.assertLess(circ.reachability_ratio, 1.0)
        self.assertGreaterEqual(circ.connected_components, 2)
        self.assertGreater(len(circ.unreachable_islands), 0)

        band_by_y = {band["y"]: band for band in circ.floor_elevation_bands}
        self.assertTrue(band_by_y[0]["reachable"])
        self.assertFalse(band_by_y[4]["reachable"])
        self.assertIsNone(band_by_y[4]["shortest_path_length"])
        self.assertIsNone(band_by_y[4]["trace"])

    def test_defect_floating_gravity_sand_and_gravel(self) -> None:
        cottage = _build_clean_two_story_cottage(name="Floating Gravity")
        cottage.place((3, 3, 3), "minecraft:sand")
        cottage.place((5, 3, 3), "minecraft:gravel")

        report = audit_building(cottage)
        self.assertFalse(report.passed)
        self.assertFalse(report.spatial_lint_passed)
        self.assertEqual(report.defect_counts_by_code.get("floating_gravity_block"), 2)

    def test_defect_excessive_unsupported_cantilever(self) -> None:
        cottage = _build_clean_two_story_cottage(name="Excessive Cantilever")
        # Extend an unsupported 6-block horizontal beam east from wall x=8 at y=3 (span=6 > 4)
        for dx in range(1, 7):
            cottage.place((8 + dx, 3, 4), "minecraft:stone_bricks")

        report = audit_building(cottage)
        self.assertFalse(report.passed)
        self.assertFalse(report.spatial_lint_passed)
        self.assertIn("excessive_cantilever", report.defect_counts_by_code)

    def test_defect_blocked_doorway(self) -> None:
        cottage = _build_clean_two_story_cottage(name="Blocked Doorway")
        # Block the inside of the closed spruce door at (4, 1, 1)
        cottage.place((4, 1, 1), "minecraft:cobblestone")

        report = audit_building(cottage)
        self.assertFalse(report.passed)
        self.assertFalse(report.spatial_lint_passed)
        self.assertIn("obstructed_doorway", report.defect_counts_by_code)
        self.assertLess(report.circulation.reachability_ratio, 1.0)

    def test_thirty_material_palette_flags_backpack_windowing_and_multi_chest(self) -> None:
        b = Building("Thirty Material Palette")
        palette = [
            "minecraft:stone_bricks",
            "minecraft:oak_planks",
            "minecraft:spruce_planks",
            "minecraft:birch_planks",
            "minecraft:dark_oak_planks",
            "minecraft:bricks",
            "minecraft:polished_andesite",
            "minecraft:polished_diorite",
            "minecraft:polished_granite",
            "minecraft:deepslate_bricks",
            "quark:blue_shingles",
            "quark:red_shingles",
            "quark:green_shingles",
            "quark:cobblestone_bricks",
            "quark:limestone_bricks",
            "handcrafted:oak_board",
            "handcrafted:spruce_board",
            "handcrafted:birch_board",
            "handcrafted:dark_oak_board",
            "handcrafted:acacia_board",
            "chipped:stacked_spruce_planks",
            "chipped:stacked_oak_planks",
            "chipped:mossy_stone_bricks",
            "chipped:carved_stone_bricks",
            "chipped:smooth_stone_bricks",
            "twigs:polished_tuff_bricks",
            "twigs:cobblestone_bricks",
            "twigs:mossy_bricks",
            "supplementaries:timber_frame",
            "decorative_blocks:rocky_dirt",
        ]
        self.assertEqual(len(palette), 30)
        # Place 1 block of each of the 30 distinct materials in a flat walkable 6x5 pad at y=0
        for idx, block_id in enumerate(palette):
            b.place((idx % 6, 0, idx // 6), block_id)

        report = audit_building(b, flat_ground_y=0, chest_slots=16, stack_size=64)
        log = report.logistics

        self.assertEqual(log.distinct_items, 30)
        self.assertEqual(log.total_item_units, 30)
        self.assertEqual(log.total_stacks, 30)
        self.assertEqual(log.supply_chest_count, 2)  # ceil(30 / 16) == 2
        self.assertTrue(log.requires_backpack_windowing)
        self.assertEqual(
            set(log.bom_by_namespace),
            {"minecraft", "quark", "handcrafted", "chipped", "twigs", "supplementaries", "decorative_blocks"},
        )
        self.assertEqual(log.namespace_totals["minecraft"], 10)
        self.assertEqual(log.namespace_totals["quark"], 5)
        self.assertEqual(log.namespace_totals["handcrafted"], 5)
        self.assertEqual(log.namespace_totals["chipped"], 5)
        self.assertEqual(log.namespace_totals["twigs"], 3)
        self.assertEqual(log.namespace_totals["supplementaries"], 1)
        self.assertEqual(log.namespace_totals["decorative_blocks"], 1)

    def test_fence_gate_passability_and_double_slab_bom(self) -> None:
        b = Building("Fence Gate Courtyard")
        # 5x5 stone floor at y=0 flush with ground_y=0
        for x in range(5):
            for z in range(5):
                b.place((x, 0, z), "minecraft:stone_bricks")
        # Perimeter fence enclosure at y=1 with a closed fence gate at (2, 1, 0)
        for x in range(5):
            for z in range(5):
                if x not in (0, 4) and z not in (0, 4):
                    continue
                if (x, z) == (2, 0):
                    b.place((2, 1, 0), "minecraft:oak_fence_gate", facing="north", open="false")
                else:
                    b.place((x, 1, z), "minecraft:oak_fence")
        # Double slab consumes 2 slab items
        b.place((2, 0, 2), "minecraft:oak_slab", type="double")

        report = audit_building(b, flat_ground_y=0)
        # Module B treats fence gates as passable pedestrian cells (matching in-game walkThroughDoors)
        self.assertEqual(report.circulation.reachability_ratio, 1.0)
        self.assertEqual(report.circulation.connected_components, 1)
        self.assertIn((2, 0, 0), report.circulation.fence_gate_thresholds)
        self.assertEqual(report.logistics.bom_by_item.get("minecraft:oak_slab"), 2)

    def test_empty_building_and_validation_guards(self) -> None:
        empty = Building("Empty")
        report = audit_building(empty)
        self.assertTrue(report.passed)
        self.assertEqual(report.total_blocks, 0)
        self.assertEqual(report.circulation.reachability_ratio, 1.0)
        self.assertEqual(report.logistics.supply_chest_count, 0)
        self.assertIsNone(report.to_dict()["bounds"])
        self.assertIn("Buildability Audit: Empty", report.to_markdown())

        with self.assertRaises(ValueError):
            audit_building(empty, chest_slots=0)
        with self.assertRaises(ValueError):
            audit_building(empty, stack_size=0)

    def test_audit_real_workspace_projects_and_serialization_roundtrip(self) -> None:
        target_projects = ("medieval_house", "enchanting_library", "lakeside_manor")
        audited: dict[str, BuildabilityReport] = {}

        for proj_name in target_projects:
            proj_dir = PROJECTS_DIR / proj_name
            try:
                if not proj_dir.exists() or not (proj_dir / "building.json").exists():
                    continue
                report = audit_project(proj_dir)
            except PermissionError:
                # Skip OS-locked directories cleanly (e.g. concurrent live runs)
                continue
            audited[proj_name] = report

        self.assertGreaterEqual(
            len(audited),
            1,
            "Expected at least one readable real workspace project under projects/",
        )

        with TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for proj_name, report in audited.items():
                self.assertGreater(report.total_blocks, 0)
                self.assertGreater(report.logistics.total_item_units, 0)
                self.assertGreater(report.logistics.distinct_items, 0)
                self.assertGreaterEqual(report.circulation.reachability_ratio, 0.0)
                self.assertLessEqual(report.circulation.reachability_ratio, 1.0)

                json_path = tmp_dir / f"{proj_name}_audit.json"
                md_path = tmp_dir / f"{proj_name}_audit.md"
                write_audit_report(report, json_path, md_path)

                self.assertTrue(json_path.exists())
                self.assertTrue(md_path.exists())

                loaded = json.loads(json_path.read_text(encoding="utf-8"))
                self.assertEqual(loaded, report.to_dict())
                self.assertEqual(loaded["building_name"], report.building_name)
                self.assertIn("spatial_lint", loaded)
                self.assertIn("circulation", loaded)
                self.assertIn("logistics", loaded)
                self.assertIn("embodiment", loaded)

                md_text = md_path.read_text(encoding="utf-8")
                self.assertEqual(md_text, report.to_markdown())
                self.assertIn("## Module A", md_text)
                self.assertIn("## Module B", md_text)
                self.assertIn("## Module C", md_text)


if __name__ == "__main__":
    unittest.main()
