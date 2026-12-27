"""Integration tests for LLM Pre-Build Terrain Brief, Mid-Build Brain Group Scoring, Shortage Substitution, and Double-Eave Phase Promotion."""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock

from src.architect.codex_provider import CONTEXT_KEYS, context_message
from src.architect.planning import decide
from src.construction.plan import infer_step_contracts
from src.core.building import Building
from src.core.contracts import BuildPhase


class LlmIntelligenceIntegrationTests(unittest.TestCase):
    def test_codex_context_message_retains_shortage_advice_and_situational_digest(self) -> None:
        self.assertIn("shortage_advice", CONTEXT_KEYS)
        self.assertIn("situational_digest", CONTEXT_KEYS)
        ctx = {
            "message": "缺什么料？能不能用箱子里现有的替换继续盖？",
            "shortage_advice": {
                "pitch": "附近箱子缺少 dark_oak_stairs ×24，但存有 spruce_stairs ×128。",
                "replace_blocks": [{"match": "minecraft:dark_oak_stairs", "block": "minecraft:spruce_stairs"}],
                "fully_resolvable": True,
            },
            "situational_digest": {
                "regime": "paused_shortage",
                "placed": 120,
                "total_steps": 200,
                "concise_status_zh": "当前已放置 120/200 格，因缺料暂停。",
            },
        }
        encoded = json.loads(context_message(ctx))
        self.assertEqual(
            encoded["shortage_advice"]["replace_blocks"],
            [{"match": "minecraft:dark_oak_stairs", "block": "minecraft:spruce_stairs"}],
        )
        self.assertEqual(encoded["situational_digest"]["regime"], "paused_shortage")

    def test_planning_decide_exposes_group_intelligence_to_brain_turn(self) -> None:
        captured_contexts: list[dict] = []

        runtime = MagicMock()
        runtime.clean.side_effect = lambda s: str(s)
        runtime.share_observations = False
        runtime.task_context.side_effect = lambda offer, task: dict(task)
        runtime.client.planning.return_value = {"result": "running"}

        def fake_decide(ctx: dict) -> dict:
            captured_contexts.append(json.loads(json.dumps(ctx)))
            if len(captured_contexts) == 1:
                best_group = ctx["work"]["group_intelligence"]["recommended_group"]
                return {
                    "action": "choose_work",
                    "strategy": "prioritize",
                    "group": best_group,
                    "message": "优先建造背包现货齐全的工作组。",
                }
            return {"action": "chat", "message": "已切换至现货工作组。"}

        runtime.provider.decide.side_effect = fake_decide

        offer = {
            "job_id": "11111111-1111-1111-1111-111111111111",
            "building_version": 1,
            "lease": "22222222-2222-2222-2222-222222222222",
            "event": "progress:1",
            "strategies": ["prioritize", "collect"],
            "npc": {
                "local": [1, 2, 1],
                "materials": {"minecraft:spruce_planks": 64},
            },
            "groups": [
                {
                    "group": "g1",
                    "placements": 8,
                    "first_local": [12, 2, 12],
                    "last_local": [14, 3, 14],
                    "materials": {"minecraft:stone_bricks": 16},
                },
                {
                    "group": "g2",
                    "placements": 8,
                    "first_local": [2, 2, 2],
                    "last_local": [4, 3, 4],
                    "materials": {"minecraft:spruce_planks": 16},
                },
            ],
            "task": {"state": "running", "processed": 64, "total": 256},
        }

        decide(runtime, {"message": "推进施工"}, offer=offer)
        self.assertGreaterEqual(len(captured_contexts), 1)
        intel = captured_contexts[0]["work"]["group_intelligence"]
        self.assertEqual(intel["recommended_group"], "g2")
        # Verify the model actually picked g2 and sent apply(group="g2")
        apply_calls = [
            call for call in runtime.client.planning.call_args_list
            if call.args and call.args[0] == "apply"
        ]
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(apply_calls[0].kwargs.get("group"), "g2")

    def test_double_eave_upper_overhang_bracket_promoted_to_roof_phase(self) -> None:
        b = Building("double_eave_test")
        # Ground plinth & wall column at z=-4
        for y in range(0, 11):
            b.place((10, y, -4), "minecraft:stone_bricks" if y == 0 else "minecraft:dark_oak_log", axis="y")
        # Lower roof skirt overhanging at z=-5, y=6..7
        b.place((10, 6, -5), "supplementaries:blue_shingles_stairs", facing="north", half="bottom", shape="straight")
        b.place((10, 7, -4), "supplementaries:blue_shingles")
        # Upper eave corbel bracket overhanging at (10, 10, -5), directly above lower roof (10, 6, -5)
        b.place((10, 10, -5), "minecraft:dark_oak_stairs", facing="north", half="top", shape="straight")
        # Upper roof above corbel at (10, 11, -5)
        b.place((10, 11, -5), "supplementaries:blue_shingles_stairs", facing="north", half="bottom", shape="straight")

        contracts = infer_step_contracts(b)
        self.assertEqual(contracts[(10, 6, -5)].phase, BuildPhase.ROOF)
        self.assertEqual(contracts[(10, 10, -5)].phase, BuildPhase.ROOF)
        self.assertEqual(contracts[(10, 11, -5)].phase, BuildPhase.ROOF)
        # Main wall column below lower roof remains FOUNDATION_STAIRS / STRUCTURE
        self.assertEqual(contracts[(10, 0, -4)].phase, BuildPhase.FOUNDATION_STAIRS)
        self.assertNotIn((10, 3, -4), contracts)  # default STRUCTURE

    def test_hierarchical_reflex_dispatches_zero_detour_and_escalates_on_shortage(self) -> None:
        runtime = MagicMock()
        runtime.clean.side_effect = lambda s: str(s)
        runtime.share_observations = False
        runtime.reflex_continuation = True
        runtime.coalesce_blocker_alert.side_effect = lambda _o, _t, ending: (True, ending, {})
        runtime.task_context.side_effect = lambda offer, task: dict(task)
        runtime.client.planning.return_value = {"result": "accepted"}

        # 1. action_completed with in-hand stocked group -> System-1 reflex dispatches without calling LLM
        offer_ready = {
            "job_id": "11111111-1111-1111-1111-111111111111",
            "building_version": 1,
            "lease": "33333333-3333-3333-3333-333333333333",
            "brain": True,
            "event": "action_completed@2,0,3",
            "supply": {"warehouse_items": {"minecraft:stone_bricks": 64}},
            "npc": {"local": [0, 0, 0], "materials": {"minecraft:stone_bricks": 16}},
            "groups": [
                {
                    "group": "g1",
                    "steps": 6,
                    "first_local": [1, 0, 1],
                    "last_local": [2, 0, 3],
                    "materials": {"minecraft:stone_bricks": 6},
                }
            ],
            "task": {"state": "running", "processed": 12, "total": 60},
        }
        res_ready = decide(runtime, {"message": "推进"}, offer=offer_ready)
        self.assertEqual(res_ready, {"action": "execute_group", "group": "g1"})
        runtime.provider.decide.assert_not_called()

        # 2. action_completed with 0 in-hand and 0 warehouse stock -> escalates to System-2 LLM
        runtime.provider.decide.return_value = {"action": "chat", "message": "缺少橡木楼梯，等待补料。"}
        offer_shortage = {
            **offer_ready,
            "supply": {"warehouse_items": {}},
            "npc": {"local": [0, 0, 0], "materials": {}},
            "groups": [
                {
                    "group": "next",
                    "steps": 8,
                    "first_local": [1, 3, 1],
                    "last_local": [4, 3, 1],
                    "materials": {"minecraft:oak_stairs": 8},
                }
            ],
        }
        res_shortage = decide(runtime, {"message": "推进"}, offer=offer_shortage)
        self.assertEqual(res_shortage["action"], "chat")
        runtime.provider.decide.assert_called_once()


if __name__ == "__main__":
    unittest.main()
