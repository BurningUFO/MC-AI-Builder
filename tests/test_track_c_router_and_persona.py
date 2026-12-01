"""Track C offline multi-turn regression suite: @Builder unified router, inventory-aware design, and persona."""

from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from src.architect import planning
from src.architect.codex_provider import (
    MAX_CONTEXT_BYTES,
    SLIDING_WINDOW_RECENT,
    compact_terrain_payload,
    context_message,
)
from src.architect.persona import (
    inventory_digest_from_supply,
    is_deferrable_furnishing,
)
from src.architect.runtime import ArchitectClient, Runtime, SessionStore
from src.architect.terrain_design import json_hash
from src.core.building import write_json
from src.core.contracts import (
    BuildPhase,
    ChatActionEnvelope,
    ChatActionKind,
    CursorProgress,
    ElevationDigest,
    WorldDigest,
)
from src.renderers.revision_preview import RENDER_MODE_ENV

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "m11_manor"


class MockProvider:
    """Deterministic offline provider (zero network, zero SDK subprocess) for multi-turn Track C scenarios."""

    model = "mock-architect-v1"
    key = None

    def __init__(self, manor_blueprint: dict, tower_glass_patch: dict):
        self.manor_blueprint = manor_blueprint
        self.tower_glass_patch = tower_glass_patch
        self.decide_contexts: list[dict] = []
        self.terrain_calls: list[tuple[str, dict]] = []
        self.next_decide: dict | None = None

    def decide(self, context: dict) -> dict:
        self.decide_contexts.append(deepcopy(context))
        if self.next_decide is not None:
            out, self.next_decide = self.next_decide, None
            return out
        msg = context.get("message", "")
        if context.get("event") == "construction":
            return {
                "action": "chat",
                "message": "二层北侧临时脚手架回收路线被屋檐挡住了，我在安全落脚点停稳等你确认。",
            }
        if context.get("event") == "supply_update":
            return {
                "action": "get_material_status",
                "message": "我刚把 16 格内的三只箱子盘点完：灰岩砖、云杉木板和蓝色瓦片都很充裕。",
            }
        if any(word in msg for word in ("进度", "建到哪", "多少步")):
            return {"action": "get_construction_progress"}
        if any(word in msg for word in ("书架", "软装", "缺料", "箱子")):
            return {
                "action": "chat",
                "message": "书房里的书架属于室内软装，咱们完全可以先用箱子里现成的木石把主体和蓝瓦屋顶封顶。",
            }
        return {"action": "chat", "message": "收到，我在这儿陪你一起看现场。"}

    def terrain_with_metrics(self, purpose: str, payload: dict, *, observation=None, previews=()):
        self.terrain_calls.append((purpose, deepcopy(payload)))
        effective = {"effective": {"model": self.model}}
        if purpose == "design":
            guidance = payload.get("inventory_guidance") or {}
            stocked = guidance.get("stocked_highlights") or {}
            # Verify inventory-aware guidance was injected BEFORE model generation.
            assert "quark:limestone_bricks" in stocked, "Expected stocked limestone_bricks in pre-design guidance"
            assert "minecraft:spruce_planks" in stocked, "Expected stocked spruce_planks in pre-design guidance"
            return (
                {
                    "action": "design",
                    "reason": "顺应 11 格山坡高差错层落基，选用箱内充裕的灰岩砖砌筑台基、云杉木构架与蓝瓦坡顶。",
                    "name": self.manor_blueprint["name"],
                    "placement": {
                        "origin": [0, 0, 0],
                        "rotation": self.manor_blueprint["rotation"],
                        "footprint": deepcopy(self.manor_blueprint["footprint"]),
                    },
                    "sections": deepcopy(self.manor_blueprint["sections"]),
                    "excavation": deepcopy(self.manor_blueprint["excavation"]),
                    "landings": deepcopy(self.manor_blueprint["landings"]),
                    "observe": None,
                    "views": None,
                },
                effective,
            )
        if purpose == "edit":
            return (
                {
                    "action": "edit",
                    "reason": self.tower_glass_patch["reason"],
                    "name": None,
                    "placement": None,
                    "sections": deepcopy(self.tower_glass_patch["sections"]),
                    "excavation": None,
                    "landings": None,
                    "observe": None,
                    "views": None,
                },
                effective,
            )
        if purpose == "reflect":
            return (
                {
                    "action": "pass",
                    "reason": "山地台基、圆塔立面与屋面坡度衔接自然。",
                    "name": None,
                    "placement": None,
                    "sections": None,
                    "excavation": None,
                    "landings": None,
                    "observe": None,
                    "views": None,
                    "issue": None,
                },
                effective,
            )
        raise AssertionError(f"Unexpected terrain purpose: {purpose}")


class FakeForgeBridgeClient(ArchitectClient):
    """In-memory ArchitectClient recording stage/survey/answer/planning wire calls offline."""

    def __init__(self, terrain_snapshot: dict, supply_snapshot: dict):
        self.token = "a" * 64
        self.timeout = 5.0
        self.terrain_snapshot = terrain_snapshot
        self.supply_snapshot = supply_snapshot
        self.calls: list[tuple[str, dict | None]] = []
        self.answers: list[dict] = []
        self.staged_plans: list[tuple[str, dict]] = []
        self.planning_finishes: list[dict] = []
        self.stall_offer: dict | None = None

    def _call(self, endpoint: str, body: dict | None = None, timeout: float | None = None):
        self.calls.append((endpoint, deepcopy(body)))
        if endpoint == "architect/survey":
            assert body and body.get("action") == "terrain_map"
            return {
                "min": self.terrain_snapshot["min"],
                "max": self.terrain_snapshot["max"],
                "surface_y": self.terrain_snapshot["surface_y"],
                "surface_block": self.terrain_snapshot["surface_block"],
                "features": self.terrain_snapshot["features"],
                "relief": self.terrain_snapshot["relief"],
            }
        if endpoint == "architect/stage":
            assert body is not None
            mode = body["mode"]
            plan = body["plan"]
            if mode != "check":
                self.staged_plans.append((mode, deepcopy(plan)))
            changes = [
                {
                    "local": action["local"],
                    "world": action["local"],
                    "category": "add",
                    "actual": {"id": "minecraft:air", "properties": {}},
                    "desired": {"id": action["id"], "properties": action.get("properties", {})},
                }
                for action in plan.get("actions", ())
            ]
            foundation_count = len(plan.get("terrain", {}).get("foundation", ()))
            total_targets = len(plan.get("actions", ()))
            return {
                "new_version": {
                    "plan_id": plan["plan_id"],
                    "building_id": plan["building_id"],
                    "building_version": plan["building_version"],
                    "origin": plan["origin"],
                    "rotation": plan["rotation"],
                    "model_sha256": plan["model_sha256"],
                },
                "counts": {
                    "keep": 0,
                    "add": total_targets,
                    "remove": 0,
                    "replace": 0,
                    "conflict": 0,
                },
                "changes": changes,
                "supply": deepcopy(self.supply_snapshot),
                "terrain_sha256": json_hash(plan.get("terrain", {})),
                "terrain": {
                    "relief": self.terrain_snapshot["relief"],
                    "foundation_blocks": foundation_count,
                    "structure_blocks": total_targets - foundation_count,
                    "foundation_contacts": [],
                    "landings": [
                        {"local": pos, "initially_standable": True, "planned_standable": True}
                        for pos in plan.get("terrain", {}).get("landings", ())
                    ],
                },
            }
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


class TrackCRouterAndPersonaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.terrain_snapshot = json.loads((FIXTURES / "terrain_snapshot.json").read_text(encoding="utf-8"))
        cls.manor_blueprint = json.loads((FIXTURES / "manor_blueprint.json").read_text(encoding="utf-8"))
        cls.inventory_snapshot = json.loads((FIXTURES / "inventory_snapshot.json").read_text(encoding="utf-8"))
        cls.tower_glass_patch = json.loads(
            (FIXTURES / "revision_repros" / "m11-revision-repro-0.json").read_text(encoding="utf-8")
        )
        cls.revision_context = json.loads(
            (FIXTURES / "revision_repros" / "round_tower_revision_context.json").read_text(encoding="utf-8")
        )

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.env_patcher = patch.dict(os.environ, {RENDER_MODE_ENV: "skip"})
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)
        self.subprocess_guard = patch(
            "subprocess.run",
            side_effect=AssertionError("Hardware/Offline Redline violated: subprocess.run is forbidden!"),
        )
        self.subprocess_guard.start()
        self.addCleanup(self.subprocess_guard.stop)

        self.player_id = str(uuid4())
        self.site_auth = str(uuid4())
        self.client = FakeForgeBridgeClient(self.terrain_snapshot, self.inventory_snapshot)
        self.provider = MockProvider(self.manor_blueprint, self.tower_glass_patch)
        self.store = SessionStore(self.root / "session")
        self.runtime = Runtime(
            self.client,
            self.provider,
            self.store,
            self.root / "instance",
            None,
            render_mode="skip",
        )

    def _base_world_digest(self, *, progress: CursorProgress | None = None) -> dict:
        elev = ElevationDigest(
            area_size=tuple(self.terrain_snapshot["site"]["area_size"]),
            min_surface_y=self.terrain_snapshot["min_surface_y"],
            max_surface_y=self.terrain_snapshot["max_surface_y"],
            relief=self.terrain_snapshot["relief"],
            standable_ratio=0.84,
            unknown_columns=self.terrain_snapshot["unknown_columns"],
            feature_counts=self.terrain_snapshot["feature_counts"],
        )
        inv = inventory_digest_from_supply(self.inventory_snapshot)
        return WorldDigest(elevation=elev, progress=progress, inventory_digest=inv).to_dict()

    def _natural_builder_request(self, message: str, **extra) -> dict:
        base = {
            "request_id": str(uuid4()),
            "player_id": self.player_id,
            "site_authorization": self.site_auth,
            "site_rotation": 0,
            "dimension": "minecraft:overworld",
            "position": [254, 81, 25],
            "facing": "south",
            "suggested_origin": list(self.manor_blueprint["origin"]),
            "approved_area": {
                "min": [236, 70, 19],
                "max": [272, 110, 55],
            },
            "ground_near_anchor": {"minecraft:grass_block": 20},
            "available_mod_blocks": deepcopy(self.manor_blueprint["available_mod_blocks"]),
            "supply": deepcopy(self.inventory_snapshot),
            "phase": "DESIGNING",
            "world_digest": self._base_world_digest(),
        }
        base.update(extra)
        base["message"] = message
        return base

    def test_scenario_1_and_2_natural_mountain_manor_routes_to_sloped_terrain_with_inventory_awareness(self):
        """Scenarios 1 & 2: Pure @Builder sloped manor auto-routing + M11 inventory-aware ('看米下锅') breakdown."""
        req = self._natural_builder_request("在这片山坡上帮我建一座带圆塔的错层折岚庄园")
        self.assertNotIn("terrain_design", req)
        self.assertNotIn("survey", req)

        self.runtime.handle(req)

        # Scenario 1 assertions: auto-routed to sloped terrain design via WorldDigest.elevation.relief == 11
        self.assertEqual(self.provider.decide_contexts, [], "Should not fall into flat INTENT_SCHEMA decide()")
        self.assertEqual([purpose for purpose, _ in self.provider.terrain_calls], ["design", "reflect"])
        self.assertEqual(len(self.client.staged_plans), 1)
        staged_mode, staged_plan = self.client.staged_plans[0]
        self.assertEqual(staged_mode, "new")
        self.assertIn("terrain", staged_plan)
        self.assertEqual(staged_plan["model_sha256"], self.manor_blueprint["model_sha256"])
        self.assertEqual(len(staged_plan["actions"]), 5973)

        # Scenario 2 assertions: inventory_digest & '看米下锅' guidance injected pre-generation + clear breakdown
        design_payload = self.provider.terrain_calls[0][1]
        self.assertIn("inventory_digest", design_payload)
        self.assertIn("inventory_guidance", design_payload)
        guidance = design_payload["inventory_guidance"]
        self.assertIn("看米下锅", guidance["policy"])
        self.assertGreaterEqual(guidance["stocked_highlights"]["quark:limestone_bricks"], 1081)
        self.assertGreaterEqual(guidance["stocked_highlights"]["minecraft:spruce_planks"], 1225)
        self.assertGreaterEqual(guidance["stocked_highlights"]["quark:blue_shingles"], 930)
        self.assertEqual(
            set(guidance["deferrable_furnishings"]),
            {"quark:dark_oak_bookshelf", "quark:spruce_bookshelf"},
        )

        self.assertEqual(len(self.client.answers), 1)
        answer = self.client.answers[0]
        self.assertTrue(answer["review"])
        envelope = ChatActionEnvelope.from_dict(answer["envelope"])
        self.assertIn("箱内已备齐", envelope.reply_text)
        self.assertIn("紧缺可替代/可后置软装项", envelope.reply_text)
        self.assertTrue(any("盘点摘要" in line and "箱内已备齐" in line for line in envelope.material_lines))
        button_kinds = [btn.kind for btn in envelope.buttons]
        self.assertIn(ChatActionKind.APPROVE_BUILD, button_kinds)
        self.assertIn(ChatActionKind.SKIP_SHORTAGE_FURNISHING, button_kinds)
        self.assertIn(ChatActionKind.APPROVE_MATERIAL_SWAP, button_kinds)
        self.assertIn(ChatActionKind.REJECT_DRAFT, button_kinds)

    def test_scenario_3_mid_construction_null_draft_round_tower_glass_swap_routes_to_revision(self):
        """Scenario 3: Post-approval (draft == None, active job at 1,116 placed blocks) @Builder glass swap."""
        # Turn 1: Create initial manor design via natural @Builder request
        initial_req = self._natural_builder_request("在这片山坡上设计一座折岚庄园")
        self.runtime.handle(initial_req)
        _, v1_plan = self.client.staged_plans[-1]
        v1_job_id = v1_plan["plan_id"]

        # Simulate Forge approval: session.draft becomes None; active job is mid-construction at 1,116 placed blocks!
        active_progress = CursorProgress(
            job_id=v1_job_id,
            state="running",
            processed=self.revision_context["processed_at_revision"],
            total=self.revision_context["target_count"],
            placed=self.revision_context["placed_at_revision"],
            removed=49,
            deferred_shortage_count=0,
            current_phase=BuildPhase.STRUCTURE,
            current_cluster_id="round_tower_c2",
        )
        active_job = {
            "job_id": v1_job_id,
            "building_id": v1_plan["building_id"],
            "building_version": 1,
            "origin": v1_plan["origin"],
            "rotation": v1_plan["rotation"],
            "model_sha256": v1_plan["model_sha256"],
            "state": "running",
            "processed": 1165,
            "placed": 1116,
            "total": 5973,
        }

        # Turn 2: Mid-build natural status query does NOT hijack into terrain revision
        status_req = self._natural_builder_request(
            "现在建到哪里了？完成多少步了？",
            phase="BUILDING",
            job=active_job,
            world_digest=self._base_world_digest(progress=active_progress),
        )
        self.assertNotIn("draft", status_req)
        self.runtime.handle(status_req)
        status_reply = self.client.answers[-1]["message"]
        self.assertIn("1165/5973", status_reply)
        self.assertIn("1116", status_reply)
        self.assertEqual(len(self.client.staged_plans), 1, "Status query must not stage a revision")

        # Turn 3: Mid-construction @Builder localized round-tower glass swap with draft == None!
        revise_req = self._natural_builder_request(
            "把圆塔玻璃换成蓝色染色玻璃",
            phase="BUILDING",
            job=active_job,
            world_digest=self._base_world_digest(progress=active_progress),
        )
        self.assertIsNone(revise_req.get("draft"))
        decide_count_before = len(self.provider.decide_contexts)

        self.runtime.handle(revise_req)

        # Must NOT fall into ordinary INTENT_SCHEMA decide() or schema failure!
        self.assertEqual(len(self.provider.decide_contexts), decide_count_before)
        self.assertEqual(self.provider.terrain_calls[-2][0], "edit")
        self.assertEqual(self.provider.terrain_calls[-1][0], "reflect")
        self.assertEqual(len(self.client.staged_plans), 2)

        rev_mode, v2_plan = self.client.staged_plans[-1]
        self.assertEqual(rev_mode, "revise")
        self.assertEqual(v2_plan["building_id"], v1_plan["building_id"])
        self.assertEqual(v2_plan["building_version"], 2)
        self.assertEqual(v2_plan["origin"], v1_plan["origin"])
        self.assertEqual(v2_plan["rotation"], v1_plan["rotation"])
        self.assertEqual(v2_plan["terrain"], v1_plan["terrain"])
        self.assertEqual(v2_plan["model_sha256"], self.revision_context["candidate_model_sha256"])

        rev_answer = self.client.answers[-1]
        self.assertTrue(rev_answer["review"])
        self.assertIn("局部改图改动 24 格", rev_answer["message"])
        rev_envelope = ChatActionEnvelope.from_dict(rev_answer["envelope"])
        self.assertEqual(rev_envelope.buttons[0].kind, ChatActionKind.APPROVE_REVISION)
        self.assertEqual(
            rev_envelope.buttons[0].architect_command(),
            f"/architect approve {v2_plan['plan_id']}",
        )

    def test_scenario_4_missing_quark_bookshelf_prompt_returns_clickable_skip_and_swap_buttons(self):
        """Scenario 4: Missing quark:*_bookshelf soft furnishing returns ChatActionEnvelope with skip & swap buttons."""
        self.assertTrue(is_deferrable_furnishing("quark:spruce_bookshelf"))
        self.assertTrue(is_deferrable_furnishing("quark:dark_oak_bookshelf"))
        self.assertFalse(is_deferrable_furnishing("quark:limestone_bricks"))

        job_id = self.revision_context["original_plan"]
        progress = CursorProgress(
            job_id=job_id,
            state="paused",
            processed=5831,
            total=5973,
            placed=5831,
            removed=0,
            deferred_shortage_count=142,
            current_phase=BuildPhase.FURNISHING,
            current_cluster_id="study_bookshelves",
        )

        # Both natural @Builder chat about missing bookshelves AND supply_update event emit clickable buttons
        for idx, extra in enumerate((
            {"phase": "BUILDING"},
            {"phase": "SUPPLY_CHECK", "event": "supply_update"},
        )):
            with self.subTest(case=idx):
                req = self._natural_builder_request(
                    "书房里的 quark 书架还没做够，能不能先跳过软装继续施工，或者先用箱子里的木板替代？",
                    job={
                        "job_id": job_id,
                        "building_version": 1,
                        "state": "paused",
                        "reason": "awaiting_materials",
                        "processed": 5831,
                        "placed": 5831,
                        "total": 5973,
                    },
                    world_digest=self._base_world_digest(progress=progress),
                    **extra,
                )
                self.runtime.handle(req)
                answer = self.client.answers[-1]
                self.assertIn("envelope", answer)
                envelope = ChatActionEnvelope.from_dict(answer["envelope"])
                self.assertIn("紧缺可替代/可后置软装项", envelope.reply_text)
                self.assertIn("spruce_bookshelf ×112", envelope.reply_text)
                self.assertIn("dark_oak_bookshelf ×30", envelope.reply_text)

                by_kind = {btn.kind: btn for btn in envelope.buttons}
                self.assertIn(ChatActionKind.SKIP_SHORTAGE_FURNISHING, by_kind)
                self.assertIn(ChatActionKind.APPROVE_MATERIAL_SWAP, by_kind)
                self.assertIn(ChatActionKind.RESCAN_SUPPLY, by_kind)

                skip_btn = by_kind[ChatActionKind.SKIP_SHORTAGE_FURNISHING]
                self.assertEqual(skip_btn.architect_command(), f"/architect skip_shortage {job_id}")

                swap_btn = by_kind[ChatActionKind.APPROVE_MATERIAL_SWAP]
                self.assertEqual(swap_btn.target_id, job_id)
                self.assertIn("bookshelf", swap_btn.payload["from"])
                self.assertTrue(swap_btn.payload["to"].endswith("_planks"))
                self.assertTrue(swap_btn.architect_command().startswith(f"/architect swap_material {job_id} "))

    def test_scenario_5_stuck_cursor_blocker_dedup_circuit_breaker_eliminates_5x_spam(self):
        """Scenario 5: 5 repeated stall polls at same (job_id, cursor, root_cause) -> 1 alert, 0 duplicate spam."""
        job_id = self.revision_context["original_plan"]
        lease_id = str(uuid4())
        self.client.stall_offer = {
            "job_id": job_id,
            "lease": lease_id,
            "player_id": self.player_id,
            "site_authorization": self.site_auth,
            "building_version": 1,
            "brain": False,
            "event": "failure:1165",
            "strategies": [],
            "groups": [],
            "task": {
                "job_id": job_id,
                "building_version": 1,
                "state": "paused",
                "reason": "scaffold_cleanup_unreachable",
                "processed": 1165,
                "total": 5973,
                "last_failure": {
                    "operation": "remove_scaffold",
                    "reason": "scaffold_cleanup_unreachable",
                },
            },
        }

        for _ in range(5):
            planning.run_once(self.runtime)

        self.assertEqual(len(self.client.planning_finishes), 5)
        notified_finishes = [row for row in self.client.planning_finishes if row.get("notify") is True]
        suppressed_finishes = [row for row in self.client.planning_finishes if row.get("notify") is False]

        self.assertEqual(len(notified_finishes), 1, "Exactly 1 player alert must be emitted across 5 stall polls")
        self.assertEqual(len(suppressed_finishes), 4, "Polls 2..5 at same cursor & root cause must be suppressed")
        self.assertEqual(len(self.runtime.emitted_blocker_envelopes), 1)
        self.assertEqual(self.runtime.suppressed_blocker_count, 4)

        first_alert = ChatActionEnvelope.from_dict(notified_finishes[0]["envelope"])
        self.assertEqual(
            [btn.kind for btn in first_alert.buttons],
            [ChatActionKind.RESUME_JOB, ChatActionKind.CANCEL_JOB],
        )

        # Survives Runtime restart via SQLite persistence
        reopened_runtime = Runtime(
            self.client,
            self.provider,
            SessionStore(self.root / "session"),
            self.root / "instance",
            None,
            render_mode="skip",
        )
        planning.run_once(reopened_runtime)
        self.assertFalse(self.client.planning_finishes[-1]["notify"])

        # Advancing cursor to a genuinely new step resets dedup for the new cursor
        self.client.stall_offer["event"] = "failure:1420"
        self.client.stall_offer["task"]["processed"] = 1420
        planning.run_once(reopened_runtime)
        self.assertTrue(self.client.planning_finishes[-1]["notify"])

    def test_scenario_6_long_multi_turn_sliding_window_compression_stays_within_max_context_bytes(self):
        """Scenario 6: 25+ turn conversation sliding-window compression strictly within MAX_CONTEXT_BYTES."""
        conv_key = self.runtime.conversation_key({"player_id": self.player_id, "site_authorization": self.site_auth})
        actions_cycle = (
            "create_design", "chat", "terrain_design", "get_material_status",
            "revise_design", "terrain_edit", "get_construction_progress", "surgical_edit",
        )
        for turn_idx in range(1, 26):
            act = actions_cycle[(turn_idx - 1) % len(actions_cycle)]
            user_msg = f"第{turn_idx}轮需求：请调整山坡折岚庄园第{turn_idx}处立面细部、灰岩基座与檐口挑出比例，兼顾箱内云杉库存。" * 3
            bot_reply = f"第{turn_idx}轮回复：已核对现场高差与 16 格箱内灰岩、云杉余量，局部更新完成并保持结构贯通。" * 3
            self.store.remember(str(uuid4()), conv_key, user_msg[:420], act, bot_reply[:300])

        req = self._natural_builder_request(
            "第26轮：帮我总结刚才的立面定稿，确认现在施工进度如何？",
            available_mod_blocks={f"quark:custom_stone_variant_{i}": {} for i in range(220)},
            workspace_projects=[
                {"name": f"project_{i}", "title": f"示例大型庄园工程_{i}", "aliases": [f"别名_{i}_a", f"别名_{i}_b"]}
                for i in range(36)
            ],
        )
        # Also populate a large voxel module list in active spec to stress-test multi-stage compaction
        active_plan_id = str(uuid4())
        heavy_modules = [
            {"mode": "fill", "from": [-6, i % 8, -6], "to": [6, i % 8, 6], "block": "minecraft:stone_bricks"}
            for i in range(48)
        ]
        write_json(self.root / "dummy.json", {"ok": True})
        from src.architect.design import VoxelDesign

        heavy_model = VoxelDesign.edit({"name": "大型测试宅邸", "modules": heavy_modules[:16]}).building()
        self.store.reserve(
            active_plan_id,
            "voxel_heavy",
            0,
            heavy_model,
            tuple(self.manor_blueprint["origin"]),
            0,
            {"name": "大型测试宅邸", "modules": heavy_modules},
            "create_design",
            kind="voxel",
        )
        req["draft"] = {
            "plan_id": active_plan_id,
            "building_id": "voxel_heavy",
            "building_version": 1,
            "origin": list(self.manor_blueprint["origin"]),
            "rotation": 0,
            "revision": False,
        }

        lang_ctx = self.runtime.language_context(req, req["message"])
        lang_ctx["workspace_projects"] = req["workspace_projects"]
        self.assertEqual(len(lang_ctx["recent"]), 25)

        encoded = context_message(lang_ctx)
        byte_len = len(encoded.encode("utf-8"))
        self.assertLessEqual(byte_len, MAX_CONTEXT_BYTES)

        decoded = json.loads(encoded)
        self.assertIn("history_summary", decoded)
        self.assertEqual(decoded["history_summary"]["compressed_turns"], 25 - SLIDING_WINDOW_RECENT)
        self.assertIn("第1轮需求", decoded["history_summary"]["initial_goal"])
        self.assertGreaterEqual(len(decoded["history_summary"]["key_decisions"]), 2)
        self.assertLessEqual(len(decoded["recent"]), SLIDING_WINDOW_RECENT)
        self.assertIn("第25轮需求", decoded["recent"][-1]["message"])

        # Also verify terrain payload compaction stays strictly bounded
        bloated_terrain = {
            "message": "山坡庄园细化",
            "terrain": {
                "features": [[x, z, 0, 2, "logs", "minecraft:spruce_log"] for x in range(30) for z in range(25)],
                "low_plants": [[x, z, 0, 0] for x in range(40) for z in range(40)],
            },
            "material_palette": [f"mod:block_variant_{i}" for i in range(600)],
            "inventory_guidance": {"stocked_highlights": {f"quark:item_{i}": i * 10 for i in range(60)}},
        }
        compact_str = compact_terrain_payload(bloated_terrain, max_bytes=40_000)
        self.assertLessEqual(len(compact_str.encode("utf-8")), 40_000)


if __name__ == "__main__":
    unittest.main()
