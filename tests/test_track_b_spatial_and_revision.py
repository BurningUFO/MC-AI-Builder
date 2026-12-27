"""Offline unit tests for Track B: Sub-20ms SpatialLinter, High-Level Primitives, and 3-in-1 Surgical Revisions."""

from copy import deepcopy
from dataclasses import asdict
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from src.architect import planning
from src.architect.codex_provider import (
    BLOCK_PROPERTY_FIELDS,
    EDIT_FIELDS,
    FIELDS,
    INTENT_DESIGN_FIELDS,
    INTENT_SCHEMA,
    MODULE_FIELDS,
    context_message,
    decode_intent,
)
from src.architect.design import Cottage, DesignError, MODULE_ALLOWED_KEYS, SpatialLintError, VoxelDesign
from src.architect.grammar import GRAMMAR_PROMPT
from src.architect.providers import PROMPT as PROVIDER_PROMPT, parse_intent
from src.architect.runtime import ArchitectClient, Runtime, SessionStore
from src.architect.spatial_linter import SpatialLinter, local_terrain_surface
from src.architect.surgical import apply_edit, replace_blocks as surgical_replace_blocks, roof_cells
from src.architect.survey import PROMPT as SURVEY_PROMPT, SiteView, checked_design, decode as survey_decode
from src.architect.terrain_design import (
    ARTIFACTS,
    apply_patch,
    build_candidate,
    compile_sections,
    decode,
    handle,
    instructions as terrain_instructions,
    json_hash,
    schema,
    verify_effect,
)
from src.construction.plan import PLAN_SCHEMA_V2, infer_step_contracts, make_plan, read_action_contracts
from src.core.building import Building, write_json
from src.core.contracts import BuildPhase, ChatActionEnvelope, ChatActionKind
from src.renderers.revision_preview import RENDER_MODE_ENV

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
        self.assertLess(min(samples), 20.0, f"Expected <20ms best lint latency on M11, got {samples}")
        self.assertLess(median(samples), 50.0, f"Expected <50ms median lint latency on M11, got {samples}")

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


def _assert_strict_json_schema_node(test_case: unittest.TestCase, node: dict, path: str = "$") -> None:
    if not isinstance(node, dict):
        return
    node_type = node.get("type")
    is_obj = node_type == "object" or (isinstance(node_type, list) and "object" in node_type)
    if is_obj:
        props = node.get("properties")
        test_case.assertIsInstance(props, dict, f"{path} missing properties")
        test_case.assertEqual(node.get("required"), list(props), f"{path} required != properties")
        test_case.assertIs(node.get("additionalProperties"), False, f"{path} additionalProperties must be False")
        for key, child in props.items():
            _assert_strict_json_schema_node(test_case, child, f"{path}.{key}")
    if "items" in node and isinstance(node["items"], dict):
        _assert_strict_json_schema_node(test_case, node["items"], f"{path}[]")
    for branch_idx, branch in enumerate(node.get("anyOf", ())):
        _assert_strict_json_schema_node(test_case, branch, f"{path}.anyOf[{branch_idx}]")


class _TrackBMockBridge(ArchitectClient):
    def __init__(self, terrain_snapshot: dict, supply_snapshot: dict):
        self.token = "b" * 64
        self.timeout = 5.0
        self.terrain_snapshot = terrain_snapshot
        self.supply_snapshot = supply_snapshot
        self.staged: list[tuple[str, dict, dict | None]] = []
        self.check_plans: list[dict] = []
        self.answers: list[dict] = []
        self.planning_finishes: list[dict] = []
        self.stall_offer: dict | None = None

    def _call(self, endpoint: str, body: dict | None = None, timeout: float | None = None):
        if endpoint == "architect/survey":
            return {
                "site_origin": deepcopy(self.terrain_snapshot["site"]["origin"]),
                "min": deepcopy(self.terrain_snapshot["min"]),
                "max": deepcopy(self.terrain_snapshot["max"]),
                "surface_y": deepcopy(self.terrain_snapshot["surface_y"]),
                "surface_block": deepcopy(self.terrain_snapshot["surface_block"]),
                "features": deepcopy(self.terrain_snapshot["features"]),
                "relief": self.terrain_snapshot["relief"],
            }
        if endpoint == "architect/stage":
            assert body is not None
            mode = body["mode"]
            plan = body["plan"]
            if mode == "check":
                self.check_plans.append(deepcopy(plan))
            else:
                self.staged.append((mode, deepcopy(plan), deepcopy(body.get("design_review"))))
            total = len(plan.get("actions", ()))
            fnd = len((plan.get("terrain") or {}).get("foundation", ()))
            changes = [
                {
                    "local": row["local"],
                    "world": row["local"],
                    "category": "add",
                    "actual": {"id": "minecraft:air", "properties": {}},
                    "desired": {"id": row["id"], "properties": row.get("properties", {})},
                }
                for row in plan.get("actions", ())
            ]
            out = {
                "new_version": {
                    "plan_id": plan["plan_id"],
                    "building_id": plan["building_id"],
                    "building_version": plan["building_version"],
                    "origin": plan["origin"],
                    "rotation": plan["rotation"],
                    "model_sha256": plan["model_sha256"],
                },
                "counts": {"keep": 0, "add": total, "remove": 0, "replace": 0, "conflict": 0},
                "changes": changes,
                "supply": deepcopy(self.supply_snapshot),
            }
            if "terrain" in plan:
                out["terrain_sha256"] = json_hash(plan["terrain"])
                out["terrain"] = {
                    "relief": self.terrain_snapshot["relief"],
                    "foundation_blocks": fnd,
                    "structure_blocks": total - fnd,
                    "foundation_contacts": [],
                    "landings": [
                        {"local": pos, "initially_standable": True, "planned_standable": True}
                        for pos in plan["terrain"].get("landings", ())
                    ],
                }
            return out
        if endpoint == "architect/answer":
            assert body is not None
            self.answers.append(deepcopy(body))
            return {"ok": True}
        if endpoint == "architect/preview":
            return {"ok": True}
        if endpoint == "architect/planning":
            assert body is not None
            op = body["operation"]
            if op == "claim":
                return deepcopy(self.stall_offer) if self.stall_offer else {}
            if op == "thinking":
                return {"state": "thinking"}
            if op == "finish":
                self.planning_finishes.append(deepcopy(body))
                return {"state": "finished"}
        raise AssertionError(f"Unhandled endpoint: {endpoint}")


class TrackBPipelineUnificationAndRoutingTests(unittest.TestCase):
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
        cls.inventory = json.loads((FIXTURES / "inventory_snapshot.json").read_text(encoding="utf-8"))

    def setUp(self):
        self.env_patcher = patch.dict(os.environ, {RENDER_MODE_ENV: "skip"})
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)

    @staticmethod
    def _strict_module(overrides: dict) -> dict:
        base = {k: None for k in MODULE_FIELDS}
        base.update(overrides)
        if isinstance(base.get("properties"), dict):
            full_props = {pk: None for pk in BLOCK_PROPERTY_FIELDS}
            full_props.update(base["properties"])
            base["properties"] = full_props
        return base

    def test_flatland_schema_decoder_parser_and_builder_end_to_end_all_primitives(self):
        # 1. Verify strict structured-output JSON schema invariants on INTENT_SCHEMA and terrain schemas
        _assert_strict_json_schema_node(self, INTENT_SCHEMA)
        _assert_strict_json_schema_node(self, schema("design", MODULE_FIELDS))
        _assert_strict_json_schema_node(self, schema("edit", MODULE_FIELDS))
        _assert_strict_json_schema_node(self, schema("reflect", MODULE_FIELDS))
        _assert_strict_json_schema_node(self, schema("correct", MODULE_FIELDS))
        self.assertEqual(set(MODULE_FIELDS), MODULE_ALLOWED_KEYS)
        self.assertEqual(MODULE_FIELDS["pitch"]["enum"], [1, 2, 3, 4, None])
        self.assertEqual(MODULE_FIELDS["overhang"]["enum"], [0, 1, 2, None])
        self.assertEqual(EDIT_FIELDS["width"]["enum"], [1, 2, 3, 4, 5, None])
        self.assertEqual(EDIT_FIELDS["height"]["enum"], [1, 2, 3, 4, 5, None])

        # Prompts coherently advertise the full primitive set and flatland vs terrain drop_to_ground behavior
        for mode_name in ("roof_courses", "drop_to_ground", "door", "window_group", "replace_blocks", "curve", "field"):
            self.assertIn(mode_name, PROVIDER_PROMPT)
            self.assertIn(mode_name, SURVEY_PROMPT)
            self.assertIn(mode_name, GRAMMAR_PROMPT)
        self.assertIn("y=0", GRAMMAR_PROMPT)
        self.assertIn("surface_y", GRAMMAR_PROMPT)

        # 2. Full strict Codex JSON intent with explicit nulls across all 12 modes -> decode_intent -> VoxelDesign.building
        strict_modules = [
            # drop_to_ground on flatland extends y=2 seed down to y=0
            self._strict_module({
                "mode": "drop_to_ground", "from": [-4, 0, -4], "to": [4, 0, 4],
                "block": "minecraft:stone_bricks", "hollow": False,
            }),
            self._strict_module({
                "mode": "drop_to_ground", "from": [-4, 2, -6], "to": [-4, 2, -6],
                "block": "minecraft:cobblestone",
            }),
            self._strict_module({
                "mode": "shell", "from": [-4, 1, -4], "to": [4, 5, 4],
                "block": "minecraft:spruce_planks",
            }),
            self._strict_module({"mode": "erase", "from": [-3, 1, -3], "to": [3, 5, 3]}),
            self._strict_module({
                "mode": "framing", "from": [-4, 1, -4], "to": [4, 5, 4],
                "block": "minecraft:spruce_log", "spacing": 4,
            }),
            # Corner stair shape in block_properties
            self._strict_module({
                "mode": "fill", "from": [4, 1, -5], "to": [4, 1, -5],
                "block": "minecraft:stone_brick_stairs",
                "properties": {"facing": "south", "half": "bottom", "shape": "outer_left"},
            }),
            # 4-wall window_group with stair sill_block & stair lintel_block -> oriented per wall normal!
            self._strict_module({
                "mode": "window_group", "from": [-4, 2, -4], "to": [4, 3, 4],
                "block": "minecraft:light_blue_stained_glass",
                "width": 1, "height": 2, "spacing": 6, "margin": 1,
                "sill_block": "minecraft:stone_brick_stairs",
                "lintel_block": "minecraft:spruce_stairs",
            }),
            # Door with explicit hinge placed after window_group
            self._strict_module({
                "mode": "door", "from": [0, 1, -4], "to": [0, 2, -4],
                "block": "minecraft:spruce_door", "facing": "north", "hinge": "right",
            }),
            # Planar curve arch + field ring ornament
            self._strict_module({
                "mode": "curve", "from": [-2, 6, -4], "control_a": [-1, 7, -4],
                "control_b": [1, 7, -4], "to": [2, 6, -4],
                "block": "minecraft:stone_bricks",
            }),
            self._strict_module({
                "mode": "field", "from": [-1, 0, -1], "to": [1, 0, 1],
                "where": "x*x + z*z <= 1", "block": "minecraft:polished_andesite",
            }),
            # roof_courses with vanilla backing_block alongside modded available_mod_blocks + null connect_steps
            self._strict_module({
                "mode": "roof_courses", "style": "gable", "from": [-4, 6, -4], "to": [4, 8, 4],
                "block": "minecraft:spruce_planks", "overhang": 1, "pitch": 1,
                "backing_block": "minecraft:deepslate_bricks", "connect_steps": None,
            }),
            # replace_blocks with null from/to and array match
            self._strict_module({
                "mode": "replace_blocks", "from": None, "to": None,
                "match": ["*light_blue_stained_glass"],
                "block": "minecraft:blue_stained_glass",
            }),
        ]
        strict_intent = {k: None for k in FIELDS}
        strict_changes = {k: None for k in INTENT_DESIGN_FIELDS}
        strict_changes.update({"name": "All Primitives Cabin", "lighting": "lantern", "modules": strict_modules})
        strict_intent.update({"action": "create_design", "kind": "voxel", "changes": strict_changes})

        decoded = decode_intent(json.dumps(strict_intent))
        self.assertTrue(all(None not in mod.values() for mod in decoded["changes"]["modules"]))

        # Also verify survey.decode strips module nulls identically
        survey_payload = {
            "action": "design", "kind": "voxel", "offset": None, "pad": 0,
            "changes": strict_changes, "reason": "平坦开阔地基适合建木石小屋。",
        }
        survey_decoded = survey_decode(json.dumps(survey_payload), INTENT_DESIGN_FIELDS)
        self.assertTrue(all(None not in mod.values() for mod in survey_decoded["changes"]["modules"]))

        design = VoxelDesign.edit(decoded["changes"])
        model = design.building(self.materials)

        # Verify flatland drop_to_ground extended (-4, 2, -6) down to y=0..2
        for y in (0, 1, 2):
            self.assertEqual(model.blocks[(-4, y, -6)].state.block_id, "minecraft:cobblestone")
        # Verify corner stair shape & explicit door hinge
        self.assertEqual(dict(model.blocks[(4, 1, -5)].state.properties)["shape"], "outer_left")
        self.assertEqual(dict(model.blocks[(0, 1, -4)].state.properties)["hinge"], "right")
        # Verify replace_blocks swapped glazing to blue_stained_glass
        self.assertTrue(any(b.state.block_id == "minecraft:blue_stained_glass" for b in model.blocks.values()))
        self.assertFalse(any(b.state.block_id == "minecraft:light_blue_stained_glass" for b in model.blocks.values()))
        # Verify window_group stair sills on 4 walls have all 4 distinct wall-normal facings (not hardcoded 'north')!
        sill_facings = {
            dict(blk.state.properties)["facing"]
            for pos, blk in model.blocks.items()
            if pos[1] == 1 and blk.state.block_id == "minecraft:stone_brick_stairs" and abs(pos[2]) <= 4 and abs(pos[0]) <= 4
        }
        self.assertEqual(sill_facings, {"north", "east", "south", "west"})
        lintel_facings = {
            dict(blk.state.properties)["facing"]
            for pos, blk in model.blocks.items()
            if pos[1] == 4 and blk.state.block_id == "minecraft:spruce_stairs"
        }
        self.assertEqual(lintel_facings, {"north", "east", "south", "west"})
        # Verify roof_cells handles roof_courses cleanly after null-stripping (and even if raw nulls passed)
        detected_roof = roof_cells({"kind": "voxel", "parameters": {"modules": strict_modules}}, model)
        self.assertGreater(len(detected_roof), 20)

        # 3. Verify surgical_edit with surface="replace_blocks" through decode_intent -> parse_intent -> Runtime.local_edit
        strict_edit = {k: None for k in EDIT_FIELDS}
        strict_edit.update({
            "surface": "replace_blocks",
            "to_block": "quark:limestone_bricks",
            "match": "minecraft:stone_bricks",
            "box": {"from": [-4, 0, -4], "to": [4, 0, 4]},
        })
        edit_payload = {k: None for k in FIELDS}
        edit_payload.update({"action": "surgical_edit", "base_version": 1, "edit": strict_edit})
        parsed_edit = decode_intent(json.dumps(edit_payload))
        self.assertEqual(parsed_edit["edit"]["surface"], "replace_blocks")

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SessionStore(root)
            bridge = _TrackBMockBridge(self.terrain, self.inventory)
            runtime = Runtime(bridge, Mock(key=None), store, root, None, render_mode="skip")
            create_req = {
                "request_id": str(uuid4()), "player_id": "p1", "dimension": "minecraft:overworld",
                "position": [0, 64, 0], "facing": "north", "suggested_origin": [10, 64, 10],
                "approved_area": {"min": [-20, 50, -20], "max": [40, 100, 40]},
                "ground_near_anchor": {}, "available_mod_blocks": self.materials, "message": "建小屋",
            }
            created_spec = runtime.design(create_req, decoded)
            edit_req = {
                **create_req,
                "request_id": str(uuid4()),
                "draft": {"plan_id": created_spec["plan"]["plan_id"], "building_version": 1, "revision": False},
                "message": "把地基石砖换成灰岩砖",
            }
            edited_spec = runtime.local_edit(edit_req, parsed_edit)
            edited_model = Building.read(store.directory(edited_spec["plan"]["plan_id"]) / "building.json")
            self.assertEqual(edited_model.blocks[(-4, 0, -4)].state.block_id, "quark:limestone_bricks")

    def test_terrain_seam_schema_non_sticky_override_per_section_caps_and_prompts(self):
        # 1. Prompt checks: no 'clarify' leak into reflect/correct; replace_blocks & seam_override documented
        edit_inst = terrain_instructions("edit")
        reflect_inst = terrain_instructions("reflect")
        correct_inst = terrain_instructions("correct")
        self.assertIn("replace_blocks", edit_inst)
        self.assertIn("seam_override", edit_inst)
        self.assertIn("clarify", edit_inst)
        self.assertNotIn("clarify", reflect_inst)
        self.assertNotIn("clarify", correct_inst)
        self.assertIn("改动碰到了未选中的建筑部分", correct_inst)

        # 2. Schema checks: seam_override integer 1..32 in edit/reflect/correct, omitted on initial design
        design_sc = schema("design", MODULE_FIELDS)
        edit_sc = schema("edit", MODULE_FIELDS)
        self.assertNotIn("seam_override", design_sc["properties"])
        self.assertIn("seam_override", edit_sc["properties"])
        seam_branches = edit_sc["properties"]["seam_override"]["anyOf"]
        int_branch = next(b for b in seam_branches if b.get("type") == "integer")
        self.assertEqual(int_branch["enum"], list(range(1, 33)))
        # Empty replace_blocks list rejected by decode
        with self.assertRaises(Exception):
            decode(json.dumps({
                "action": "edit", "reason": "空替换", "name": None, "placement": None, "sections": None,
                "replace_blocks": [], "seam_override": None, "excavation": None, "landings": None,
                "observe": None, "views": None,
            }), "edit")

        # 3. Non-sticky seam_override across sequential revisions
        pre_blueprint = {
            **self.blueprint,
            "sections": [s for s in self.blueprint["sections"] if s["id"] != "entry_stair_grade"],
        }
        raw_stair_sec = self.stairs_patch["rejected_attempt"]["proposed_patch"]["sections"][0]
        rev1_patch = {
            "sections": [{**raw_stair_sec, "seam_override": 6}],
            "landings": self.stairs_patch["rejected_attempt"]["proposed_patch"]["landings"],
        }
        rev1_data, rev1_changed = apply_patch(pre_blueprint, rev1_patch, self.materials)
        self.assertEqual(rev1_changed, 12)
        for saved_sec in rev1_data["sections"]:
            self.assertNotIn("seam_override", saved_sec, "Transient seam_override must not persist into saved sections")

        # Sequential revision 2 on entry_stair_grade touching another stone_piers cell WITHOUT seam_override must fail!
        extra_touch_module = {"mode": "fill", "from": [-13, 0, -7], "to": [-13, 0, -7], "block": "minecraft:stone_bricks"}
        saved_entry_sec = next(s for s in rev1_data["sections"] if s["id"] == "entry_stair_grade")
        rev2_patch_without_seam = {
            "sections": [{**saved_entry_sec, "modules": [*saved_entry_sec["modules"], extra_touch_module]}],
        }
        with self.assertRaisesRegex(DesignError, "未选中"):
            apply_patch(rev1_data, rev2_patch_without_seam, self.materials)

        # 4. Per-section integer cap enforcement (sec_a cap=2 cannot borrow sec_b cap=12!)
        base_doc = {
            "name": "Seam cap test",
            "footprint": {"from": [0, 0, 0], "to": [6, 0, 6]},
            "excavation": [],
            "landings": [[3, 1, 3]],
            "sections": [
                {"id": "core_deck", "role": "structure", "modules": [
                    {"mode": "fill", "from": [0, 0, 0], "to": [6, 0, 6], "block": "minecraft:oak_planks"},
                ]},
                {"id": "sec_a", "role": "foundation", "modules": [
                    {"mode": "fill", "from": [0, 0, -1], "to": [2, 0, -1], "block": "minecraft:stone_bricks"},
                ]},
                {"id": "sec_b", "role": "foundation", "modules": [
                    {"mode": "fill", "from": [6, 0, 7], "to": [6, 0, 7], "block": "minecraft:stone_bricks"},
                ]},
            ],
        }
        # sec_a overwrites 3 boundary cells of core_deck ([0..2, 0, 0]) with seam_override=2; sec_b overwrites 1 cell with seam_override=12
        over_cap_patch = {
            "sections": [
                {"id": "sec_a", "role": "foundation", "seam_override": 2, "modules": [
                    {"mode": "fill", "from": [0, 0, -1], "to": [2, 0, 0], "block": "minecraft:cobblestone"},
                ]},
                {"id": "sec_b", "role": "foundation", "seam_override": 12, "modules": [
                    {"mode": "fill", "from": [6, 0, 6], "to": [6, 0, 7], "block": "minecraft:cobblestone"},
                ]},
            ]
        }
        with self.assertRaisesRegex(DesignError, r"sec_a.*上限 2"):
            apply_patch(base_doc, over_cap_patch, {})

        over_cap_patch["sections"][0]["seam_override"] = 3
        capped_ok, count_ok = apply_patch(base_doc, over_cap_patch, {})
        self.assertEqual(count_ok, 8)
        # Multi-section array replace_blocks
        multi_rb, rb_count = apply_patch(capped_ok, {
            "replace_blocks": [{
                "section": ["sec_a", "sec_b"],
                "match": ["minecraft:cobblestone"],
                "to_block": "minecraft:stone_bricks",
            }],
        }, {})
        self.assertEqual(rb_count, 8)
        self.assertTrue(multi_rb["sections"])

    def test_runtime_flatland_spatial_linter_bounded_retry_and_delta_legacy_edits(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SessionStore(root)
            bridge = _TrackBMockBridge(self.terrain, self.inventory)
            provider = Mock(key=None)
            contexts_seen: list[dict] = []

            broken_modules = [
                *_base_valid_two_storey_modules(),
                {"mode": "fill", "from": [0, 1, -3], "to": [0, 1, -3], "block": "minecraft:stone_bricks"},
            ]
            clean_modules = _base_valid_two_storey_modules()

            decisions = iter([
                {"action": "create_design", "kind": "voxel", "changes": {"name": "Try1", "modules": broken_modules}},
                {"action": "create_design", "kind": "voxel", "changes": {"name": "Try2", "modules": clean_modules}},
            ])

            def fake_decide(ctx):
                contexts_seen.append(deepcopy(ctx))
                return next(decisions)

            provider.decide.side_effect = fake_decide
            runtime = Runtime(bridge, provider, store, root, None, render_mode="skip")

            req = {
                "request_id": str(uuid4()), "player_id": "tester", "dimension": "minecraft:overworld",
                "position": [0, 64, 0], "facing": "north", "suggested_origin": [10, 64, 10],
                "approved_area": {"min": [-20, 50, -20], "max": [40, 100, 40]},
                "ground_near_anchor": {}, "message": "帮我盖一栋双层木屋",
            }
            runtime.handle(req)

            # First attempt blocked by SpatialLinter before stage; second attempt got feedback and staged once!
            self.assertEqual(len(contexts_seen), 2)
            self.assertIn("validation", contexts_seen[1])
            self.assertIn("obstructed_doorway", contexts_seen[1]["validation"])
            # Also verify codex_provider.context_message preserves 'validation' in wire JSON!
            wire_ctx = json.loads(context_message(contexts_seen[1]))
            self.assertIn("obstructed_doorway", wire_ctx["validation"])
            self.assertEqual(len(bridge.staged), 1)

            # Bounded retry exhaustion: max 3 total calls (1 + 2 retries), no infinite loop!
            bridge.staged.clear()
            provider.decide.side_effect = lambda ctx: {
                "action": "create_design", "kind": "voxel", "changes": {"name": "AlwaysBroken", "modules": broken_modules}
            }
            provider.decide.reset_mock()
            exhaust_req = {**req, "request_id": str(uuid4())}
            runtime.handle(exhaust_req)
            self.assertEqual(provider.decide.call_count, 3)
            self.assertEqual(len(bridge.staged), 0)
            self.assertIn("obstructed_doorway", bridge.answers[-1]["message"])

            # Delta-linting on legacy building with pre-existing defect:
            # Seed a V1 building that already has floating gravel at (2, 3, 2)
            legacy_design = VoxelDesign.edit({"name": "Legacy house", "modules": clean_modules, "lighting": "none"})
            legacy_model = legacy_design.building()
            legacy_model.place((2, 3, 2), "minecraft:gravel")
            legacy_plan_id = str(uuid4())
            legacy_spec = store.reserve(
                legacy_plan_id, "voxel_legacy", 0, legacy_model, (10, 64, 10), 0,
                legacy_design, "create_design", kind="voxel",
            )

            # Valid local_edit (roof swap) does NOT touch (2, 3, 2) -> allowed by delta-linting!
            edit_req = {
                **req, "request_id": str(uuid4()),
                "draft": {"plan_id": legacy_plan_id, "building_version": legacy_spec["plan"]["building_version"], "revision": False},
            }
            edited_spec = runtime.local_edit(edit_req, {
                "action": "surgical_edit",
                "base_version": legacy_spec["plan"]["building_version"],
                "edit": {"surface": "roof", "material": "minecraft:dark_oak_planks"},
            })
            self.assertEqual(edited_spec["plan"]["building_version"], 2)

            # Introducing a NEW spatial defect (blocking the front doorway at [0, 1, -3]) IS rejected!
            bad_rev_req = {
                **req, "request_id": str(uuid4()),
                "draft": {"plan_id": edited_spec["plan"]["plan_id"], "building_version": 2, "revision": True},
            }
            with self.assertRaises(SpatialLintError) as err_ctx:
                runtime.design(bad_rev_req, {
                    "action": "revise_design",
                    "kind": "voxel",
                    "base_version": 2,
                    "changes": {
                        "overlay": True,
                        "modules": [{"mode": "fill", "from": [0, 1, -3], "to": [0, 1, -3], "block": "minecraft:stone_bricks"}],
                    },
                })
            self.assertIn("obstructed_doorway", str(err_ctx.exception))
            self.assertNotIn("[2, 3, 2]", str(err_ctx.exception))

    def test_flatland_plan_v2_step_contracts_wood_stone_roofs_cottage_footings_and_v1_make_plan_default(self):
        # 1. Bare make_plan preserves V1 default
        cottage_model = Cottage().building([[-1, -2], [0, 1]])
        bare_v1 = make_plan(cottage_model, building_id="cottage_v1", version=1, origin=(0, 64, 0))
        self.assertEqual(bare_v1["schema_version"], 1)

        # 2. Single-storey (y=4 <= 5!) wood roof & pitch=1 slab+stair roof_courses classify roof stairs as ROOF (not FURNISHING or FOUNDATION_STAIRS)
        single_storey_roof_modules = [
            {"mode": "fill", "from": [-3, 0, -3], "to": [3, 0, 3], "block": "minecraft:stone_bricks"},
            {"mode": "shell", "from": [-3, 1, -3], "to": [3, 3, 3], "block": "minecraft:oak_planks"},
            {"mode": "erase", "from": [-2, 1, -2], "to": [2, 3, 2]},
            {"mode": "door", "from": [0, 1, -3], "to": [0, 2, -3], "block": "minecraft:oak_door", "facing": "north"},
            {"mode": "roof", "style": "gable", "from": [-3, 4, -3], "to": [3, 4, 3],
             "block": "minecraft:oak_planks", "overhang": 1},
        ]
        pitch1_courses_modules = [
            {"mode": "fill", "from": [-3, 0, -3], "to": [3, 0, 3], "block": "minecraft:stone_bricks"},
            {"mode": "shell", "from": [-3, 1, -3], "to": [3, 3, 3], "block": "minecraft:spruce_planks"},
            {"mode": "erase", "from": [-2, 1, -2], "to": [2, 3, 2]},
            {"mode": "door", "from": [0, 1, -3], "to": [0, 2, -3], "block": "minecraft:spruce_door", "facing": "north"},
            {"mode": "roof_courses", "style": "gable", "from": [-3, 4, -3], "to": [3, 6, 3],
             "block": "minecraft:stone_bricks", "overhang": 1, "pitch": 1},
        ]

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SessionStore(root)
            bridge = _TrackBMockBridge(self.terrain, self.inventory)
            runtime = Runtime(bridge, Mock(key=None), store, root, None, render_mode="skip")
            base_req = {
                "request_id": str(uuid4()), "player_id": "p1", "dimension": "minecraft:overworld",
                "position": [0, 64, 0], "facing": "north", "suggested_origin": [10, 64, 10],
                "approved_area": {"min": [-20, 50, -20], "max": [40, 100, 40]},
                "ground_near_anchor": {}, "message": "盖平地木屋",
            }

            for label, mods, stair_id in (
                ("gable_y4_oak", single_storey_roof_modules, "minecraft:oak_stairs"),
                ("pitch1_stone_brick", pitch1_courses_modules, "minecraft:stone_brick_stairs"),
            ):
                with self.subTest(case=label):
                    spec = runtime.design(
                        {**base_req, "request_id": str(uuid4())},
                        {"action": "create_design", "kind": "voxel", "changes": {"name": label, "modules": mods, "lighting": "none"}},
                    )
                    plan = spec["plan"]
                    self.assertEqual(plan["schema_version"], PLAN_SCHEMA_V2)
                    contracts = read_action_contracts(plan)
                    built = Building.read(store.directory(plan["plan_id"]) / "building.json")
                    roof_stair_positions = [pos for pos, b in built.blocks.items() if b.state.block_id == stair_id]
                    self.assertGreater(len(roof_stair_positions), 6)
                    for pos in roof_stair_positions:
                        self.assertEqual(contracts[pos].phase, BuildPhase.ROOF, f"{label} stair at {pos} misclassified")
                        self.assertFalse(contracts[pos].defer_on_shortage)

                    # Also verify bare infer_step_contracts(built) without module provenance
                    geom_only = infer_step_contracts(built)
                    for pos in roof_stair_positions:
                        self.assertEqual(geom_only[pos].phase, BuildPhase.ROOF, f"Bare geometry {label} stair at {pos}")
                        self.assertFalse(geom_only[pos].defer_on_shortage)

            # 3. Surveyed cottage with 2-tuple footing [[-1, -2], [0, 1]] emits Plan V2 without 3-tuple unpacking crash
            fit = {"width": 7, "depth": 9, "entries": ["center"], "eaves": True,
                   "footing_rows": [0, 4, 0, 0, 0, 8, 0, 0, 0]}
            pad = {"id": 0, "offset_from_mark": [0, 0, 0], "rotation": 0, "sizes": [fit]}
            view = SiteView({}, b"", "", [0, 0, 0], [], {}, [pad])
            cottage_intent = checked_design(view, {"kind": "cottage", "pad": 0, "changes": {"roof_form": "eaves"}})
            cottage_spec = runtime.design({**base_req, "request_id": str(uuid4()), "survey": True}, cottage_intent)
            self.assertEqual(cottage_spec["plan"]["schema_version"], PLAN_SCHEMA_V2)
            cottage_contracts = read_action_contracts(cottage_spec["plan"])
            for fx, fz in cottage_intent["_survey_footing"]:
                self.assertEqual(cottage_contracts[(fx, -1, fz)].phase, BuildPhase.FOUNDATION_STAIRS)

    def test_active_terrain_project_mid_construction_evaluative_revision_readonly_query_and_blocker_dedup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SessionStore(root / "session")
            bridge = _TrackBMockBridge(self.terrain, self.inventory)
            provider = Mock(key=None, model="track-b-test-model")
            site_auth = str(uuid4())
            player_id = str(uuid4())
            site_origin = list(self.terrain["site"]["origin"])

            # Provider handles terrain design -> edit (replace_blocks) -> reflect, plus read-only progress decide
            terrain_calls: list[tuple[str, dict]] = []

            def fake_terrain(purpose, payload, **kwargs):
                terrain_calls.append((purpose, deepcopy(payload)))
                eff = {"effective": {"model": provider.model}}
                if purpose == "design":
                    return ({
                        "action": "design",
                        "reason": "依山错层布置庄园",
                        "name": self.blueprint["name"],
                        "placement": {
                            "origin": [0, 0, 0],
                            "rotation": self.blueprint["rotation"],
                            "footprint": deepcopy(self.blueprint["footprint"]),
                        },
                        "sections": deepcopy(self.blueprint["sections"]),
                        "excavation": deepcopy(self.blueprint["excavation"]),
                        "landings": deepcopy(self.blueprint["landings"]),
                        "observe": None,
                        "views": None,
                    }, eff)
                if purpose == "edit":
                    # Assert updated mid-construction scope prompt is injected
                    self.assertIn("replace_blocks", payload.get("construction_scope", ""))
                    target_glass = (
                        "minecraft:glass"
                        if "采光" in payload.get("message", "")
                        else "minecraft:blue_stained_glass"
                    )
                    match_glass = (
                        "*blue_stained_glass"
                        if "采光" in payload.get("message", "")
                        else "*light_blue_stained_glass"
                    )
                    return ({
                        "action": "edit",
                        "reason": "按需求调整圆塔窗玻璃透光与色调。",
                        "name": None,
                        "placement": None,
                        "sections": None,
                        "replace_blocks": [{
                            "section": "round_tower",
                            "box": None,
                            "match": match_glass,
                            "where": None,
                            "to_block": target_glass,
                            "properties": None,
                        }],
                        "seam_override": None,
                        "excavation": None,
                        "landings": None,
                        "observe": None,
                        "views": None,
                    }, eff)
                if purpose == "reflect":
                    return ({"action": "pass", "reason": "审阅通过", "issue": None}, eff)
                raise AssertionError(purpose)

            provider.terrain_with_metrics.side_effect = fake_terrain
            decide_contexts: list[dict] = []

            def fake_decide(ctx):
                decide_contexts.append(deepcopy(ctx))
                msg = ctx.get("message", "")
                if "好了吗" in msg:
                    return {"action": "get_construction_progress"}
                if "采光" in msg:
                    # Simulate planning.decide proposing surgical_edit on an implicit phrasing that bypassed regex
                    return {
                        "action": "surgical_edit",
                        "base_version": ctx["design"]["version"],
                        "edit": {"surface": "roof", "material": "minecraft:spruce_planks"},
                    }
                return {"action": "chat", "message": "现场一切正常。"}

            provider.decide.side_effect = fake_decide
            runtime = Runtime(bridge, provider, store, root / "instance", None, render_mode="skip")

            def make_req(message: str, **extra) -> dict:
                base = {
                    "request_id": str(uuid4()),
                    "player_id": player_id,
                    "site_authorization": site_auth,
                    "site_origin": site_origin,
                    "site_rotation": 0,
                    "dimension": "minecraft:overworld",
                    "position": [254, 81, 25],
                    "facing": "south",
                    "suggested_origin": site_origin,
                    "approved_area": {"min": [236, 70, 19], "max": [272, 110, 55]},
                    "ground_near_anchor": {"minecraft:grass_block": 20},
                    "available_mod_blocks": deepcopy(self.materials),
                    "supply": deepcopy(self.inventory),
                    "phase": "BUILDING",
                    "message": message,
                }
                base.update(extra)
                return base

            # 1. Create initial terrain project
            runtime.handle(make_req("在这片山坡上建一座折岚庄园", terrain_design="new", phase="DESIGNING"))
            self.assertEqual(len(bridge.staged), 1)
            v1_mode, v1_plan, v1_review = bridge.staged[-1]
            self.assertEqual(v1_mode, "new")
            self.assertIsNotNone(v1_review)

            # Active job mid-construction (draft=None; also test building_id-only lookup without job_id on revise!)
            active_job = {
                "job_id": v1_plan["plan_id"],
                "building_id": v1_plan["building_id"],
                "building_version": 1,
                "state": "running",
                "terrain": True,
                "preparing": False,
                "processed": 1165,
                "placed": 1116,
                "total": 5973,
            }

            # 2. Read-only query "建好了吗？" MUST answer status without entering terrain_design.handle or staging!
            terrain_count_before = len(terrain_calls)
            runtime.handle(make_req("建好了吗？", job=active_job))
            self.assertEqual(len(terrain_calls), terrain_count_before, "Read-only query must not invoke terrain pipeline")
            self.assertEqual(len(bridge.staged), 1, "Read-only query must not stage a plan")
            self.assertIn("1165/5973", bridge.answers[-1]["message"])

            # 3. Evaluative natural-language phrasing "圆塔玻璃颜色太浅了，深一点更好。" (no explicit 改/换 verb!)
            #    Also test fallback when job only carries building_id without job_id!
            job_building_only = {k: v for k, v in active_job.items() if k != "job_id"}
            runtime.handle(make_req("圆塔玻璃颜色太浅了，深一点更好。", job=job_building_only))
            self.assertEqual([p for p, _ in terrain_calls[-2:]], ["edit", "reflect"])
            self.assertEqual(len(bridge.staged), 2)
            v2_mode, v2_plan, v2_review = bridge.staged[-1]
            self.assertEqual(v2_mode, "revise")
            self.assertIsNotNone(v2_review)
            self.assertEqual(v2_plan["building_version"], 2)
            self.assertEqual(v2_plan["model_sha256"], self.tower_ctx["candidate_model_sha256"])

            # 4. Post-intent routing: un-regexed phrasing where planning.decide sees is_terrain=True & returns surgical_edit
            active_job_v2 = {**active_job, "job_id": v2_plan["plan_id"], "building_version": 2}
            runtime.handle(make_req("二楼北侧采光稍微局促", job=active_job_v2))
            self.assertTrue(decide_contexts[-1]["design"]["is_terrain"])
            self.assertTrue(decide_contexts[-1]["design"]["terrain_sections"])
            self.assertEqual(len(bridge.staged), 3)
            v3_mode, v3_plan, v3_review = bridge.staged[-1]
            self.assertEqual(v3_mode, "revise")
            self.assertIsNotNone(v3_review)
            self.assertEqual(v3_plan["building_version"], 3)

            # 5. Missing site_authorization on active terrain revision returns clean message instead of 1-96 module crash
            no_auth_req = make_req("圆塔玻璃颜色太浅了，深一点更好。", job=active_job_v2)
            no_auth_req.pop("site_authorization")
            runtime.handle(no_auth_req)
            self.assertEqual(len(bridge.staged), 3)
            self.assertIn("site_authorization", bridge.answers[-1]["message"])
            self.assertNotIn("1–96", bridge.answers[-1]["message"])

            # 6. Blocker alert dedup: has_deferrable_shortage + step-coord key + clear_blocker_alerts on resume/supply
            bridge.stall_offer = {
                "job_id": v3_plan["plan_id"],
                "lease": str(uuid4()),
                "player_id": player_id,
                "site_authorization": site_auth,
                "building_version": 3,
                "brain": False,
                "event": "failure:1165",
                "strategies": [],
                "groups": [],
                "world_digest": {
                    "inventory_digest": {"deferrable_shortages": ["quark:spruce_bookshelf"]},
                },
                "task": {
                    "job_id": v3_plan["plan_id"],
                    "building_version": 3,
                    "state": "paused",
                    "reason": "no_reachable_placement_stance",
                    "processed": 1165,
                    "total": 5973,
                    "deferred_shortage_count": 19,
                    "next_step": {"local": [3, 4, 7], "operation": "place", "block": "minecraft:spruce_log"},
                    "last_failure": {"reason": "no_reachable_placement_stance"},
                },
            }
            planning.run_once(runtime)
            planning.run_once(runtime)
            self.assertTrue(bridge.planning_finishes[-2]["notify"])
            self.assertFalse(bridge.planning_finishes[-1]["notify"])
            env = ChatActionEnvelope.from_dict(bridge.planning_finishes[-2]["envelope"])
            self.assertIn(ChatActionKind.SKIP_SHORTAGE_FURNISHING, [b.kind for b in env.buttons])

            # Step rotation at the SAME integer cursor (1165) to a different local target [-2, 5, 1] MUST notify!
            bridge.stall_offer["task"]["next_step"]["local"] = [-2, 5, 1]
            planning.run_once(runtime)
            self.assertTrue(bridge.planning_finishes[-1]["notify"])

            # Repeating [-2, 5, 1] is suppressed until player explicitly resumes or says "材料齐了"
            planning.run_once(runtime)
            self.assertFalse(bridge.planning_finishes[-1]["notify"])
            runtime.handle(make_req("材料齐了", job={**active_job_v2, "job_id": v3_plan["plan_id"]}))
            planning.run_once(runtime)
            self.assertTrue(bridge.planning_finishes[-1]["notify"])


if __name__ == "__main__":
    unittest.main()
