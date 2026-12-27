"""Unit tests for headless Java SimBatchCli and Python src.sim_runner bridge."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.core.building import Building
from src.exporters.sponge_schem import write_sponge_schem
from src.exporters.structure_nbt import write_structure_nbt
from src.sim_runner import SimRunReport, _parse_report, compute_required_inventory, simulate_building

ROOT = Path(__file__).resolve().parents[1]


def build_multistory_timber_house() -> Building:
    """Build a 2-story timber house with stairs, paired double doors, high gable roof, and sneak furniture."""
    b = Building("Multi-Story Timber House")

    # 1. Foundation slab & Story 1 floor deck at y=0 (x=0..8, z=0..6)
    for x in range(0, 9):
        for z in range(0, 7):
            is_edge = x in (0, 8) or z in (0, 6)
            b.place((x, 0, z), "minecraft:stone_bricks" if is_edge else "minecraft:spruce_planks")
    # Front entry step stairs leading up from ground (y=-1) onto threshold
    b.place((4, 0, -1), "minecraft:stone_brick_stairs", facing="south", half="bottom", shape="straight")
    b.place((5, 0, -1), "minecraft:stone_brick_stairs", facing="south", half="bottom", shape="straight")

    # 2. Story 1 & Story 2 walls (y=1..8) with timber corner posts
    for y in range(1, 9):
        for x in (0, 8):
            for z in (0, 6):
                b.place((x, y, z), "minecraft:stripped_spruce_log", axis="y")
        for x in range(1, 8):
            for z in (0, 6):
                # Paired double doors opening at north facade (z=0, x=4..5, y=1..2)
                if z == 0 and x in (4, 5) and y in (1, 2):
                    continue
                if y in (2, 6) and x in (2, 6):
                    b.place((x, y, z), "minecraft:glass")
                else:
                    b.place((x, y, z), "minecraft:spruce_planks")
        for z in range(1, 6):
            for x in (0, 8):
                if y in (2, 6) and z in (2, 4):
                    b.place((x, y, z), "minecraft:glass")
                else:
                    b.place((x, y, z), "minecraft:spruce_planks")

    # Paired double doors (left & right hinges) at north entry (x=4..5, y=1..2, z=0)
    b.place((4, 1, 0), "minecraft:spruce_door", facing="south", half="lower", hinge="right", open="false", powered="false")
    b.place((4, 2, 0), "minecraft:spruce_door", facing="south", half="upper", hinge="right", open="false", powered="false")
    b.place((5, 1, 0), "minecraft:spruce_door", facing="south", half="lower", hinge="left", open="false", powered="false")
    b.place((5, 2, 0), "minecraft:spruce_door", facing="south", half="upper", hinge="left", open="false", powered="false")

    # 3. Story 2 floor deck at y=4 leaving stairwell opening at x=2..5, z=5
    for x in range(1, 8):
        for z in range(1, 6):
            if z == 5 and 2 <= x <= 5:
                continue
            b.place((x, 4, z), "minecraft:spruce_planks")

    # Directional interior stairs ascending east along z=5 from Story 1 (y=1) to Story 2 (y=5)
    for step_idx, sx in enumerate((2, 3, 4, 5)):
        sy = 1 + step_idx
        for sup_y in range(1, sy):
            b.place((sx, sup_y, 5), "minecraft:spruce_planks")
        b.place((sx, sy, 5), "minecraft:spruce_stairs", facing="east", half="bottom", shape="straight")

    # 4. High gable roof (y=9..13) with gable end walls at z=0,6 -> requires temporary dirt scaffolds
    for z in (0, 6):
        for x in range(1, 8):
            peak_wall_y = 12 - abs(x - 4)
            for y in range(9, peak_wall_y + 1):
                b.place((x, y, z), "minecraft:spruce_planks")

    for z in range(0, 7):
        b.place((0, 9, z), "quark:blue_shingles_stairs", facing="east", half="bottom", shape="straight")
        b.place((8, 9, z), "quark:blue_shingles_stairs", facing="west", half="bottom", shape="straight")
        for offset in (1, 2, 3):
            course_y = 9 + offset  # y=10, 11, 12
            b.place((offset, course_y - 1, z), "quark:blue_shingles")
            b.place((offset, course_y, z), "quark:blue_shingles_stairs", facing="east", half="bottom", shape="straight")
            b.place((8 - offset, course_y - 1, z), "quark:blue_shingles")
            b.place((8 - offset, course_y, z), "quark:blue_shingles_stairs", facing="west", half="bottom", shape="straight")
        b.place((4, 12, z), "quark:blue_shingles")
        b.place((4, 13, z), "quark:blue_shingles")

    # 5. Furnishings: handcrafted tables + quark:spruce_bookshelf sneak-placed directly atop table + lighting
    b.place((2, 1, 2), "handcrafted:spruce_table", color="none", shape="single", waterlogged="false")
    b.place((3, 1, 2), "handcrafted:spruce_table", color="none", shape="single", waterlogged="false")
    b.place((2, 2, 2), "quark:spruce_bookshelf")
    b.place((6, 1, 2), "minecraft:lantern", hanging="false")
    b.place((2, 3, 1), "minecraft:wall_torch", facing="south")
    b.place((6, 5, 2), "minecraft:lantern", hanging="false")
    b.place((2, 5, 2), "handcrafted:spruce_table", color="none", shape="single", waterlogged="false")
    b.place((2, 6, 2), "quark:spruce_bookshelf")

    return b


class SimBatchRunnerTest(unittest.TestCase):
    def test_parse_report_handles_null_topped_out_under_not_applicable_shortage(self) -> None:
        raw = {
            "status": "COMPLETED",
            "passed": True,
            "targetBlocks": 20,
            "placedBlocks": 20,
            "clearedBlocks": 0,
            "supplyTrips": 1,
            "travelDistance": 18.5,
            "scaffoldsPlaced": 0,
            "scaffoldsRemoved": 0,
            "activeScaffolds": 0,
            "sneakPlacements": 0,
            "furnitureSwallowedEvents": 0,
            "llmRescueTurns": 0,
            "worldVerified": True,
            "blockedTarget": None,
            "blockedReason": None,
            "elapsedMs": 42,
            "placedByPhase": {"FOUNDATION_STAIRS": 10, "STRUCTURE": 10},
            "shortageStage": {
                "status": "NOT_APPLICABLE",
                "toppedOutUnderShortage": None,
                "deferredShortageCount": 0,
                "blockedReason": None,
                "blockedTarget": None,
                "targetBlocks": 20,
                "placedBlocks": 0,
                "activeScaffolds": 0,
                "elapsedMs": 1,
                "withheldItems": {},
                "restockedCompleted": False,
                "restockedStage": None,
            },
        }
        report = _parse_report("No-Furnishing Shell", raw)
        self.assertIsNone(report.topped_out_under_shortage)
        self.assertIsNotNone(report.shortage_stage)
        self.assertEqual(report.shortage_stage["status"], "NOT_APPLICABLE")
        self.assertIsNone(report.shortage_stage["topped_out_under_shortage"])
        self.assertEqual(report.deferred_shortage_count, 0)
        self.assertIsNone(report.to_dict()["topped_out_under_shortage"])
        self.assertIn("`None`", report.to_markdown())

    def test_inventory_accounting_handles_doors_torches_pots_and_double_slabs(self) -> None:
        b = Building("Inventory Accounting Test")
        b.place((0, 0, 0), "minecraft:stone_brick_slab", type="double")
        b.place((1, 0, 0), "minecraft:spruce_door", facing="north", half="lower", hinge="left", open="false")
        b.place((1, 1, 0), "minecraft:spruce_door", facing="north", half="upper", hinge="left", open="false")
        b.place((2, 0, 0), "minecraft:wall_torch", facing="north")
        b.place((3, 0, 0), "minecraft:potted_bamboo")
        b.place((4, 0, 0), "minecraft:potted_azalea_bush")

        inv = compute_required_inventory(b)
        self.assertEqual(inv["minecraft:stone_brick_slab"], 2)
        self.assertEqual(inv["minecraft:spruce_door"], 1)
        self.assertEqual(inv["minecraft:torch"], 1)
        self.assertNotIn("minecraft:wall_torch", inv)
        self.assertEqual(inv["minecraft:flower_pot"], 2)
        self.assertEqual(inv["minecraft:bamboo"], 1)
        self.assertEqual(inv["minecraft:azalea"], 1)
        self.assertEqual(inv["minecraft:dirt"], 256)
        self.assertEqual(inv["minecraft:iron_pickaxe"], 1)
        self.assertEqual(inv["minecraft:iron_axe"], 1)

    def test_multistory_timber_house_with_legacy_compare_and_shortage_topout(self) -> None:
        house = build_multistory_timber_house()
        report = simulate_building(house, compare_legacy=True, test_shortage=True)

        self.assertIsInstance(report, SimRunReport)
        self.assertTrue(report.passed, f"Expected pass, got: {report.to_dict()}")
        self.assertEqual(report.status, "COMPLETED")
        self.assertEqual(report.placed_blocks, report.target_blocks)
        self.assertEqual(report.placed_blocks, len(house.blocks))
        self.assertEqual(report.active_scaffolds, 0)
        self.assertEqual(report.scaffolds_placed, report.scaffolds_removed)
        self.assertGreater(report.scaffolds_placed, 0, "High gable roof must require temporary dirt scaffolds")
        self.assertGreaterEqual(report.sneak_placements, 2, "Bookshelves atop handcrafted tables must use Shift sneak")
        self.assertEqual(report.furniture_swallowed_events, 0)
        self.assertEqual(report.llm_rescue_turns, 0)
        self.assertTrue(report.world_verified)

        # Verify compare_legacy=True output
        self.assertIsNotNone(report.legacy_y_layer)
        self.assertEqual(report.legacy_y_layer["status"], "COMPLETED")
        self.assertEqual(report.legacy_y_layer["placed_blocks"], report.target_blocks)
        self.assertIsNotNone(report.travel_distance_reduction_percent)

        # Verify test_shortage=True output
        self.assertIsNotNone(report.shortage_stage)
        self.assertTrue(report.topped_out_under_shortage)
        self.assertGreater(report.deferred_shortage_count or 0, 0)
        self.assertIsNotNone(report.restocked_stage)
        self.assertTrue(report.restocked_stage["passed"])
        self.assertEqual(report.restocked_stage["status"], "COMPLETED")

        # Verify report serialization helpers
        as_dict = report.to_dict()
        self.assertEqual(as_dict["status"], "COMPLETED")
        self.assertIn("legacy_y_layer", as_dict)
        self.assertIn("shortage_stage", as_dict)
        md = report.to_markdown()
        self.assertIn("Multi-Story Timber House", md)
        self.assertIn("PASS", md)
        self.assertIn("Legacy Y-Layer", md)
        self.assertIn("Defer-on-Shortage", md)

    def test_real_project_m1_wall_and_schematic_nbt_roundtrip(self) -> None:
        m1_wall_path = ROOT / "projects" / "m1_wall" / "building.json"
        self.assertTrue(m1_wall_path.is_file(), f"Missing {m1_wall_path}")

        report = simulate_building(m1_wall_path, compare_legacy=True)
        self.assertTrue(report.passed, f"m1_wall failed: {report.to_dict()}")
        self.assertEqual(report.status, "COMPLETED")
        self.assertEqual(report.placed_blocks, report.target_blocks)
        self.assertEqual(report.active_scaffolds, 0)
        self.assertTrue(report.world_verified)
        self.assertIsNotNone(report.legacy_y_layer)
        self.assertTrue(report.legacy_y_layer["passed"])

        # Also verify .schem and .nbt loading via simulate_building
        wall = Building.read(m1_wall_path)
        with TemporaryDirectory() as tmp:
            schem_path = Path(tmp) / "m1_wall.schem"
            nbt_path = Path(tmp) / "m1_wall.nbt"
            write_sponge_schem(wall, schem_path)
            write_structure_nbt(wall, nbt_path)

            schem_report = simulate_building(schem_path)
            self.assertTrue(schem_report.passed, f"schem failed: {schem_report.to_dict()}")
            self.assertEqual(schem_report.placed_blocks, len(wall.blocks))

            nbt_report = simulate_building(nbt_path)
            self.assertTrue(nbt_report.passed, f"nbt failed: {nbt_report.to_dict()}")
            self.assertEqual(nbt_report.placed_blocks, len(wall.blocks))

    def test_floating_structure_reports_blocked_cleanly(self) -> None:
        floating = Building("Floating Support Failure")
        floating.place((0, 0, 0), "minecraft:stone_bricks")
        floating.place((0, 4, 0), "minecraft:stone_bricks")

        report = simulate_building(floating)
        self.assertFalse(report.passed)
        self.assertEqual(report.status, "BLOCKED")
        self.assertEqual(report.target_blocks, 2)
        self.assertEqual(report.placed_blocks, 0)
        self.assertFalse(report.world_verified)
        self.assertIsNotNone(report.blocked_reason)
        self.assertIn("Structural support failure", report.blocked_reason or "")
        self.assertIsNotNone(report.blocked_target)

    def test_real_project_cliffside_lantern_archive_if_present(self) -> None:
        cliffside_path = ROOT / "projects" / "cliffside_lantern_archive" / "building.json"
        if not cliffside_path.is_file():
            self.skipTest(f"Optional project not present: {cliffside_path}")

        expected_targets = sum(
            1 for blk in Building.read(cliffside_path).blocks.values()
            if blk.state.block_id not in {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}
        )
        report = simulate_building(cliffside_path, compare_legacy=True, test_shortage=True)
        self.assertIsInstance(report, SimRunReport)
        self.assertEqual(report.target_blocks, expected_targets)
        self.assertIn(report.status, {"COMPLETED", "PAUSED", "BLOCKED", "FAILED"})
        self.assertIsNotNone(report.legacy_y_layer)
        self.assertIsNotNone(report.shortage_stage)
        if report.passed:
            self.assertEqual(report.status, "COMPLETED")
            self.assertEqual(report.placed_blocks, report.target_blocks)
            self.assertEqual(report.active_scaffolds, 0)
            self.assertTrue(report.world_verified)
            self.assertTrue(report.topped_out_under_shortage)
            self.assertIsNotNone(report.restocked_stage)
            self.assertTrue(report.restocked_stage["passed"])
        else:
            self.assertTrue(report.blocked_reason or report.blocked_target)
            self.assertIn("FAIL", report.to_markdown())


if __name__ == "__main__":
    unittest.main()
