"""Offline unit tests for Track B: Sub-20ms SpatialLinter, High-Level Primitives, and 3-in-1 Surgical Revisions."""

from dataclasses import asdict
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from src.architect.codex_provider import MODULE_FIELDS
from src.architect.design import DesignError, VoxelDesign
from src.architect.runtime import SessionStore
from src.architect.spatial_linter import SpatialLinter, local_terrain_surface
from src.architect.surgical import apply_edit, replace_blocks as surgical_replace_blocks
from src.architect.terrain_design import (
    ARTIFACTS,
    apply_patch,
    build_candidate,
    compile_sections,
    decode,
    handle,
    json_hash,
    schema,
    verify_effect,
)
from src.construction.plan import make_plan
from src.core.building import Building, write_json

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "m11_manor"


def _load_m11_fixtures():
    blueprint = json.loads((FIXTURES / "manor_blueprint.json").read_text(encoding="utf-8"))
    terrain = json.loads((FIXTURES / "terrain_snapshot.json").read_text(encoding="utf-8"))
    repro_0 = json.loads((FIXTURES / "revision_repros" / "m11-revision-repro-0.json").read_text(encoding="utf-8"))
    repro_1 = json.loads((FIXTURES / "revision_repros" / "m11-revision-repro-1.json").read_text(encoding="utf-8"))
    tower_ctx = json.loads(
        (FIXTURES / "revision_repros" / "round_tower_revision_context.json").read_text(encoding="utf-8")
    )
    stairs_patch = json.loads(
        (FIXTURES / "revision_repros" / "north_entry_stairs_patch.json").read_text(encoding="utf-8")
    )
    return blueprint, terrain, repro_0, repro_1, tower_ctx, stairs_patch


def _base_valid_two_storey_modules():
    """Construct a clean, walkable two-storey house with exterior ground access, paired door, and open stairwell."""
    return [
        # Ground floor deck y=0
        {"mode": "fill", "from": [-4, 0, -4], "to": [4, 0, 4], "block": "minecraft:stone_bricks"},
        # Perimeter walls y=1..8
        {"mode": "shell", "from": [-4, 1, -4], "to": [4, 8, 4], "block": "minecraft:spruce_planks"},
        {"mode": "erase", "from": [-3, 1, -3], "to": [3, 8, 3]},
        # Second floor deck y=4
        {"mode": "fill", "from": [-3, 4, -3], "to": [3, 4, 3], "block": "minecraft:spruce_planks"},
        # Stairwell cutout on y=4 for ascending stairs along west wall x=-3, z=-2..1
        {"mode": "erase", "from": [-3, 4, -2], "to": [-3, 4, 1]},
        # Ascending stairs from y=1 (z=-2) to y=4 (z=1) facing south (supported laterally by x=-4 wall)
        {"mode": "fill", "from": [-3, 1, -2], "to": [-3, 1, -2], "block": "minecraft:spruce_stairs",
         "properties": {"facing": "south", "half": "bottom"}},
        {"mode": "fill", "from": [-3, 2, -1], "to": [-3, 2, -1], "block": "minecraft:spruce_stairs",
         "properties": {"facing": "south", "half": "bottom"}},
        {"mode": "fill", "from": [-3, 3, 0], "to": [-3, 3, 0], "block": "minecraft:spruce_stairs",
         "properties": {"facing": "south", "half": "bottom"}},
        {"mode": "fill", "from": [-3, 4, 1], "to": [-3, 4, 1], "block": "minecraft:spruce_stairs",
         "properties": {"facing": "south", "half": "bottom"}},
        # Front paired door at (0, 1..2, -4)
        {"mode": "door", "from": [0, 1, -4], "to": [0, 2, -4], "block": "minecraft:spruce_door", "facing": "north"},
        # Roof at y=9
        {"mode": "roof", "style": "gable", "from": [-4, 9, -4], "to": [4, 9, 4],
         "block": "minecraft:spruce_planks", "overhang": 1, "hollow": True},
    ]


class TrackBSpatialLinterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (
            cls.blueprint,
            cls.terrain,
            cls.repro_0,
            cls.repro_1,
            cls.tower_ctx,
            cls.stairs_patch,
        ) = _load_m11_fixtures()
        cls.materials = cls.blueprint["available_mod_blocks"]
        cls.manor_building = Building.read(FIXTURES / "manor_blueprint.json")

    def test_m11_manor_5973_blocks_lints_cleanly_under_20ms(self):
        self.assertEqual(len(self.manor_building.blocks), 5973)
        # Warm-up run + timed runs
        first = SpatialLinter.lint(
            self.manor_building,
            terrain=self.terrain,
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
            landings=self.blueprint["landings"],
            excavation=self.blueprint["terrain"]["excavation"],
            sections=self.blueprint["sections"],
        )
        self.assertTrue(first.ok, first.format_feedback())
        self.assertEqual(first.errors, ())

        samples = []
        for _ in range(5):
            rep = SpatialLinter.lint(
                self.manor_building,
                terrain=self.terrain,
                origin=self.blueprint["origin"],
                rotation=self.blueprint["rotation"],
                landings=self.blueprint["landings"],
                excavation=self.blueprint["terrain"]["excavation"],
                sections=self.blueprint["sections"],
            )
            self.assertTrue(rep.ok)
            samples.append(rep.elapsed_ms)
        self.assertLess(median(samples), 20.0, f"Expected <20ms median lint latency on M11, got {samples}")
        self.assertLess(samples[-1], 20.0, f"Expected <20ms single lint latency on M11, got {samples[-1]:.2f}ms")

    def test_baseline_two_storey_house_passes_linter_cleanly(self):
        design = VoxelDesign.edit({"name": "Clean two storey", "modules": _base_valid_two_storey_modules(), "lighting": "none"})
        report = design.lint(landings=[[0, 1, -5], [0, 1, 0], [1, 5, 2]])
        self.assertTrue(report.ok, report.format_feedback())
        self.assertEqual(report.errors, ())
        self.assertLess(report.elapsed_ms, 20.0)

    def test_defect_01_m11_pre_fix_north_gate_stair_1block_jump_gap_caught_at_z_minus_8(self):
        pre_sections = [s for s in self.blueprint["sections"] if s["id"] != "entry_stair_grade"]
        pre_model, _, _ = compile_sections(self.blueprint["name"], pre_sections, self.materials)
        self.assertEqual(len(pre_model.blocks), 5967)
        pre_plan = make_plan(
            pre_model,
            building_id=self.blueprint["building_id"],
            version=1,
            origin=tuple(self.blueprint["origin"]),
            rotation=self.blueprint["rotation"],
        )
        self.assertEqual(pre_plan["model_sha256"], self.stairs_patch["before_model_sha256"])

        report = SpatialLinter.lint(
            pre_model,
            terrain=self.terrain,
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
            landings=self.blueprint["landings"],
            excavation=self.blueprint["terrain"]["excavation"],
            sections=pre_sections,
        )
        self.assertFalse(report.ok)
        gap_defects = [d for d in report.errors if d.code == "entry_step_gap"]
        self.assertTrue(gap_defects, f"Expected entry_step_gap, got {report.defects}")
        gap = gap_defects[0]
        self.assertIn(gap.position, {(-1, 0, -8), (0, 0, -8)})
        self.assertEqual(gap.details["gap_blocks"], 1.0)
        self.assertIn(gap.details["to"], ([-1, 1, -7], [0, 1, -7]))
        self.assertIn("0.5", gap.hint)
        self.assertIn("unreachable_landing", report.codes())

    def test_defect_02_stair_head_bonk_caught_with_exact_coordinates(self):
        modules = [m for m in _base_valid_two_storey_modules() if m != {"mode": "erase", "from": [-3, 4, -2], "to": [-3, 4, 1]}]
        # Leave only [-3, 4, 1] open so lower stairs hit the y=4 floor slab above them
        modules.append({"mode": "erase", "from": [-3, 4, 1], "to": [-3, 4, 1]})
        design = VoxelDesign.edit({"name": "Head bonk house", "modules": modules, "lighting": "none"})
        report = design.lint(landings=[[0, 1, -5], [0, 1, 0], [1, 5, 2]])
        self.assertFalse(report.ok)
        bonks = [d for d in report.errors if d.code == "stair_headroom"]
        self.assertTrue(bonks)
        self.assertIn(bonks[0].position, {(-3, 1, -2), (-3, 2, -1), (-3, 3, 0)})
        self.assertIn("碰头", bonks[0].message)
        self.assertIn("净空", bonks[0].hint)

    def test_defect_03_furniture_blocked_doorway_caught(self):
        modules = [
            *_base_valid_two_storey_modules(),
            {"mode": "fill", "from": [0, 1, -3], "to": [0, 1, -3], "block": "handcrafted:spruce_table"},
        ]
        mod_blocks = {"handcrafted:spruce_table": {"properties": {"color": "none", "shape": "single", "waterlogged": "false"}}}
        design = VoxelDesign.edit({"name": "Blocked door house", "modules": modules, "lighting": "none"})
        report = design.lint(mod_blocks, landings=[[0, 1, -5], [0, 1, 0], [1, 5, 2]])
        self.assertFalse(report.ok)
        blocked = [d for d in report.errors if d.code == "obstructed_doorway"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0].position, (0, 1, -4))
        self.assertEqual(blocked[0].details["blocker_position"], [0, 1, -3])
        self.assertEqual(blocked[0].details["blocker"], "handcrafted:spruce_table")
        self.assertIn("家具", blocked[0].hint)

    def test_defect_04_isolated_second_floor_caught(self):
        modules = [
            m for m in _base_valid_two_storey_modules()
            if not (m.get("block") == "minecraft:spruce_stairs" or m == {"mode": "erase", "from": [-3, 4, -2], "to": [-3, 4, 1]})
        ]
        design = VoxelDesign.edit({"name": "No stairs house", "modules": modules, "lighting": "none"})
        report = design.lint(landings=[[0, 1, -5], [0, 1, 0]])
        self.assertFalse(report.ok)
        isolated = [d for d in report.errors if d.code == "isolated_floor"]
        self.assertTrue(isolated)
        self.assertEqual(isolated[0].position[1], 5)
        self.assertIn("楼梯", isolated[0].hint)

    def test_defect_05_floating_gravel_caught(self):
        design = VoxelDesign.edit({"name": "Gravel test", "modules": _base_valid_two_storey_modules(), "lighting": "none"})
        building = design.building()
        building.place((2, 3, 2), "minecraft:gravel")
        report = SpatialLinter.lint(building)
        self.assertFalse(report.ok)
        grav = [d for d in report.errors if d.code == "floating_gravity_block"]
        self.assertEqual(len(grav), 1)
        self.assertEqual(grav[0].position, (2, 3, 2))
        self.assertIn("minecraft:gravel", grav[0].message)
        self.assertIn("[2, 2, 2]", grav[0].hint)

    def test_defect_06_floating_sand_and_concrete_powder_caught(self):
        design = VoxelDesign.edit({"name": "Sand test", "modules": _base_valid_two_storey_modules(), "lighting": "none"})
        building = design.building()
        building.place((-1, 3, 1), "minecraft:sand")
        building.place((1, 6, 1), "minecraft:red_sand")
        building.place((2, 6, -1), "minecraft:white_concrete_powder")
        report = SpatialLinter.lint(building)
        self.assertFalse(report.ok)
        grav_positions = {d.position for d in report.errors if d.code == "floating_gravity_block"}
        self.assertEqual(grav_positions, {(-1, 3, 1), (1, 6, 1), (2, 6, -1)})

    def test_defect_07_excessive_overhang_cantilever_caught(self):
        modules = [
            *_base_valid_two_storey_modules(),
            # 7-block unsupported horizontal cantilever projecting east from x=5..11 at y=5
            {"mode": "fill", "from": [5, 5, 0], "to": [11, 5, 1], "block": "minecraft:spruce_planks"},
        ]
        design = VoxelDesign.edit({"name": "Cantilever house", "modules": modules, "lighting": "none"})
        report = design.lint()
        self.assertFalse(report.ok)
        cantilevers = [d for d in report.errors if d.code == "excessive_cantilever"]
        self.assertEqual(len(cantilevers), 1)
        self.assertEqual(cantilevers[0].position[0], 11)
        self.assertEqual(cantilevers[0].details["cantilever_span"], 7)
        self.assertIn("悬挑", cantilevers[0].hint)

    def test_defect_08_mismatched_half_door_caught(self):
        modules = [m for m in _base_valid_two_storey_modules() if m.get("mode") != "door"]
        # Place only lower half of door without upper half
        modules.append({
            "mode": "fill", "from": [0, 1, -4], "to": [0, 1, -4], "block": "minecraft:spruce_door",
            "properties": {"facing": "north", "half": "lower", "hinge": "left", "open": "false", "powered": "false"},
        })
        modules.append({"mode": "erase", "from": [0, 2, -4], "to": [0, 2, -4]})
        design = VoxelDesign.edit({"name": "Broken door house", "modules": modules, "lighting": "none"})
        report = design.lint()
        self.assertFalse(report.ok)
        door_errs = [d for d in report.errors if d.code == "mismatched_door"]
        self.assertEqual(len(door_errs), 1)
        self.assertEqual(door_errs[0].position, (0, 1, -4))
        self.assertIn("upper", door_errs[0].hint)

    def test_defect_09_landing_over_void_caught(self):
        design = VoxelDesign.edit({"name": "Void landing", "modules": _base_valid_two_storey_modules(), "lighting": "none"})
        report = design.lint(landings=[[0, 1, -5], [9, 6, -9]])
        self.assertFalse(report.ok)
        void_errs = [d for d in report.errors if d.code == "landing_over_void"]
        self.assertEqual(len(void_errs), 1)
        self.assertEqual(void_errs[0].position, (9, 6, -9))
        self.assertIn("[9, 5, -9]", void_errs[0].hint)

    def test_defect_10_sealed_ground_room_caught(self):
        modules = [
            *_base_valid_two_storey_modules(),
            # Partition off east half (x=1..3, z=-3..3) on ground floor y=1..3 with no door
            {"mode": "fill", "from": [1, 1, -3], "to": [1, 3, 3], "block": "minecraft:stone_bricks"},
        ]
        design = VoxelDesign.edit({"name": "Sealed room house", "modules": modules, "lighting": "none"})
        report = design.lint(landings=[[0, 1, -5], [-1, 1, 0], [-1, 5, 2]])
        self.assertFalse(report.ok)
        sealed = [d for d in report.errors if d.code == "sealed_room"]
        self.assertEqual(len(sealed), 1)
        self.assertIn(sealed[0].position[0], (2, 3))
        self.assertEqual(sealed[0].position[1], 1)
        self.assertIn("门洞", sealed[0].hint)

    def test_defect_11_floating_structure_cluster_caught(self):
        modules = [
            *_base_valid_two_storey_modules(),
            {"mode": "fill", "from": [8, 6, 8], "to": [9, 6, 9], "block": "minecraft:stone_bricks"},
        ]
        design = VoxelDesign.edit({"name": "Floating turret", "modules": modules, "lighting": "none"})
        report = design.lint()
        self.assertFalse(report.ok)
        floating = [d for d in report.errors if d.code == "floating_structure"]
        self.assertEqual(len(floating), 1)
        self.assertEqual(floating[0].position, (8, 6, 8))
        self.assertIn("drop_to_ground", floating[0].hint)

    def test_online_terrain_handle_precheck_blocks_defect_before_forge_stage_and_blender(self):
        # First decision has a sealed ground room (missing doorway), second fixes it with a door module
        bad_design = {
            "action": "design",
            "reason": "初稿封闭小屋",
            "name": "Slope cottage",
            "placement": {"origin": [0, 0, 0], "rotation": 0, "footprint": {"from": [-3, 1, -3], "to": [3, 1, 3]}},
            "sections": [
                {
                    "id": "foundation_piers",
                    "role": "foundation",
                    "modules": [{"mode": "drop_to_ground", "from": [-3, 0, -3], "to": [3, 0, 3],
                                 "block": "minecraft:cobblestone", "hollow": True}],
                },
                {
                    "id": "cabin_body",
                    "role": "structure",
                    "modules": [
                        {"mode": "fill", "from": [-3, 1, -3], "to": [3, 1, 3], "block": "minecraft:spruce_planks"},
                        {"mode": "shell", "from": [-3, 2, -3], "to": [3, 4, 3], "block": "minecraft:spruce_planks"},
                        {"mode": "erase", "from": [-2, 2, -2], "to": [2, 4, 2]},
                        {"mode": "roof", "style": "gable", "from": [-3, 5, -3], "to": [3, 5, 3],
                         "block": "minecraft:spruce_planks", "overhang": 1, "hollow": True},
                    ],
                },
            ],
            "excavation": [],
            "landings": [[0, -1, -11], [0, 2, 0]],
        }
        good_design = {
            **bad_design,
            "sections": [
                bad_design["sections"][0],
                {
                    "id": "entry_steps",
                    "role": "foundation",
                    "modules": [
                        {"mode": "drop_to_ground", "from": [0, -1, -6], "to": [0, -1, -6], "block": "minecraft:stone_brick_stairs",
                         "properties": {"facing": "south", "half": "bottom"}},
                        {"mode": "drop_to_ground", "from": [0, 0, -5], "to": [0, 0, -5], "block": "minecraft:stone_brick_stairs",
                         "properties": {"facing": "south", "half": "bottom"}},
                        {"mode": "drop_to_ground", "from": [0, 1, -4], "to": [0, 1, -4], "block": "minecraft:stone_brick_stairs",
                         "properties": {"facing": "south", "half": "bottom"}},
                    ],
                },
                {
                    **bad_design["sections"][1],
                    "modules": [
                        *bad_design["sections"][1]["modules"],
                        {"mode": "door", "from": [0, 2, -3], "to": [0, 3, -3],
                         "block": "minecraft:spruce_door", "facing": "north"},
                    ],
                },
            ],
        }
        flat_terrain = {
            "min": [-12, -5, -12],
            "max": [12, 10, 12],
            "surface_y": [[-2 for _ in range(25)] for _ in range(25)],
            "surface_block": [["minecraft:grass_block" for _ in range(25)] for _ in range(25)],
            "features": [],
        }

        with TemporaryDirectory() as temp:
            identifier = str(uuid4())
            runtime = Mock(store=SessionStore(Path(temp)), projects=None, share_observations=False,
                           clean=str, render_mode="skip", blender=None)
            runtime.proposal_id.return_value = identifier
            runtime.client.survey.return_value = flat_terrain
            runtime.client.stage.side_effect = lambda _, mode, plan, **kwargs: {
                "new_version": {"origin": plan["origin"], "rotation": plan["rotation"]},
                "changes": [],
                "terrain_sha256": json_hash(plan["terrain"]),
                "terrain": {"foundation_contacts": [], "structure_blocks": 120, "foundation_blocks": 40},
            }
            runtime.provider.terrain_with_metrics.side_effect = [
                (bad_design, {}),
                (good_design, {}),
                ({"action": "pass", "reason": "审阅通过"}, {}),
            ]

            def mock_render(_, folder, _field, _mark, _plan, report):
                write_json(folder / "review.json", report)
                for name in ARTIFACTS:
                    (folder / name).write_bytes(b"ok")
                return ARTIFACTS

            request = {
                "request_id": str(uuid4()),
                "terrain_design": "new",
                "suggested_origin": [100, 70, 100],
                "player_id": "tester",
            }
            with patch("src.architect.terrain_design.render", side_effect=mock_render) as render_spy:
                handle(runtime, request, "在平缓坡地建一座木屋")

            # Stage was NOT called on bad_design (only 1 "check" stage + 1 final "new" publish stage = 2 total)!
            self.assertEqual(runtime.client.stage.call_count, 2)
            self.assertEqual(render_spy.call_count, 1)
            second_call_ctx = runtime.provider.terrain_with_metrics.call_args_list[1].args[1]
            self.assertIn("空间与结构预检未通过", second_call_ctx["validation"])


class TrackBPrimitivesAndSurgicalRevisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (
            cls.blueprint,
            cls.terrain,
            cls.repro_0,
            cls.repro_1,
            cls.tower_ctx,
            cls.stairs_patch,
        ) = _load_m11_fixtures()
        cls.materials = cls.blueprint["available_mod_blocks"]

    def test_m11_round_tower_glass_swap_via_module_patch_and_replace_blocks(self):
        expected_hash = self.tower_ctx["candidate_model_sha256"]
        expected_cells = {tuple(pt) for pt in self.tower_ctx["changed_cells"]}
        before_model, before_owners, _ = compile_sections(
            self.blueprint["name"], self.blueprint["sections"], self.materials
        )

        # 1. Replay official m11-revision-repro-0.json & m11-revision-repro-1.json
        for repro in (self.repro_0, self.repro_1):
            edited, count = apply_patch(self.blueprint, repro, self.materials)
            self.assertEqual(count, 24)
            after_model, plan = build_candidate(
                edited,
                self.materials,
                plan_id=self.tower_ctx["candidate_plan"],
                building_id=self.blueprint["building_id"],
                version=self.tower_ctx["candidate_version"],
                origin=self.blueprint["origin"],
                rotation=self.blueprint["rotation"],
            )
            self.assertEqual(plan["model_sha256"], expected_hash)
            diff_cells = {pos for pos in before_model.blocks if before_model.blocks[pos] != after_model.blocks[pos]}
            self.assertEqual(diff_cells, expected_cells)

        # 2. Replay via lightweight replace_blocks by section + wildcard (without rewriting 9 tower modules)
        patch_by_section = decode(
            json.dumps({
                "action": "edit",
                "reason": "仅通过 replace_blocks 将圆塔淡蓝玻璃替换为蓝色玻璃。",
                "name": None,
                "placement": None,
                "sections": None,
                "replace_blocks": [
                    {
                        "section": "round_tower",
                        "box": None,
                        "match": "*light_blue_stained_glass",
                        "where": None,
                        "block": "minecraft:blue_stained_glass",
                        "properties": None,
                    }
                ],
                "seam_override": None,
                "excavation": None,
                "landings": None,
                "observe": None,
                "views": None,
            }),
            "edit",
        )
        edited_rb, count_rb = apply_patch(self.blueprint, patch_by_section, self.materials)
        self.assertEqual(count_rb, 24)
        _, plan_rb = build_candidate(
            edited_rb,
            self.materials,
            plan_id=self.tower_ctx["candidate_plan"],
            building_id=self.blueprint["building_id"],
            version=self.tower_ctx["candidate_version"],
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
        )
        self.assertEqual(plan_rb["model_sha256"], expected_hash)

        # 3. Replay via bounding box + where predicate without naming section
        edited_box, count_box = apply_patch(
            self.blueprint,
            {
                "replace_blocks": [
                    {
                        "box": {"from": [-14, 2, 10], "to": [-9, 15, 15]},
                        "match": "minecraft:light_blue_stained_glass",
                        "where": "(y-2)%4<2",
                        "block": "minecraft:blue_stained_glass",
                    }
                ]
            },
            self.materials,
        )
        self.assertEqual(count_box, 24)
        _, plan_box = build_candidate(
            edited_box,
            self.materials,
            plan_id=self.tower_ctx["candidate_plan"],
            building_id=self.blueprint["building_id"],
            version=self.tower_ctx["candidate_version"],
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
        )
        self.assertEqual(plan_box["model_sha256"], expected_hash)

        # 4. Direct in-place surgical.replace_blocks on Building
        cloned = Building.read(FIXTURES / "manor_blueprint.json")
        _, changed_list = surgical_replace_blocks(
            cloned,
            {"section": "round_tower", "match": "minecraft:light_blue_stained_glass", "block": "minecraft:blue_stained_glass"},
            owners=before_owners,
            available_mod_blocks=self.materials,
        )
        self.assertEqual(set(changed_list), expected_cells)
        direct_plan = make_plan(
            cloned,
            building_id=self.blueprint["building_id"],
            version=2,
            origin=tuple(self.blueprint["origin"]),
            rotation=self.blueprint["rotation"],
        )
        self.assertEqual(direct_plan["model_sha256"], expected_hash)

    def test_m11_north_entry_stairs_cross_section_patch_passes_first_attempt_with_seam_override(self):
        # Reconstruct pre-reflection M11 (5,967 blocks, before entry_stair_grade)
        pre_blueprint = {
            **self.blueprint,
            "sections": [s for s in self.blueprint["sections"] if s["id"] != "entry_stair_grade"],
        }
        pre_model, _, _ = compile_sections(pre_blueprint["name"], pre_blueprint["sections"], self.materials)
        raw_rejected_patch = self.stairs_patch["rejected_attempt"]["proposed_patch"]

        # Without seam_override, touching stone_piers is rejected
        with self.assertRaisesRegex(DesignError, "未选中"):
            apply_patch(pre_blueprint, raw_rejected_patch, self.materials)

        # With section-level seam_override, passes 100% on the first attempt!
        section_with_seam = {
            **raw_rejected_patch["sections"][0],
            "seam_override": ["stone_piers"],
        }
        patch_with_seam = {**raw_rejected_patch, "sections": [section_with_seam]}
        edited, changed_count = apply_patch(pre_blueprint, patch_with_seam, self.materials)
        self.assertEqual(changed_count, 12)  # 6 cobblestone backing seam overrides + 6 elevated stairs

        after_model, _ = build_candidate(
            edited,
            self.materials,
            plan_id=str(uuid4()),
            building_id=self.blueprint["building_id"],
            version=1,
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
        )
        proof = verify_effect(self.stairs_patch["issue"]["effect"], pre_model, after_model, {}, {})
        self.assertEqual((proof["before"], proof["after"]), (0, 2))

        # Verify SpatialLinter now passes 100% on the seam-overridden north gate!
        lint_after = SpatialLinter.lint(
            after_model,
            terrain=self.terrain,
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
            landings=edited["landings"],
            excavation=self.blueprint["terrain"]["excavation"],
            sections=edited["sections"],
        )
        self.assertTrue(lint_after.ok, lint_after.format_feedback())

        # Also passes when seam_override=True is passed via apply_patch on full manor_blueprint
        edited_post, changed_post = apply_patch(
            self.blueprint, raw_rejected_patch, self.materials, seam_override=True
        )
        self.assertEqual(changed_post, 6)
        self.assertTrue(edited_post["sections"])

        # Guardrails: cap exceeded or unauthorized target section must still fail
        with self.assertRaisesRegex(DesignError, "上限"):
            apply_patch(pre_blueprint, raw_rejected_patch, self.materials, seam_override=4)
        with self.assertRaisesRegex(DesignError, "未授权"):
            apply_patch(pre_blueprint, raw_rejected_patch, self.materials, seam_override=["decks"])

    def test_high_level_primitives_roof_courses_drop_to_ground_door_and_window_group(self):
        # Ensure terrain_design.schema builds cleanly with MODULE_FIELDS
        built_schema = schema("design", MODULE_FIELDS)
        self.assertEqual(built_schema["type"], "object")
        edit_schema = schema("edit", MODULE_FIELDS)
        self.assertIn("replace_blocks", edit_schema["properties"])

        # 1. drop_to_ground on M11's real sloped terrain_snapshot (relief=11)
        surf = local_terrain_surface(
            self.terrain,
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
        )
        pier_design = VoxelDesign.edit({
            "name": "Slope piers",
            "modules": [
                {"mode": "drop_to_ground", "from": [-8, 0, -6], "to": [8, 0, 10],
                 "block": "minecraft:cobblestone", "spacing": 4},
            ],
            "lighting": "none",
        })
        pier_model = pier_design.building(
            terrain=self.terrain,
            origin=self.blueprint["origin"],
            rotation=self.blueprint["rotation"],
        )
        cols = {}
        for x, y, z in pier_model.blocks:
            cols.setdefault((x, z), []).append(y)
        self.assertGreaterEqual(len(cols), 12)
        for (x, z), ys in cols.items():
            self.assertEqual(min(ys), surf[(x, z)] + 1, f"Column {(x, z)} did not land on terrain+1")
            self.assertEqual(max(ys), 0)

        # 2. window_group across a large 30 x 16 x 38 shell (18,240 interior cells > 16,384 field cap!)
        # + double door + conical roof_courses
        grand_hall = VoxelDesign.edit({
            "name": "Grand hall",
            "modules": [
                {"mode": "shell", "from": [-14, 1, -18], "to": [15, 12, 19], "block": "quark:limestone_bricks",
                 "where": None},
                # Carve multi-storey windows on all 4 walls without hitting 16,384 volume failure
                {"mode": "window_group", "from": [-14, 3, -18], "to": [15, 10, 19],
                 "block": "minecraft:light_blue_stained_glass",
                 "width": 2, "height": 2, "spacing": 5, "vertical_spacing": 4, "margin": 2,
                 "sill_block": "minecraft:stone_brick_slab", "lintel_block": "quark:polished_limestone"},
                # Double north entrance door with automatic mirrored hinges
                {"mode": "door", "from": [0, 2, -18], "to": [1, 3, -18],
                 "block": "minecraft:spruce_door", "facing": "north"},
                # Conical turret roof discretized via roof.py roof_courses
                {"mode": "roof_courses", "style": "cone", "from": [-4, 13, -4], "to": [4, 17, 4],
                 "block": "quark:blue_shingles", "overhang": 1, "connect_steps": True},
            ],
            "lighting": "none",
        })
        hall_model = grand_hall.building(self.materials)
        # Check double door hinges & halves
        self.assertEqual(
            dict(hall_model.blocks[(0, 2, -18)].state.properties),
            {"facing": "north", "half": "lower", "hinge": "left", "open": "false", "powered": "false"},
        )
        self.assertEqual(
            dict(hall_model.blocks[(1, 3, -18)].state.properties),
            {"facing": "north", "half": "upper", "hinge": "right", "open": "false", "powered": "false"},
        )
        # Check window glazing, sills, and lintels placed
        glaze_count = sum(
            1 for b in hall_model.blocks.values() if b.state.block_id == "minecraft:light_blue_stained_glass"
        )
        self.assertGreater(glaze_count, 40)
        self.assertTrue(any(b.state.block_id == "minecraft:stone_brick_slab" for b in hall_model.blocks.values()))
        self.assertTrue(any(b.state.block_id == "quark:polished_limestone" for b in hall_model.blocks.values()))
        # Check roof_courses produced slabs, stairs, and blocks from quark:blue_shingles family
        roof_ids = {b.state.block_id for pos, b in hall_model.blocks.items() if pos[1] >= 13}
        self.assertIn("quark:blue_shingles_slab", roof_ids)
        self.assertTrue(roof_ids & {"quark:blue_shingles", "quark:blue_shingles_stairs"})

    def test_surgical_apply_edit_supports_bmc4_mod_blocks_on_wall_roof_and_window(self):
        design = VoxelDesign.edit({
            "name": "Modded cabin",
            "lighting": "none",
            "modules": [
                {"mode": "fill", "from": [-3, 0, -3], "to": [3, 0, 3], "block": "minecraft:stone_bricks"},
                {"mode": "shell", "from": [-3, 1, -3], "to": [3, 4, 3], "block": "minecraft:spruce_planks"},
                {"mode": "erase", "from": [-2, 1, -2], "to": [2, 4, 2]},
                {"mode": "door", "from": [0, 1, -3], "to": [0, 2, -3], "block": "minecraft:spruce_door", "facing": "north"},
                {"mode": "roof", "style": "gable", "from": [-3, 5, -3], "to": [3, 5, 3],
                 "block": "minecraft:spruce_planks", "overhang": 1},
            ],
        })
        building = design.building(self.materials)
        spec = {"kind": "voxel", "parameters": asdict(design), "available_mod_blocks": self.materials}

        # 1. Swap south wall to modded quark:limestone_bricks
        apply_edit(building, spec, {"surface": "wall", "material": "quark:limestone_bricks"},
                   {"position": [0, 2, 3], "face": "south"})
        self.assertEqual(building.blocks[(0, 2, 3)].state.block_id, "quark:limestone_bricks")
        # Door on north wall untouched
        self.assertEqual(building.blocks[(0, 1, -3)].state.block_id, "minecraft:spruce_door")

        # 2. Swap entire pitched roof to modded quark:blue_shingles (auto-mapping _stairs & _slab!)
        apply_edit(building, spec, {"surface": "roof", "material": "quark:blue_shingles"}, None)
        roof_block_ids = {b.state.block_id for pos, b in building.blocks.items() if pos[1] >= 5}
        self.assertIn("quark:blue_shingles", roof_block_ids)
        self.assertIn("quark:blue_shingles_stairs", roof_block_ids)
        self.assertIn("quark:blue_shingles_slab", roof_block_ids)

        # 3. Unadvertised mod block is still rejected
        with self.assertRaises(DesignError):
            apply_edit(building, spec, {"surface": "wall", "material": "quark:unregistered_brick"},
                       {"position": [0, 2, 3], "face": "south"})


if __name__ == "__main__":
    unittest.main()
