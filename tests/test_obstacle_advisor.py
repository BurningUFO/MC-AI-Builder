"""Offline unit tests for the Deterministic Embodied Obstacle & Self-Healing Advisor."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
import unittest

from src.architect.obstacle_advisor import (
    MAX_REPAIR_PROMPT_CHARS,
    OBSTACLE_CATEGORIES,
    ObstacleAdvice,
    advise_construction_obstacle,
    is_managed_support_block,
)
from src.construction.plan import make_plan
from src.core.building import Building
from src.core.contracts import ChatActionButton, ChatActionEnvelope, ChatActionKind


class ObstacleAdvisorTests(unittest.TestCase):
    def _assert_valid_advice(self, advice: ObstacleAdvice, expected_category: str) -> None:
        self.assertIsInstance(advice, ObstacleAdvice)
        self.assertTrue(advice.has_obstacle)
        self.assertEqual(advice.category, expected_category)
        self.assertIn(advice.category, OBSTACLE_CATEGORIES)
        self.assertTrue(advice.diagnosis_zh.strip())
        self.assertTrue(advice.repair_prompt_brief.strip())
        self.assertLessEqual(len(advice.repair_prompt_brief), MAX_REPAIR_PROMPT_CHARS)
        self.assertGreaterEqual(len(advice.suggested_edits), 1)
        self.assertGreaterEqual(len(advice.action_buttons), 1)
        for btn in advice.action_buttons:
            self.assertIsInstance(btn, ChatActionButton)
            self.assertIsInstance(btn.kind, ChatActionKind)
            # Every button must cleanly validate inside a ChatActionEnvelope
            env = ChatActionEnvelope(reply_text=advice.diagnosis_zh[:580], buttons=(btn,))
            self.assertEqual(len(env.buttons), 1)
        # Immutable dataclass + JSON-serializable to_dict()
        with self.assertRaises(FrozenInstanceError):
            advice.category = "mutated"  # type: ignore[misc]
        roundtrip = json.loads(json.dumps(advice.to_dict()))
        self.assertEqual(roundtrip["category"], expected_category)
        self.assertTrue(roundtrip["has_obstacle"])

    def test_category_1_managed_container_support_barrel_lantern_plan_and_building(self) -> None:
        b = Building("Container Prop House")
        b.place((10, 5, 10), "minecraft:spruce_planks")
        b.place((10, 6, 10), "minecraft:barrel", facing="up", open="false")
        b.place((10, 7, 10), "minecraft:lantern", hanging="false", waterlogged="false")
        b.place((9, 7, 10), "quark:dark_oak_bookshelf")
        plan = make_plan(b, building_id="medieval_house", version=1, origin=(0, 64, 0), rotation=0)

        status = {
            "job": {
                "job_id": "job_mh_01",
                "state": "paused",
                "reason": "no_reachable_placement_stance",
                "processed": 1464,
                "total": 1474,
                "next_step": {"local": [10, 7, 10], "block": "minecraft:lantern"},
                "last_failure": {
                    "reason": "no_reachable_placement_stance",
                    "local": [10, 7, 10],
                    "block": "minecraft:lantern",
                },
            }
        }

        for plan_input in (plan, b):
            with self.subTest(plan_type=type(plan_input).__name__):
                advice = advise_construction_obstacle(status, plan=plan_input, target_id="job_mh_01")
                self._assert_valid_advice(advice, "managed_container_support")
                self.assertEqual(advice.reason_code, "no_reachable_placement_stance")
                self.assertEqual(advice.target_local, (10, 7, 10))
                self.assertEqual(advice.target_block, "minecraft:lantern")
                self.assertEqual(advice.blocking_positions, ((10, 6, 10),))
                self.assertIn("[10, 7, 10]", advice.diagnosis_zh)
                self.assertIn("[10, 6, 10]", advice.diagnosis_zh)
                self.assertIn("barrel", advice.diagnosis_zh)
                self.assertIn("spruce_planks", advice.repair_prompt_brief)
                edit_actions = [e["action"] for e in advice.suggested_edits]
                self.assertIn("detach_managed_container_prop", edit_actions)
                self.assertIn("substitute_container_support", edit_actions)
                btn_kinds = [btn.kind for btn in advice.action_buttons]
                self.assertIn(ChatActionKind.APPROVE_REVISION, btn_kinds)
                self.assertIn(ChatActionKind.APPROVE_MATERIAL_SWAP, btn_kinds)

        # Hanging lantern underneath a managed chest also classifies as managed_container_support
        b_hang = Building("Hanging Under Chest")
        b_hang.place((2, 3, 2), "minecraft:chest", facing="north")
        b_hang.place((2, 2, 2), "minecraft:soul_lantern", hanging="true")
        hang_status = {
            "task": {
                "state": "paused",
                "last_failure": {"reason": "placement_rejected", "local": [2, 2, 2]},
            }
        }
        hang_advice = advise_construction_obstacle(hang_status, plan=b_hang)
        self._assert_valid_advice(hang_advice, "managed_container_support")
        self.assertEqual(hang_advice.blocking_positions, ((2, 3, 2),))
        self.assertTrue(is_managed_support_block("minecraft:furnace"))
        self.assertTrue(is_managed_support_block("minecraft:lectern"))
        self.assertTrue(is_managed_support_block("minecraft:red_bed"))
        self.assertFalse(is_managed_support_block("minecraft:spruce_planks"))

    def test_category_2_enclosed_cavity_and_would_seal_neighbor(self) -> None:
        # 6-neighbor enclosed cavity around (3, 2, 3)
        b = Building("Sealed Vault")
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, 1, 0), (0, -1, 0)):
            b.place((3 + dx, 2 + dy, 3 + dz), "minecraft:stone_bricks")
        b.place((3, 2, 3), "minecraft:oak_planks")

        cavity_status = {
            "job": {
                "state": "paused",
                "reason": "no_reachable_placement_stance",
                "next_step": {"local": [3, 2, 3], "block": "minecraft:oak_planks"},
                "last_failure": {"reason": "no_reachable_placement_stance", "local": [3, 2, 3]},
            }
        }
        advice = advise_construction_obstacle(cavity_status, plan=b)
        self._assert_valid_advice(advice, "enclosed_cavity_or_sealed_sightline")
        self.assertEqual(advice.target_local, (3, 2, 3))
        self.assertEqual(len(advice.blocking_positions), 6)
        self.assertIn((4, 2, 3), advice.blocking_positions)
        self.assertIn("open_access", advice.repair_prompt_brief)
        self.assertEqual(advice.suggested_edits[0]["strategy"], "open_access")

        # Explicit would_seal_neighbor reason
        seal_offer = {
            "event": "failure:would_seal_neighbor",
            "task": {
                "state": "paused",
                "last_failure": {
                    "reason": "would_seal_neighbor",
                    "local": [3, 2, 3],
                    "sealed_neighbor": [3, 2, 4],
                },
            },
        }
        seal_advice = advise_construction_obstacle(seal_offer, plan=b)
        self._assert_valid_advice(seal_advice, "enclosed_cavity_or_sealed_sightline")
        self.assertEqual(seal_advice.reason_code, "would_seal_neighbor")
        self.assertIn((3, 2, 4), seal_advice.blocking_positions)

    def test_category_3_missing_support_anchor_hanging_floor_and_wall(self) -> None:
        # 3a. Top-hung lantern lacking sturdy DOWN support at (4, 4, 4) (occupied by non-sturdy glass_pane)
        b_hang = Building("Hanging No Anchor")
        b_hang.place((4, 0, 4), "minecraft:stone_bricks")
        b_hang.place((4, 3, 4), "minecraft:lantern", hanging="true")
        b_hang.place((4, 4, 4), "minecraft:glass_pane")
        hang_status = {
            "job": {
                "state": "paused",
                "last_failure": {"reason": "placement_rejected", "local": [4, 3, 4]},
            }
        }
        hang_advice = advise_construction_obstacle(hang_status, plan=b_hang)
        self._assert_valid_advice(hang_advice, "missing_support_anchor")
        self.assertEqual(hang_advice.blocking_positions, ((4, 4, 4),))
        self.assertIn("[4, 4, 4]", hang_advice.diagnosis_zh)
        self.assertIn("DOWN", hang_advice.repair_prompt_brief)

        # 3b. Floor-mounted potted plant lacking UP support at (2, 1, 2) (empty air above y=0 floor)
        b_floor = Building("Floating Pot")
        b_floor.place((0, 0, 0), "minecraft:stone_bricks")
        b_floor.place((2, 2, 2), "minecraft:potted_oak_sapling")
        floor_status = {
            "job": {
                "state": "paused",
                "last_failure": {"reason": "unexpected_block_state", "local": [2, 2, 2]},
            }
        }
        floor_advice = advise_construction_obstacle(floor_status, plan=b_floor)
        self._assert_valid_advice(floor_advice, "missing_support_anchor")
        self.assertEqual(floor_advice.blocking_positions, ((2, 1, 2),))
        self.assertIn("[2, 1, 2]", floor_advice.diagnosis_zh)
        self.assertIn("UP", floor_advice.repair_prompt_brief)

        # 3c. Wall-mounted torch lacking sturdy backing at (1, 2, 2) when facing=east
        b_wall = Building("Floating Wall Torch")
        b_wall.place((0, 0, 0), "minecraft:stone_bricks")
        b_wall.place((2, 2, 2), "minecraft:wall_torch", facing="east")
        wall_status = {
            "job": {
                "state": "paused",
                "last_failure": {"reason": "placement_rejected", "local": [2, 2, 2]},
            }
        }
        wall_advice = advise_construction_obstacle(wall_status, plan=b_wall)
        self._assert_valid_advice(wall_advice, "missing_support_anchor")
        self.assertEqual(wall_advice.blocking_positions, ((1, 2, 2),))
        self.assertIn("[1, 2, 2]", wall_advice.diagnosis_zh)

    def test_category_4_protected_or_out_of_bounds(self) -> None:
        for reason in ("protected_facility", "outside_approved_area", "unsafe_interaction"):
            with self.subTest(reason=reason):
                status = {
                    "job": {
                        "state": "paused",
                        "reason": reason,
                        "last_failure": {
                            "reason": reason,
                            "local": [15, 2, -1],
                            "block": "minecraft:spruce_planks",
                        },
                    }
                }
                advice = advise_construction_obstacle(status, target_id="site_auth_07")
                self._assert_valid_advice(advice, "protected_or_out_of_bounds")
                self.assertEqual(advice.reason_code, reason)
                self.assertEqual(advice.target_local, (15, 2, -1))
                self.assertIn((15, 2, -1), advice.blocking_positions)
                btn_kinds = [b.kind for b in advice.action_buttons]
                self.assertIn(ChatActionKind.APPROVE_SITE, btn_kinds)
                site_btn = next(b for b in advice.action_buttons if b.kind == ChatActionKind.APPROVE_SITE)
                self.assertEqual(site_btn.target_id, "site_auth_07")

    def test_category_5_scaffold_cleanup_and_high_overhang(self) -> None:
        # 5a. Explicit scaffold cleanup failure
        for reason in ("scaffold_cleanup_unreachable", "scaffold_cleanup_blocked"):
            with self.subTest(reason=reason):
                offer = {
                    "event": "failure:507",
                    "task": {
                        "state": "paused",
                        "next_step": {"local": [3, 6, 7], "block": "minecraft:spruce_log"},
                        "last_failure": {
                            "reason": reason,
                            "route": {"failed_scaffold_offsets": [[0, -3, 1]]},
                        },
                    },
                }
                advice = advise_construction_obstacle(offer)
                self._assert_valid_advice(advice, "scaffold_or_high_overhang_blocked")
                self.assertEqual(advice.reason_code, reason)
                self.assertIn("scaffold_descent", advice.repair_prompt_brief)
                self.assertEqual(advice.suggested_edits[0]["strategy"], "scaffold_descent")

        # 5b. High-altitude overhang (local_y >= 4) lacking stance/scaffold column
        b_high = Building("High Overhang")
        b_high.place((4, 0, 4), "minecraft:stone_bricks")
        b_high.place((4, 1, 4), "minecraft:oak_fence")
        b_high.place((4, 6, 4), "minecraft:spruce_stairs", facing="north", half="bottom")
        high_status = {
            "job": {
                "state": "paused",
                "reason": "no_reachable_placement_stance",
                "next_step": {"local": [4, 6, 4], "block": "minecraft:spruce_stairs"},
                "last_failure": {"reason": "no_reachable_placement_stance", "local": [4, 6, 4]},
            }
        }
        high_advice = advise_construction_obstacle(high_status, plan=b_high)
        self._assert_valid_advice(high_advice, "scaffold_or_high_overhang_blocked")
        self.assertEqual(high_advice.target_local, (4, 6, 4))
        self.assertIn((4, 0, 4), high_advice.blocking_positions)
        self.assertIn("scaffold_descent", high_advice.repair_prompt_brief)

    def test_no_obstacle_clean_return_for_nominal_and_supply_shortages(self) -> None:
        cases = [
            ("none_input", None),
            ("empty_dict", {}),
            (
                "running_nominal_with_stale_failure",
                {
                    "job": {
                        "state": "running",
                        "processed": 50,
                        "total": 100,
                        "last_failure": {"reason": "placement_stalled", "local": [1, 2, 3]},
                    }
                },
            ),
            ("completed_job", {"job": {"state": "completed", "processed": 100, "total": 100}}),
            (
                "supply_shortage_awaiting_materials",
                {
                    "job": {
                        "state": "paused",
                        "reason": "awaiting_materials",
                        "last_failure": {"reason": "out_of_material", "local": [1, 2, 3]},
                    }
                },
            ),
            (
                "supply_shortage_out_of_tool",
                {
                    "event": "failure:out_of_tool",
                    "task": {"state": "paused", "reason": "out_of_tool"},
                },
            ),
        ]
        for label, payload in cases:
            with self.subTest(case=label):
                advice = advise_construction_obstacle(payload)
                self.assertFalse(advice.has_obstacle)
                self.assertEqual(advice.category, "none")
                self.assertEqual(advice.blocking_positions, ())
                self.assertEqual(advice.suggested_edits, ())
                self.assertEqual(advice.action_buttons, ())
                self.assertEqual(advice.diagnosis_zh, "")
                self.assertEqual(advice.repair_prompt_brief, "")

    def test_validly_anchored_prop_rejection_and_malformed_support_token_guards(self) -> None:
        # Validly anchored floor lantern or wall torch with placement_rejected must NOT falsely report missing_support_anchor
        b = Building("Anchored Prop Rejection")
        for x in range(3):
            for z in range(3):
                b.place((x, 0, z), "minecraft:spruce_planks")
        b.place((1, 1, 1), "minecraft:lantern", hanging="false")
        status = {
            "job": {
                "state": "paused",
                "reason": "placement_rejected",
                "next_step": {"local": [1, 1, 1], "block": "minecraft:lantern"},
                "last_failure": {"reason": "placement_rejected", "local": [1, 1, 1]},
            }
        }
        advice = advise_construction_obstacle(status, plan=b)
        self.assertTrue(advice.has_obstacle)
        self.assertNotEqual(advice.category, "missing_support_anchor")
        self.assertNotIn("支座位置为空", advice.diagnosis_zh)

        # Malformed support_block token must omit APPROVE_MATERIAL_SWAP rather than emitting empty payload={}
        malformed_status = {
            "job": {
                "state": "paused",
                "reason": "no_reachable_placement_stance",
                "next_step": {"local": [2, 2, 2], "block": "minecraft:lantern"},
                "last_failure": {
                    "reason": "no_reachable_placement_stance",
                    "local": [2, 2, 2],
                    "support_block": "bad token:barrel",
                    "support_local": [2, 1, 2],
                },
            }
        }
        mal_advice = advise_construction_obstacle(malformed_status)
        self._assert_valid_advice(mal_advice, "managed_container_support")
        for btn in mal_advice.action_buttons:
            self.assertNotEqual(btn.kind.value, "approve_material_swap")


if __name__ == "__main__":
    unittest.main()
