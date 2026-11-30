"""Stage 0 offline unit tests for M11 static fixtures, no-GPU guardrails, and cross-end contracts."""

import json
import math
import os
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import zlib

from src.__main__ import render_project, run_blender
from src.architect.design import DesignError
from src.architect.runtime import ArchitectClient
from src.architect.terrain_design import apply_patch, build_candidate
from src.construction.plan import demo_wall, make_plan, read_action_contracts
from src.construction.review_preview import preview_review
from src.core.building import Building, write_json
from src.core.contracts import (
    BuildPhase,
    ChatActionButton,
    ChatActionEnvelope,
    ChatActionKind,
    CursorProgress,
    ElevationDigest,
    InventoryDigest,
    StepContract,
    WorldDigest,
)
from src.renderers.revision_preview import (
    RENDER_MODE_ENV,
    TINY_PNG_BYTES,
    render_revision_placeholder,
    resolve_render_mode,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "m11_manor"


class Stage0FixturesTests(unittest.TestCase):
    def test_m11_terrain_and_blueprint_fixtures_are_compact_and_authentic(self):
        terrain = json.loads((FIXTURES / "terrain_snapshot.json").read_text(encoding="utf-8"))
        self.assertEqual(terrain["site"]["area_size"], [33, 30, 33])
        self.assertEqual(len(terrain["surface_y"]), 33)
        self.assertEqual(len(terrain["surface_y"][0]), 33)
        self.assertEqual(terrain["relief"], 11)
        self.assertGreater(len(terrain["features"]), 400)
        self.assertGreater(len(terrain["existing_blocks"]), 50)

        blueprint_path = FIXTURES / "manor_blueprint.json"
        self.assertLess(blueprint_path.stat().st_size, 600_000)
        raw = json.loads(blueprint_path.read_text(encoding="utf-8"))
        building = Building.read(blueprint_path)
        self.assertEqual(building.name, "折岚庄园")
        self.assertEqual(len(building.blocks), 5973)

        plan = make_plan(
            building,
            building_id=raw["building_id"],
            version=raw["building_version"],
            origin=tuple(raw["origin"]),
            rotation=raw["rotation"],
        )
        self.assertEqual(plan["model_sha256"], raw["model_sha256"])

    def test_m11_inventory_and_revision_repros_replay_offline(self):
        inventory = json.loads((FIXTURES / "inventory_snapshot.json").read_text(encoding="utf-8"))
        self.assertEqual(inventory["scan_radius"], 16)
        self.assertEqual(inventory["containers_count"], 3)
        center = inventory["scan_center"]
        for chest in inventory["containers"]:
            self.assertLessEqual(math.dist(center, chest["position"]), 16.0)
        self.assertEqual(
            inventory["shortages"],
            {"quark:dark_oak_bookshelf": 30, "quark:spruce_bookshelf": 112},
        )
        self.assertGreaterEqual(inventory["warehouse_items"]["quark:limestone_bricks"], 1081)
        self.assertGreaterEqual(inventory["warehouse_items"]["quark:blue_shingles"], 930)

        blueprint = json.loads((FIXTURES / "manor_blueprint.json").read_text(encoding="utf-8"))
        materials = blueprint["available_mod_blocks"]
        repro_0 = json.loads((FIXTURES / "revision_repros" / "m11-revision-repro-0.json").read_text(encoding="utf-8"))
        repro_1 = json.loads((FIXTURES / "revision_repros" / "m11-revision-repro-1.json").read_text(encoding="utf-8"))
        context = json.loads(
            (FIXTURES / "revision_repros" / "round_tower_revision_context.json").read_text(encoding="utf-8")
        )
        for repro in (repro_0, repro_1):
            edited, count = apply_patch(blueprint, repro, materials)
            self.assertEqual(count, 24)
            _, candidate_plan = build_candidate(
                edited,
                materials,
                plan_id=context["candidate_plan"],
                building_id=blueprint["building_id"],
                version=context["candidate_version"],
                origin=blueprint["origin"],
                rotation=blueprint["rotation"],
            )
            self.assertEqual(candidate_plan["model_sha256"], context["candidate_model_sha256"])

        stairs = json.loads(
            (FIXTURES / "revision_repros" / "north_entry_stairs_patch.json").read_text(encoding="utf-8")
        )
        with self.assertRaisesRegex(DesignError, "未选中"):
            apply_patch(blueprint, stairs["rejected_attempt"]["proposed_patch"], materials)
        self.assertEqual(stairs["verified_effect"]["after"], 2)


class NoGpuRenderGuardrailTests(unittest.TestCase):
    def _sample_report(self) -> dict:
        return {
            "new_version": {
                "plan_id": str(uuid4()),
                "building_id": "voxel_manor",
                "building_version": 1,
                "model_sha256": "a" * 64,
            },
            "changes": [
                {
                    "local": [0, 0, 0],
                    "category": "add",
                    "actual": {"id": "minecraft:air", "properties": {}},
                    "desired": {"id": "minecraft:stone_bricks", "properties": {}},
                }
            ],
            "terrain": {
                "landings": [{"local": [0, 0, -2]}, {"local": [0, 1, 0]}, {"local": [0, 5, 2]}],
            },
        }

    def test_tiny_png_is_valid_rgb_png_and_bpy_is_not_imported(self):
        self.assertNotIn("bpy", sys.modules)
        self.assertEqual(TINY_PNG_BYTES[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", TINY_PNG_BYTES[16:24])
        self.assertEqual((width, height), (1, 1))
        idat_len = int.from_bytes(TINY_PNG_BYTES[33:37], "big")
        idat_chunk = TINY_PNG_BYTES[37:41 + idat_len]
        idat_crc = int.from_bytes(TINY_PNG_BYTES[41 + idat_len:45 + idat_len], "big")
        self.assertEqual(zlib.crc32(idat_chunk) & 0xFFFFFFFF, idat_crc)
        self.assertEqual(len(zlib.decompress(idat_chunk[4:])), 4)

    def test_skip_and_mock_modes_never_launch_blender_subprocess(self):
        report = self._sample_report()
        with TemporaryDirectory() as temp, patch("subprocess.run", side_effect=AssertionError("subprocess forbidden")):
            root = Path(temp)
            report_file = root / "review.json"
            write_json(report_file, report)

            with patch.dict(os.environ, {RENDER_MODE_ENV: "skip"}):
                self.assertEqual(resolve_render_mode(), "skip")
                skip_out = root / "skip-out"
                meta = preview_review(report_file, None, skip_out, None, multi_angle=True)
                self.assertIsInstance(meta, dict)
                self.assertTrue(meta["skipped"])
                self.assertFalse(skip_out.exists())
                with self.assertRaisesRegex(RuntimeError, "blocked by no-GPU guardrail"):
                    run_blender(root / "blender.exe", root / "script.py")

            mock_out = root / "mock-out"
            blend_path = preview_review(report_file, None, mock_out, None, multi_angle=True, render_mode="mock")
            self.assertEqual(blend_path, mock_out.resolve() / "revision-review.blend")
            for expected in ("revision-review.blend", "current.png", "proposed.png", "proposed-rear.png"):
                self.assertTrue((mock_out / expected).is_file(), expected)

            model_path = root / "building.json"
            demo_wall().write(model_path)
            proj_skip = render_project(root / "blender.exe", model_path, root / "proj-skip", "medieval_house", render_mode="skip")
            self.assertTrue(proj_skip["skipped"])
            proj_mock = render_project(root / "blender.exe", model_path, root / "proj-mock", "medieval_house", render_mode="mock")
            self.assertTrue(proj_mock.is_file())
            self.assertTrue((root / "proj-mock" / "verification.json").is_file())

            placeholder = render_revision_placeholder(report, root / "direct-mock", multi_angle=False, render_mode="mock")
            self.assertEqual(placeholder["mode"], "mock")
            self.assertFalse(placeholder["skipped"])

            with self.assertRaises(ValueError):
                resolve_render_mode("invalid-gpu-mode")


class CrossEndContractsTests(unittest.TestCase):
    def test_plan_v2_preserves_v1_model_sha256_and_round_trips_step_contracts(self):
        wall = demo_wall()
        v1 = make_plan(wall, building_id="m1_wall", version=1, origin=(10, 64, 10))
        self.assertEqual(v1["schema_version"], 1)
        self.assertTrue(all(c.is_default for c in read_action_contracts(v1).values()))

        v2 = make_plan(
            wall,
            building_id="m1_wall",
            version=1,
            origin=(10, 64, 10),
            step_contracts={
                (0, 0, 0): StepContract(BuildPhase.FOUNDATION_STAIRS, "base_footing", False),
                (1, 1, 0): {"phase": "FURNISHING", "cluster_id": "glazing_a", "defer_on_shortage": True},
                (0, 2, 0): StepContract(BuildPhase.ROOF, "eave_cap", False),
            },
        )
        self.assertEqual(v2["schema_version"], 2)
        self.assertEqual(v1["model_sha256"], v2["model_sha256"])

        contracts = read_action_contracts(v2)
        self.assertEqual(contracts[(0, 0, 0)], StepContract(BuildPhase.FOUNDATION_STAIRS, "base_footing", False))
        self.assertEqual(contracts[(1, 1, 0)], StepContract(BuildPhase.FURNISHING, "glazing_a", True))
        self.assertEqual(contracts[(0, 2, 0)], StepContract(BuildPhase.ROOF, "eave_cap", False))
        self.assertEqual(contracts[(7, 0, 0)], StepContract(BuildPhase.STRUCTURE, None, False))

    def test_world_digest_and_chat_action_envelope_serialization_and_passthrough(self):
        digest = WorldDigest(
            elevation=ElevationDigest(
                area_size=(33, 30, 33),
                min_surface_y=-9,
                max_surface_y=2,
                relief=11,
                standable_ratio=0.85,
                unknown_columns=79,
                feature_counts={"vegetation": 455, "soil": 1},
            ),
            progress=CursorProgress(
                job_id="430d949b-6eec-5e9d-8335-c2fc6aef3cc7",
                state="paused",
                processed=1165,
                total=5973,
                placed=1116,
                removed=49,
                deferred_shortage_count=19,
                current_phase=BuildPhase.FURNISHING,
                current_cluster_id="library_shelves",
            ),
            inventory_digest=InventoryDigest(
                scan_radius=16,
                containers=3,
                warehouse_approved=True,
                stocked_totals={"quark:limestone_bricks": 704},
                missing_totals={"quark:spruce_bookshelf": 14, "quark:dark_oak_bookshelf": 5},
                deferrable_shortages=("quark:spruce_bookshelf", "quark:dark_oak_bookshelf"),
            ),
        )
        restored_digest = WorldDigest.from_dict(json.loads(json.dumps(digest.to_dict())))
        self.assertEqual(digest, restored_digest)

        plan_id = "430d949b-6eec-5e9d-8335-c2fc6aef3cc7"
        envelope = ChatActionEnvelope(
            reply_text="书架软装暂缺 19 格，可跳过缺料软装继续施工。",
            buttons=(
                ChatActionButton(ChatActionKind.APPROVE_SITE, "批准施工区", target_id="site-01"),
                ChatActionButton(ChatActionKind.APPROVE_BUILD, "批准开工", target_id=plan_id),
                ChatActionButton(
                    ChatActionKind.APPROVE_MATERIAL_SWAP,
                    "批准局部换料",
                    target_id=plan_id,
                    payload={"from": "minecraft:light_blue_stained_glass", "to": "minecraft:blue_stained_glass"},
                    style="secondary",
                ),
                ChatActionButton(
                    ChatActionKind.SKIP_SHORTAGE_FURNISHING,
                    "跳过缺料软装继续施工",
                    target_id=plan_id,
                    hover_text="后置云杉/深色橡木书架",
                ),
            ),
            material_lines=("用料 1/1  spruce_bookshelf ×14（还差 14）",),
        )
        wire = json.loads(json.dumps(envelope.to_dict()))
        restored_env = ChatActionEnvelope.from_dict(wire)
        self.assertEqual(envelope, restored_env)
        self.assertEqual(restored_env.buttons[0].architect_command(), "/architect site confirm site-01")
        self.assertEqual(restored_env.buttons[1].architect_command(), f"/architect approve {plan_id}")
        self.assertEqual(
            restored_env.buttons[2].architect_command(),
            f"/architect swap_material {plan_id} minecraft:light_blue_stained_glass minecraft:blue_stained_glass",
        )
        self.assertEqual(restored_env.buttons[3].architect_command(), f"/architect skip_shortage {plan_id}")

        with self.assertRaises(ValueError):
            ChatActionButton(ChatActionKind.APPROVE_BUILD, "非法注入", target_id="id\n/op bad")

        with TemporaryDirectory() as temp:
            cfg = Path(temp) / "architect.json"
            write_json(cfg, {"port": 18999, "token": "a" * 64})
            client = ArchitectClient(cfg)
            client._call = Mock(return_value={"ok": True})
            client.answer("req-1", envelope=envelope)
            endpoint, body = client._call.call_args.args
            self.assertEqual(endpoint, "architect/answer")
            self.assertEqual(body["message"], envelope.reply_text)
            self.assertEqual(len(body["chat_actions"]), 4)
            self.assertEqual(body["envelope"]["reply_text"], envelope.reply_text)


if __name__ == "__main__":
    unittest.main()
