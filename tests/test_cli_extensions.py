"""Fast pure-CPU offline integration tests for CLI extensions (`export`, `audit`, `import-plan`, `health`)."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import src.__main__ as cli_main
from src.construction.plan import canonical_model_sha256, read_action_contracts
from src.core.building import Building
from src.core.contracts import BuildPhase
from src.exporters import read_sponge_schem, read_structure_nbt


REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_ARCHIVE_PROJECT = REPO_ROOT / "projects" / "cliffside_lantern_archive"


def _run_cli(*argv: str) -> tuple[int, str, str]:
    """Invoke `src.__main__.main()` in-process with isolated argv and captured output."""
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with (
        patch.dict(os.environ, {"MC_AI_BUILDER_RENDER_MODE": "skip"}, clear=False),
        patch.object(sys, "argv", ["mc-ai-builder", *argv]),
        redirect_stdout(out_buf),
        redirect_stderr(err_buf),
    ):
        rc = cli_main.main()
    return rc, out_buf.getvalue(), err_buf.getvalue()


def _build_clean_house(name: str = "Clean Test Pavilion") -> Building:
    """Compact multi-phase house that passes SpatialLinter & circulation audit and covers all 4 BuildPhases."""
    b = Building(name)

    # Phase 1: FOUNDATION_STAIRS (y=0 solid floor + entry threshold stair from synthetic ground y=-1)
    for x in range(5):
        for z in range(5):
            b.place((x, 0, z), "minecraft:stone_bricks")
    b.place(
        (2, 0, -1),
        "minecraft:stone_brick_stairs",
        facing="south",
        half="bottom",
        shape="straight",
        waterlogged="false",
    )

    # Phase 2: STRUCTURE (y=1..3 perimeter walls, oak_log corners, spruce_planks infill)
    for y in range(1, 4):
        for x in range(5):
            for z in range(5):
                if x not in (0, 4) and z not in (0, 4):
                    continue
                if (x, z) == (2, 0) and y in (1, 2):
                    continue  # doorway opening
                if (x, z) in ((0, 0), (4, 0), (0, 4), (4, 4)):
                    b.place((x, y, z), "minecraft:oak_log", axis="y")
                else:
                    b.place((x, y, z), "minecraft:spruce_planks")

    # Phase 4: FURNISHING (2-high door + deferrable interior furnishings)
    b.place(
        (2, 1, 0),
        "minecraft:spruce_door",
        facing="south",
        half="lower",
        hinge="left",
        open="false",
        powered="false",
    )
    b.place(
        (2, 2, 0),
        "minecraft:spruce_door",
        facing="south",
        half="upper",
        hinge="left",
        open="false",
        powered="false",
    )
    b.place((1, 1, 3), "minecraft:bookshelf")
    b.place((1, 2, 3), "minecraft:bookshelf")
    b.place((3, 1, 3), "minecraft:lantern", hanging="false", waterlogged="false")

    # Phase 3: ROOF (y=4..5 gable roof with spruce stairs + ridge slabs)
    for x in range(5):
        b.place((x, 4, 0), "minecraft:spruce_stairs", facing="south", half="bottom", shape="straight", waterlogged="false")
        b.place((x, 4, 4), "minecraft:spruce_stairs", facing="north", half="bottom", shape="straight", waterlogged="false")
        for z in (1, 2, 3):
            b.place((x, 4, z), "minecraft:spruce_planks")
        b.place((x, 5, 1), "minecraft:spruce_stairs", facing="south", half="bottom", shape="straight", waterlogged="false")
        b.place((x, 5, 3), "minecraft:spruce_stairs", facing="north", half="bottom", shape="straight", waterlogged="false")
        b.place((x, 5, 2), "minecraft:spruce_slab", type="bottom", waterlogged="false")

    return b


def _build_defective_house(name: str = "Repairable Gravity House") -> Building:
    """Clean house with an intentional floating_gravity_block defect that surgical repair can heal."""
    b = _build_clean_house(name)
    # Place sand at (3, 2, 1) with air directly underneath at (3, 1, 1) and solid floor at (3, 0, 1).
    # Connected horizontally to wall (4, 2, 1), so it triggers `floating_gravity_block` cleanly.
    b.place((3, 2, 1), "minecraft:sand")
    return b


class CliExtensionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._env_patch = patch.dict(os.environ, {"MC_AI_BUILDER_RENDER_MODE": "skip"}, clear=False)
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()

    def test_export_schem_v2_v3_and_nbt_with_roundtrip_verification(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            if (REAL_ARCHIVE_PROJECT / "building.json").is_file():
                source_project = REAL_ARCHIVE_PROJECT
                expected = Building.read(REAL_ARCHIVE_PROJECT / "building.json")
            else:
                source_project = tmp_path / "fixture_project"
                expected = _build_clean_house("Fallback Export Fixture")
                expected.write(source_project / "building.json")

            schem_v2 = tmp_path / "export_v2.schem"
            schem_v3 = tmp_path / "export_v3.schem"
            struct_nbt = tmp_path / "export.nbt"

            rc_v2, out_v2, err_v2 = _run_cli(
                "export", str(source_project),
                "--format", "schem",
                "--schem-version", "2",
                "--verify-roundtrip",
                "--out", str(schem_v2),
            )
            self.assertEqual(rc_v2, 0, err_v2)
            self.assertTrue(schem_v2.is_file() and schem_v2.stat().st_size > 0)
            self.assertIn(f"Exported {len(expected.blocks)} blocks (schem)", out_v2)
            self.assertEqual(read_sponge_schem(schem_v2, name=expected.name).blocks, expected.blocks)

            rc_v3, out_v3, err_v3 = _run_cli(
                "export", str(source_project),
                "--format", "schem",
                "--schem-version", "3",
                "--verify-roundtrip",
                "--out", str(schem_v3),
            )
            self.assertEqual(rc_v3, 0, err_v3)
            self.assertTrue(schem_v3.is_file() and schem_v3.stat().st_size > 0)
            self.assertIn(f"Exported {len(expected.blocks)} blocks (schem)", out_v3)
            self.assertEqual(read_sponge_schem(schem_v3, name=expected.name).blocks, expected.blocks)

            rc_nbt, out_nbt, err_nbt = _run_cli(
                "export", str(source_project),
                "--format", "nbt",
                "--verify-roundtrip",
                "--out", str(struct_nbt),
            )
            self.assertEqual(rc_nbt, 0, err_nbt)
            self.assertTrue(struct_nbt.is_file() and struct_nbt.stat().st_size > 0)
            self.assertIn(f"Exported {len(expected.blocks)} blocks (nbt)", out_nbt)
            expected_no_air = {
                pos: blk for pos, blk in expected.blocks.items() if blk.state.block_id != "minecraft:air"
            }
            self.assertEqual(read_structure_nbt(struct_nbt, name=expected.name).blocks, expected_no_air)

            struct_nbt_air = tmp_path / "export_include_air.nbt"
            rc_nbt_air, out_nbt_air, err_nbt_air = _run_cli(
                "export", str(source_project),
                "--format", "nbt",
                "--include-air",
                "--verify-roundtrip",
                "--out", str(struct_nbt_air),
            )
            self.assertEqual(rc_nbt_air, 0, err_nbt_air)
            self.assertTrue(struct_nbt_air.is_file() and struct_nbt_air.stat().st_size > 0)
            self.assertIn(f"Exported {len(expected.blocks)} blocks (nbt)", out_nbt_air)
            origin, maximum = expected.bounds()
            expected_volume = (
                (maximum[0] - origin[0] + 1)
                * (maximum[1] - origin[1] + 1)
                * (maximum[2] - origin[2] + 1)
            )
            self.assertEqual(len(read_structure_nbt(struct_nbt_air, name=expected.name).blocks), expected_volume)

            # Explicit minecraft:air entry must pass --verify-roundtrip both with and without --include-air
            air_project = tmp_path / "explicit_air_project"
            air_building = _build_clean_house("Explicit Air Pavilion")
            air_building.place((2, 1, 2), "minecraft:air")
            air_building.write(air_project / "building.json")

            air_nbt_omit = tmp_path / "explicit_air_omit.nbt"
            rc_air_omit, _, err_air_omit = _run_cli(
                "export", str(air_project),
                "--format", "nbt",
                "--verify-roundtrip",
                "--out", str(air_nbt_omit),
            )
            self.assertEqual(rc_air_omit, 0, err_air_omit)
            self.assertNotIn((2, 1, 2), read_structure_nbt(air_nbt_omit, name=air_building.name).blocks)

            air_nbt_dense = tmp_path / "explicit_air_dense.nbt"
            rc_air_dense, _, err_air_dense = _run_cli(
                "export", str(air_project),
                "--format", "nbt",
                "--include-air",
                "--verify-roundtrip",
                "--out", str(air_nbt_dense),
            )
            self.assertEqual(rc_air_dense, 0, err_air_dense)
            restored_dense = read_structure_nbt(air_nbt_dense, name=air_building.name)
            self.assertEqual(restored_dense.blocks[(2, 1, 2)].state.block_id, "minecraft:air")

    def test_audit_cli_outputs_and_strict_exit_codes(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            clean_dir = tmp_path / "clean_proj"
            _build_clean_house("Clean Pavilion").write(clean_dir / "building.json")

            clean_json = tmp_path / "reports" / "clean.json"
            clean_md = tmp_path / "reports" / "clean.md"

            rc_pass, stdout_pass, stderr_pass = _run_cli(
                "audit", str(clean_dir),
                "--out", str(clean_json),
                "--markdown", str(clean_md),
                "--strict",
            )
            self.assertEqual(rc_pass, 0, stderr_pass)
            self.assertTrue(clean_json.is_file())
            self.assertTrue(clean_md.is_file())
            clean_payload = json.loads(clean_json.read_text(encoding="utf-8"))
            self.assertTrue(clean_payload["passed"])
            self.assertTrue(clean_payload["spatial_lint"]["passed"])
            self.assertEqual(clean_payload["spatial_lint"]["error_count"], 0)
            self.assertGreaterEqual(clean_payload["circulation"]["reachability_ratio"], 0.90)
            clean_md_text = clean_md.read_text(encoding="utf-8")
            self.assertIn("# Buildability Audit: Clean Pavilion", clean_md_text)
            self.assertIn("**PASS**", clean_md_text)
            self.assertIn("**PASS**", stdout_pass)

            bad_dir = tmp_path / "defective_proj"
            _build_defective_house("Defective Gravity Pavilion").write(bad_dir / "building.json")

            bad_json = tmp_path / "reports" / "bad.json"
            bad_md = tmp_path / "reports" / "bad.md"

            # Non-strict mode still returns 0 while recording the audit failure
            rc_nonstrict, _, stderr_nonstrict = _run_cli(
                "audit", str(bad_dir),
                "--out", str(bad_json),
                "--markdown", str(bad_md),
            )
            self.assertEqual(rc_nonstrict, 0, stderr_nonstrict)
            bad_payload = json.loads(bad_json.read_text(encoding="utf-8"))
            self.assertFalse(bad_payload["passed"])
            self.assertFalse(bad_payload["spatial_lint"]["passed"])
            self.assertGreaterEqual(bad_payload["spatial_lint"]["error_count"], 1)
            self.assertIn("floating_gravity_block", bad_payload["spatial_lint"]["defect_counts_by_code"])

            # Strict mode returns 1 on SpatialLinter defect
            strict_json = tmp_path / "reports" / "bad_strict.json"
            strict_md = tmp_path / "reports" / "bad_strict.md"
            rc_fail, stdout_fail, stderr_fail = _run_cli(
                "audit", str(bad_dir),
                "--out", str(strict_json),
                "--markdown", str(strict_md),
                "--strict",
            )
            self.assertEqual(rc_fail, 1, stderr_fail)
            self.assertTrue(strict_json.is_file())
            self.assertTrue(strict_md.is_file())
            strict_payload = json.loads(strict_json.read_text(encoding="utf-8"))
            self.assertFalse(strict_payload["passed"])
            strict_md_text = strict_md.read_text(encoding="utf-8")
            self.assertIn("**FAIL**", strict_md_text)
            self.assertIn("floating_gravity_block", strict_md_text)
            self.assertIn("**FAIL**", stdout_fail)

    def test_import_plan_cli_from_schem_and_nbt_with_rotation_and_origin(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            source_dir = tmp_path / "source_proj"
            source_building = _build_clean_house("Four Phase Import House")
            source_building.write(source_dir / "building.json")

            schem_file = tmp_path / "four_phase.schem"
            nbt_file = tmp_path / "four_phase.nbt"

            rc_exp_s, _, err_exp_s = _run_cli("export", str(source_dir), "--format", "schem", "--out", str(schem_file))
            self.assertEqual(rc_exp_s, 0, err_exp_s)
            rc_exp_n, _, err_exp_n = _run_cli("export", str(source_dir), "--format", "nbt", "--out", str(nbt_file))
            self.assertEqual(rc_exp_n, 0, err_exp_n)

            hashes: list[str] = []
            for label, src_file in (("schem", schem_file), ("nbt", nbt_file)):
                out_dir = tmp_path / f"imported_{label}"
                rc, stdout, stderr = _run_cli(
                    "import-plan", str(src_file),
                    "--rotation", "90",
                    "--origin", "10", "64", "20",
                    "--out-dir", str(out_dir),
                )
                self.assertEqual(rc, 0, f"{label} import failed: {stderr}")
                self.assertIn(f"Imported {len(source_building.blocks)} blocks", stdout)

                building_file = out_dir / "building.json"
                plan_file = out_dir / "construction-plan.json"
                manifest_file = out_dir / "import-manifest.json"
                self.assertTrue(building_file.is_file())
                self.assertTrue(plan_file.is_file())
                self.assertTrue(manifest_file.is_file())

                imported_building = Building.read(building_file)
                self.assertEqual(len(imported_building.blocks), len(source_building.blocks))

                plan = json.loads(plan_file.read_text(encoding="utf-8"))
                manifest = json.loads(manifest_file.read_text(encoding="utf-8"))

                self.assertEqual(plan["schema_version"], 2)
                self.assertEqual(plan["origin"], [10, 64, 20])
                self.assertEqual(plan["rotation"], 90)
                self.assertEqual(len(plan["actions"]), len(source_building.blocks))

                expected_sha = canonical_model_sha256(plan["actions"])
                self.assertEqual(plan["model_sha256"], expected_sha)
                self.assertEqual(manifest["model_sha256"], expected_sha)
                self.assertTrue(manifest["audit_passed"])
                hashes.append(expected_sha)

                contracts = read_action_contracts(plan)
                self.assertEqual(len(contracts), len(source_building.blocks))
                phases_seen = {contract.phase for contract in contracts.values()}
                self.assertEqual(
                    phases_seen,
                    {
                        BuildPhase.FOUNDATION_STAIRS,
                        BuildPhase.STRUCTURE,
                        BuildPhase.ROOF,
                        BuildPhase.FURNISHING,
                    },
                )
                self.assertTrue(
                    any(contract.defer_on_shortage for contract in contracts.values()),
                    "Expected at least one defer_on_shortage furnishing contract",
                )

            # Both .schem and .nbt imports of the identical building must yield identical canonical geometry hashes
            self.assertEqual(hashes[0], hashes[1])

    def test_health_cli_workspace_scan_filters_custom_and_heals_repairable(self) -> None:
        with TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            projects_dir = ws / "projects"

            _build_clean_house("Alpha Healthy").write(projects_dir / "alpha_healthy" / "building.json")
            _build_defective_house("Beta Repairable").write(projects_dir / "beta_repairable" / "building.json")
            _build_clean_house("Transient Custom Voxel").write(projects_dir / "custom_voxel_1234" / "building.json")

            out_default = Path(tmp) / "health_default.json"
            t0 = time.perf_counter()
            rc_def, stdout_def, stderr_def = _run_cli(
                "health",
                "--workspace", str(ws),
                "--out", str(out_default),
            )
            elapsed_def = time.perf_counter() - t0
            self.assertEqual(rc_def, 0, stderr_def)
            self.assertLess(elapsed_def, 5.0)
            self.assertTrue(out_default.is_file())
            self.assertIn("alpha_healthy", stdout_def)
            self.assertIn("beta_repairable", stdout_def)

            report_def = json.loads(out_default.read_text(encoding="utf-8"))
            self.assertFalse(report_def["include_custom"])
            self.assertEqual(report_def["summary"]["scanned_count"], 2)
            self.assertEqual(report_def["summary"]["custom_skipped_count"], 1)
            self.assertEqual(report_def["summary"]["passed_before_count"], 1)
            self.assertEqual(report_def["summary"]["passed_after_count"], 2)
            self.assertEqual(report_def["summary"]["healed_count"], 1)
            self.assertEqual(report_def["summary"]["schem_v2_valid_count"], 2)

            by_id = {entry["project_id"]: entry for entry in report_def["projects"]}
            self.assertEqual(set(by_id.keys()), {"alpha_healthy", "beta_repairable"})
            self.assertTrue(by_id["alpha_healthy"]["passed_before"])
            self.assertTrue(by_id["alpha_healthy"]["passed_after"])
            self.assertEqual(by_id["alpha_healthy"]["suggestion_count"], 0)
            self.assertTrue(by_id["alpha_healthy"]["schem_v2"]["ok"])

            beta = by_id["beta_repairable"]
            self.assertFalse(beta["passed_before"])
            self.assertTrue(beta["passed_after"])
            self.assertTrue(beta["healed"])
            self.assertGreaterEqual(beta["errors_before"], 1)
            self.assertEqual(beta["errors_after"], 0)
            self.assertGreaterEqual(beta["suggestion_count"], 1)
            self.assertIn("support_gravity_block", {s["action"] for s in beta["suggestions"]})

            skipped_by_id = {entry["project_id"]: entry for entry in report_def["skipped"]}
            self.assertIn("custom_voxel_1234", skipped_by_id)
            self.assertEqual(skipped_by_id["custom_voxel_1234"]["reason"], "excluded_custom")

            # Re-run with --include-custom
            out_all = Path(tmp) / "health_all.json"
            rc_all, stdout_all, stderr_all = _run_cli(
                "health",
                "--workspace", str(ws),
                "--include-custom",
                "--out", str(out_all),
            )
            self.assertEqual(rc_all, 0, stderr_all)
            self.assertTrue(out_all.is_file())
            self.assertIn("custom_voxel_1234", stdout_all)

            report_all = json.loads(out_all.read_text(encoding="utf-8"))
            self.assertTrue(report_all["include_custom"])
            self.assertEqual(report_all["summary"]["scanned_count"], 3)
            self.assertEqual(report_all["summary"]["custom_skipped_count"], 0)
            self.assertEqual(
                {entry["project_id"] for entry in report_all["projects"]},
                {"alpha_healthy", "beta_repairable", "custom_voxel_1234"},
            )

    def test_health_cli_with_simulate_heals_defective_house_to_completed_survival_sim(self) -> None:
        with TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            projects_dir = ws / "projects"

            _build_clean_house("Alpha Healthy").write(projects_dir / "alpha_healthy" / "building.json")
            _build_defective_house("Beta Repairable").write(projects_dir / "beta_repairable" / "building.json")

            out_sim = Path(tmp) / "health_sim.json"
            rc, stdout, stderr = _run_cli(
                "health",
                "--workspace", str(ws),
                "--simulate",
                "--out", str(out_sim),
            )
            self.assertEqual(rc, 0, stderr)
            self.assertTrue(out_sim.is_file())
            self.assertIn("Survival Sim", stdout)
            self.assertIn("## Embodied Survival Simulation Verification", stdout)
            self.assertIn("COMPLETED", stdout)

            report = json.loads(out_sim.read_text(encoding="utf-8"))
            self.assertTrue(report["simulate"])
            self.assertEqual(report["summary"]["scanned_count"], 2)
            self.assertEqual(report["summary"]["passed_before_count"], 1)
            self.assertEqual(report["summary"]["passed_after_count"], 2)
            self.assertEqual(report["summary"]["healed_count"], 1)
            self.assertEqual(report["summary"]["sim_passed_before"], 1)
            self.assertEqual(report["summary"]["sim_passed_after"], 2)
            self.assertGreater(report["summary"]["total_simulated_blocks_placed_after"], 0)

            expected_sim_keys = {
                "status",
                "passed",
                "placed_blocks",
                "target_blocks",
                "world_verified",
                "supply_trips",
                "travel_distance",
                "scaffolds_placed",
                "active_scaffolds",
                "blocked_reason",
                "blocked_target",
                "elapsed_ms",
            }
            by_id = {entry["project_id"]: entry for entry in report["projects"]}

            alpha = by_id["alpha_healthy"]
            self.assertEqual(set(alpha["before_simulation"].keys()), expected_sim_keys)
            self.assertEqual(alpha["before_simulation"], alpha["after_simulation"])
            self.assertEqual(alpha["after_simulation"]["status"], "COMPLETED")
            self.assertTrue(alpha["after_simulation"]["passed"])
            self.assertTrue(alpha["after_simulation"]["world_verified"])

            beta = by_id["beta_repairable"]
            self.assertFalse(beta["passed_before"])
            self.assertTrue(beta["passed_after"])
            self.assertTrue(beta["healed"])
            self.assertEqual(set(beta["before_simulation"].keys()), expected_sim_keys)
            self.assertEqual(set(beta["after_simulation"].keys()), expected_sim_keys)
            self.assertEqual(beta["before_simulation"]["status"], "BLOCKED")
            self.assertFalse(beta["before_simulation"]["passed"])
            self.assertEqual(beta["after_simulation"]["status"], "COMPLETED")
            self.assertTrue(beta["after_simulation"]["passed"])
            self.assertTrue(beta["after_simulation"]["world_verified"])
            self.assertEqual(
                beta["after_simulation"]["placed_blocks"],
                beta["after_simulation"]["target_blocks"],
            )
            self.assertEqual(
                report["summary"]["total_simulated_blocks_placed_after"],
                alpha["after_simulation"]["placed_blocks"] + beta["after_simulation"]["placed_blocks"],
            )


if __name__ == "__main__":
    unittest.main()
