"""Unit tests for the Workspace Project Library Health Scanner & Non-Destructive Surgical Repair Advisor."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.buildability_audit import BuildabilityReport, audit_building
from src.core.building import Building
from src.project_health import (
    PortfolioHealthReport,
    RepairSuggestion,
    VALID_REPAIR_ACTIONS,
    apply_suggested_repairs,
    scan_workspace_projects,
    suggest_surgical_repairs,
)


ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = ROOT / "projects"


def _build_two_story_cottage(
    name: str = "Two-Story Test Cottage",
    *,
    include_entry_step: bool = True,
    plinth_extra_height: int = 0,
) -> Building:
    """Construct a valid 2-story cottage with closed door, interior stair flight, and pitched gable roof."""
    b = Building(name)
    fy = plinth_extra_height

    # Optional solid plinth foundation below floor y=fy down to y=0
    for py in range(0, fy + 1):
        for x in range(9):
            for z in range(9):
                b.place((x, py, z), "minecraft:stone_bricks")

    if include_entry_step:
        for idx in range(1, fy + 2):
            sy = fy - (idx - 1)
            sz = -idx
            for sup_y in range(0, sy):
                b.place((4, sup_y, sz), "minecraft:stone_bricks")
            b.place(
                (4, sy, sz),
                "minecraft:stone_brick_stairs",
                facing="south",
                half="bottom",
                shape="straight",
                waterlogged="false",
            )

    # Perimeter walls y=(fy+1)..(fy+7) with door cutout at (4, fy+1..fy+2, 0)
    for y in range(fy + 1, fy + 8):
        for x in range(9):
            for z in range(9):
                if x not in (0, 8) and z not in (0, 8):
                    continue
                if x == 4 and z == 0 and y in (fy + 1, fy + 2):
                    continue
                if x in (0, 8) and z in (0, 8):
                    b.place((x, y, z), "minecraft:spruce_log", axis="y")
                else:
                    b.place((x, y, z), "minecraft:spruce_planks")

    # Closed 2-high spruce door at (4, fy+1..fy+2, 0)
    b.place(
        (4, fy + 1, 0),
        "minecraft:spruce_door",
        facing="south",
        half="lower",
        hinge="left",
        open="false",
        powered="false",
    )
    b.place(
        (4, fy + 2, 0),
        "minecraft:spruce_door",
        facing="south",
        half="upper",
        hinge="left",
        open="false",
        powered="false",
    )

    # Second-floor deck at y=fy+4 with stairwell cutout at x=1, z=2..5
    stairwell_cutout = {(1, fy + 4, z) for z in range(2, 6)}
    for x in range(1, 8):
        for z in range(1, 8):
            if (x, fy + 4, z) in stairwell_cutout:
                continue
            b.place((x, fy + 4, z), "minecraft:oak_planks")

    # Interior stair flight ascending south from y=fy to y=fy+4
    for step in range(4):
        b.place(
            (1, fy + 1 + step, 2 + step),
            "minecraft:oak_stairs",
            facing="south",
            half="bottom",
            shape="straight",
            waterlogged="false",
        )

    # Pitched gable roof starting at eave y=fy+7
    for step in range(5):
        ry = fy + 7 + step
        wx = -1 + step
        ex = 9 - step
        for z in range(-1, 10):
            if step >= 1:
                b.place((wx, ry - 1, z), "minecraft:spruce_planks")
                b.place((ex, ry - 1, z), "minecraft:spruce_planks")
            b.place(
                (wx, ry, z),
                "minecraft:spruce_stairs",
                facing="east",
                half="bottom",
                shape="straight",
                waterlogged="false",
            )
            b.place(
                (ex, ry, z),
                "minecraft:spruce_stairs",
                facing="west",
                half="bottom",
                shape="straight",
                waterlogged="false",
            )
        if step >= 1:
            for gx in range(wx + 1, ex):
                b.place((gx, ry - 1, 0), "minecraft:spruce_planks")
                b.place((gx, ry - 1, 8), "minecraft:spruce_planks")

    for z in range(-1, 10):
        b.place((4, fy + 11, z), "minecraft:spruce_planks")
        b.place((4, fy + 12, z), "minecraft:spruce_slab", type="bottom", waterlogged="false")

    return b


def _snapshot_blocks(building: Building) -> dict[tuple[int, int, int], tuple[str, tuple[tuple[str, str], ...]]]:
    return {pos: (blk.state.block_id, blk.state.properties) for pos, blk in building.blocks.items()}


class ProjectHealthSurgicalRepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ["MC_AI_BUILDER_RENDER_MODE"] = "skip"

    def test_baseline_cottage_is_healthy_and_emits_no_repairs(self) -> None:
        cottage = _build_two_story_cottage()
        before = audit_building(cottage)
        self.assertTrue(before.passed)
        self.assertEqual(suggest_surgical_repairs(cottage, before), [])

    def test_heal_entry_step_gap_raised_plinth_door_without_step(self) -> None:
        broken = _build_two_story_cottage("Raised Plinth Missing Step", include_entry_step=False)
        frozen = _snapshot_blocks(broken)

        before = audit_building(broken)
        self.assertFalse(before.passed)
        self.assertIn("entry_step_gap", before.defect_counts_by_code)
        self.assertEqual(before.circulation.reachability_ratio, 0.0)

        suggestions = suggest_surgical_repairs(broken, before)
        self.assertGreaterEqual(len(suggestions), 1)
        step_sugs = [s for s in suggestions if s.action == "add_threshold_step"]
        self.assertEqual(len(step_sugs), 1)
        step = step_sugs[0]
        self.assertEqual(step.defect_code, "entry_step_gap")
        self.assertEqual(step.target_pos, (4, 0, -1))
        self.assertEqual(step.proposed_block_id, "minecraft:stone_brick_stairs")
        self.assertEqual(step.proposed_properties.get("facing"), "south")
        self.assertEqual(step.proposed_properties.get("half"), "bottom")

        repaired = apply_suggested_repairs(broken, suggestions)
        self.assertIsNot(repaired, broken)
        self.assertEqual(_snapshot_blocks(broken), frozen, "Input Building must never be mutated")

        after = audit_building(repaired)
        self.assertTrue(after.passed, f"Expected repaired building to pass, got {after.top_actionable_defects}")
        self.assertEqual(after.spatial_error_count, 0)
        self.assertEqual(after.circulation.reachability_ratio, 1.0)

    def test_heal_multi_step_raised_plinth_door(self) -> None:
        broken = _build_two_story_cottage(
            "Raised Plus-Two Plinth Missing Steps",
            include_entry_step=False,
            plinth_extra_height=1,
        )
        before = audit_building(broken)
        self.assertFalse(before.passed)

        suggestions = suggest_surgical_repairs(broken, before)
        self.assertTrue(all(s.action == "add_threshold_step" for s in suggestions))
        self.assertGreaterEqual(len(suggestions), 2)

        repaired = apply_suggested_repairs(broken, suggestions)
        after = audit_building(repaired)
        self.assertTrue(after.passed, f"Expected multi-step plinth repair to pass, got {after.top_actionable_defects}")
        self.assertEqual(after.circulation.reachability_ratio, 1.0)

    def test_heal_stair_headroom_low_ceiling_beam_without_breaking_roof(self) -> None:
        broken = _build_two_story_cottage("Stairwell Headroom Beam")
        # Place low ceiling beam at +2 (1, 3, 2) and uncut stairwell plank at +3 (1, 4, 2) over bottom stair (1, 1, 2)
        broken.place((1, 3, 2), "minecraft:spruce_planks")
        broken.place((1, 4, 2), "minecraft:oak_planks")
        frozen = _snapshot_blocks(broken)
        roof_before = {pos: blk.state.key for pos, blk in broken.blocks.items() if pos[1] >= 7}

        before = audit_building(broken)
        self.assertFalse(before.passed)
        self.assertIn("stair_headroom", before.defect_counts_by_code)

        suggestions = suggest_surgical_repairs(broken, before)
        trim_targets = {s.target_pos for s in suggestions if s.action == "trim_stair_ceiling"}
        self.assertIn((1, 3, 2), trim_targets)
        self.assertIn((1, 4, 2), trim_targets)
        for s in suggestions:
            self.assertIn(s.action, VALID_REPAIR_ACTIONS)
            self.assertLess(s.target_pos[1], 7, "Surgical trim must never target exterior roof shell")

        repaired = apply_suggested_repairs(broken, suggestions)
        self.assertEqual(_snapshot_blocks(broken), frozen)
        roof_after = {pos: blk.state.key for pos, blk in repaired.blocks.items() if pos[1] >= 7}
        self.assertEqual(roof_before, roof_after, "Exterior roof shell must remain 100% intact")

        after = audit_building(repaired)
        self.assertTrue(after.passed, f"Expected stair headroom repair to pass, got {after.top_actionable_defects}")
        self.assertEqual(after.spatial_error_count, 0)
        self.assertEqual(after.circulation.reachability_ratio, 1.0)

    def test_apply_suggested_repairs_refuses_to_pierce_exterior_roof_shell(self) -> None:
        cottage = _build_two_story_cottage("Roof Protection Guard")
        roof_cell = (0, 8, 4)
        self.assertIn(roof_cell, cottage.blocks)
        unsafe_suggestion = RepairSuggestion(
            defect_code="stair_headroom",
            position=(0, 6, 4),
            action="trim_stair_ceiling",
            target_pos=roof_cell,
            proposed_block_id=None,
            proposed_properties={},
            rationale="Synthetic attempt to pierce exterior pitched roof slope.",
        )

        repaired = apply_suggested_repairs(cottage, [unsafe_suggestion])
        self.assertIn(roof_cell, repaired.blocks, "apply_suggested_repairs must block roof-piercing edits")
        self.assertEqual(repaired.blocks[roof_cell].state, cottage.blocks[roof_cell].state)

        # Conversely, non-roof interior ceiling trims may also convert a beam to an upper slab
        cottage.place((3, 3, 3), "minecraft:spruce_planks")
        convert_suggestion = RepairSuggestion(
            defect_code="stair_headroom",
            position=(3, 1, 3),
            action="trim_stair_ceiling",
            target_pos=(3, 3, 3),
            proposed_block_id="minecraft:spruce_slab",
            proposed_properties={"type": "top", "waterlogged": "false"},
            rationale="Convert interior beam to upper slab without touching exterior roof shell.",
        )
        converted = apply_suggested_repairs(cottage, [convert_suggestion])
        self.assertEqual(converted.blocks[(3, 3, 3)].state.block_id, "minecraft:spruce_slab")
        self.assertEqual(dict(converted.blocks[(3, 3, 3)].state.properties).get("type"), "top")
        self.assertEqual(cottage.blocks[(3, 3, 3)].state.block_id, "minecraft:spruce_planks")

    def test_heal_floating_gravity_blocks_gravel_sand_and_concrete_powder(self) -> None:
        broken = _build_two_story_cottage("Floating Gravity Blocks")
        # Indoor floating gravel & sand below 2nd-floor deck + exterior detached floating concrete_powder
        broken.place((3, 3, 3), "minecraft:gravel")
        broken.place((5, 3, 3), "minecraft:sand")
        broken.place((11, 1, 4), "minecraft:white_concrete_powder")
        frozen = _snapshot_blocks(broken)

        before = audit_building(broken)
        self.assertFalse(before.passed)
        self.assertEqual(before.defect_counts_by_code.get("floating_gravity_block"), 3)

        suggestions = suggest_surgical_repairs(broken, before)
        grav_sugs = {s.target_pos: s for s in suggestions if s.action == "support_gravity_block"}
        self.assertIn((3, 2, 3), grav_sugs)
        self.assertIn((5, 2, 3), grav_sugs)
        self.assertIn((11, 0, 4), grav_sugs)
        self.assertEqual(grav_sugs[(5, 2, 3)].proposed_block_id, "minecraft:sandstone")
        self.assertEqual(grav_sugs[(11, 0, 4)].proposed_block_id, "minecraft:white_concrete")

        repaired = apply_suggested_repairs(broken, suggestions)
        self.assertEqual(_snapshot_blocks(broken), frozen)

        after = audit_building(repaired)
        self.assertTrue(after.passed, f"Expected floating gravity repair to pass, got {after.top_actionable_defects}")
        self.assertNotIn("floating_gravity_block", after.defect_counts_by_code)
        self.assertNotIn("floating_structure", after.defect_counts_by_code)

    def test_heal_obstructed_doorway_clutter_and_alias_code(self) -> None:
        broken = _build_two_story_cottage("Obstructed Doorway")
        # Block interior doorway clearance with a 2-high barrel + flower_pot stack at (4, 1..2, 1)
        broken.place((4, 1, 1), "minecraft:barrel", facing="up", open="false")
        broken.place((4, 2, 1), "minecraft:flower_pot")
        frozen = _snapshot_blocks(broken)

        before = audit_building(broken)
        self.assertFalse(before.passed)
        self.assertIn("obstructed_doorway", before.defect_counts_by_code)

        suggestions = suggest_surgical_repairs(broken, before)
        removed_targets = {s.target_pos for s in suggestions if s.action == "remove_obstruction"}
        self.assertIn((4, 1, 1), removed_targets)
        self.assertIn((4, 2, 1), removed_targets)

        repaired = apply_suggested_repairs(broken, suggestions)
        self.assertEqual(_snapshot_blocks(broken), frozen)
        after = audit_building(repaired)
        self.assertTrue(after.passed, f"Expected doorway clutter removal to pass, got {after.top_actionable_defects}")
        self.assertEqual(after.circulation.reachability_ratio, 1.0)

        # Also verify `door_obstruction` code alias in a caller-supplied BuildabilityReport
        alias_defect = {
            "code": "door_obstruction",
            "position": [4, 1, 0],
            "severity": "error",
            "message": "Door obstructed",
            "hint": "Remove obstruction",
            "details": {"blocker": "minecraft:barrel", "blocker_position": [4, 1, 1]},
        }
        custom_report = BuildabilityReport(
            building_name=before.building_name,
            bounds_min=before.bounds_min,
            bounds_max=before.bounds_max,
            flat_ground_y=before.flat_ground_y,
            total_blocks=before.total_blocks,
            passed=False,
            spatial_lint_passed=False,
            spatial_lint_elapsed_ms=before.spatial_lint_elapsed_ms,
            spatial_error_count=1,
            spatial_warning_count=0,
            defect_counts_by_code={"door_obstruction": 1},
            top_actionable_defects=(alias_defect,),
            circulation=before.circulation,
            logistics=before.logistics,
            embodiment=before.embodiment,
        )
        alias_sugs = suggest_surgical_repairs(broken, custom_report)
        self.assertTrue(any(s.action == "remove_obstruction" for s in alias_sugs))

    def test_combined_four_defect_building_heals_from_fail_to_pass(self) -> None:
        broken = _build_two_story_cottage("All Four Defects", include_entry_step=False)
        # Add a second side doorway at (8, 1..2, 4) with exterior step (9, 0, 4) and interior clutter (7, 1, 4)
        # so both `entry_step_gap` (front door) and `obstructed_doorway` (side door) fire simultaneously
        broken.blocks.pop((8, 1, 4), None)
        broken.blocks.pop((8, 2, 4), None)
        broken.place(
            (8, 1, 4),
            "minecraft:spruce_door",
            facing="west",
            half="lower",
            hinge="left",
            open="false",
            powered="false",
        )
        broken.place(
            (8, 2, 4),
            "minecraft:spruce_door",
            facing="west",
            half="upper",
            hinge="left",
            open="false",
            powered="false",
        )
        broken.place(
            (9, 0, 4),
            "minecraft:stone_brick_stairs",
            facing="west",
            half="bottom",
            shape="straight",
            waterlogged="false",
        )
        broken.place((7, 1, 4), "minecraft:cobblestone")
        # + stair_headroom
        broken.place((1, 4, 2), "minecraft:oak_planks")
        # + floating_gravity_block
        broken.place((6, 3, 6), "minecraft:gravel")
        frozen = _snapshot_blocks(broken)

        before = audit_building(broken)
        self.assertFalse(before.passed)
        for expected_code in ("entry_step_gap", "stair_headroom", "floating_gravity_block", "obstructed_doorway"):
            self.assertIn(expected_code, before.defect_counts_by_code)

        suggestions = suggest_surgical_repairs(broken)
        actions = {s.action for s in suggestions}
        self.assertEqual(
            actions,
            {"add_threshold_step", "trim_stair_ceiling", "support_gravity_block", "remove_obstruction"},
        )

        repaired = apply_suggested_repairs(broken, suggestions)
        self.assertEqual(_snapshot_blocks(broken), frozen)

        after = audit_building(repaired)
        self.assertTrue(after.passed, f"Combined repair failed: {after.top_actionable_defects}")
        self.assertEqual(after.spatial_error_count, 0)
        self.assertEqual(after.circulation.reachability_ratio, 1.0)

        # Also verify single doorway simultaneously obstructed inside AND missing its exterior step heals in 1 pass
        single_door_combo = _build_two_story_cottage("Single Door Double Fault", include_entry_step=False)
        single_door_combo.place((4, 1, 1), "minecraft:cobblestone")
        self.assertFalse(audit_building(single_door_combo).passed)
        combo_repaired = apply_suggested_repairs(single_door_combo, suggest_surgical_repairs(single_door_combo))
        self.assertTrue(audit_building(combo_repaired).passed)

    def test_repair_suggestion_validation_rejects_unknown_action(self) -> None:
        with self.assertRaises(ValueError):
            RepairSuggestion(
                defect_code="entry_step_gap",
                position=(0, 0, 0),
                action="demolish_roof",
                target_pos=(0, 1, 0),
                proposed_block_id=None,
            )

    def test_detach_managed_container_prop_heals_container_lantern_fixture_to_completed(self) -> None:
        from src.sim_runner import simulate_building

        self.assertIn("detach_managed_container_prop", VALID_REPAIR_ACTIONS)

        # Build a compact grounded cottage with:
        # - an unplaceable floor lantern sitting on a managed barrel at (1, 2, 3),
        # - a valid floor lantern sitting on solid spruce_planks at (3, 2, 3) (must be preserved!),
        # - a hanging lantern attached under a managed chest at (3, 2, 1) (must be detached!).
        b = Building("Container Lantern Fixture")
        for x in range(5):
            for z in range(5):
                b.place((x, 0, z), "minecraft:stone_bricks")
        b.place(
            (2, 0, -1),
            "minecraft:stone_brick_stairs",
            facing="south",
            half="bottom",
            shape="straight",
            waterlogged="false",
        )
        for y in range(1, 5):
            for x in range(5):
                for z in range(5):
                    if x not in (0, 4) and z not in (0, 4):
                        continue
                    if (x, z) == (2, 0) and y in (1, 2):
                        continue
                    b.place((x, y, z), "minecraft:spruce_planks")
        b.place(
            (2, 1, 0),
            "minecraft:spruce_door",
            facing="south",
            half="lower",
            hinge="left",
            open="false",
            powered="false",
        )
        b.place(
            (2, 2, 0),
            "minecraft:spruce_door",
            facing="south",
            half="upper",
            hinge="left",
            open="false",
            powered="false",
        )
        for x in range(5):
            for z in range(5):
                b.place((x, 5, z), "minecraft:spruce_planks")

        # Unplaceable lantern perched on a barrel
        b.place((1, 1, 3), "minecraft:barrel", facing="up", open="false")
        b.place((1, 2, 3), "minecraft:lantern", hanging="false", waterlogged="false")
        # Valid lantern perched on solid spruce_planks (must remain intact!)
        b.place((3, 1, 3), "minecraft:spruce_planks")
        b.place((3, 2, 3), "minecraft:lantern", hanging="false", waterlogged="false")
        # Unplaceable hanging lantern under a managed chest
        b.place((3, 3, 1), "minecraft:chest", facing="south")
        b.place((3, 2, 1), "minecraft:soul_lantern", hanging="true", waterlogged="false")

        frozen = _snapshot_blocks(b)
        before_sim = simulate_building(b)
        self.assertFalse(before_sim.passed)
        self.assertEqual(before_sim.status, "PAUSED")

        suggestions = suggest_surgical_repairs(b)
        detach_sugs = [s for s in suggestions if s.action == "detach_managed_container_prop"]
        detach_targets = {s.target_pos for s in detach_sugs}
        self.assertEqual(detach_targets, {(1, 2, 3), (3, 2, 1)})
        for s in detach_sugs:
            self.assertEqual(s.defect_code, "managed_container_support")
            self.assertIsNone(s.proposed_block_id)

        repaired = apply_suggested_repairs(b, suggestions)
        self.assertEqual(_snapshot_blocks(b), frozen, "Input Building must never be mutated")
        self.assertNotIn((1, 2, 3), repaired.blocks)
        self.assertNotIn((3, 2, 1), repaired.blocks)
        self.assertIn((1, 1, 3), repaired.blocks, "Barrel container itself must be preserved")
        self.assertIn((3, 3, 1), repaired.blocks, "Chest container itself must be preserved")
        self.assertIn((3, 2, 3), repaired.blocks, "Lantern on solid spruce_planks must be preserved")

        after_sim = simulate_building(repaired)
        self.assertTrue(after_sim.passed, f"Expected healed fixture to complete, got {after_sim}")
        self.assertEqual(after_sim.status, "COMPLETED")
        self.assertTrue(after_sim.world_verified)
        self.assertEqual(after_sim.placed_blocks, after_sim.target_blocks)

    def test_medieval_house_heals_managed_container_props_to_completed_non_destructively(self) -> None:
        from src.sim_runner import simulate_building

        bp = PROJECTS_DIR / "medieval_house" / "building.json"
        if not bp.is_file():
            self.skipTest("medieval_house blueprint not present")
        pre_sha = sha256(bp.read_bytes()).hexdigest()

        building = Building.read(bp)
        suggestions = suggest_surgical_repairs(building)
        detach_targets = {
            s.target_pos for s in suggestions if s.action == "detach_managed_container_prop"
        }
        self.assertIn((10, 7, 10), detach_targets)
        self.assertIn((2, 7, 8), detach_targets)

        repaired = apply_suggested_repairs(building, suggestions)
        sim = simulate_building(repaired)
        self.assertTrue(sim.passed, f"Expected medieval_house to complete after surgical healing, got {sim}")
        self.assertEqual(sim.status, "COMPLETED")
        self.assertTrue(sim.world_verified)
        self.assertEqual(sim.placed_blocks, sim.target_blocks)
        self.assertEqual(sha256(bp.read_bytes()).hexdigest(), pre_sha)

    def test_detach_managed_container_prop_never_cascades_to_stacked_structural_blocks(self) -> None:
        b = Building("Stacked Brick Over Prop Guard")
        b.place((0, 0, 0), "minecraft:stone_bricks")
        b.place((0, 1, 0), "minecraft:barrel", facing="up", open="false")
        b.place((0, 2, 0), "minecraft:torch")
        b.place((0, 3, 0), "minecraft:stone_bricks")
        b.place((0, 4, 0), "minecraft:stone_bricks")
        b.place((0, 5, 0), "minecraft:stone_bricks")

        suggestions = suggest_surgical_repairs(b)
        detach_targets = [s.target_pos for s in suggestions if s.action == "detach_managed_container_prop"]
        self.assertEqual(detach_targets, [])
        repaired = apply_suggested_repairs(b, suggestions)
        self.assertIn((0, 3, 0), repaired.blocks)
        self.assertIn((0, 4, 0), repaired.blocks)
        self.assertIn((0, 5, 0), repaired.blocks)


class PortfolioWorkspaceScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ["MC_AI_BUILDER_RENDER_MODE"] = "skip"

    def test_synthetic_workspace_scan_handles_locked_folders_custom_filter_and_schem_v2(self) -> None:
        with TemporaryDirectory() as tmp:
            ws = Path(tmp)
            projects = ws / "projects"

            clean = _build_two_story_cottage("Clean Villa")
            clean.write(projects / "clean_villa" / "building.json")

            fixable = _build_two_story_cottage("Fixable Cabin", include_entry_step=False)
            fixable.place((5, 3, 5), "minecraft:gravel")
            fixable.write(projects / "fixable_cabin" / "building.json")

            custom_proj = _build_two_story_cottage("Custom Hash Cabin", include_entry_step=False)
            custom_proj.write(projects / "custom_cabin_deadbeef" / "building.json")

            locked_path = projects / "locked_manor" / "building.json"
            clean.write(locked_path)
            (projects / "empty_stub").mkdir(parents=True, exist_ok=True)

            orig_read = Building.read

            def _guarded_read(path: Path) -> Building:
                if Path(path).parent.name == "locked_manor":
                    raise PermissionError(13, "Permission denied (simulated OS lock)", str(path))
                return orig_read(path)

            with patch.object(Building, "read", side_effect=_guarded_read):
                report = scan_workspace_projects(ws, include_custom=False)
                report_with_custom = scan_workspace_projects(ws, include_custom=True)

            self.assertIsInstance(report, PortfolioHealthReport)
            self.assertEqual(report.scanned_count, 2)
            self.assertEqual(set(report.by_project_id), {"clean_villa", "fixable_cabin"})
            self.assertEqual(report.permission_skipped_count, 1)
            self.assertEqual(report.custom_skipped_count, 1)
            self.assertEqual(report.passed_before_count, 1)
            self.assertEqual(report.passed_after_count, 2)
            self.assertEqual(report.healed_count, 1)
            self.assertEqual(report.schem_v2_valid_count, 2)

            fix_entry = report.by_project_id["fixable_cabin"]
            self.assertFalse(fix_entry.passed_before)
            self.assertTrue(fix_entry.passed_after)
            self.assertTrue(fix_entry.healed)
            self.assertGreater(fix_entry.schem_v2_bytes, 0)
            self.assertLess(fix_entry.errors_after, fix_entry.errors_before)

            # With include_custom=True, custom_cabin_deadbeef is scanned and healed too
            self.assertEqual(report_with_custom.scanned_count, 3)
            self.assertIn("custom_cabin_deadbeef", report_with_custom.by_project_id)
            self.assertTrue(report_with_custom.by_project_id["custom_cabin_deadbeef"].passed_after)

            payload = report.to_dict()
            serialized = json.dumps(payload)
            self.assertEqual(json.loads(serialized)["summary"]["healed_count"], 1)

            markdown = report.to_markdown()
            self.assertIn("# Workspace Project Library Health Report", markdown)
            self.assertIn("`fixable_cabin`", markdown)
            self.assertIn("`locked_manor`", markdown)

    def test_scan_real_workspace_projects_non_destructively(self) -> None:
        # Record pre-scan SHA-256 of accessible project blueprints to prove strict non-destructiveness
        pre_hashes: dict[str, str] = {}
        if PROJECTS_DIR.exists():
            for name in sorted(os.listdir(PROJECTS_DIR)):
                if name.startswith("custom_"):
                    continue
                bp = PROJECTS_DIR / name / "building.json"
                try:
                    if bp.is_file():
                        pre_hashes[name] = sha256(bp.read_bytes()).hexdigest()
                except OSError:
                    continue

        report = scan_workspace_projects(ROOT, include_custom=False)
        self.assertGreaterEqual(report.scanned_count, 1)
        self.assertEqual(report.schem_v2_valid_count, report.scanned_count)

        # Ensure no custom_* projects leaked into default scan
        for proj in report.projects:
            self.assertFalse(proj.project_id.startswith("custom_"))
            self.assertTrue(proj.schem_v2_ok, f"Sponge .schem v2 failed for {proj.project_id}: {proj.schem_v2_error}")
            self.assertGreater(proj.schem_v2_bytes, 0)
            self.assertLessEqual(proj.errors_after, proj.errors_before)
            self.assertGreaterEqual(proj.reachability_after + 1e-9, proj.reachability_before)

        by_id = report.by_project_id
        if "cliffside_lantern_archive" in by_id:
            cla = by_id["cliffside_lantern_archive"]
            self.assertTrue(cla.passed_before)
            self.assertTrue(cla.passed_after)
            self.assertEqual(cla.errors_after, 0)

        if "medieval_house" in by_id:
            mh = by_id["medieval_house"]
            self.assertGreater(mh.errors_before, 0)
            self.assertLess(mh.errors_after, mh.errors_before)
            self.assertGreater(mh.reachability_after, mh.reachability_before)

        if "enchanting_library" in by_id:
            el = by_id["enchanting_library"]
            self.assertGreater(el.errors_before, 0)
            self.assertLess(el.errors_after, el.errors_before)
            self.assertGreater(el.reachability_after, el.reachability_before)

        # Verify JSON and Markdown portfolio outputs are well-formed
        as_dict = report.to_dict()
        roundtrip = json.loads(json.dumps(as_dict))
        self.assertEqual(roundtrip["summary"]["scanned_count"], report.scanned_count)
        self.assertGreater(report.total_errors_reduced, 0)

        md = report.to_markdown()
        self.assertIn("## Portfolio Health Summary", md)
        for pid in by_id:
            self.assertIn(f"`{pid}`", md)

        # Verify zero bytes changed on disk across all accessible workspace blueprints
        for name, expected_sha in pre_hashes.items():
            bp = PROJECTS_DIR / name / "building.json"
            self.assertEqual(sha256(bp.read_bytes()).hexdigest(), expected_sha)

    def test_synthetic_workspace_scan_with_simulate_verifies_repair_and_reuses_unchanged_sim(self) -> None:
        from src.sim_runner import simulate_building as real_simulate_building

        def _build_mini_house(name: str, *, add_floating_sand: bool = False) -> Building:
            b = Building(name)
            for x in range(5):
                for z in range(5):
                    b.place((x, 0, z), "minecraft:stone_bricks")
            b.place(
                (2, 0, -1),
                "minecraft:stone_brick_stairs",
                facing="south",
                half="bottom",
                shape="straight",
                waterlogged="false",
            )
            for y in range(1, 4):
                for x in range(5):
                    for z in range(5):
                        if x not in (0, 4) and z not in (0, 4):
                            continue
                        if (x, z) == (2, 0) and y in (1, 2):
                            continue
                        b.place((x, y, z), "minecraft:spruce_planks")
            b.place(
                (2, 1, 0),
                "minecraft:spruce_door",
                facing="south",
                half="lower",
                hinge="left",
                open="false",
                powered="false",
            )
            b.place(
                (2, 2, 0),
                "minecraft:spruce_door",
                facing="south",
                half="upper",
                hinge="left",
                open="false",
                powered="false",
            )
            for x in range(5):
                b.place((x, 4, 0), "minecraft:spruce_stairs", facing="south", half="bottom", shape="straight", waterlogged="false")
                b.place((x, 4, 4), "minecraft:spruce_stairs", facing="north", half="bottom", shape="straight", waterlogged="false")
                for z in (1, 2, 3):
                    b.place((x, 4, z), "minecraft:spruce_planks")
                b.place((x, 5, 1), "minecraft:spruce_stairs", facing="south", half="bottom", shape="straight", waterlogged="false")
                b.place((x, 5, 3), "minecraft:spruce_stairs", facing="north", half="bottom", shape="straight", waterlogged="false")
                b.place((x, 5, 2), "minecraft:spruce_slab", type="bottom", waterlogged="false")
            if add_floating_sand:
                b.place((3, 2, 1), "minecraft:sand")
            return b

        with TemporaryDirectory() as tmp:
            ws = Path(tmp)
            projects = ws / "projects"

            _build_mini_house("Clean Mini").write(projects / "clean_mini" / "building.json")
            _build_mini_house("Defective Mini", add_floating_sand=True).write(
                projects / "defective_mini" / "building.json"
            )
            air_only = Building("Air Only")
            air_only.place((0, 0, 0), "minecraft:air")
            air_only.write(projects / "air_only" / "building.json")

            # Verify default simulate=False omits simulation fields
            report_no_sim = scan_workspace_projects(ws, include_custom=False)
            self.assertFalse(report_no_sim.simulate)
            self.assertFalse(report_no_sim.has_simulation)
            no_sim_dict = report_no_sim.to_dict()
            self.assertNotIn("simulate", no_sim_dict)
            self.assertNotIn("sim_passed_before", no_sim_dict["summary"])
            for p_dict in no_sim_dict["projects"]:
                self.assertNotIn("before_simulation", p_dict)
                self.assertNotIn("after_simulation", p_dict)
            self.assertNotIn("## Embodied Survival Simulation Verification", report_no_sim.to_markdown())

            # Verify simulate=True runs headless Java simulator and reuses before_sim when unchanged
            with patch("src.sim_runner.simulate_building", wraps=real_simulate_building) as sim_spy:
                report = scan_workspace_projects(ws, include_custom=False, simulate=True)

            # air_only (1 call -> ValueError caught), clean_mini (1 call, reused), defective_mini (2 calls: before + after)
            self.assertEqual(sim_spy.call_count, 4)
            self.assertTrue(report.simulate)
            self.assertTrue(report.has_simulation)

            clean_entry = report.by_project_id["clean_mini"]
            self.assertIsNotNone(clean_entry.before_sim)
            self.assertIs(clean_entry.after_sim, clean_entry.before_sim)
            self.assertEqual(clean_entry.after_sim.status, "COMPLETED")
            self.assertTrue(clean_entry.after_sim.passed)
            self.assertTrue(clean_entry.after_sim.world_verified)

            defective_entry = report.by_project_id["defective_mini"]
            self.assertFalse(defective_entry.passed_before)
            self.assertTrue(defective_entry.passed_after)
            self.assertTrue(defective_entry.healed)
            self.assertIsNotNone(defective_entry.before_sim)
            self.assertIsNotNone(defective_entry.after_sim)
            self.assertIsNot(defective_entry.after_sim, defective_entry.before_sim)
            self.assertFalse(defective_entry.before_sim.passed)
            self.assertEqual(defective_entry.before_sim.status, "BLOCKED")
            self.assertTrue(defective_entry.sim_healed)
            self.assertEqual(defective_entry.after_sim.status, "COMPLETED")
            self.assertTrue(defective_entry.after_sim.passed)
            self.assertTrue(defective_entry.after_sim.world_verified)
            self.assertEqual(
                defective_entry.after_sim.placed_blocks,
                defective_entry.after_sim.target_blocks,
            )

            air_entry = report.by_project_id["air_only"]
            self.assertIsNone(air_entry.before_sim)
            self.assertIsNone(air_entry.after_sim)

            self.assertEqual(report.sim_passed_before, 1)
            self.assertEqual(report.sim_passed_after, 2)
            self.assertEqual(report.sim_healed_count, 1)
            self.assertEqual(
                report.total_simulated_blocks_placed_after,
                clean_entry.after_sim.placed_blocks + defective_entry.after_sim.placed_blocks,
            )

            payload = json.loads(json.dumps(report.to_dict()))
            self.assertTrue(payload["simulate"])
            self.assertEqual(payload["summary"]["sim_passed_before"], 1)
            self.assertEqual(payload["summary"]["sim_passed_after"], 2)
            self.assertEqual(
                payload["summary"]["total_simulated_blocks_placed_after"],
                report.total_simulated_blocks_placed_after,
            )
            expected_sim_keys = {
                "status",
                "passed",
                "placed_blocks",
                "target_blocks",
                "world_verified",
                "supply_trips",
                "travel_distance",
                "scaffolds_placed",
                "active_scaffolds",
                "blocked_reason",
                "blocked_target",
                "elapsed_ms",
            }
            by_pid = {p["project_id"]: p for p in payload["projects"]}
            self.assertEqual(set(by_pid["clean_mini"]["before_simulation"].keys()), expected_sim_keys)
            self.assertEqual(
                by_pid["clean_mini"]["before_simulation"],
                by_pid["clean_mini"]["after_simulation"],
            )
            self.assertEqual(set(by_pid["defective_mini"]["before_simulation"].keys()), expected_sim_keys)
            self.assertEqual(set(by_pid["defective_mini"]["after_simulation"].keys()), expected_sim_keys)
            self.assertEqual(by_pid["defective_mini"]["after_simulation"]["status"], "COMPLETED")
            self.assertTrue(by_pid["defective_mini"]["after_simulation"]["passed"])
            self.assertIsNone(by_pid["air_only"]["before_simulation"])
            self.assertIsNone(by_pid["air_only"]["after_simulation"])

            md = report.to_markdown()
            self.assertIn("Survival Sim", md)
            self.assertIn("## Embodied Survival Simulation Verification", md)
            self.assertIn("COMPLETED", md)


if __name__ == "__main__":
    unittest.main()
