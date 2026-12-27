"""Stage R4.3: Full M11 5,973-block《折岚庄园》cheat-free live construction in isolated BMC4 copy.

Runs the full 5,973-block M11 mountain manor blueprint under Plan Contract V2 in a brand-new
isolated BMC4 survival world copy (Minecraft 1.20.1 + Forge 47.4.20 + 387 BMC4 mods + Fake Players 3.0.0)
with real supply chests, real NPC walking/scaffolding/reclaiming/soffit-reopening, zero teleportation,
zero creative mode, zero setBlock shortcuts, and strict ConnectedStateMatcher world verification.
"""

from collections import Counter
from math import dist
from pathlib import Path
from time import monotonic, sleep
import json
import os
import sys

import live_paths  # noqa: F401
from m10_live import pack_stock, read, record
from src.architect.providers import FixtureProvider
from src.architect.runtime import Runtime, SessionStore
from src.assets.projects import ProjectLibrary
from src.construction.client import BridgeClient
from tests.builder_upgrade_smoke import world as plan_world
from tests.m1_smoke import require, wait_for
from tests.m5_b_smoke import fixture, fmt
from tests.m6_c_smoke import CopyGame, ROOT, synthetic_copy
from tests.m6_d_smoke import agent
from tests.m7_a_smoke import freeze_mob_edits
from tests.m7_q_smoke import grant, stock
from tools.mc_paths import TERRAIN_SOURCE_PARENTS, resolved
from tools.world_copy import activate_run, create_copy, file_manifest

PORT = 18933
SITE = {
    "origin": [254, 82, 37],
    "area": {"min": [238, 73, 21], "max": [270, 102, 53]},
    "spawn": [254, 81, 25],
    "player": [254, 82, 37],
    "direction": "north",
}
M11_BLUEPRINT = ROOT / "tests" / "fixtures" / "m11_manor" / "manor_blueprint.json"


class M11BlueprintProvider(FixtureProvider):
    model = "m11-approved-blueprint"

    def __init__(self, blueprint: dict):
        super().__init__()
        self.blueprint = blueprint

    def terrain_with_metrics(self, purpose, context, *, observation=None, previews=()):
        metrics = {"effective": {"model": self.model}, "images": len(previews or ())}
        if purpose == "design":
            return {
                "action": "design",
                "name": self.blueprint["name"],
                "placement": {
                    "origin": [0, 0, 0],
                    "rotation": self.blueprint["rotation"],
                    "footprint": self.blueprint["footprint"],
                },
                "excavation": self.blueprint["excavation"],
                "landings": self.blueprint["landings"],
                "sections": self.blueprint["sections"],
                "views": None,
                "observe": None,
                "reason": "已载入折岚庄园 5973 格完整基准蓝图并完成空间与地形核对。",
                "replace_blocks": None,
                "seam_override": False,
            }, metrics
        if purpose == "reflect":
            return {
                "action": "keep",
                "summary": "M11 5,973-block benchmark blueprint verified.",
                "issue": None,
                "sections": None,
                "excavation": None,
                "landings": None,
                "replace_blocks": None,
                "seam_override": False,
            }, metrics
        raise AssertionError(f"Unexpected M11 provider purpose: {purpose}")


class M11LiveGame(CopyGame):
    def __enter__(self):
        super().__enter__()
        self.bridge = BridgeClient(self.world / "config" / "mcaibuilder-copy.json", timeout=30)
        return self

    def runtime(self, provider):
        return Runtime(
            self.client,
            provider,
            SessionStore(self.world / "architect-previews"),
            self.settings["instance"],
            self.settings["blender"],
            projects=None,
            parallel_planning=False,
        )


def resolve_terrain_source() -> Path:
    for parent in resolved(TERRAIN_SOURCE_PARENTS):
        if parent.is_dir():
            matches = sorted(parent.glob("m6-terrain-source-*"))
            if matches:
                return matches[0]
    raise RuntimeError("Could not find m6-terrain-source-* under mc-test/base/terrain-sources")


def provision_m11_chests(run, terrain, site, plan, report):
    cargo = Counter(
        {
            key: row["required"]
            for key, row in report["supply"]["requirements"].items()
            if row["required"] and row["unit"] != "durability"
        }
    )
    cargo.update({"minecraft:dirt": 320, "minecraft:crafting_table": 1})
    bins = pack_stock(cargo)
    protected = {tuple(plan_world(plan, row)) for row in plan["terrain"]["excavation"]}
    protected.update(tuple(row["world"]) for row in report["changes"])
    protected.update(tuple(plan_world(plan, row)) for row in plan["terrain"]["landings"])
    protected.add(tuple(site["spawn"]))
    rows = [
        tuple(row["p"])
        for row in terrain
        if row["anchor"]
        and row["stand"]
        and row["clear"]
        and all(a + 1 <= value <= b - 1 for a, value, b in zip(site["area"]["min"], row["p"], site["area"]["max"]))
        and all(dist(row["p"], blocked) >= 2 for blocked in protected)
        and not (abs(row["p"][0] - site["origin"][0]) < 11 and abs(row["p"][2] - site["origin"][2]) < 10)
    ]
    rows.sort(key=lambda p: dist(p, site["spawn"]))
    rows_set = set(rows)
    tool_batches = [
        [
            ("minecraft:iron_pickaxe", 1),
            ("minecraft:iron_pickaxe", 1),
            ("minecraft:iron_axe", 1),
            ("minecraft:iron_axe", 1),
            ("minecraft:iron_shovel", 1),
            ("minecraft:iron_shovel", 1),
            ("minecraft:iron_shovel", 1),
        ],
        [
            ("minecraft:iron_pickaxe", 1),
            ("minecraft:iron_axe", 1),
            ("minecraft:iron_shovel", 1),
            ("minecraft:iron_shovel", 1),
            ("minecraft:iron_shovel", 1),
            ("minecraft:shears", 1),
        ],
    ]
    receipts = []
    for i, batch in enumerate(bins):
        pairs = [
            (chest, feet)
            for chest in rows
            if chest in rows_set
            and all(dist(chest, item["chest"]) >= 3 for item in receipts)
            for feet in (
                (chest[0], chest[1], chest[2] + 1),
                (chest[0], chest[1], chest[2] - 1),
                (chest[0] + 1, chest[1], chest[2]),
                (chest[0] - 1, chest[1], chest[2]),
            )
            if feet in rows_set
        ]
        require(pairs, f"Expected safe native warehouse stances outside M11 footprint (bin {i + 1}/{len(bins)})")
        chest, feet = pairs[0]
        rows_set.discard(chest)
        stacks = [
            (item, min(64, count - offset))
            for item, count in batch.items()
            for offset in range(0, count, 64)
        ]
        if i < len(tool_batches):
            stacks.extend(tool_batches[i])
        require(len(stacks) <= 27, f"Chest bin {i} exceeded 27 slots: {len(stacks)}")
        receipt = stock(run, {"chest": chest, "stance": feet}, items=stacks)
        receipts.append({"chest": chest, "stance": feet, "receipt": receipt})
    run.chat.submit(run.child, "/architect supply " + fmt(receipts[-1]["chest"]))
    wait_for(
        run.child,
        lambda: run.bridge.health()["site_authorization"].get("warehouse_approved"),
        "M11 warehouse authorization",
        seconds=30,
    )
    return receipts


def main():
    os.environ.setdefault("MC_AI_BUILDER_PROFILE", "1")
    run_tag = os.environ.get("M11_RUN_TAG", "v1-2-m11-live")
    if len(sys.argv) > 1:
        game = Path(sys.argv[1]).resolve()
    else:
        source_inst = resolve_terrain_source()
        game = create_copy(
            source_inst,
            source_inst / "saves" / "m1-construction",
            terrain_fixture=True,
            tag=run_tag,
            purpose=f"{run_tag}: full 5,973-block M11 mountain manor live construction & V1.2 squeeze benchmark",
        )
    activate_run(
        game,
        purpose="V1 Stage R4.3 full 5,973-block M11 mountain manor live construction",
        scripts=["tests/live/v1_r4_m11_live.py"],
    )
    marker = synthetic_copy(game)
    source_world = Path(marker["source_world"])
    baseline = file_manifest(source_world, world=True)
    evidence_path = game / "v1-m11-live-evidence.json"
    blueprint = read(M11_BLUEPRINT)
    provider = M11BlueprintProvider(blueprint)
    trace = read(evidence_path) or {"passed": False, "game": str(game), "site": SITE}
    trace["passed"] = False
    trace.pop("error", None)
    prior_wall = float(trace.get("cumulative_wall_seconds", trace.get("final_wall_seconds", 0.0)) or 0.0)

    try:
        (game / ".mcaibuilder-stop").unlink(missing_ok=True)
        (game / ".mcaibuilder-test-confirm-fix").write_text("1\n", encoding="utf-8")
        with M11LiveGame(game, PORT) as run:
            print(f"Booted isolated BMC4 copy for M11 at {game}", flush=True)
            freeze_mob_edits(run)
            run.chat.submit(run.child, "/gamerule randomTickSpeed 0")
            run.chat.submit(run.child, "/gamerule doMobSpawning false")

            existing_job = (run.bridge.status().get("job") or {})
            if existing_job.get("job_id") and existing_job.get("target_count") == 5973:
                plan_id = existing_job["job_id"]
                print(f"Resuming existing M11 live job {plan_id} from placed={existing_job.get('placed')}", flush=True)
                run.chat.submit(run.child, "/gamemode spectator")
                run.chat.submit(run.child, "/tp @s 254 100 23")
                sleep(5)
                run.chat.submit(
                    run.child,
                    "/tp @e[type=!player,type=!players:fake_player,type=!item,type=!experience_orb,type=!armor_stand,x=254,y=85,z=37,distance=..25] 230 86 21",
                )
                sleep(1)
                existing_job = (run.bridge.status().get("job") or {})
                if existing_job.get("state") == "paused":
                    run.chat.send(run.child, "/architect resume " + plan_id, "已继续施工")
            else:
                run.chat.submit(run.child, "/gamemode survival")
                sleep(1)
                terrain, _ = run.terrain()
                fixture(run.child, "field", position=SITE["player"])
                auth = run.bridge.health()["site_authorization"]
                if not auth.get("approved"):
                    auth = grant(run, SITE, "terrain", minutes=480)
                trace["authorization"] = auth
                record(evidence_path, trace)

                with agent(run, provider):
                    msg_start = len(run.chat.messages())
                    run.chat.submit(run.child, "/architect design 构建折岚庄园 5973 格完整基准建筑并提交审批。")

                    def staged():
                        msgs = run.chat.messages()[msg_start:]
                        if not any("Blender 最终预览" in ln for ln in msgs):
                            return None
                        folders = [
                            p for p in (game / "architect-previews").iterdir()
                            if p.is_dir() and (p / "preview-manifest.json").is_file()
                        ]
                        return max(folders, key=lambda p: p.stat().st_mtime_ns) if folders else None

                    folder = wait_for(run.child, staged, "M11 Blender preview & Forge stage", seconds=420)
                    plan = read(folder / "construction-plan.json")
                    report = read(folder / "review.json")
                    require(len(plan["actions"]) == 5973, f"Expected 5973 M11 targets, got {len(plan['actions'])}")
                    require(report["counts"]["conflict"] == 0, f"M11 site conflicts: {report['counts']}")
                    plan_id = plan["plan_id"]
                    trace["plan_id"] = plan_id
                    trace["folder"] = str(folder)
                    trace["counts"] = report["counts"]
                    trace["warehouses"] = provision_m11_chests(run, terrain, SITE, plan, report)
                    record(evidence_path, trace)

                    run.chat.send(run.child, "/architect approve " + plan_id, "已批准 V1")

            # Keep spectator player inside approved area [238..270, 73..102, 21..53] so chunks stay loaded and commands are authorized
            run.chat.submit(run.child, "/gamemode spectator")
            run.chat.submit(run.child, "/tp @s 254 100 23")
            run.chat.submit(
                run.child,
                "/tp @e[type=!player,type=!players:fake_player,type=!item,type=!experience_orb,type=!armor_stand,x=254,y=85,z=37,distance=..25] 230 86 21",
            )

            t0 = monotonic()
            last_point = None
            last_change_at = monotonic()
            last_save_at = 0.0
            timeline = trace.setdefault("timeline", [])

            while monotonic() - t0 < 14400:  # up to 240 minutes wall-clock budget for clean 0->5973 survival run
                if run.child.poll() is not None:
                    raise RuntimeError(f"BMC4 client exited ({run.child.returncode}) during M11 live build")
                try:
                    status = run.bridge.status()
                except (TimeoutError, OSError) as net_err:
                    print(f"[M11] transient bridge status timeout ({net_err}); retrying...", flush=True)
                    sleep(3.0)
                    continue
                job = status.get("job") or {}
                point = (
                    job.get("state"),
                    job.get("processed"),
                    job.get("placed"),
                    job.get("reason"),
                    job.get("temporary_blocks", 0),
                )
                now = monotonic()
                if point != last_point:
                    if last_point is None or point[1] != last_point[1] or point[2] != last_point[2]:
                        last_change_at = now
                    elapsed_s = round(now - t0, 1)
                    print(f"[M11 +{elapsed_s}s] {point}", flush=True)
                    last_point = point
                if now - last_save_at >= 30.0:
                    last_save_at = now
                    timeline.append({
                        "elapsed_s": round(now - t0, 1),
                        "tick": status.get("game_tick"),
                        "state": job.get("state"),
                        "processed": job.get("processed"),
                        "placed": job.get("placed"),
                        "reason": job.get("reason"),
                        "active_scaffolds": job.get("temporary_blocks", 0),
                        "npc": status.get("npc"),
                    })
                    record(evidence_path, trace)
                if job.get("state") in {"completed", "failed", "cancelled"}:
                    break
                if job.get("state") == "paused" and job.get("reason") not in {None, "visual_checkpoint"}:
                    print(f"M11 paused with reason={job.get('reason')} at placed={job.get('placed')}", flush=True)
                    break
                if now - last_change_at > 600:
                    print("No processed/placed change for 600s; pausing cleanly to preserve live state", flush=True)
                    run.chat.submit(run.child, "/architect pause")
                    sleep(5)
                    break
                sleep(4.0)

            final_prog = run.bridge.progress()
            expected_places = trace.get("counts", {}).get("add", 0) + trace.get("counts", {}).get("replace", 0)
            seg_wall = round(monotonic() - t0, 2)
            cum_wall = round(prior_wall + seg_wall, 2)
            trace["final_wall_seconds"] = seg_wall
            trace["cumulative_wall_seconds"] = cum_wall
            ver_obj = final_prog["job"].get("verification") or {}
            npc_obj = final_prog.get("npc") or {}
            supply_obj = final_prog["job"].get("supply") or {}
            trips_raw = supply_obj.get("trips", 0)
            trips_count = len(trips_raw) if isinstance(trips_raw, list) else int(trips_raw or 0)
            matched_cnt = int(ver_obj.get("matched", 0) or 0)
            eff_blocks = matched_cnt or int(final_prog["job"].get("placed", 0) or 0)
            walked_blks = float(npc_obj.get("walked_blocks", 0.0) or 0.0)
            trace["final_progress"] = {
                "job_id": final_prog["job"].get("job_id"),
                "state": final_prog["job"].get("state"),
                "reason": final_prog["job"].get("reason"),
                "processed": final_prog["job"].get("processed"),
                "placed": final_prog["job"].get("placed"),
                "removed": final_prog["job"].get("removed"),
                "expected_places": expected_places,
                "target_count": final_prog["job"].get("target_count"),
                "matched_blocks": matched_cnt,
                "blocks_per_second": round(eff_blocks / max(0.1, cum_wall), 3),
                "blocks_per_minute": round(60.0 * eff_blocks / max(0.1, cum_wall), 1),
                "walked_blocks": round(walked_blks, 2),
                "walked_per_block": round(walked_blks / max(1, eff_blocks), 3),
                "active_scaffolds": final_prog["job"].get("temporary_blocks", 0),
                "supply_trips": trips_count,
                "npc_transfers": len(supply_obj.get("transfers") or ()),
                "verification": ver_obj,
                "performance": final_prog["job"].get("performance"),
                "npc": npc_obj,
            }
            record(evidence_path, trace)

        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        require(trace["source_unchanged"], "Source world must remain 100% untouched")
        ver = (trace["final_progress"].get("verification") or {})
        fp = trace["final_progress"]
        trace["passed"] = (
            fp["state"] == "completed"
            and fp["target_count"] == 5973
            and int(fp.get("processed") or 0) >= 5973
            and (not expected_places or fp["placed"] >= expected_places - 32)
            and fp["active_scaffolds"] == 0
            and ver.get("passed") is True
            and ver.get("matched") == 5973
            and len(ver.get("target_mismatches") or ()) == 0
        )
        record(evidence_path, trace)
        print("M11 FINAL SUMMARY:", json.dumps(trace["final_progress"], ensure_ascii=False), flush=True)
        require(trace["passed"], f"M11 did not reach full 5973 verified completion: {trace['final_progress']}")
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        record(evidence_path, trace)
        raise


if __name__ == "__main__":
    main()
