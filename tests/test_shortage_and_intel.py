"""Offline unit tests for shortage_advisor.py and construction_intel.py."""

import unittest

from src.architect.construction_intel import (
    build_situational_digest,
    score_planning_offer_groups,
)
from src.architect.shortage_advisor import (
    advise_material_shortages,
    classify_geometry_class,
    compute_free_surplus,
)
from src.architect.spatial_linter import SpatialLinter
from src.architect.surgical import replace_blocks
from src.construction.plan import infer_step_contracts
from src.core.building import Building
from src.core.contracts import BuildPhase, ChatActionButton, ChatActionEnvelope, ChatActionKind


class ShortageAdvisorTests(unittest.TestCase):
    def test_strict_geometry_classification_never_crosses_classes(self):
        self.assertEqual(classify_geometry_class("minecraft:dark_oak_stairs"), "stairs")
        self.assertEqual(classify_geometry_class("minecraft:spruce_slab"), "slab")
        self.assertEqual(classify_geometry_class("minecraft:stripped_spruce_log"), "log_axis")
        self.assertEqual(classify_geometry_class("minecraft:spruce_planks"), "planks_full")
        self.assertEqual(classify_geometry_class("minecraft:stone_bricks"), "masonry_full")
        self.assertEqual(classify_geometry_class("minecraft:mossy_cobblestone_wall"), "wall")
        self.assertEqual(classify_geometry_class("minecraft:oak_fence"), "fence")
        self.assertEqual(classify_geometry_class("minecraft:oak_fence_gate"), "fence_gate")
        self.assertEqual(classify_geometry_class("minecraft:oak_trapdoor"), "trapdoor")
        self.assertEqual(classify_geometry_class("minecraft:oak_door"), "door")
        self.assertEqual(classify_geometry_class("minecraft:light_blue_stained_glass"), "glass_full")
        self.assertEqual(classify_geometry_class("minecraft:light_blue_stained_glass_pane"), "glass_pane")
        self.assertEqual(classify_geometry_class("minecraft:lantern"), "light_hanging_or_standing")
        self.assertEqual(classify_geometry_class("minecraft:bookshelf"), "bookshelf_block")
        self.assertEqual(classify_geometry_class("handcrafted:oak_bookshelf"), "bookshelf_block")
        # Tools and gravity blocks must never be classified as substitutable blocks
        self.assertIsNone(classify_geometry_class("minecraft:iron_pickaxe"))
        self.assertIsNone(classify_geometry_class("minecraft:sand"))
        self.assertIsNone(classify_geometry_class("minecraft:gravel"))

    def test_stair_and_plank_shortage_preserves_geometry_and_affinity(self):
        # Chest has huge spruce_planks surplus (200), spruce_stairs surplus (36), oak_stairs surplus (120),
        # and oak_planks surplus (80). dark_oak_stairs must NEVER match spruce_planks and should prefer
        # dark-timber spruce_stairs over oak_stairs despite oak_stairs having more surplus.
        materials_status = {
            "requirements": {
                "minecraft:dark_oak_stairs": {
                    "unit": "items", "required": 24, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 24,
                },
                "minecraft:birch_planks": {
                    "unit": "items", "required": 32, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 32,
                },
                "minecraft:spruce_stairs": {
                    "unit": "items", "required": 10, "npc": 6, "warehouse": 40, "craftable": 0, "missing": 0,
                },
            },
            "npc_items": {
                "minecraft:spruce_stairs": 6,
            },
            "warehouse_items": {
                "minecraft:spruce_stairs": 40,  # free_surplus = 6 + 40 - 10 = 36
                "minecraft:oak_stairs": 120,
                "minecraft:spruce_planks": 200,
                "minecraft:oak_planks": 80,
            },
        }
        plan = advise_material_shortages(materials_status, target_id="job_alpha")
        self.assertTrue(plan.has_shortage)
        self.assertTrue(plan.fully_resolvable_by_substitution)
        self.assertEqual(plan.unresolved_items, [])

        by_missing = {s.missing_item: s for s in plan.substitutions}
        stair_sub = by_missing["minecraft:dark_oak_stairs"]
        self.assertEqual(stair_sub.substitute_item, "minecraft:spruce_stairs")
        self.assertEqual(stair_sub.geometry_class, "stairs")
        self.assertEqual(stair_sub.available_surplus, 36)
        self.assertEqual(stair_sub.allocated_count, 24)
        self.assertNotEqual(stair_sub.substitute_item, "minecraft:spruce_planks")

        plank_sub = by_missing["minecraft:birch_planks"]
        # Warm timber birch prefers oak_planks over spruce_planks despite spruce having larger surplus
        self.assertEqual(plank_sub.substitute_item, "minecraft:oak_planks")
        self.assertEqual(plank_sub.geometry_class, "planks_full")
        self.assertEqual(plank_sub.allocated_count, 32)

    def test_dark_oak_stairs_never_matches_spruce_planks_when_no_stairs_stocked(self):
        materials_status = {
            "requirements": {
                "minecraft:dark_oak_stairs": {
                    "unit": "items", "required": 16, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 16,
                },
                "minecraft:oak_door": {
                    "unit": "items", "required": 2, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 2,
                },
            },
            "npc_items": {},
            "warehouse_items": {
                "minecraft:spruce_planks": 512,
                "minecraft:dark_oak_planks": 512,
                "minecraft:oak_trapdoor": 64,
                "minecraft:oak_slab": 128,
            },
        }
        plan = advise_material_shortages(materials_status)
        self.assertTrue(plan.has_shortage)
        self.assertFalse(plan.fully_resolvable_by_substitution)
        self.assertEqual(plan.substitutions, [])
        self.assertEqual(plan.replace_blocks_rules, [])
        unresolved_ids = {item["item"] for item in plan.unresolved_items}
        self.assertEqual(unresolved_ids, {"minecraft:dark_oak_stairs", "minecraft:oak_door"})

    def test_no_double_counting_when_two_missing_stairs_compete_for_same_surplus(self):
        materials_status = {
            "requirements": {
                "minecraft:dark_oak_stairs": {
                    "unit": "items", "required": 16, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 16,
                },
                "minecraft:birch_stairs": {
                    "unit": "items", "required": 16, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 16,
                },
                "minecraft:spruce_stairs": {
                    "unit": "items", "required": 10, "npc": 5, "warehouse": 25, "craftable": 0, "missing": 0,
                },
            },
            "npc_items": {"minecraft:spruce_stairs": 5},
            "warehouse_items": {"minecraft:spruce_stairs": 25},  # true free surplus = 5 + 25 - 10 = 20
        }
        surplus = compute_free_surplus(materials_status)
        self.assertEqual(surplus["minecraft:spruce_stairs"], 20)

        plan = advise_material_shortages(materials_status)
        self.assertTrue(plan.has_shortage)
        self.assertFalse(plan.fully_resolvable_by_substitution)

        spruce_allocations = [
            s.allocated_count for s in plan.substitutions if s.substitute_item == "minecraft:spruce_stairs"
        ]
        # Cumulative allocations across all missing items must NEVER exceed the 20 free surplus!
        self.assertLessEqual(sum(spruce_allocations), 20)
        self.assertEqual(sum(spruce_allocations), 20)

        # Higher-affinity dark_oak_stairs gets full 16; birch_stairs gets remaining 4 and 12 unresolved
        by_missing = {s.missing_item: s for s in plan.substitutions}
        self.assertEqual(by_missing["minecraft:dark_oak_stairs"].allocated_count, 16)
        self.assertEqual(by_missing["minecraft:birch_stairs"].allocated_count, 4)
        self.assertEqual(len(plan.unresolved_items), 1)
        self.assertEqual(plan.unresolved_items[0]["item"], "minecraft:birch_stairs")
        self.assertEqual(plan.unresolved_items[0]["missing_count"], 12)
        # Only the fully covered single-material swap gets an unscoped replace_blocks rule
        self.assertEqual(
            plan.replace_blocks_rules,
            [{"match": "minecraft:dark_oak_stairs", "block": "minecraft:spruce_stairs"}],
        )

    def test_full_single_material_coverage_preferred_over_split(self):
        materials_status = {
            "requirements": {
                "minecraft:dark_oak_stairs": {
                    "unit": "items", "required": 20, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 20,
                },
            },
            "npc_items": {},
            "warehouse_items": {
                "minecraft:spruce_stairs": 12,    # higher affinity, but insufficient for full coverage
                "minecraft:mangrove_stairs": 28,  # harmonious dark timber AND full single-material coverage
            },
        }
        plan = advise_material_shortages(materials_status)
        self.assertTrue(plan.fully_resolvable_by_substitution)
        self.assertEqual(len(plan.substitutions), 1)
        self.assertEqual(plan.substitutions[0].substitute_item, "minecraft:mangrove_stairs")
        self.assertEqual(plan.substitutions[0].allocated_count, 20)

    def test_tool_durability_shortage_isolated_without_block_substitution(self):
        materials_status = {
            "requirements": {
                "minecraft:iron_pickaxe": {
                    "unit": "durability", "required": 120, "npc": 20, "warehouse": 0, "craftable": 0, "missing": 100,
                    "equivalent": "minecraft:stone_pickaxe",
                },
                "minecraft:stone_bricks": {
                    "unit": "items", "required": 30, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 30,
                },
            },
            "npc_items": {"minecraft:iron_pickaxe": 20},
            "warehouse_items": {
                "minecraft:polished_andesite": 64,
                "minecraft:cobblestone": 128,
            },
        }
        plan = advise_material_shortages(materials_status, target_id="job_tool_check")
        self.assertTrue(plan.has_shortage)
        self.assertFalse(plan.fully_resolvable_by_substitution)
        # Stone bricks substituted cleanly by polished_andesite
        self.assertEqual(len(plan.substitutions), 1)
        self.assertEqual(plan.substitutions[0].missing_item, "minecraft:stone_bricks")
        self.assertEqual(plan.substitutions[0].substitute_item, "minecraft:polished_andesite")
        # Tool strictly isolated in unresolved_items
        self.assertEqual(len(plan.unresolved_items), 1)
        tool_entry = plan.unresolved_items[0]
        self.assertEqual(tool_entry["item"], "minecraft:iron_pickaxe")
        self.assertEqual(tool_entry["kind"], "tool")
        self.assertEqual(tool_entry["unit"], "durability")
        self.assertEqual(tool_entry["missing_count"], 100)
        self.assertEqual(tool_entry["equivalent"], "minecraft:stone_pickaxe")
        self.assertIn("iron_pickaxe", plan.player_pitch_zh)
        self.assertIn("不可用建筑方块替代", plan.player_pitch_zh)

    def test_replace_blocks_rules_apply_cleanly_to_building_preserving_states_and_buttons(self):
        # Build a tiny valid stepped structure with stairs + planks + log axis
        model = Building("shortage_swap_demo")
        for x in range(3):
            for z in range(3):
                model.place((x, 0, z), "minecraft:stone_bricks")
        model.place((0, 1, 0), "minecraft:dark_oak_log", axis="y")
        model.place((1, 1, 0), "minecraft:dark_oak_stairs", facing="north", half="bottom", shape="straight", waterlogged="false")
        model.place((2, 1, 0), "minecraft:dark_oak_stairs", facing="east", half="top", shape="outer_right", waterlogged="false")

        materials_status = {
            "npc_items": {},
            "warehouse_items": {
                "minecraft:stone_bricks": 20,
                "minecraft:spruce_log": 16,
                "minecraft:spruce_stairs": 16,
            },
        }
        # Derive requirements directly from Building when Forge `requirements` dict is omitted
        plan = advise_material_shortages(materials_status, building=model, target_id="plan_42")
        self.assertTrue(plan.has_shortage)
        self.assertTrue(plan.fully_resolvable_by_substitution)
        self.assertEqual(len(plan.replace_blocks_rules), 2)
        for rule in plan.replace_blocks_rules:
            self.assertEqual(set(rule.keys()), {"match", "block"})

        # Apply generated rules through real surgical.replace_blocks and verify BlockState preservation
        updated, changed = replace_blocks(model, plan.replace_blocks_rules)
        self.assertEqual(len(changed), 3)
        self.assertEqual(updated.blocks[(0, 1, 0)].state.block_id, "minecraft:spruce_log")
        self.assertEqual(dict(updated.blocks[(0, 1, 0)].state.properties)["axis"], "y")
        self.assertEqual(updated.blocks[(1, 1, 0)].state.block_id, "minecraft:spruce_stairs")
        self.assertEqual(dict(updated.blocks[(1, 1, 0)].state.properties)["facing"], "north")
        self.assertEqual(dict(updated.blocks[(1, 1, 0)].state.properties)["half"], "bottom")
        self.assertEqual(updated.blocks[(2, 1, 0)].state.block_id, "minecraft:spruce_stairs")
        self.assertEqual(dict(updated.blocks[(2, 1, 0)].state.properties)["half"], "top")
        self.assertEqual(dict(updated.blocks[(2, 1, 0)].state.properties)["shape"], "outer_right")

        # Verify SpatialLinter stays clean after substitution
        lint_report = SpatialLinter.lint(updated)
        self.assertTrue(lint_report.ok, lint_report.format_feedback())

        # Verify ChatActionButton & ChatActionEnvelope serialization
        self.assertGreaterEqual(len(plan.suggested_buttons), 2)
        self.assertTrue(all(isinstance(b, ChatActionButton) for b in plan.suggested_buttons))
        kinds = [b.kind for b in plan.suggested_buttons]
        self.assertIn(ChatActionKind.APPROVE_MATERIAL_SWAP, kinds)
        self.assertIn(ChatActionKind.RESCAN_SUPPLY, kinds)
        swap_btn = next(b for b in plan.suggested_buttons if b.kind == ChatActionKind.APPROVE_MATERIAL_SWAP)
        self.assertIn("@Builder", swap_btn.hover_text or "")
        self.assertEqual(swap_btn.target_id, "plan_42")

        envelope = plan.to_chat_envelope()
        self.assertIsInstance(envelope, ChatActionEnvelope)
        as_dict = plan.to_dict()
        self.assertEqual(as_dict["has_shortage"], True)
        self.assertEqual(as_dict["fully_resolvable_by_substitution"], True)
        self.assertEqual(len(as_dict["replace_blocks_rules"]), 2)

    def test_no_shortage_returns_clean_empty_plan(self):
        materials_status = {
            "requirements": {
                "minecraft:oak_planks": {
                    "unit": "items", "required": 32, "npc": 16, "warehouse": 32, "craftable": 0, "missing": 0,
                },
            },
            "npc_items": {"minecraft:oak_planks": 16},
            "warehouse_items": {"minecraft:oak_planks": 32},
        }
        plan = advise_material_shortages(materials_status)
        self.assertFalse(plan.has_shortage)
        self.assertTrue(plan.fully_resolvable_by_substitution)
        self.assertEqual(plan.substitutions, [])
        self.assertEqual(plan.unresolved_items, [])
        self.assertEqual(plan.replace_blocks_rules, [])
        self.assertEqual(plan.suggested_buttons, [])
        self.assertIn("无需替换", plan.player_pitch_zh)

    def test_plan_actions_derivation_and_deferrable_furnishing_buttons(self):
        plan_actions = [
            {"local": [0, 0, 0], "id": "minecraft:oak_slab", "item_id": "minecraft:oak_slab", "properties": {"type": "double"}},
            {"local": [1, 0, 0], "id": "minecraft:oak_door", "item_id": "minecraft:oak_door", "properties": {"half": "lower"}},
            {"local": [1, 1, 0], "id": "minecraft:oak_door", "item_id": "minecraft:oak_door", "properties": {"half": "upper"}},
            {"local": [2, 0, 0], "id": "handcrafted:oak_bookshelf", "item_id": "handcrafted:oak_bookshelf", "properties": {}},
        ]
        materials_status = {
            "npc_items": {},
            "warehouse_items": {
                "minecraft:spruce_slab": 10,
                "minecraft:oak_door": 1,
                "unsupported_mod:weird_bookshelf": 10,  # filtered out by available_mod_blocks
            },
        }
        plan = advise_material_shortages(
            materials_status,
            plan_actions=plan_actions,
            target_id="plan_99",
            available_mod_blocks=("handcrafted:oak_bookshelf",),
        )
        self.assertTrue(plan.has_shortage)
        self.assertFalse(plan.fully_resolvable_by_substitution)
        # Double oak_slab requires 2 units -> substituted cleanly by spruce_slab
        self.assertEqual(len(plan.substitutions), 1)
        self.assertEqual(plan.substitutions[0].missing_item, "minecraft:oak_slab")
        self.assertEqual(plan.substitutions[0].missing_count, 2)
        self.assertEqual(plan.substitutions[0].substitute_item, "minecraft:spruce_slab")
        # Door only required 1 (upper half deduplicated), so NOT missing!
        # Bookshelf unresolved & deferrable (unsupported mod bookshelf ignored)
        self.assertEqual(len(plan.unresolved_items), 1)
        self.assertEqual(plan.unresolved_items[0]["item"], "handcrafted:oak_bookshelf")
        self.assertTrue(plan.unresolved_items[0]["deferrable"])
        btn_kinds = [b.kind for b in plan.suggested_buttons]
        self.assertIn(ChatActionKind.APPROVE_MATERIAL_SWAP, btn_kinds)
        self.assertIn(ChatActionKind.SKIP_SHORTAGE_FURNISHING, btn_kinds)
        self.assertIn(ChatActionKind.RESCAN_SUPPLY, btn_kinds)

    def test_stone_masonry_affinity_ranking_order(self):
        materials_status = {
            "requirements": {
                "minecraft:stone_bricks": {
                    "unit": "items", "required": 20, "npc": 0, "warehouse": 0, "craftable": 0, "missing": 20,
                },
            },
            "npc_items": {},
            "warehouse_items": {
                "minecraft:deepslate_bricks": 128,
                "minecraft:cobblestone": 64,
                "minecraft:polished_andesite": 32,
                "minecraft:sand": 256,  # gravity block, must never be chosen
            },
        }
        plan = advise_material_shortages(materials_status)
        self.assertTrue(plan.fully_resolvable_by_substitution)
        self.assertEqual(plan.substitutions[0].substitute_item, "minecraft:polished_andesite")
        self.assertEqual(plan.substitutions[0].geometry_class, "masonry_full")


class ConstructionIntelTests(unittest.TestCase):
    def test_situational_digest_sprinting_nominal_wall_time_and_eta(self):
        status = {
            "game_tick": 24000,
            "activity": "placing",
            "job": {
                "state": "running",
                "placed": 120,
                "removed": 0,
                "processed": 120,
                "total": 240,
                "temporary_blocks": 0,
                "current_phase": "STRUCTURE",
                "deferred_shortage_count": 0,
                "supply": {"phase": "ready", "trips": 2},
            },
            "npc": {
                "present": True,
                "walked_blocks": 180.0,
            },
            "materials": {"requirements": {}},
        }
        digest = build_situational_digest(status, elapsed_wall_s=120.0)
        self.assertEqual(digest["state"], "running")
        self.assertIsNone(digest["reason"])
        self.assertEqual(digest["placed"], 120)
        self.assertEqual(digest["processed"], 120)
        self.assertEqual(digest["total_steps"], 240)
        self.assertEqual(digest["progress_pct"], 50.0)
        self.assertEqual(digest["active_scaffolds"], 0)
        self.assertEqual(digest["walked_blocks"], 180.0)
        self.assertEqual(digest["walked_per_placement"], 1.5)
        self.assertEqual(digest["supply_trips"], 2)
        self.assertEqual(digest["throughput_blocks_per_min"], 60.0)
        self.assertEqual(digest["eta_seconds"], 120.0)
        self.assertEqual(digest["regime"], "sprinting_nominal")
        # Concise 2-sentence Chinese briefing
        brief = digest["concise_status_zh"]
        self.assertEqual(brief.count("。"), 2)
        self.assertIn("120/240", brief)
        self.assertIn("60.0", brief)

    def test_situational_digest_high_altitude_scaffolding_uses_tick_span(self):
        # 2400 ticks @ 20 TPS = 120s elapsed; 60 placed -> 30.0 blocks/min
        status = {
            "game_tick": 12400,
            "activity": "scaffolding_place",
            "job": {
                "state": "running",
                "started_tick": 10000,
                "placed": 60,
                "removed": 0,
                "processed": 60,
                "total": 180,
                "temporary_blocks": 9,
                "current_phase": "ROOF",
                "deferred_shortage_count": 3,
                "supply": {"phase": "ready", "trips": 4},
            },
            "npc": {
                "present": True,
                "walked_blocks": 210.0,
                "scaffold_base": [10, 64, 10],
                "scaffold_work_y": 73,
            },
        }
        digest = build_situational_digest(status)
        self.assertEqual(digest["regime"], "high_altitude_scaffolding")
        self.assertEqual(digest["active_scaffolds"], 9)
        self.assertEqual(digest["deferred_shortage_count"], 3)
        self.assertEqual(digest["elapsed_seconds"], 120.0)
        self.assertEqual(digest["throughput_blocks_per_min"], 30.0)
        self.assertEqual(digest["eta_seconds"], 240.0)
        self.assertEqual(digest["walked_per_placement"], 3.5)
        self.assertIn("高空搭架", digest["concise_status_zh"])
        self.assertIn("脚手架 9 格", digest["concise_status_zh"])

    def test_situational_digest_paused_shortage_and_paused_obstacle_and_resupply(self):
        shortage_status = {
            "game_tick": 5000,
            "activity": "paused:awaiting_materials",
            "job": {
                "state": "paused",
                "reason": "awaiting_materials",
                "placed": 40,
                "removed": 2,
                "processed": 42,
                "total": 200,
                "temporary_blocks": 1,
                "supply": {"phase": "awaiting_materials", "trips": 1},
            },
            "npc": {"walked_blocks": 80.0},
            "materials": {
                "requirements": {
                    "minecraft:spruce_stairs": {"required": 20, "missing": 12},
                }
            },
        }
        d_short = build_situational_digest(shortage_status, elapsed_wall_s=60.0)
        self.assertEqual(d_short["regime"], "paused_shortage")
        self.assertIsNone(d_short["eta_seconds"])
        self.assertEqual(d_short["missing_material_types"], 1)
        self.assertIn("材料短缺暂停", d_short["concise_status_zh"])

        obstacle_status = {
            "game_tick": 5200,
            "activity": "paused:no_reachable_placement_stance",
            "job": {
                "state": "paused",
                "reason": "no_reachable_placement_stance",
                "placed": 40,
                "removed": 0,
                "processed": 40,
                "total": 200,
                "temporary_blocks": 0,
            },
            "npc": {"walked_blocks": 100.0},
        }
        d_obs = build_situational_digest(obstacle_status, elapsed_wall_s=60.0)
        self.assertEqual(d_obs["regime"], "paused_obstacle")
        self.assertIn("障碍或站位受阻", d_obs["concise_status_zh"])

        resupply_status = {
            "game_tick": 5400,
            "activity": "collecting",
            "job": {
                "state": "running",
                "placed": 80,
                "removed": 0,
                "processed": 80,
                "total": 200,
                "temporary_blocks": 0,
                "supply": {"phase": "fetching", "trips": 3},
            },
            "npc": {"walked_blocks": 240.0},
        }
        d_resupply = build_situational_digest(resupply_status, elapsed_wall_s=100.0)
        self.assertEqual(d_resupply["regime"], "warehouse_resupply")
        self.assertIn("补料", d_resupply["concise_status_zh"])

    def test_score_planning_offer_groups_ranks_in_hand_group_ahead_of_chest_trip_group(self):
        offer = {
            "event": "action_completed",
            "strategies": ["prioritize", "collect", "craft"],
            "task": {
                "npc": {"local": [1, 1, 1]},
            },
            "groups": [
                {
                    "group": "g1",
                    "steps": 12,
                    "first_local": [1, 1, 2],  # right next to NPC, but 0% in backpack!
                    "last_local": [3, 1, 3],
                    "materials": {"minecraft:stone_bricks": 12},
                },
                {
                    "group": "g2",
                    "steps": 10,
                    "first_local": [5, 1, 5],  # slightly further, but 100% carried in backpack!
                    "last_local": [7, 1, 6],
                    "materials": {"minecraft:spruce_planks": 10},
                },
            ],
        }
        status_payload = {
            "npc": {
                "present": True,
                "materials": {"minecraft:spruce_planks": 32},
            },
            "materials": {
                "warehouse_items": {"minecraft:stone_bricks": 64},
            },
        }
        intel = score_planning_offer_groups(offer, status_payload)
        self.assertEqual(intel["recommended_group"], "g2")
        self.assertEqual(intel["recommended_strategy"], "prioritize")
        ranked = intel["ranked_groups"]
        self.assertEqual([g["group"] for g in ranked], ["g2", "g1"])

        g2, g1 = ranked[0], ranked[1]
        self.assertEqual(g2["in_hand_coverage"], 1.0)
        self.assertEqual(g2["total_stock_coverage"], 1.0)
        self.assertTrue(g2["zero_detour_ready"])
        self.assertEqual(g1["in_hand_coverage"], 0.0)
        self.assertEqual(g1["total_stock_coverage"], 1.0)
        self.assertFalse(g1["zero_detour_ready"])
        self.assertGreater(g2["utility_score"], g1["utility_score"] + 2.0)
        self.assertIn("g2", intel["brain_brief_zh"])
        self.assertIn("零折返", intel["brain_brief_zh"])

    def test_score_planning_offer_groups_breaks_ties_by_proximity_and_world_origin_transform(self):
        # Both groups 100% in-hand; NPC world pos [108, 65, 202] with origin [100, 64, 200], rot 0 -> local [8, 1, 2]
        offer = {
            "event": "approved",
            "strategies": ["prioritize"],
            "groups": [
                {
                    "group": "g_far",
                    "placements": 8,
                    "first_local": [0, 1, 0],
                    "last_local": [10, 1, 10],  # wide span + far
                    "materials": {"minecraft:oak_planks": 8},
                },
                {
                    "group": "g_near",
                    "placements": 8,
                    "first_local": [8, 1, 3],
                    "last_local": [9, 1, 4],  # close + compact
                    "materials": {"minecraft:oak_planks": 8},
                },
            ],
        }
        status_payload = {
            "job": {"origin": [100, 64, 200], "rotation": 0},
            "npc": {
                "position": [108.0, 65.0, 202.0],
                "materials": {"minecraft:oak_planks": 64},
            },
        }
        intel = score_planning_offer_groups(offer, status_payload)
        self.assertEqual(intel["recommended_group"], "g_near")
        g_near, g_far = intel["ranked_groups"]
        self.assertLess(g_near["distance_to_npc"], g_far["distance_to_npc"])
        self.assertGreater(g_near["proximity_score"], g_far["proximity_score"])
        self.assertLess(g_near["spatial_span"], g_far["spatial_span"])
        self.assertGreater(g_near["compact_cluster_bonus"], g_far["compact_cluster_bonus"])
        self.assertGreater(g_near["utility_score"], g_far["utility_score"])

    def test_score_planning_offer_groups_handles_collect_strategy_and_empty_groups(self):
        # When no group has in-hand items but warehouse has stock, recommend "collect"
        offer_collect = {
            "event": "failure:12",
            "strategies": ["prioritize", "collect"],
            "groups": [
                {
                    "group": "g1",
                    "steps": 6,
                    "first_local": [0, 0, 0],
                    "last_local": [2, 0, 2],
                    "materials": {"minecraft:bricks": 6},
                },
            ],
        }
        status_wh = {
            "npc": {"materials": {}},
            "materials": {"warehouse_items": {"minecraft:bricks": 64}},
        }
        intel_collect = score_planning_offer_groups(offer_collect, status_wh)
        self.assertEqual(intel_collect["recommended_group"], "g1")
        self.assertEqual(intel_collect["recommended_strategy"], "collect")

        # Empty groups offer should degrade gracefully
        intel_empty = score_planning_offer_groups({"event": "approved", "groups": [], "strategies": ["upper_stance"]})
        self.assertEqual(intel_empty["ranked_groups"], [])
        self.assertIsNone(intel_empty["recommended_group"])
        self.assertEqual(intel_empty["recommended_strategy"], "upper_stance")

    def test_situational_digest_build_performance_block_and_completed_job(self):
        status = {
            "game_tick": 9000,
            "activity": "idle",
            "job": {
                "state": "completed",
                "placed": 300,
                "removed": 15,
                "processed": 315,
                "total": 315,
                "temporary_blocks": 0,
                "performance": {
                    "execution_wall_ms": 180000.0,
                    "first_game_tick": 5400,
                    "last_game_tick": 9000,
                    "walked_blocks": 450.0,
                },
                "supply": {"phase": "completed", "trips": 5},
            },
            "npc": {"present": True},
        }
        digest = build_situational_digest(status)
        self.assertEqual(digest["state"], "completed")
        self.assertEqual(digest["progress_pct"], 100.0)
        self.assertEqual(digest["eta_seconds"], 0.0)
        self.assertEqual(digest["elapsed_seconds"], 180.0)
        self.assertEqual(digest["throughput_blocks_per_min"], 105.0)
        self.assertEqual(digest["walked_blocks"], 450.0)
        self.assertEqual(digest["walked_per_placement"], 1.5)
        self.assertIn("已完工", digest["concise_status_zh"])

    def test_score_planning_offer_reads_offer_supply_npc_items_and_requirements_fallback(self):
        # Live BMC4 Case 2 offer shape: status_payload is None and offer["npc"] has no materials;
        # NPC backpack inventory arrives inside offer["supply"]["npc_items"].
        offer_with_npc_items = {
            "event": "action_completed",
            "can_prepare": False,
            "supply": {
                "warehouse_items": {"minecraft:spruce_planks": 69},
                "npc_items": {"minecraft:spruce_planks": 59},
            },
            "groups": [
                {
                    "group": "next",
                    "steps": 12,
                    "first_local": [0, 1, 0],
                    "last_local": [3, 1, 2],
                    "materials": {"minecraft:spruce_planks": 12},
                },
            ],
        }
        intel = score_planning_offer_groups(offer_with_npc_items)
        self.assertEqual(intel["recommended_group"], "next")
        top = intel["ranked_groups"][0]
        self.assertEqual(top["in_hand_coverage"], 1.0)
        self.assertEqual(top["total_stock_coverage"], 1.0)
        self.assertTrue(top["zero_detour_ready"])

        # Fallback when npc_items is omitted but offer["supply"]["requirements"] carries npc counts.
        offer_req_fallback = {
            "event": "action_completed",
            "can_prepare": False,
            "supply": {
                "warehouse_items": {"minecraft:spruce_planks": 69},
                "requirements": {
                    "minecraft:spruce_planks": {
                        "required": 12,
                        "npc": 59,
                        "warehouse": 69,
                        "missing": 0,
                    },
                },
            },
            "groups": offer_with_npc_items["groups"],
        }
        intel_req = score_planning_offer_groups(offer_req_fallback)
        self.assertEqual(intel_req["ranked_groups"][0]["in_hand_coverage"], 1.0)
        self.assertTrue(intel_req["ranked_groups"][0]["zero_detour_ready"])

    def test_plan_contracts_invariant_i7_canopy_stair_and_load_bearing_glass(self):
        # I-7a: Cantilevered porch canopy bottom stair over hanging lantern (or air) is NOT FURNISHING,
        # while a floor-backed chair bottom stair at y > 1 remains FURNISHING.
        canopy = Building("i7a_canopy")
        for x in range(3):
            for z in range(3):
                canopy.place((x, 0, z), "minecraft:stone_bricks")
                canopy.place((x, 1, z), "minecraft:spruce_planks")
        for x in range(3):
            for y in range(2, 4):
                canopy.place((x, y, 0), "minecraft:spruce_planks")
                canopy.place((x, y, 2), "minecraft:spruce_planks")
        canopy.place((1, 3, -1), "minecraft:spruce_stairs", facing="south", half="bottom", shape="straight")
        canopy.place((1, 2, -1), "minecraft:lantern", hanging="true")
        canopy.place((1, 2, 1), "minecraft:spruce_stairs", facing="north", half="bottom", shape="straight")

        contracts_a = infer_step_contracts(canopy)
        canopy_phase = contracts_a[(1, 3, -1)].phase if (1, 3, -1) in contracts_a else BuildPhase.STRUCTURE
        self.assertNotEqual(canopy_phase, BuildPhase.FURNISHING)
        self.assertEqual(contracts_a[(1, 2, -1)].phase, BuildPhase.FURNISHING)
        self.assertEqual(contracts_a[(1, 2, 1)].phase, BuildPhase.FURNISHING)

        # I-7b: Vertical load-bearing glass supporting disconnected copper roof ribs promotes out of FURNISHING,
        # while a normal window glass pane inside a grounded wall stays FURNISHING.
        dome = Building("i7b_dome")
        dome.place((0, 0, 0), "minecraft:stone_bricks")
        dome.place((0, 1, 0), "minecraft:glass")
        dome.place((0, 2, 0), "minecraft:glass")
        dome.place((0, 3, 0), "minecraft:waxed_weathered_cut_copper")
        contracts_b = infer_step_contracts(dome)
        for y in (1, 2):
            c = contracts_b.get((0, y, 0))
            ph = c.phase if c is not None else BuildPhase.STRUCTURE
            self.assertIn(ph, (BuildPhase.STRUCTURE, BuildPhase.ROOF))
            if c is not None:
                self.assertFalse(c.defer_on_shortage)

        # Grounded wall window glass must remain FURNISHING (non-load-bearing infill).
        wall = Building("i7b_window_wall")
        for x in range(3):
            wall.place((x, 0, 0), "minecraft:stone_bricks")
            wall.place((x, 2, 0), "minecraft:spruce_planks")
        wall.place((0, 1, 0), "minecraft:spruce_planks")
        wall.place((1, 1, 0), "minecraft:glass")
        wall.place((2, 1, 0), "minecraft:spruce_planks")
        contracts_w = infer_step_contracts(wall)
        self.assertEqual(contracts_w[(1, 1, 0)].phase, BuildPhase.FURNISHING)


if __name__ == "__main__":
    unittest.main()
