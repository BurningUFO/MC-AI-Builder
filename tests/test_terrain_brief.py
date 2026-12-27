import unittest
from dataclasses import replace

from src.architect.spatial_linter import SpatialLintReport, SpatialLinter
from src.buildability_audit import _build_synthetic_flat_terrain
from src.architect.terrain_brief import (
    compute_terrain_intelligence_brief,
    format_actionable_lint_repairs,
    format_terrain_brief_for_prompt,
)
from src.core.building import Building


def survey(height, *, size=17, start=-8, **fields):
    coords = range(start, start + size)
    return {
        "min": [start, -12, start], "max": [coords[-1], 24, coords[-1]],
        "surface_y": [[height(x, z) for x in coords] for z in coords],
        "standable": ["+" * size] * size, "features": [], "worksite_mode": "manual",
        **fields,
    }


def broken_cottage():
    building = Building("Four spatial defects")
    for x in range(7):
        for z in range(7):
            building.place((x, 0, z), "minecraft:stone_bricks")
            building.place((x, 4, z), "minecraft:oak_planks")
            if x in (0, 6) or z in (0, 6):
                for y in range(1, 4):
                    building.place((x, y, z), "minecraft:oak_planks")
    for x, z, facing in ((3, 0, "south"), (6, 3, "west")):
        for y, half in ((1, "lower"), (2, "upper")):
            building.place((x, y, z), "minecraft:oak_door", facing=facing, half=half, hinge="left",
                           open="false", powered="false")
    building.place((7, 0, 3), "minecraft:stone_brick_stairs", facing="west", half="bottom", shape="straight")
    building.place((5, 1, 3), "minecraft:barrel")
    building.place((1, 1, 2), "minecraft:oak_stairs", facing="south", half="bottom", shape="straight")
    building.place((1, 2, 3), "minecraft:oak_stairs", facing="south", half="bottom", shape="straight")
    building.place((1, 3, 2), "minecraft:stone_bricks")
    building.place((4, 3, 4), "minecraft:gravel")
    return building


class TerrainBriefTests(unittest.TestCase):
    def test_flat_forge_survey_has_four_clear_entries_and_no_earthwork(self):
        brief = compute_terrain_intelligence_brief(survey(lambda x, z: 0), requested_footprint=(7, 7))
        self.assertEqual((brief["min_y"], brief["max_y"], brief["median_y"], brief["relief"]), (0, 0, 0, 0))
        self.assertEqual(brief["slope_aspect"], "flat")
        self.assertEqual(brief["slope_vector"], (0.0, 0.0))
        self.assertEqual(len(brief["safe_footprints"]), 3)
        best = brief["safe_footprints"][0]
        self.assertEqual((best["origin_xz"], best["width"], best["depth"]), ((-3, -3), 7, 7))
        self.assertEqual((best["recommended_floor_y"], best["estimated_cut_cells"], best["estimated_fill_piers"]), (0, 0, 0))
        entries = [entry for entry in brief["recommended_entries"] if entry["footprint_index"] == 0]
        self.assertEqual({entry["outward_dir"]: entry["threshold"] for entry in entries}, {
            "north": (0, 0, -3), "south": (0, 0, 3), "west": (-3, 0, 0), "east": (3, 0, 0),
        })
        self.assertTrue(all(entry["step_delta"] == 0 and len(entry["clear_run_xz"]) == 3 for entry in entries))

    def test_steep_hillside_avoids_tree_canopy_protected_chest_and_hazard(self):
        features = [[0, 0, 1, 7, "logs", "minecraft:oak_log"], [1, 0, 5, 7, "leaves", "minecraft:oak_leaves"],
                    [-1, 0, 1, 1, "protected", "minecraft:chest"], [2, 2, 4, 5, "hazard", "minecraft:water"]]
        field = survey(lambda x, z: x // 2, features=features, worksite_mode="terrain", limits={"max_excavation": 10})
        brief = compute_terrain_intelligence_brief(field, requested_footprint=(7, 7))
        self.assertGreaterEqual(brief["relief"], 5)
        self.assertEqual(brief["slope_vector"], (0.5, 0.0))
        self.assertEqual(brief["slope_aspect"], "steep_west_downslope")
        self.assertEqual(len(brief["safe_footprints"]), 3)
        blocked = {(x, z) for x, z, *_ in features}
        for pad in brief["safe_footprints"]:
            x, z = pad["origin_xz"]
            footprint = {(i, j) for i in range(x, x + 7) for j in range(z, z + 7)}
            self.assertTrue(footprint.isdisjoint(blocked))
            actual_cut = sum(max(0, i // 2 - pad["recommended_floor_y"]) for i, _ in footprint)
            self.assertEqual(pad["estimated_cut_cells"], actual_cut)
            self.assertLessEqual(actual_cut, 10)
        best_entry = brief["recommended_entries"][0]
        self.assertEqual(best_entry["step_delta"], 0)
        self.assertIn(best_entry["outward_dir"], {"north", "south", "east"})
        self.assertTrue(set(best_entry["clear_run_xz"]).isdisjoint(blocked))

    def test_three_dimensional_offsets_and_partial_grids(self):
        brief = compute_terrain_intelligence_brief({"min": [-4, 35, -6], "size": [4, 2],
                                                   "surface_y": [[-3, None], None, [-1, 0, 1]]})
        self.assertEqual(brief["min_y"], -3)
        self.assertEqual(brief["median_y"], -0.5)
        self.assertEqual(brief["relief"], 4)
        self.assertEqual(brief["slope_vector"], (1.0, 0.0))
        self.assertEqual(brief["safe_footprints"], [])
        shifted = compute_terrain_intelligence_brief(survey(lambda x, z: 2, min=[25, -30]), requested_footprint=(7, 7))
        self.assertEqual(shifted["safe_footprints"][0]["origin_xz"], (25, -20))
        self.assertEqual(shifted["recommended_entries"][0]["floor_y"], 2)

    def test_missing_terrain_uses_unknown_relief_and_still_budgets_stock(self):
        for field in (None, {}, {"min": [0], "surface_y": [[None, "bad", True]]}):
            with self.subTest(field=field):
                brief = compute_terrain_intelligence_brief(field, warehouse_items={"stone_bricks": 140})
                self.assertIsNone(brief["relief"])
                self.assertEqual(brief["slope_aspect"], "unknown")
                self.assertEqual(brief["safe_footprints"], [])
                self.assertEqual(brief["recommended_entries"], [])
                self.assertEqual(brief["material_budget"]["feasible_total_blocks"], 140)

    def test_clearance_modes_and_cell_budgets_count_voxels_once(self):
        rows = [[0, 0, 1, 2], [0, 0, 2, 3]]
        field = survey(lambda x, z: 0, size=7, start=-3, plants=rows, low_plants=rows,
                       features=[[1, 0, 1, 1, "logs", "oak_log"]], worksite_mode="trees")
        for limits in ({"max_vegetation_clearance": 2}, {"max_excavation": 3}, {"max_tree_clearance": 0}):
            with self.subTest(limits=limits):
                brief = compute_terrain_intelligence_brief(dict(field, limits=limits), requested_footprint=(7, 7))
                self.assertEqual(brief["safe_footprints"], [])
        manual = compute_terrain_intelligence_brief(dict(field, worksite_mode="manual"), requested_footprint=(7, 7))
        self.assertEqual(manual["safe_footprints"], [])
        allowed = compute_terrain_intelligence_brief(dict(field, limits={"max_excavation": 4}), requested_footprint=(7, 7))
        self.assertEqual(allowed["safe_footprints"][0]["estimated_cut_cells"], 4)

    def test_one_and_two_block_approaches_include_exact_stair_and_support(self):
        for first_height in (1, 0):
            with self.subTest(first_height=first_height):
                field = survey(lambda x, z: 2 if x >= 0 else first_height if x == -1 else 1,
                               size=10, start=-3, limits={"max_pier_height": 0})
                field["surface_y"] = field["surface_y"][:7]
                field["standable"] = field["standable"][:7]
                field["max"][2] = 3
                brief = compute_terrain_intelligence_brief(field, requested_footprint=(7, 7))
                entry = brief["recommended_entries"][0]
                self.assertEqual(entry["threshold"], (0, 2, 0))
                self.assertEqual(entry["exterior_landing_xz"], (-2, 0))
                self.assertEqual(entry["exterior_ground_y"], first_height)
                self.assertEqual(entry["step_delta"], 2 - first_height)
                self.assertEqual(entry["exterior_step"], (-1, 2, 0))
                self.assertEqual(entry["step_facing"], "east")
                self.assertEqual(entry.get("exterior_foundation_step"), (-1, 1, 0) if first_height == 0 else None)
                building = Building("West approach")
                for x in (0, 1):
                    building.place((x, 2, 0), "minecraft:stone_bricks")
                for y, half in ((3, "lower"), (4, "upper")):
                    building.place((0, y, 0), "minecraft:oak_door", facing="east", half=half, hinge="left",
                                   open="false", powered="false")
                if first_height == 0:
                    building.place(entry["exterior_foundation_step"], "minecraft:stone_bricks")
                building.place(entry["exterior_step"], "minecraft:stone_brick_stairs", facing="east", half="bottom")
                report = SpatialLinter.lint(building, terrain=field, landings=[(-2, 2, 0), (1, 3, 0)])
                self.assertFalse({"entry_step_gap", "obstructed_doorway", "unreachable_landing"} & report.codes())

    def test_numeric_headroom_must_allow_the_raised_step_and_two_air_blocks(self):
        field = survey(lambda x, z: 2 if x >= 0 else 1, size=9, start=-2,
                       headroom=[[2] * 9 for _ in range(9)], limits={"max_pier_height": 0})
        brief = compute_terrain_intelligence_brief(field, requested_footprint=(7, 7))
        self.assertFalse(any(entry["outward_dir"] == "west" for entry in brief["recommended_entries"]))
        for row in field["headroom"]:
            row[1] = 3
        brief = compute_terrain_intelligence_brief(field, requested_footprint=(7, 7))
        self.assertTrue(any(entry["outward_dir"] == "west" and entry["step_delta"] == 1
                            for entry in brief["recommended_entries"]))

    def test_door_run_rejects_blocked_or_unknown_exterior_columns(self):
        field = survey(lambda x, z: 0, size=11, start=-5, limits={"max_pier_height": 0},
                       features=[[4, j, 1, 1, "facility", "chest"] for j in range(-2, 3)])
        field["standable"] = ["+++++?+++++"] * 2 + ["+++++++++++"] * 9
        field["surface_y"][8][5] = None
        brief = compute_terrain_intelligence_brief(field, requested_footprint=(7, 7))
        first_entries = [e for e in brief["recommended_entries"] if e["footprint_index"] == 0]
        self.assertTrue(first_entries)
        self.assertTrue(all((4, 0) not in e["clear_run_xz"] and (0, 3) not in e["clear_run_xz"]
                            and (0, -4) not in e["clear_run_xz"] for e in first_entries))

    def test_survival_budget_roles_tiers_family_ranking_and_palette(self):
        items = {"spruce_planks": 280, "minecraft:stone_bricks": 192, "spruce_log": 90,
                 "dark_oak_stairs": 12, "stone_brick_stairs": 128, "stone_brick_slab": 31,
                 "oak_door": 4, "glass_pane": 32, "lantern": 5, "bookshelf": 8, "sand": 64,
                 "diamond_pickaxe": 1, "unused:deepslate": 999, "gravel": -1}
        budget = compute_terrain_intelligence_brief(None, warehouse_items=items,
                                                    palette=[i for i in items if i != "unused:deepslate"])["material_budget"]
        self.assertEqual(budget["feasible_total_blocks"], 733)
        self.assertEqual(set(budget["primary_candidates"]), {
            "minecraft:spruce_planks", "minecraft:stone_bricks", "minecraft:stone_brick_stairs",
        })
        self.assertEqual(budget["families"]["primary_timber_planks_logs"][0],
                         {"family": "minecraft:spruce", "count": 370, "tier": "abundant"})
        self.assertEqual(budget["roles"]["fenestration_and_doors"][0]["tier"], "moderate")
        self.assertEqual([row["item_id"] for row in budget["roles"]["lighting_and_furnishing"]],
                         ["minecraft:bookshelf", "minecraft:lantern"])
        self.assertTrue(any("dark_oak_stairs x12" in warning and "never use for main walls or roof" in warning
                            for warning in budget["warnings"]))

    def test_prompt_length_keeps_whole_high_priority_coordinates(self):
        brief = compute_terrain_intelligence_brief(survey(lambda x, z: 0), requested_footprint=(7, 7),
                                                    warehouse_items={"stone_bricks": 128, "dark_oak_stairs": 12})
        prompt = format_terrain_brief_for_prompt(brief)
        self.assertLessEqual(len(prompt), 1500)
        self.assertIn("XZ=(-3,-3)", prompt)
        self.assertIn("(-3,0,0)", prompt)
        self.assertIn("dark_oak_stairs x12", prompt)
        short = format_terrain_brief_for_prompt(brief, max_chars=245)
        self.assertLessEqual(len(short), 245)
        self.assertIn("XZ=(-3,-3)", short)
        self.assertTrue(short.startswith("[TERRAIN & LOGISTICS INTELLIGENCE BRIEF]"))
        self.assertEqual(format_terrain_brief_for_prompt(brief, max_chars=0), "")
        self.assertEqual(len(format_terrain_brief_for_prompt(brief, max_chars=4)), 4)
        self.assertEqual(prompt, format_terrain_brief_for_prompt(brief))

    def test_real_multi_issue_lint_report_gets_coordinate_exact_repairs(self):
        building = broken_cottage()
        original = dict(building.blocks)
        terrain = _build_synthetic_flat_terrain(*building.bounds(), -1)
        report = SpatialLinter.lint(building, terrain=terrain, ground_y=-1, landings=[(3, 0, -2), (3, 1, 1)])
        self.assertTrue({"entry_step_gap", "stair_headroom", "obstructed_doorway", "floating_gravity_block"} <= report.codes())
        output = format_actionable_lint_repairs(building, report, max_items=4)
        for line, coords, fix in (("entry_step_gap", "(3,0,-1)", "facing=south"),
                                  ("stair_headroom", "(1,3,2)", "clear"),
                                  ("door_obstruction", "(5,1,3)", "clear"),
                                  ("floating_gravity_block", "(4,2,4)", "support")):
            with self.subTest(code=line):
                related = next(item for item in output.splitlines() if item.startswith(f"- {line}"))
                self.assertIn(coords, related)
                self.assertIn(fix, related)
        self.assertEqual(len(output.splitlines()), 5)
        self.assertEqual(building.blocks, original)

    def test_repair_formatter_accepts_door_alias_and_lints_when_report_missing(self):
        building = broken_cottage()
        report = SpatialLinter.lint(building, ground_y=-1)
        door = next(d for d in report.defects if d.code == "obstructed_doorway")
        alias = SpatialLintReport(False, (replace(door, code="door_obstruction"),), 0.0)
        self.assertIn("door_obstruction at (6,1,3): clear block at (5,1,3)",
                      format_actionable_lint_repairs(building, alias, max_items=1))
        self.assertIn("floating_gravity_block", format_actionable_lint_repairs(building))
        self.assertEqual(format_actionable_lint_repairs(Building("empty")), "")
        self.assertEqual(format_actionable_lint_repairs(building, alias, max_items=0), "")


if __name__ == "__main__":
    unittest.main()
