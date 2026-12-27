"""Pure-CPU offline integration tests for Runtime / Planning intelligence wiring & DualBrainProvider."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from src.architect import construction_intel, planning
from src.architect.gemini_provider import DualBrainProvider
from src.architect.providers import (
    InvalidOutput,
    ModelBudgetExhausted,
    ModelCancelled,
    ModelRateLimited,
    ModelTimeout,
)
from src.architect.runtime import ArchitectClient, Runtime, SessionStore
from src.core.contracts import ChatActionEnvelope, ChatActionKind


class _RecordingClient(ArchitectClient):
    """In-memory ArchitectClient stub capturing answers and planning operations without network I/O."""

    def __init__(self) -> None:
        self.token = "offline-test-token"
        self.answers: list[dict] = []
        self.planning_calls: list[dict] = []

    def _call(self, endpoint: str, body=None, **_kwargs):
        if endpoint == "architect/answer":
            self.answers.append(dict(body or {}))
            return {"ok": True}
        if endpoint == "architect/planning":
            payload = dict(body or {})
            self.planning_calls.append(payload)
            op = payload.get("operation")
            if op == "act":
                return {"result": "accepted", "execution": payload.get("action")}
            if op in ("thinking", "finish"):
                return {"ok": True}
            return {"result": "completed"}
        raise AssertionError(f"Unexpected bridge endpoint in offline test: {endpoint}")


class _InMemoryStore:
    """Fast in-memory SessionStore double for latency-sensitive System-1 reflex tests."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.saved_work: list[tuple[str, str, dict | None, dict | None]] = []
        self._blocker_keys: set[tuple[str, str, int, str]] = set()

    def design(self, _plan_id):
        return None

    def latest_building_design(self, _building_id, _version=None):
        return None

    def dialog(self, _player_id, limit=32):
        return []

    def task_memory(self, _session, _job):
        return [], {}

    def save_work(self, session, job, decision=None, *, subgoals=None):
        self.saved_work.append((session, job, decision, subgoals))

    def record_blocker_alert(self, session, job, cursor, category, _message=""):
        key = (session, job, cursor, category)
        first = key not in self._blocker_keys
        self._blocker_keys.add(key)
        return first


def _base_request(**overrides) -> dict:
    req = {
        "request_id": str(uuid4()),
        "player_id": "player-offline-1",
        "dimension": "minecraft:overworld",
        "position": [10, 64, 12],
        "facing": "south",
        "suggested_origin": [12, 64, 14],
        "approved_area": {"min": [0, 60, 0], "max": [32, 90, 32]},
        "ground_near_anchor": {},
        "message": "帮我看看材料够不够？",
    }
    req.update(overrides)
    return req


def _reflex_offer(
    *,
    event: str = "action_completed",
    user_hint: str | None = None,
    npc_materials: dict[str, int] | None = None,
    warehouse_items: dict[str, int] | None = None,
    groups: list[dict] | None = None,
) -> dict:
    job_id = str(uuid4())
    offer: dict = {
        "job_id": job_id,
        "building_version": 1,
        "lease": str(uuid4()),
        "player_id": "player-reflex-1",
        "brain": True,
        "event": event,
        "can_move": True,
        "can_prepare": True,
        "strategies": ["prioritize", "collect"],
        "npc": {
            "present": True,
            "local": [1, 0, 1],
            "materials": (
                {"minecraft:spruce_planks": 16, "minecraft:stone_bricks": 16}
                if npc_materials is None
                else npc_materials
            ),
        },
        "supply": {
            "mode": "survival",
            "warehouse_approved": True,
            "warehouse_items": (
                {"minecraft:oak_planks": 32, "minecraft:spruce_planks": 64}
                if warehouse_items is None
                else warehouse_items
            ),
        },
        "groups": (
            [
                {
                    "group": "g_warehouse_far",
                    "steps": 4,
                    "operation": "place",
                    "materials": {"minecraft:oak_planks": 4},
                    "first_local": [20, 0, 20],
                    "last_local": [23, 0, 20],
                },
                {
                    "group": "g_partial_near",
                    "steps": 4,
                    "operation": "place",
                    "materials": {"minecraft:spruce_planks": 2, "minecraft:oak_planks": 2},
                    "first_local": [2, 0, 2],
                    "last_local": [3, 0, 2],
                },
                {
                    "group": "g_ready_far",
                    "steps": 3,
                    "operation": "place",
                    "materials": {"minecraft:stone_bricks": 3},
                    "first_local": [18, 0, 18],
                    "last_local": [18, 0, 20],
                },
                {
                    "group": "g_best_ready",
                    "steps": 6,
                    "operation": "place",
                    "materials": {"minecraft:spruce_planks": 6},
                    "first_local": [1, 0, 1],
                    "last_local": [2, 0, 2],
                },
            ]
            if groups is None
            else groups
        ),
        "task": {
            "job_id": job_id,
            "state": "running",
            "processed": 12,
            "total": 40,
            "placed": 12,
            "building_version": 1,
        },
    }
    if user_hint is not None:
        offer["user_hint"] = user_hint
    return offer


class RuntimeIntelWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._env_patch = patch.dict(os.environ, {"MC_AI_BUILDER_RENDER_MODE": "skip"}, clear=False)
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()

    def test_language_context_and_material_reply_shortage_substitution_wiring(self) -> None:
        with TemporaryDirectory() as tmp:
            client = _RecordingClient()
            store = SessionStore(Path(tmp))
            provider = MagicMock()
            provider.key = None
            provider.decide.return_value = {
                "action": "get_material_status",
                "message": "我核对了一下附近箱子的备料情况。",
            }
            runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")

            supply = {
                "mode": "survival",
                "warehouse_approved": True,
                "containers": 2,
                "reason": "awaiting_materials",
                "requirements": {
                    "minecraft:dark_oak_stairs": {
                        "unit": "items", "required": 16, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 16,
                    },
                    "minecraft:birch_planks": {
                        "unit": "items", "required": 24, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 24,
                    },
                    "minecraft:spruce_stairs": {
                        "unit": "items", "required": 8, "npc": 4, "warehouse": 32, "craftable": 0, "missing": 0,
                    },
                },
                "npc_items": {
                    "minecraft:spruce_stairs": 4,
                },
                "warehouse_items": {
                    "minecraft:spruce_stairs": 32,  # free surplus = 4 + 32 - 8 = 28 >= 16
                    "minecraft:oak_planks": 64,     # free surplus = 64 >= 24
                },
            }
            request = _base_request(
                supply=supply,
                world_digest={
                    "schema_version": 1,
                    "progress": {
                        "job_id": "job_wood_swap_01",
                        "state": "paused",
                        "processed": 10,
                        "total": 60,
                        "placed": 10,
                    },
                },
            )

            # 1. Verify Runtime.language_context populates context["shortage_advice"]
            ctx = runtime.language_context(request, "材料够不够？")
            self.assertIn("shortage_advice", ctx)
            advice = ctx["shortage_advice"]
            self.assertTrue(advice["fully_resolvable"])
            self.assertIn(
                {"match": "minecraft:dark_oak_stairs", "block": "minecraft:spruce_stairs"},
                advice["replace_blocks"],
            )
            self.assertIn(
                {"match": "minecraft:birch_planks", "block": "minecraft:oak_planks"},
                advice["replace_blocks"],
            )
            self.assertIn("spruce_stairs", advice["pitch"])
            self.assertIn("oak_planks", advice["pitch"])

            # 2. Verify Runtime.material_reply includes Chinese substitution pitch & merges buttons without duplicates
            reply = runtime.material_reply(request, "材料够不够？")
            self.assertEqual(provider.decide.call_count, 1)
            self.assertIn("spruce_stairs", reply)
            self.assertIn("替换", reply)

            self.assertEqual(len(client.answers), 1)
            answer_payload = client.answers[0]
            self.assertIn("envelope", answer_payload)
            envelope = ChatActionEnvelope.from_dict(answer_payload["envelope"])
            kinds = [btn.kind for btn in envelope.buttons]
            commands = [btn.architect_command() for btn in envelope.buttons]

            self.assertIn(ChatActionKind.APPROVE_MATERIAL_SWAP, kinds)
            self.assertIn(ChatActionKind.RESCAN_SUPPLY, kinds)
            # RESCAN_SUPPLY is generated by both persona.build_supply_envelope and shortage_advisor;
            # merging must deduplicate by architect_command().
            self.assertEqual(len(commands), len(set(commands)))
            self.assertEqual(kinds.count(ChatActionKind.RESCAN_SUPPLY), 1)

            swap_btn = next(btn for btn in envelope.buttons if btn.kind == ChatActionKind.APPROVE_MATERIAL_SWAP)
            self.assertEqual(swap_btn.target_id, "job_wood_swap_01")
            self.assertIn(swap_btn.payload.get("from"), {"minecraft:dark_oak_stairs", "minecraft:birch_planks"})
            self.assertIn(swap_btn.payload.get("to"), {"minecraft:spruce_stairs", "minecraft:oak_planks"})

    def test_language_context_populates_situational_digest_during_active_job(self) -> None:
        with TemporaryDirectory() as tmp:
            client = _RecordingClient()
            store = SessionStore(Path(tmp))
            provider = MagicMock()
            provider.key = None
            runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")

            job_id = str(uuid4())
            active_request = _base_request(
                activity="climbing_scaffold",
                npc={
                    "present": True,
                    "walked_blocks": 80.0,
                    "scaffold_work_y": 72,
                },
                job={
                    "job_id": job_id,
                    "state": "running",
                    "building_version": 2,
                    "processed": 45,
                    "total": 100,
                    "placed": 40,
                    "removed": 5,
                    "current_phase": "STRUCTURE",
                    "temporary_blocks": 4,
                    "supply": {"phase": "idle", "trips": 2},
                    "performance": {
                        "execution_wall_ms": 60_000,
                        "walked_blocks": 80.0,
                    },
                },
            )

            ctx = runtime.language_context(active_request, "现在施工进度怎么样？")
            self.assertIn("situational_digest", ctx)
            expected_digest = construction_intel.build_situational_digest(active_request)
            self.assertEqual(ctx["situational_digest"], expected_digest)

            digest = ctx["situational_digest"]
            self.assertEqual(digest["state"], "running")
            self.assertEqual(digest["regime"], "high_altitude_scaffolding")
            self.assertEqual(digest["processed"], 45)
            self.assertEqual(digest["total_steps"], 100)
            self.assertEqual(digest["remaining_steps"], 55)
            self.assertEqual(digest["progress_pct"], 45.0)
            self.assertEqual(digest["active_scaffolds"], 4)
            self.assertEqual(digest["walked_blocks"], 80.0)
            self.assertEqual(digest["walked_per_placement"], 2.0)
            self.assertEqual(digest["supply_trips"], 2)
            self.assertEqual(digest["throughput_blocks_per_min"], 45.0)
            self.assertGreater(digest["eta_seconds"], 0.0)
            self.assertIn("45/100", digest["concise_status_zh"])

            # Without an active job, situational_digest is not injected
            idle_ctx = runtime.language_context(_base_request(), "你好")
            self.assertNotIn("situational_digest", idle_ctx)
            self.assertNotIn("obstacle_advice", idle_ctx)

    def test_language_context_wires_obstacle_advice_on_paused_obstacle_and_skips_shortage(self) -> None:
        from src.core.building import Building

        with TemporaryDirectory() as tmp:
            client = _RecordingClient()
            store = SessionStore(Path(tmp))
            provider = MagicMock()
            provider.key = None
            runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")

            job_id = str(uuid4())
            model = Building("Barrel Lantern Fixture")
            model.place((10, 5, 10), "minecraft:spruce_planks")
            model.place((10, 6, 10), "minecraft:barrel", facing="up", open="false")
            model.place((10, 7, 10), "minecraft:lantern", hanging="false", waterlogged="false")
            store.reserve(
                job_id,
                "medieval_house",
                0,
                model,
                (12, 64, 14),
                0,
                {},
                "load_project",
                kind="project",
                source_project="medieval_house",
            )

            paused_obstacle_req = _base_request(
                job={
                    "job_id": job_id,
                    "state": "paused",
                    "reason": "no_reachable_placement_stance",
                    "building_version": 1,
                    "processed": 1464,
                    "total": 1474,
                    "placed": 1464,
                    "next_step": {"local": [10, 7, 10], "block": "minecraft:lantern"},
                    "last_failure": {
                        "reason": "no_reachable_placement_stance",
                        "local": [10, 7, 10],
                        "block": "minecraft:lantern",
                    },
                },
            )
            ctx = runtime.language_context(paused_obstacle_req, "为什么停在 1464 步不动了？")
            self.assertEqual(ctx["situational_digest"]["regime"], "paused_obstacle")
            self.assertIn("obstacle_advice", ctx)
            obs = ctx["obstacle_advice"]
            self.assertTrue(obs["has_obstacle"])
            self.assertEqual(obs["category"], "managed_container_support")
            self.assertEqual(obs["target_local"], [10, 7, 10])
            self.assertEqual(obs["blocking_positions"], [[10, 6, 10]])
            self.assertLessEqual(len(obs["repair_prompt_brief"]), 900)
            self.assertGreaterEqual(len(obs["action_buttons"]), 1)

            # Pure supply pause (paused_shortage) must NOT attach obstacle_advice
            shortage_req = _base_request(
                job={
                    "job_id": job_id,
                    "state": "paused",
                    "reason": "awaiting_materials",
                    "building_version": 1,
                    "processed": 100,
                    "total": 1474,
                    "placed": 100,
                },
            )
            shortage_ctx = runtime.language_context(shortage_req, "怎么暂停了？")
            self.assertEqual(shortage_ctx["situational_digest"]["regime"], "paused_shortage")
            self.assertNotIn("obstacle_advice", shortage_ctx)

    def test_planning_expose_work_attaches_obstacle_advice_on_failure_offer(self) -> None:
        from src.core.building import Building

        with TemporaryDirectory() as tmp:
            client = _RecordingClient()
            store = SessionStore(Path(tmp))
            seen_contexts: list[dict] = []

            def _capture_decide(ctx: dict) -> dict:
                seen_contexts.append(dict(ctx))
                return {"action": "chat", "message": "已定位障碍根因。"}

            provider = MagicMock()
            provider.key = None
            provider.decide.side_effect = _capture_decide
            runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")

            job_id = str(uuid4())
            model = Building("Failure Offer Barrel Lantern")
            model.place((10, 5, 10), "minecraft:spruce_planks")
            model.place((10, 6, 10), "minecraft:barrel", facing="up", open="false")
            model.place((10, 7, 10), "minecraft:lantern", hanging="false", waterlogged="false")
            store.reserve(
                job_id,
                "medieval_house",
                0,
                model,
                (0, 64, 0),
                0,
                {},
                "load_project",
                kind="project",
                source_project="medieval_house",
            )

            failure_offer = {
                "job_id": job_id,
                "building_version": 1,
                "lease": str(uuid4()),
                "player_id": "player-failure-1",
                "brain": True,
                "event": "failure:no_reachable_placement_stance",
                "can_move": True,
                "can_prepare": False,
                "strategies": ["prioritize", "open_access"],
                "groups": [
                    {
                        "group": "next",
                        "steps": 1,
                        "operation": "place",
                        "materials": {"minecraft:lantern": 1},
                        "first_local": [10, 7, 10],
                        "last_local": [10, 7, 10],
                    }
                ],
                "task": {
                    "job_id": job_id,
                    "state": "paused",
                    "reason": "no_reachable_placement_stance",
                    "processed": 1464,
                    "total": 1474,
                    "placed": 1464,
                    "building_version": 1,
                    "next_step": {"local": [10, 7, 10], "block": "minecraft:lantern"},
                    "last_failure": {
                        "reason": "no_reachable_placement_stance",
                        "local": [10, 7, 10],
                        "block": "minecraft:lantern",
                    },
                },
            }

            intent = planning.decide(
                runtime,
                {"message": "根据这次施工失败事件决定下一步。", "event": "construction"},
                offer=failure_offer,
            )
            self.assertEqual(intent["action"], "chat")
            self.assertEqual(len(seen_contexts), 1)
            work_ctx = seen_contexts[0]["work"]
            self.assertIn("obstacle_advice", work_ctx)
            obs = work_ctx["obstacle_advice"]
            self.assertTrue(obs["has_obstacle"])
            self.assertEqual(obs["category"], "managed_container_support")
            self.assertEqual(obs["reason_code"], "no_reachable_placement_stance")
            self.assertEqual(obs["target_local"], [10, 7, 10])
            self.assertEqual(obs["blocking_positions"], [[10, 6, 10]])
            self.assertLessEqual(len(obs["repair_prompt_brief"]), 900)

    def test_reflex_continuation_system1_fast_path_under_5ms_zero_llm_calls(self) -> None:
        with TemporaryDirectory() as tmp:
            for event_name in ("action_completed", "action_completed@12,65,-4"):
                with self.subTest(event=event_name):
                    client = _RecordingClient()
                    store = _InMemoryStore(Path(tmp))
                    provider = MagicMock()
                    provider.key = None
                    provider.decide.side_effect = AssertionError("System-2 LLM must not be called on System-1 reflex")
                    runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")

                    offer = _reflex_offer(event=event_name)
                    context = {"message": "根据这次施工事件决定下一步。", "event": "construction"}

                    started = time.perf_counter()
                    intent = planning.decide(runtime, context, offer=offer)
                    elapsed_ms = (time.perf_counter() - started) * 1000.0

                    self.assertEqual(intent, {"action": "execute_group", "group": "g_best_ready"})
                    self.assertEqual(provider.decide.call_count, 0)
                    self.assertLess(elapsed_ms, 5.0, f"System-1 reflex took {elapsed_ms:.3f} ms (limit 5.0 ms)")

                    act_calls = [c for c in client.planning_calls if c.get("operation") == "act"]
                    self.assertEqual(len(act_calls), 1)
                    self.assertEqual(act_calls[0]["action"], "execute_group")
                    self.assertEqual(act_calls[0]["group"], "g_best_ready")
                    self.assertEqual(len(store.saved_work), 1)

            # Non-`next` fully-stocked group with unstocked `next` sends ONLY `reorder_work` on the current lease (1 act call!)
            client = _RecordingClient()
            store = _InMemoryStore(Path(tmp))
            provider = MagicMock()
            provider.key = None
            provider.decide.side_effect = AssertionError("System-2 LLM must not be called when warehouse has full stock")
            runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")
            offer_wh = _reflex_offer(
                event="action_completed@12,65,-4",
                npc_materials={},
                warehouse_items={"minecraft:oak_planks": 32},
                groups=[
                    {
                        "group": "next",
                        "steps": 2,
                        "operation": "place",
                        "materials": {"minecraft:birch_planks": 2},
                        "first_local": [1, 0, 1],
                        "last_local": [2, 0, 1],
                    },
                    {
                        "group": "g_wh_stocked",
                        "steps": 4,
                        "operation": "place",
                        "materials": {"minecraft:oak_planks": 4},
                        "first_local": [2, 0, 2],
                        "last_local": [5, 0, 2],
                    },
                ],
            )
            started = time.perf_counter()
            wh_intent = planning.decide(runtime, {"message": "next", "event": "construction"}, offer=offer_wh)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            self.assertEqual(wh_intent, {"action": "reorder_work", "group": "g_wh_stocked"})
            self.assertEqual(provider.decide.call_count, 0)
            self.assertLess(elapsed_ms, 5.0)
            act_calls = [c for c in client.planning_calls if c.get("operation") == "act"]
            self.assertEqual(len(act_calls), 1)
            self.assertEqual(act_calls[0]["action"], "reorder_work")
            self.assertEqual(act_calls[0]["group"], "g_wh_stocked")
            self.assertEqual(len(store.saved_work), 1)

            # Follow-up lease once `next` is fully stocked dispatches ONLY `prepare_materials(collect)` (1 act call)
            client2 = _RecordingClient()
            store2 = _InMemoryStore(Path(tmp))
            runtime2 = Runtime(client2, provider, store2, instance=None, blender=None, render_mode="skip")
            offer_next_stocked = _reflex_offer(
                event="action_completed@12,65,-4",
                npc_materials={},
                warehouse_items={"minecraft:oak_planks": 32},
                groups=[
                    {
                        "group": "next",
                        "steps": 4,
                        "operation": "place",
                        "materials": {"minecraft:oak_planks": 4},
                        "first_local": [2, 0, 2],
                        "last_local": [5, 0, 2],
                    },
                ],
            )
            started = time.perf_counter()
            collect_intent = planning.decide(runtime2, {"message": "next", "event": "construction"}, offer=offer_next_stocked)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            self.assertEqual(collect_intent, {"action": "prepare_materials", "strategy": "collect"})
            self.assertEqual(provider.decide.call_count, 0)
            self.assertLess(elapsed_ms, 5.0)
            act_actions_2 = [c["action"] for c in client2.planning_calls if c.get("operation") == "act"]
            self.assertEqual(act_actions_2, ["prepare_materials"])

    def test_reflex_continuation_uses_offer_supply_npc_items_and_respects_can_prepare_false(self) -> None:
        with TemporaryDirectory() as tmp:
            # 1. Exact live BMC4 Case 2 offer payload: offer["supply"] carries warehouse_items + npc_items,
            #    offer["can_prepare"] is False, and offer has no top-level npc.materials field.
            client = _RecordingClient()
            store = _InMemoryStore(Path(tmp))
            provider = MagicMock()
            provider.key = None
            provider.decide.side_effect = AssertionError("System-2 LLM must not be called when npc_items covers group")
            runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")

            job_id = str(uuid4())
            live_offer = {
                "job_id": job_id,
                "building_version": 1,
                "lease": str(uuid4()),
                "player_id": "player-live-bmc4",
                "brain": True,
                "event": "action_completed",
                "can_move": True,
                "can_prepare": False,
                "strategies": ["prioritize"],
                "supply": {
                    "warehouse_items": {"minecraft:spruce_planks": 69},
                    "npc_items": {"minecraft:spruce_planks": 59},
                },
                "groups": [
                    {
                        "group": "next",
                        "steps": 14,
                        "operation": "place",
                        "materials": {"minecraft:spruce_planks": 14},
                        "first_local": [0, 1, 0],
                        "last_local": [3, 1, 3],
                    },
                ],
                "task": {
                    "job_id": job_id,
                    "state": "running",
                    "processed": 20,
                    "total": 80,
                    "placed": 20,
                    "building_version": 1,
                },
            }
            context = {"message": "根据这次施工事件决定下一步。", "event": "construction"}
            intel = construction_intel.score_planning_offer_groups(live_offer)
            self.assertEqual(intel["ranked_groups"][0]["in_hand_coverage"], 1.0)
            intent = planning.decide(runtime, context, offer=live_offer)

            self.assertEqual(intent, {"action": "execute_group", "group": "next"})
            self.assertEqual(provider.decide.call_count, 0)
            act_calls = [c for c in client.planning_calls if c.get("operation") == "act"]
            self.assertEqual(len(act_calls), 1)
            self.assertEqual(act_calls[0]["action"], "execute_group")
            self.assertEqual(act_calls[0]["group"], "next")
            self.assertFalse(any(c.get("action") == "prepare_materials" for c in act_calls))

            # 2. Defensive guard: even if in_hand_coverage < 1.0 (ready_group is None), can_prepare=False
            #    must NEVER dispatch prepare_materials into 409 supply_already_ready — it executes "next" directly!
            client_guard = _RecordingClient()
            store_guard = _InMemoryStore(Path(tmp))
            provider_guard = MagicMock()
            provider_guard.key = None
            provider_guard.decide.side_effect = AssertionError("System-2 LLM must not be called when can_prepare=False")
            runtime_guard = Runtime(client_guard, provider_guard, store_guard, instance=None, blender=None, render_mode="skip")

            guard_offer = dict(live_offer)
            guard_offer["supply"] = {"warehouse_items": {"minecraft:spruce_planks": 69}}
            ctx_guard = {"message": "根据这次施工事件决定下一步。", "event": "construction"}
            guard_intent = planning.decide(runtime_guard, ctx_guard, offer=guard_offer)

            self.assertEqual(guard_intent, {"action": "execute_group", "group": "next"})
            self.assertEqual(provider_guard.decide.call_count, 0)
            guard_acts = [c for c in client_guard.planning_calls if c.get("operation") == "act"]
            self.assertEqual([c["action"] for c in guard_acts], ["execute_group"])
            self.assertEqual(guard_acts[0]["group"], "next")

    def test_reflex_continuation_escalates_to_system2_when_preconditions_unmet(self) -> None:
        escalation_cases = [
            ("job_started_event", _reflex_offer(event="job_started")),
            ("action_failed_event", _reflex_offer(event="action_failed")),
            ("player_hint_event", _reflex_offer(event="player_hint")),
            ("explicit_user_hint", _reflex_offer(event="action_completed", user_hint="请先砌西侧外墙")),
            (
                "zero_stocked_groups",
                _reflex_offer(
                    event="action_completed",
                    npc_materials={},
                    warehouse_items={},
                ),
            ),
            (
                "partial_coverage_only",
                _reflex_offer(
                    event="action_completed",
                    npc_materials={"minecraft:spruce_planks": 2},
                    warehouse_items={},
                    groups=[
                        {
                            "group": "next",
                            "steps": 4,
                            "operation": "place",
                            "materials": {"minecraft:spruce_planks": 2, "minecraft:oak_planks": 2},
                            "first_local": [1, 0, 1],
                            "last_local": [4, 0, 1],
                        },
                    ],
                ),
            ),
            (
                "partial_warehouse_coverage_only",
                _reflex_offer(
                    event="action_completed",
                    npc_materials={},
                    warehouse_items={"minecraft:spruce_planks": 2},
                    groups=[
                        {
                            "group": "next",
                            "steps": 4,
                            "operation": "place",
                            "materials": {"minecraft:spruce_planks": 4},
                            "first_local": [1, 0, 1],
                            "last_local": [4, 0, 1],
                        },
                    ],
                ),
            ),
        ]

        with TemporaryDirectory() as tmp:
            for case_name, offer in escalation_cases:
                with self.subTest(case=case_name):
                    client = _RecordingClient()
                    store = _InMemoryStore(Path(tmp))
                    provider = MagicMock()
                    provider.key = None
                    provider.decide.return_value = {
                        "action": "chat",
                        "message": f"system2_handled:{case_name}",
                    }
                    runtime = Runtime(client, provider, store, instance=None, blender=None, render_mode="skip")

                    context = {"message": "根据这次施工事件决定下一步。", "event": "construction"}
                    intent = planning.decide(runtime, context, offer=offer)

                    self.assertEqual(provider.decide.call_count, 1)
                    self.assertEqual(intent["action"], "chat")
                    self.assertEqual(intent["message"], f"system2_handled:{case_name}")
                    act_calls = [c for c in client.planning_calls if c.get("operation") == "act"]
                    self.assertEqual(act_calls, [])

    def test_dual_brain_provider_sticky_hot_failover_on_rate_limit_and_budget_exhausted(self) -> None:
        # 1. Primary raises ModelRateLimited (429) -> fails over to secondary in 1 turn and sticks
        primary_429 = MagicMock()
        primary_429.model = "gemini-primary-429"
        primary_429.decide.side_effect = ModelRateLimited("HTTP 429 RESOURCE_EXHAUSTED")
        primary_429.decide_with_metrics.side_effect = AssertionError("Primary must not be re-hit after failover")

        secondary = MagicMock()
        secondary.model = "codex-fallback"
        secondary.decide.side_effect = [
            {"action": "chat", "message": "fallback_turn_1"},
            {"action": "chat", "message": "fallback_turn_2"},
        ]
        secondary.decide_with_metrics.return_value = (
            {"action": "chat", "message": "fallback_turn_3"},
            {"status": "completed", "effective": {"model": "codex-fallback"}},
        )

        dual = DualBrainProvider(primary_429, secondary, primary_name="gemini", fallback_name="codex")
        self.assertFalse(dual.failed_over)
        self.assertIs(dual.active_provider, primary_429)
        self.assertEqual(dual.model, "gemini-primary-429")

        turn1 = dual.decide({"message": "turn 1"})
        self.assertEqual(turn1, {"action": "chat", "message": "fallback_turn_1"})
        self.assertTrue(dual.failed_over)
        self.assertIs(dual.active_provider, secondary)
        self.assertEqual(dual.model, "codex-fallback")
        self.assertIn("ModelRateLimited", dual.failover_reason or "")
        self.assertEqual(primary_429.decide.call_count, 1)
        self.assertEqual(secondary.decide.call_count, 1)

        # Sticky routing: subsequent turns go straight to secondary without re-hitting primary
        turn2 = dual.decide({"message": "turn 2"})
        self.assertEqual(turn2, {"action": "chat", "message": "fallback_turn_2"})
        turn3_intent, turn3_metrics = dual.decide_with_metrics({"message": "turn 3"})
        self.assertEqual(turn3_intent, {"action": "chat", "message": "fallback_turn_3"})
        self.assertEqual(turn3_metrics["status"], "completed")
        self.assertEqual(primary_429.decide.call_count, 1)
        self.assertEqual(primary_429.decide_with_metrics.call_count, 0)
        self.assertEqual(secondary.decide.call_count, 2)
        self.assertEqual(secondary.decide_with_metrics.call_count, 1)

        # 2. Primary raises ModelBudgetExhausted -> immediate 1-turn failover & sticky routing
        primary_budget = MagicMock()
        primary_budget.terrain_with_metrics.side_effect = ModelBudgetExhausted("Gemini turn budget exhausted")
        primary_budget.decide.side_effect = AssertionError("Primary must not be re-hit after budget failover")

        secondary_budget = MagicMock()
        secondary_budget.terrain_with_metrics.return_value = ({"action": "accept", "reason": "ok"}, {"status": "completed"})
        secondary_budget.decide.return_value = {"action": "chat", "message": "post_budget_sticky"}

        dual_budget = DualBrainProvider(primary_budget, secondary_budget)
        res, _ = dual_budget.terrain_with_metrics("design", {"brief": "test"})
        self.assertEqual(res["action"], "accept")
        self.assertTrue(dual_budget.failed_over)
        self.assertIn("ModelBudgetExhausted", dual_budget.failover_reason or "")
        self.assertEqual(primary_budget.terrain_with_metrics.call_count, 1)

        post = dual_budget.decide({"message": "follow up"})
        self.assertEqual(post, {"action": "chat", "message": "post_budget_sticky"})
        self.assertEqual(primary_budget.decide.call_count, 0)
        self.assertEqual(secondary_budget.decide.call_count, 1)

        # 3. Non-failover errors (InvalidOutput, ModelCancelled, ModelTimeout) propagate without failing over
        for non_failover_exc in (
            InvalidOutput("bad schema"),
            ModelCancelled("cancelled by user"),
            ModelTimeout("deadline exceeded"),
        ):
            with self.subTest(exc=type(non_failover_exc).__name__):
                p = MagicMock()
                p.decide.side_effect = non_failover_exc
                fb = MagicMock()
                d = DualBrainProvider(p, fb)
                with self.assertRaises(type(non_failover_exc)):
                    d.decide({"message": "hi"})
                self.assertFalse(d.failed_over)
                self.assertEqual(fb.decide.call_count, 0)


if __name__ == "__main__":
    unittest.main()
