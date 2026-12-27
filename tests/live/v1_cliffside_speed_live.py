"""Live End-to-End Speed, Accuracy & Sponge .schem Round-Trip Survival Acceptance on《栖霞山馆》V2.

Verifies in an isolated BMC4 survival world under mc-test/runs/ (Minecraft 1.20.1 + Forge 47.4.20 + 387 BMC4 mods + Fake Players 3.0.0):
1. Exports `projects/cliffside_lantern_archive` (1,581 blocks, 38 BMC4/vanilla materials, double-eave
   swept roofs, open bamboo lattice cupola, cantilevered tea belvedere) to Sponge `.schem` v2 and
   vanilla `.nbt`, reads both back losslessly, and compiles a verified survival Plan Contract v2 via
   `compile_imported_survival_plan`;
2. Boots a fresh 387-mod BMC4 integrated survival client, loads the 1,581-block project through
   `@Builder` chat, verifies hologram ghost projection, and stocks real Quark survival chests
   (zero creative mode, zero pre-filled inventory, zero teleportation);
3. Executes full 1,581-block survival construction with V1.1 Trapezoidal Sprinting & Braking,
   Multi-Chest Yard Sweep, LocalDistanceField Geodesic Stance Selection, and Cross-Cluster 4.5m
   Co-Reachable 1-Tick Draining;
4. Records quantitative throughput (`blocks/sec`, `blocks/min`, `supply_trips`, `npc_transfers`,
   `walked_blocks`, `walked_per_block`, `BuildPerformance` spans) AND verifies 100.0% block & property
   accuracy both in live Forge `ConnectedStateMatcher` (`0` mismatches, `0` remaining scaffolds) and
   on disk via raw Anvil `.mca` region chunk audit after clean server save & shutdown.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from time import monotonic, sleep

import live_paths  # noqa: F401
from medieval_house_acceptance import (
    CHEST,
    audit_saved_world,
    capture,
    follow,
    pack_stock,
    record,
    spectator,
    stop_client,
)
from src.construction.blueprint_import import compile_imported_survival_plan
from src.construction.client import BridgeClient
from src.core.building import Building, write_json
from src.exporters import (
    read_sponge_schem,
    read_structure_nbt,
    write_sponge_schem,
    write_structure_nbt,
)
from tests.builder_upgrade_smoke import projection, world
from tests.companion_smoke import fixture, items, speak
from tests.m1_smoke import require, wait_for
from tests.m3_smoke import stop_runtime
from tests.m5_a_smoke import PlayerChat
from tests.project_library_smoke import plans
from tools.m1_client import BRIDGE_JAR, PLAYERS_JAR, ROOT, configure_world, launch_client
from tools.mc_paths import RUNS, TERRAIN_SOURCE_PARENTS, resolved
from tools.mcai_launcher import SETUP, find_setup, read_object
from tools.world_copy import activate_run, link_or_copy

PROJECT_NAME = "cliffside_lantern_archive"
ORIGIN = [22, -60, 15]
CAMERA = [42, -50, 36]
LOOK_AT = [23, -52, 14]
PORT = 18937


def resolve_bmc4_pack_source() -> Path:
    for parent in resolved(TERRAIN_SOURCE_PARENTS):
        if parent.is_dir():
            matches = sorted(parent.glob("m6-terrain-source-*"))
            for cand in matches:
                if (cand / ".mcaibuilder-test").is_file() and (cand / "mods").is_dir():
                    return cand.resolve(strict=True)
    raise RuntimeError("Could not find marked BMC4 pack source under mc-test/base/terrain-sources")


def create_run_dir(tag: str) -> Path:
    RUNS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    short_id = secrets.token_hex(4)
    run_dir = (RUNS / f"{stamp}_{tag}_{short_id}").resolve()
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / ".mcaibuilder-test").touch()
    return run_dir


def prelink_pack_jars(pack_source: Path, client_dir: Path) -> int:
    mods_dir = client_dir / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    skip = {BRIDGE_JAR.name, PLAYERS_JAR.name, "mcaibuilder-bridge-0.1.0.jar", "mcaibuilder-bridge-0.2.0.jar"}
    count = 0
    for jar in sorted((pack_source / "mods").glob("*.jar")):
        if jar.name in skip:
            continue
        dst = mods_dir / jar.name
        if not dst.exists():
            link_or_copy(jar, dst)
        count += 1
    return count


def start_architect_daemon(client_dir: Path, workspace: Path, instance: Path, blender: Path):
    stop_file = client_dir / ".stop-architect"
    stop_file.unlink(missing_ok=True)
    log_handle = (workspace / "architect.log").open("wb")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-m",
            "src.architect",
            "--provider",
            "fixture",
            "--instance",
            str(instance),
            "--config",
            str(client_dir / "config" / "mcaibuilder-architect.json"),
            "--project-root",
            str(ROOT),
            "--blender",
            str(blender),
            "--stop-file",
            str(stop_file),
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    return proc, stop_file, log_handle


def stop_architect_daemon(daemon) -> None:
    if daemon is None:
        return
    proc, stop_file, log_handle = daemon
    try:
        if proc.poll() is None:
            stop_file.touch()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                stop_runtime(proc)
        stop_file.unlink(missing_ok=True)
    finally:
        log_handle.close()


def main() -> None:
    settings = find_setup(read_object(SETUP))
    pack_source = resolve_bmc4_pack_source()
    project_dir = ROOT / "projects" / PROJECT_NAME
    model = Building.read(project_dir / "building.json")
    total_blocks = len(model.blocks)
    require(total_blocks >= 1500, f"Expected >=1500 blocks in {PROJECT_NAME}, got {total_blocks}")

    run_tag = os.environ.get("CLIFFSIDE_RUN_TAG", "v1-2-cliffside-speed")
    os.environ.setdefault("MC_AI_BUILDER_PROFILE", "1")
    if len(sys.argv) > 1:
        run_root = Path(sys.argv[1]).resolve()
        run_root.mkdir(parents=True, exist_ok=True)
        (run_root / ".mcaibuilder-test").touch()
    else:
        run_root = create_run_dir(run_tag)

    activate_run(
        run_root,
        purpose=f"{run_tag}: Cliffside Lantern Archive 1,581-block .schem/.nbt round-trip & sprinting survival benchmark",
        scripts=["tests/live/v1_cliffside_speed_live.py"],
    )

    workspace = run_root / "cliffside-acceptance"
    workspace.mkdir(parents=True, exist_ok=True)
    client_dir = run_root / "client"
    client_dir.mkdir(parents=True, exist_ok=True)
    (client_dir / ".mcaibuilder-test").touch()
    evidence_path = run_root / f"{run_tag}-evidence.json"

    # Step 1: Verify lossless Sponge .schem v2 & Structure .nbt export -> read-back -> Plan Contract v2 compile
    schem_path = workspace / "cliffside_lantern_archive.schem"
    nbt_path = workspace / "cliffside_lantern_archive.nbt"
    write_sponge_schem(model, schem_path, version=2)
    write_structure_nbt(model, nbt_path)
    restored_schem = read_sponge_schem(schem_path, name=model.name)
    restored_nbt = read_structure_nbt(nbt_path, name=model.name)
    require(
        restored_schem.blocks == model.blocks and restored_nbt.blocks == model.blocks,
        "Sponge .schem v2 and Structure .nbt round-trips must preserve 100% of 1,581 blocks & properties",
    )
    imported_bundle = compile_imported_survival_plan(
        schem_path,
        building_id=PROJECT_NAME,
        source_project=PROJECT_NAME,
        origin=tuple(ORIGIN),
        rotation=0,
        ground_align=False,
        center_xz=False,
        out_dir=workspace / "imported-bundle",
    )

    linked_jars = prelink_pack_jars(pack_source, client_dir)
    require(linked_jars == 387, f"Expected 387 BMC4 pack JARs, linked {linked_jars}")

    config_path = configure_world(
        client_dir,
        PORT,
        pack_source=pack_source,
        architect=True,
        survival=True,
        copy_pack_defaults=True,
    )
    site_cfg = json.loads(config_path.read_text(encoding="utf-8"))
    site_cfg["area"] = {"min": [0, -64, 0], "max": [63, -30, 63]}
    site_cfg["npc_spawn"] = [26, -60, 27]
    write_json(config_path, site_cfg)

    trace: dict = {
        "passed": False,
        "project": PROJECT_NAME,
        "run": str(run_root),
        "client_dir": str(client_dir),
        "origin": ORIGIN,
        "total_blocks": total_blocks,
        "bmc4_pack_jars": linked_jars,
        "schem_bytes": schem_path.stat().st_size,
        "nbt_bytes": nbt_path.stat().st_size,
        "schem_roundtrip_exact": True,
        "nbt_roundtrip_exact": True,
        "imported_model_sha256": imported_bundle.plan["model_sha256"],
        "bridge_jar": str(BRIDGE_JAR),
        "players_jar": str(PLAYERS_JAR),
    }
    record(evidence_path, trace)

    daemon = None
    child = None
    plan = None
    ver = None
    try:
        (client_dir / ".mcaibuilder-stop").unlink(missing_ok=True)
        child = launch_client(
            settings["java"],
            settings["instance"],
            client_dir,
            PORT,
            smoke=True,
            m4_smoke=True,
            m5_smoke=True,
            bmc4=True,
            pack_source=pack_source,
            project_root=ROOT,
            copy_pack_defaults=True,
            hide_console=True,
        )
        bridge = BridgeClient(config_path, timeout=15)
        wait_for(child, bridge.status, "full 387-mod BMC4 integrated Forge survival server", seconds=660)
        print(f"Booted 387-mod BMC4 survival server at {client_dir}", flush=True)

        daemon = start_architect_daemon(client_dir, workspace, settings["instance"], settings["blender"])
        chat = PlayerChat(client_dir)
        chat.submit(child, "/gamerule randomTickSpeed 0")
        chat.submit(child, "/gamerule doMobSpawning false")
        fixture(child, client_dir, "camera", CAMERA, look=LOOK_AT)

        speak(child, chat, f"@Builder 把 {PROJECT_NAME} 朝北建在 {ORIGIN[0]} {ORIGIN[1]} {ORIGIN[2]}", "[批准")
        loaded_plans = plans(client_dir, PROJECT_NAME)
        require(len(loaded_plans) == 1, f"Expected 1 loaded plan for {PROJECT_NAME}, got {len(loaded_plans)}")
        plan = loaded_plans[0]
        require(
            len(plan["actions"]) == total_blocks and plan["model_sha256"] == imported_bundle.plan["model_sha256"],
            "Loaded project plan must match .schem-imported model_sha256 bit-for-bit",
        )
        record(workspace / "construction-plan.json", plan)

        # Verify hologram ghost projection on modded & vanilla blocks before approval
        ghost_probes = []
        for probe_block in (
            "quark:cyan_shingles_stairs",
            "minecraft:bamboo_trapdoor",
            "handcrafted:spruce_chair",
            "twigs:polished_tuff_bricks",
        ):
            action_row = next((a for a in plan["actions"] if a["id"] == probe_block), None)
            if action_row is not None:
                wpos = world(plan, action_row["local"])
                probe = projection(child, client_dir, wpos)
                require(
                    probe["ghost_cells"] == total_blocks
                    and probe["projection"]["id"] == probe_block
                    and not probe["collides"]
                    and probe["block"]["id"] == "minecraft:air",
                    f"Ghost preview mismatch for {probe_block} at {wpos}: {probe}",
                )
                ghost_probes.append({"world": wpos, "id": probe_block, "ghost_cells": probe["ghost_cells"]})
        trace["ghost_projection_probes"] = ghost_probes

        review_file = client_dir / "architect-previews" / plan["plan_id"] / "review.json"
        review = wait_for(
            child,
            lambda: json.loads(review_file.read_text(encoding="utf-8")) if review_file.is_file() else None,
            "Cliffside review and material report",
            seconds=60,
        )
        counts = review["counts"]
        require(
            counts["add"] == total_blocks and not any(counts.get(k) for k in ("keep", "remove", "replace", "conflict")),
            f"Expected clean empty survival site for {total_blocks} blocks, got: {counts}",
        )

        rows = review["supply"]["requirements"]
        stock_counts = Counter({name: row["required"] for name, row in rows.items() if row["required"] > 0 and row["unit"] == "items"})
        stock_counts["minecraft:dirt"] = max(stock_counts.get("minecraft:dirt", 0), 192)
        trace["materials"] = dict(stock_counts)
        trace["chests"] = []
        packed_bins = pack_stock(stock_counts)
        for number, cargo in enumerate(packed_bins):
            pos = [12 + 4 * number, -60, 31]
            chest_items = items(cargo)
            if number == 0:
                chest_items.extend([
                    {"id": "minecraft:iron_shovel", "count": 1},
                    {"id": "minecraft:iron_shovel", "count": 1},
                    {"id": "minecraft:iron_pickaxe", "count": 1},
                    {"id": "minecraft:iron_axe", "count": 1},
                ])
            stocked = fixture(child, client_dir, "mod_chest", pos, block_id=CHEST, items=chest_items)
            require(stocked["block"]["id"] == CHEST, f"Expected Quark chest at {pos}")
            trace["chests"].append({"position": pos, "block": CHEST, "stock": dict(cargo)})

        speak(child, chat, "材料齐了", "附近库存够用")
        record(evidence_path, trace)
        print(
            f"Stocked {sum(stock_counts.values())} items across {len(trace['chests'])} Quark chests; approving survival build...",
            flush=True,
        )

        t0 = monotonic()
        speak(child, chat, "建吧", "已批准 V1")
        spectator(child, chat, client_dir)

        final_prog = follow(child, bridge, workspace, minutes=40)
        wall_s = round(monotonic() - t0, 2)
        record(workspace / "forge-finished.json", final_prog)
        job = final_prog["job"]
        npc = final_prog.get("npc") or {}
        supply_info = job.get("supply") or {}
        trips_val = supply_info.get("trips", 0)
        trips_count = len(trips_val) if isinstance(trips_val, list) else int(trips_val or 0)
        transfers = supply_info.get("transfers") or []
        walked = float(npc.get("walked_blocks", 0.0) or 0.0)
        placed = int(job.get("placed", 0) or 0)
        ver = job.get("verification") or {}

        try:
            fixture(child, client_dir, "camera", CAMERA, look=LOOK_AT)
            capture(child, client_dir, workspace / "cliffside-built.png")
        except Exception as cap_err:
            trace["screenshot_note"] = str(cap_err)

        matched_blocks = int(ver.get("matched", 0) or 0)
        effective_blocks = matched_blocks or placed
        trace["benchmark"] = {
            "state": job.get("state"),
            "reason": job.get("reason"),
            "target_blocks": total_blocks,
            "placed_blocks": placed,
            "matched_blocks": matched_blocks,
            "processed": job.get("processed"),
            "target_count": job.get("target_count"),
            "wall_seconds": wall_s,
            "blocks_per_second": round(effective_blocks / max(0.1, wall_s), 3),
            "blocks_per_minute": round(60.0 * effective_blocks / max(0.1, wall_s), 1),
            "supply_trips": trips_count,
            "npc_chest_transfers": len(transfers),
            "chests_count": len(trace["chests"]),
            "walked_blocks": round(walked, 2),
            "walked_per_block": round(walked / max(1, effective_blocks), 3),
            "active_scaffolds": job.get("temporary_blocks", 0),
            "doors_opened": npc.get("doors_opened", 0),
            "doors_restored": npc.get("doors_restored", 0),
            "verification_passed": ver.get("passed"),
            "verification_matched": matched_blocks,
            "target_mismatches": len(ver.get("target_mismatches") or ()),
            "performance": job.get("performance"),
        }
        record(evidence_path, trace)
        print("CLIFFSIDE LIVE BENCHMARK:", json.dumps(trace["benchmark"], ensure_ascii=False), flush=True)

        require(
            job.get("state") == "completed"
            and int(job.get("processed") or 0) >= total_blocks
            and job.get("target_count") == total_blocks
            and placed >= total_blocks - 8
            and job.get("temporary_blocks", 0) == 0
            and ver.get("passed") is True
            and matched_blocks == total_blocks
            and len(ver.get("target_mismatches") or ()) == 0,
            f"Cliffside live acceptance did not reach 100% zero-mismatch completion: {trace['benchmark']}",
        )

        stop_architect_daemon(daemon)
        daemon = None
        exit_code = stop_client(child, client_dir)
        child = None
        require(exit_code == 0, f"Isolated BMC4 client did not save & exit cleanly (exit={exit_code})")

        # Step 4: Raw Anvil .mca region file verification on disk
        anvil_audit = audit_saved_world(client_dir, model, plan, ver["target_states"])
        record(workspace / "saved-world-verification.json", anvil_audit)
        trace["anvil_audit"] = {
            "source_cells": anvil_audit["source_cells"],
            "matched_source_cells": anvil_audit["matched_source_cells"],
            "expected_air_cells": anvil_audit["expected_air_cells"],
            "saved_chunks": anvil_audit["saved_chunks"],
            "mismatch_count": len(anvil_audit["mismatches"]),
            "passed": not anvil_audit["mismatches"] and anvil_audit["matched_source_cells"] == total_blocks,
        }
        record(evidence_path, trace)
        require(
            trace["anvil_audit"]["passed"],
            f"Anvil .mca on-disk audit found {len(anvil_audit['mismatches'])} mismatches!",
        )
        trace["passed"] = True
        record(evidence_path, trace)
        print(
            f"CLIFFSIDE 1,581-BLOCK .SCHEM/.NBT SURVIVAL SPEED & 100% ANVIL .MCA ACCURACY: PASS "
            f"({wall_s}s, {trace['benchmark']['blocks_per_second']} blk/s, trips={trips_count})!",
            flush=True,
        )
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        record(evidence_path, trace)
        raise
    finally:
        stop_architect_daemon(daemon)
        if child is not None:
            try:
                stop_client(child, client_dir)
            except Exception:
                pass


if __name__ == "__main__":
    main()
