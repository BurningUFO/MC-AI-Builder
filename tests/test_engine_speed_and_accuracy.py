"""Offline A/B speed, consolidated multi-chest supply, and Sim-to-Real accuracy tests."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from src.construction.plan import infer_step_contracts, make_plan
from src.core.building import Building, write_json
from src.sim_runner import SimRunReport, _ensure_sim_runtime, simulate_building, synthesize_sim_fixtures
from tests.test_sim_batch_runner import build_multistory_timber_house
from tools import java_offline_test

ROOT = Path(__file__).resolve().parents[1]
M11_FIXTURES = ROOT / "tests" / "fixtures" / "m11_manor"
CLIFFSIDE_PROJECT = ROOT / "projects" / "cliffside_lantern_archive"


def _run_sim_batch_cli(
    terrain_snapshot: dict,
    blueprint: dict,
    inventory_snapshot: dict | None,
    *,
    compare_legacy: bool = False,
    test_shortage: bool = False,
) -> dict:
    java_exe, run_cp = _ensure_sim_runtime()
    tmp_root = java_offline_test.CACHE / "tmp"
    home_dir = java_offline_test.CACHE / "home"
    tmp_root.mkdir(parents=True, exist_ok=True)
    home_dir.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix="sim_speed_acc_", dir=tmp_root) as work_dir_str:
        work_dir = Path(work_dir_str)
        terrain_path = work_dir / "terrain.json"
        blueprint_path = work_dir / "blueprint.json"
        out_path = work_dir / "result.json"

        write_json(terrain_path, terrain_snapshot, compact=True)
        write_json(blueprint_path, blueprint, compact=True)

        cmd = [
            str(java_exe),
            "-ea",
            f"-Duser.home={home_dir}",
            f"-Djava.io.tmpdir={tmp_root}",
            "-cp",
            run_cp,
            "dev.mcaibuilder.bridge.sim.SimBatchCli",
            "--terrain",
            str(terrain_path),
            "--blueprint",
            str(blueprint_path),
            "--out",
            str(out_path),
        ]
        if inventory_snapshot is not None:
            inventory_path = work_dir / "inventory.json"
            write_json(inventory_path, inventory_snapshot, compact=True)
            cmd.extend(["--inventory", str(inventory_path)])
        if compare_legacy:
            cmd.append("--compare-legacy")
        if test_shortage:
            cmd.append("--test-shortage")

        env = dict(os.environ)
        env.pop("JAVA_TOOL_OPTIONS", None)
        proc = subprocess.run(
            cmd,
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"SimBatchCli failed (exit={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        return json.loads(out_path.read_text(encoding="utf-8"))


class EngineSpeedAndAccuracyTest(unittest.TestCase):
    def test_cliffside_lantern_archive_v2_simulates_100_percent_zero_mismatches(self) -> None:
        building_json = CLIFFSIDE_PROJECT / "building.json"
        self.assertTrue(building_json.is_file(), f"Missing {building_json}")

        report = simulate_building(CLIFFSIDE_PROJECT, test_shortage=True)
        self.assertIsInstance(report, SimRunReport)
        self.assertTrue(report.passed, f"Cliffside Lantern Archive V2 failed: {report.to_dict()}")
        self.assertEqual(report.status, "COMPLETED")
        self.assertGreaterEqual(report.target_blocks, 1580)
        self.assertEqual(report.placed_blocks, report.target_blocks)
        self.assertEqual(report.active_scaffolds, 0)
        self.assertEqual(report.scaffolds_placed, report.scaffolds_removed)
        self.assertEqual(report.furniture_swallowed_events, 0)
        self.assertEqual(report.llm_rescue_turns, 0)
        self.assertTrue(report.world_verified)
        # Multi-chest single-trip consolidation across 4 survival chests & 38 materials
        self.assertLessEqual(
            report.supply_trips,
            8,
            f"Expected <= 8 consolidated supply trips on 1,581-block 4-chest build, got {report.supply_trips}",
        )
        # Defer-on-shortage top-out and restock completion must also succeed 100%
        self.assertTrue(report.topped_out_under_shortage)
        self.assertIsNotNone(report.restocked_stage)
        self.assertTrue(report.restocked_stage["passed"])
        self.assertEqual(report.restocked_stage["placed_blocks"], report.target_blocks)
        self.assertEqual(report.restocked_stage["active_scaffolds"], 0)
        self.assertTrue(report.restocked_stage["world_verified"])

    def test_replica_open_trapdoor_sim_to_real_parity(self) -> None:
        b = Building("Replica Open Trapdoor Cupola")
        for x in range(0, 3):
            for z in range(0, 3):
                b.place((x, 0, z), "minecraft:stone_bricks")
        b.place((0, 1, 0), "minecraft:stripped_dark_oak_log", axis="y")
        b.place((2, 1, 0), "minecraft:stripped_dark_oak_log", axis="y")
        b.place((0, 2, 0), "minecraft:stripped_dark_oak_log", axis="y")
        b.place((2, 2, 0), "minecraft:stripped_dark_oak_log", axis="y")
        b.place((1, 1, 0), "minecraft:bamboo_trapdoor", facing="south", half="bottom", open="true", powered="false")
        b.place((1, 2, 0), "minecraft:iron_trapdoor", facing="south", half="bottom", open="true", powered="false")

        terrain, blueprint, inventory = synthesize_sim_fixtures(b)
        blueprint = make_plan(
            b,
            building_id="replica_open_trapdoor_cupola",
            version=1,
            origin=tuple(blueprint["origin"]),
            rotation=0,
            source_project="replica_open_trapdoor_cupola",
            schema_version=2,
            step_contracts=infer_step_contracts(b),
        )
        raw = _run_sim_batch_cli(terrain, blueprint, inventory)
        self.assertTrue(raw["passed"], f"Replica open trapdoors failed: {raw}")
        self.assertEqual(raw["status"], "COMPLETED")
        self.assertEqual(raw["placedBlocks"], len(b.blocks))
        self.assertEqual(raw["activeScaffolds"], 0)
        self.assertTrue(raw["worldVerified"])

    def test_m11_manor_5973_blocks_consolidated_supply_and_travel_efficiency(self) -> None:
        # 1. 468-block multi-story survival timber house: >= 50% travel distance reduction vs LEGACY_Y_LAYER
        house = build_multistory_timber_house()
        house_report = simulate_building(house, compare_legacy=True)
        self.assertTrue(house_report.passed, f"Multi-story timber house failed: {house_report.to_dict()}")
        self.assertTrue(house_report.world_verified)
        self.assertEqual(house_report.active_scaffolds, 0)
        self.assertEqual(house_report.placed_blocks, house_report.target_blocks)
        self.assertLessEqual(house_report.supply_trips, 4)
        self.assertIsNotNone(house_report.legacy_y_layer)
        self.assertTrue(house_report.legacy_y_layer["passed"])
        self.assertIsNotNone(house_report.travel_distance_reduction_percent)
        self.assertGreaterEqual(
            house_report.travel_distance_reduction_percent,
            50.0,
            f"Expected >= 50% travel distance reduction vs LEGACY_Y_LAYER on multi-story house, "
            f"got {house_report.travel_distance_reduction_percent:.2f}% "
            f"({house_report.travel_distance} vs {house_report.legacy_y_layer['travel_distance']})",
        )

        # 2. Full 5,973-block M11 Manor via SimBatchCli: consolidated multi-chest supply trips & travel efficiency
        terrain = json.loads((M11_FIXTURES / "terrain_snapshot.json").read_text(encoding="utf-8"))
        blueprint = json.loads((M11_FIXTURES / "manor_blueprint.json").read_text(encoding="utf-8"))
        inventory = copy.deepcopy(
            json.loads((M11_FIXTURES / "inventory_snapshot.json").read_text(encoding="utf-8"))
        )
        # Stock the withheld bookshelves so full-stock 5,973-block A/B parity runs end-to-end.
        first_chest_items = inventory["containers"][0]["items"]
        first_chest_items["quark:spruce_bookshelf"] = 112
        first_chest_items["quark:dark_oak_bookshelf"] = 30

        m11_raw = _run_sim_batch_cli(terrain, blueprint, inventory, compare_legacy=True)
        self.assertTrue(m11_raw["passed"], f"M11 5,973-block simulation failed: {m11_raw}")
        self.assertEqual(m11_raw["status"], "COMPLETED")
        self.assertEqual(m11_raw["targetBlocks"], 5973)
        self.assertEqual(m11_raw["placedBlocks"], 5973)
        self.assertEqual(m11_raw["activeScaffolds"], 0)
        self.assertEqual(m11_raw["llmRescueTurns"], 0)
        self.assertEqual(m11_raw["furnitureSwallowedEvents"], 0)
        self.assertTrue(m11_raw["worldVerified"])
        # Multi-chest single-trip consolidation slashes 5,973-block manor supply trips from 15 -> <= 8 (actual: 6)
        self.assertLessEqual(
            m11_raw["supplyTrips"],
            8,
            f"Expected <= 8 consolidated supply trips on 5,973-block M11 manor, got {m11_raw['supplyTrips']}",
        )
        legacy = m11_raw["legacyYLayer"]
        self.assertTrue(legacy["passed"])
        self.assertEqual(legacy["placedBlocks"], 5973)
        self.assertGreaterEqual(
            m11_raw["travelDistanceReductionPercent"],
            40.0,
            f"Expected >= 40% travel reduction on 5,973-block M11 manor, "
            f"got {m11_raw['travelDistanceReductionPercent']}% "
            f"({m11_raw['travelDistance']} vs {legacy['travelDistance']})",
        )


if __name__ == "__main__":
    unittest.main()
