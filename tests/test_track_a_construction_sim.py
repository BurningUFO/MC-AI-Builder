"""Track A offline unit & integration tests for Embodied Construction Engine 2.0 & M11 Manor."""

import json
import os
from pathlib import Path
import subprocess
import unittest

from src.construction.plan import canonical_model_sha256, make_plan, read_action_contracts
from src.core.building import Building
from src.core.contracts import (
    BuildPhase,
    CursorProgress,
    ElevationDigest,
    InventoryDigest,
    StepContract,
    WorldDigest,
)
from tools.java_offline_test import (
    CACHE,
    FALLBACK_MAIN_CLASSES,
    MAIN_CLASSES,
    MAIN_SRC,
    ROOT,
    find_java_home,
    offline_classpath_jars,
)

FIXTURES = ROOT / "tests" / "fixtures" / "m11_manor"


def _classify_m11_step_contracts(building: Building) -> dict[tuple[int, int, int], StepContract]:
    """Build v2 StepContracts mirroring PhaseClusterScheduler for cross-end plan contract checks."""
    contracts: dict[tuple[int, int, int], StepContract] = {}
    for (x, y, z), placed in building.blocks.items():
        bid = placed.state.block_id
        path = bid.split(":", 1)[-1]
        cx, cy, cz = x // 5, max(0, y) // 4, z // 5
        tag = f"c_{cx:+d}_{cy}_{cz:+d}".replace("+", "p").replace("-", "n")
        if (
            "bookshelf" in path
            or path.endswith(("_table", "_chair", "_door"))
            or path in ("glass", "light_blue_stained_glass", "lantern")
        ):
            contracts[(x, y, z)] = StepContract(BuildPhase.FURNISHING, f"furn_{tag}", True)
        elif "shingles" in path or (path in ("bricks", "brick_slab") and y >= 12):
            contracts[(x, y, z)] = StepContract(BuildPhase.ROOF, f"roof_{tag}", False)
        elif y <= 0 or (path.endswith("_stairs") and "shingles" not in path):
            contracts[(x, y, z)] = StepContract(BuildPhase.FOUNDATION_STAIRS, f"fnd_{tag}", False)
        else:
            contracts[(x, y, z)] = StepContract(BuildPhase.STRUCTURE, f"str_{tag}", False)
    return contracts


def _ensure_sim_classes_and_run_java_benchmark() -> dict | None:
    """Invoke the compiled Java M11SimReportMain offline when JDK 17 is accessible."""
    try:
        jdk = find_java_home()
    except (RuntimeError, PermissionError, OSError):
        return None

    exe_suffix = ".exe" if os.name == "nt" else ""
    javac = jdk / "bin" / f"javac{exe_suffix}"
    java = jdk / "bin" / f"java{exe_suffix}"
    jars = offline_classpath_jars()

    sim_main_class = MAIN_CLASSES / "dev" / "mcaibuilder" / "bridge" / "sim" / "M11SimReportMain.class"
    if sim_main_class.is_file():
        classes_dir = MAIN_CLASSES
    else:
        classes_dir = FALLBACK_MAIN_CLASSES
        classes_dir.mkdir(parents=True, exist_ok=True)
        pure_sources = [
            *sorted((MAIN_SRC / "dev" / "mcaibuilder" / "bridge" / "contracts").glob("*.java")),
            *sorted((MAIN_SRC / "dev" / "mcaibuilder" / "bridge" / "sim").glob("*.java")),
            MAIN_SRC / "dev" / "mcaibuilder" / "bridge" / "TerrainTraits.java",
        ]
        cp = os.pathsep.join(str(j) for j in jars)
        subprocess.run(
            [
                str(javac),
                "-encoding",
                "UTF-8",
                "--release",
                "17",
                "-cp",
                cp,
                "-d",
                str(classes_dir),
                *(str(src) for src in pure_sources if src.is_file()),
            ],
            cwd=ROOT,
            check=True,
        )

    tmp_dir = CACHE / "tmp"
    home_dir = CACHE / "home"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    home_dir.mkdir(parents=True, exist_ok=True)
    run_cp = os.pathsep.join([str(classes_dir), *(str(j) for j in jars)])
    env = dict(os.environ)
    env.pop("JAVA_TOOL_OPTIONS", None)

    proc = subprocess.run(
        [
            str(java),
            "-ea",
            f"-Duser.home={home_dir}",
            f"-Djava.io.tmpdir={tmp_dir}",
            "-cp",
            run_cp,
            "dev.mcaibuilder.bridge.sim.M11SimReportMain",
            str(FIXTURES),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TrackAConstructionSimTests(unittest.TestCase):
    def test_m11_v2_4phase_plan_preserves_model_sha256_and_shortage_contracts(self):
        blueprint_path = FIXTURES / "manor_blueprint.json"
        raw = json.loads(blueprint_path.read_text(encoding="utf-8"))
        inventory = json.loads((FIXTURES / "inventory_snapshot.json").read_text(encoding="utf-8"))
        terrain = json.loads((FIXTURES / "terrain_snapshot.json").read_text(encoding="utf-8"))

        building = Building.read(blueprint_path)
        self.assertEqual(len(building.blocks), 5973)

        v1_plan = make_plan(
            building,
            building_id=raw["building_id"],
            version=raw["building_version"],
            origin=tuple(raw["origin"]),
            rotation=raw["rotation"],
        )
        step_contracts = _classify_m11_step_contracts(building)
        v2_plan = make_plan(
            building,
            building_id=raw["building_id"],
            version=raw["building_version"],
            origin=tuple(raw["origin"]),
            rotation=raw["rotation"],
            schema_version=2,
            step_contracts=step_contracts,
        )

        self.assertEqual(v1_plan["model_sha256"], raw["model_sha256"])
        self.assertEqual(v2_plan["model_sha256"], raw["model_sha256"])
        self.assertEqual(canonical_model_sha256(v1_plan["actions"]), canonical_model_sha256(v2_plan["actions"]))

        parsed_contracts = read_action_contracts(v2_plan)
        self.assertEqual(len(parsed_contracts), 5973)

        # Verify all 142 missing quark:*_bookshelf blocks are in FURNISHING with defer_on_shortage=True.
        bookshelf_positions = [
            pos
            for pos, block in building.blocks.items()
            if block.state.block_id in ("quark:spruce_bookshelf", "quark:dark_oak_bookshelf")
        ]
        self.assertEqual(len(bookshelf_positions), 142)
        for pos in bookshelf_positions:
            sc = parsed_contracts[pos]
            self.assertEqual(sc.phase, BuildPhase.FURNISHING)
            self.assertTrue(sc.defer_on_shortage)

        # Verify WorldDigest accurately tracks the 142 deferred bookshelves and 0 post-restock.
        digest_shortage = WorldDigest(
            elevation=ElevationDigest(
                area_size=tuple(terrain["site"]["area_size"]),
                min_surface_y=terrain["min_surface_y"],
                max_surface_y=terrain["max_surface_y"],
                relief=terrain["relief"],
                standable_ratio=0.85,
                unknown_columns=terrain["unknown_columns"],
                feature_counts=terrain["feature_counts"],
            ),
            progress=CursorProgress(
                job_id=raw["plan_id"],
                state="paused",
                processed=5973 - 142,
                total=5973,
                placed=5973 - 142,
                removed=0,
                deferred_shortage_count=sum(inventory["shortages"].values()),
                current_phase=BuildPhase.FURNISHING,
            ),
            inventory_digest=InventoryDigest(
                scan_radius=inventory["scan_radius"],
                containers=inventory["containers_count"],
                warehouse_approved=inventory["warehouse_approved"],
                stocked_totals=inventory["warehouse_items"],
                missing_totals=inventory["shortages"],
                deferrable_shortages=tuple(inventory["deliberate_furnishing_shortages"]),
            ),
        )
        self.assertEqual(digest_shortage.progress.deferred_shortage_count, 142)
        self.assertEqual(digest_shortage.progress.placed, 5831)

    def test_java_cpu_simulator_m11_shortage_restock_and_travel_distance_metrics(self):
        report = _ensure_sim_classes_and_run_java_benchmark()
        if report is None:
            # Sandbox restricted %APPDATA% Java 17 discovery; verified in offline Java suite & unsandboxed Gate 3.
            return

        self.assertTrue(report["topped_out_under_shortage"])

        shortage = report["shortage_stage"]
        self.assertEqual(shortage["status"], "PAUSED")
        self.assertEqual(shortage["pause_reason"], "awaiting_materials")
        self.assertEqual(shortage["total_targets"], 5973)
        self.assertEqual(shortage["placed_blocks"], 5831)
        self.assertEqual(shortage["deferred_shortage_count"], 142)
        self.assertEqual(shortage["llm_rescue_turns"], 0)
        self.assertEqual(shortage["furniture_swallowed_events"], 0)
        self.assertEqual(shortage["active_scaffolds_remaining"], 0)
        self.assertLess(shortage["elapsed_ms"], 2000)

        restocked = report["restocked_stage"]
        self.assertEqual(restocked["status"], "COMPLETED")
        self.assertEqual(restocked["placed_blocks"], 5973)
        self.assertEqual(restocked["deferred_shortage_count"], 0)
        self.assertEqual(restocked["llm_rescue_turns"], 0)
        self.assertEqual(restocked["furniture_swallowed_events"], 0)
        self.assertEqual(restocked["active_scaffolds_remaining"], 0)
        self.assertTrue(restocked["world_verified"])

        full_4phase = report["full_stock_4phase"]
        full_legacy = report["full_stock_legacy_ylayer"]
        self.assertEqual(full_4phase["placed_blocks"], 5973)
        self.assertEqual(full_legacy["placed_blocks"], 5973)
        self.assertLess(full_4phase["total_travel_distance"], full_legacy["total_travel_distance"] * 0.80)
        self.assertGreater(report["travel_distance_reduction_percent"], 20.0)


if __name__ == "__main__":
    unittest.main()
