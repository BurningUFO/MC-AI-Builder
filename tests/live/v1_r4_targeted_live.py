"""Stage R4.1: Targeted real Forge 1.20.1 + BMC4 + Fake Players 3.0.0 live verification.

Exercises in a fresh isolated BMC4 world copy (ZERO CPU simulator, ZERO HeadlessForgeBridge):
1. Player casual check-in ("@Builder 好了吗") during an active design turn without cancelling it;
2. Cross-tick remote supply chest scaffold dirt fetch on surveyed terrain;
3. Elevated legal construction (y=0..6), pre-cap hollow chamber scaffold reclamation, and safe descent;
4. Directional stairs/slabs (actor yaw sync) and sneak placement on interactive Handcrafted furniture;
5. Deferrable furnishing shortage top-out (awaiting_materials), restock, and resume completion;
6. Live V1 -> V2 geometric coordinate addition, deletion, material replacement, and kept-block inheritance.
"""

from pathlib import Path
from threading import Event
from time import monotonic, sleep
import json
import sys

import live_paths  # noqa: F401
from m10_live import read, record
from src.architect.providers import FixtureProvider
from src.architect.runtime import Runtime, SessionStore
from src.assets.projects import ProjectLibrary
from tests.m1_smoke import require, wait_for
from tests.m5_b_smoke import fixture, fmt
from tests.m6_c_smoke import CopyGame, ROOT, synthetic_copy
from tests.m6_d_smoke import agent
from tests.m7_a_smoke import freeze_mob_edits
from tests.m7_q_smoke import grant, stock
from tools.mc_paths import TERRAIN_SOURCE_PARENTS, resolved
from tools.world_copy import activate_run, create_copy, file_manifest

PORT = 18931
SITE = {
    "origin": [254, 82, 37],
    "area": {"min": [238, 73, 21], "max": [270, 102, 53]},
    "spawn": [254, 81, 25],
    "player": [254, 82, 37],
    "chest": [252, 82, 23],
    "stance": [252, 82, 24],
    "direction": "north",
}

V1_PROMPT = (
    "/architect design 在这片平台建一座4x4双层石木瞭望塔，带北向入口台阶、透明玻璃窗、"
    "高处瓦顶与收口石砖半砖，室内放一张云杉木桌并在桌上放一个云杉书架。"
)
V2_PROMPT = (
    "@Builder 把窗玻璃换成蓝色染色玻璃，去掉屋顶最高处那块收口石砖半砖，"
    "并在入口台阶左右两侧各加一块石砖半砖，保留已建好的其余部分。"
)

INITIAL_CHEST_ITEMS = [
    ("minecraft:dirt", 64),
    ("minecraft:spruce_planks", 32),
    ("minecraft:spruce_stairs", 8),
    ("quark:limestone_bricks", 64),
    ("quark:limestone_bricks", 32),
    ("minecraft:glass", 8),
    ("minecraft:blue_stained_glass", 8),
    ("quark:blue_shingles", 32),
    ("quark:blue_shingles_stairs", 32),
    ("minecraft:stone_brick_slab", 16),
    ("handcrafted:spruce_table", 4),
    ("minecraft:iron_pickaxe", 1),
    ("minecraft:iron_axe", 1),
    ("minecraft:iron_shovel", 1),
    # Intentionally omit quark:spruce_bookshelf initially to verify shortage top-out & restock!
]


class TargetedR4Provider(FixtureProvider):
    model = "targeted-r4-fixture"

    def __init__(self):
        super().__init__()
        self.design_entered = Event()
        self.release_design = Event()
        self.calls = []

    def decide(self, context):
        msg = context.get("message", "")
        self.calls.append(("decide", msg))
        if "蓝色染色玻璃" in msg:
            return {"action": "revise_design", "message": "收到，准备按要求局部改图。"}
        return super().decide(context)

    def terrain_with_metrics(self, purpose, context, *, observation=None, previews=()):
        self.calls.append((purpose, context.get("message", "")))
        metrics = {"effective": {"model": self.model}, "images": len(previews or ())}
        if purpose == "design":
            self.design_entered.set()
            require(self.release_design.wait(timeout=90), "Timed out waiting for casual check-in release")
            decision = {
                "action": "design",
                "name": "R4 Watchtower",
                "placement": {
                    "origin": [0, 0, 0],
                    "rotation": 0,
                    "footprint": {"from": [1, 0, -4], "to": [4, 0, -1]},
                },
                "excavation": [{"from": [1, 0, -5], "to": [4, 1, 2]}],
                "landings": [[2, 0, 1], [2, 1, -2]],
                "sections": [
                    {
                        "id": "foundation_pad",
                        "role": "foundation",
                        "modules": [
                            {"mode": "fill", "from": [1, 0, -4], "to": [4, 0, -1], "block": "minecraft:spruce_planks"},
                            {"mode": "fill", "from": [4, 0, 0], "to": [4, 0, 1], "block": "minecraft:spruce_planks"},
                        ],
                    },
                    {
                        "id": "entry_trim",
                        "role": "foundation",
                        "modules": [
                            {
                                "mode": "fill",
                                "from": [2, 0, 0],
                                "to": [2, 0, 0],
                                "block": "minecraft:spruce_stairs",
                                "properties": {"facing": "north", "half": "bottom"},
                            }
                        ],
                    },
                    {
                        "id": "tower_walls",
                        "role": "structure",
                        "modules": [
                            {"mode": "fill", "from": [1, 1, -4], "to": [4, 4, -1], "block": "quark:limestone_bricks"},
                            {"mode": "erase", "from": [2, 1, -3], "to": [3, 4, -2]},
                            {"mode": "erase", "from": [2, 1, -1], "to": [2, 2, -1]},
                            {"mode": "fill", "from": [1, 2, -3], "to": [1, 2, -3], "block": "minecraft:glass"},
                        ],
                    },
                    {
                        "id": "roof_cap",
                        "role": "structure",
                        "modules": [
                            {"mode": "fill", "from": [1, 5, -4], "to": [4, 5, -1], "block": "quark:blue_shingles"},
                            {
                                "mode": "fill",
                                "from": [1, 5, -4],
                                "to": [4, 5, -4],
                                "block": "quark:blue_shingles_stairs",
                                "properties": {"facing": "south", "half": "bottom"},
                            },
                            {
                                "mode": "fill",
                                "from": [1, 5, -1],
                                "to": [4, 5, -1],
                                "block": "quark:blue_shingles_stairs",
                                "properties": {"facing": "north", "half": "bottom"},
                            },
                            {
                                "mode": "fill",
                                "from": [2, 6, -2],
                                "to": [2, 6, -2],
                                "block": "minecraft:stone_brick_slab",
                                "properties": {"type": "bottom"},
                            },
                        ],
                    },
                    {
                        "id": "interior_furnishing",
                        "role": "structure",
                        "modules": [
                            {"mode": "fill", "from": [4, 1, 1], "to": [4, 1, 1], "block": "handcrafted:spruce_table"},
                            {"mode": "fill", "from": [4, 2, 1], "to": [4, 2, 1], "block": "quark:spruce_bookshelf"},
                        ],
                    },
                ],
                "views": None,
                "observe": None,
                "reason": "已按场地高差完成双层石木瞭望塔与室内陈设方案。",
                "replace_blocks": None,
                "seam_override": False,
            }
            return decision, metrics

        if purpose == "reflect":
            return {
                "action": "keep",
                "summary": "Proportions, stair landing, and roof silhouette verified.",
                "issue": None,
                "sections": None,
                "excavation": None,
                "landings": None,
                "replace_blocks": None,
                "seam_override": False,
            }, metrics

        if purpose == "edit":
            return {
                "action": "edit",
                "name": None,
                "placement": None,
                "excavation": None,
                "landings": None,
                "sections": [
                    {
                        "id": "entry_trim",
                        "role": "foundation",
                        "modules": [
                            {
                                "mode": "fill",
                                "from": [2, 0, 0],
                                "to": [2, 0, 0],
                                "block": "minecraft:spruce_stairs",
                                "properties": {"facing": "north", "half": "bottom"},
                            },
                            {
                                "mode": "fill",
                                "from": [1, 0, 0],
                                "to": [1, 0, 0],
                                "block": "minecraft:stone_brick_slab",
                                "properties": {"type": "bottom"},
                            },
                            {
                                "mode": "fill",
                                "from": [3, 0, 0],
                                "to": [3, 0, 0],
                                "block": "minecraft:stone_brick_slab",
                                "properties": {"type": "bottom"},
                            },
                        ],
                    },
                    {
                        "id": "tower_walls",
                        "role": "structure",
                        "modules": [
                            {"mode": "fill", "from": [1, 1, -4], "to": [4, 4, -1], "block": "quark:limestone_bricks"},
                            {"mode": "erase", "from": [2, 1, -3], "to": [3, 4,-2]},
                            {"mode": "erase", "from": [2, 1, -1], "to": [2, 2, -1]},
                            {"mode": "fill", "from": [1, 2, -3], "to": [1, 2, -3], "block": "minecraft:blue_stained_glass"},
                        ],
                    },
                    {
                        "id": "roof_cap",
                        "role": "structure",
                        "modules": [
                            {"mode": "fill", "from": [1, 5, -4], "to": [4, 5, -1], "block": "quark:blue_shingles"},
                            {
                                "mode": "fill",
                                "from": [1, 5, -4],
                                "to": [4, 5, -4],
                                "block": "quark:blue_shingles_stairs",
                                "properties": {"facing": "south", "half": "bottom"},
                            },
                            {
                                "mode": "fill",
                                "from": [1, 5, -1],
                                "to": [4, 5, -1],
                                "block": "quark:blue_shingles_stairs",
                                "properties": {"facing": "north", "half": "bottom"},
                            },
                        ],
                    },
                ],
                "views": None,
                "observe": None,
                "reason": "已按场地高差完成双层石木瞭望塔与室内陈设方案。",
                "replace_blocks": None,
                "seam_override": False,
            }, metrics

        raise AssertionError(f"Unexpected terrain provider call: {purpose}")


class TargetedGame(CopyGame):
    def runtime(self, provider):
        return Runtime(
            self.client,
            provider,
            SessionStore(self.world / "architect-previews"),
            self.settings["instance"],
            self.settings["blender"],
            projects=ProjectLibrary(ROOT),
            parallel_planning=False,
        )


def resolve_terrain_source() -> Path:
    for parent in resolved(TERRAIN_SOURCE_PARENTS):
        if parent.is_dir():
            matches = sorted(parent.glob("m6-terrain-source-*"))
            if matches:
                return matches[0]
    raise RuntimeError("Could not find m6-terrain-source-* under mc-test/base/terrain-sources")


def wait_job_state(run, expected_states, *, predicate=None, seconds=480, label="job state"):
    deadline = monotonic() + seconds
    last_point = None
    while monotonic() < deadline:
        if run.child.poll() is not None:
            raise RuntimeError(f"BMC4 client exited with {run.child.returncode} while waiting for {label}")
        prog = run.bridge.progress()
        job = prog.get("job") or {}
        point = (
            job.get("state"),
            job.get("processed"),
            job.get("placed"),
            job.get("reason"),
            job.get("temporary_blocks", 0),
        )
        if point != last_point:
            print(f"[{label}] {point}", flush=True)
            last_point = point
        if job.get("state") in expected_states and (predicate is None or predicate(prog)):
            return prog
        if job.get("state") == "failed":
            raise AssertionError(f"Job failed unexpectedly during {label}: {job}")
        if (
            job.get("state") == "paused"
            and job.get("reason") not in {None, "visual_checkpoint"}
            and not (
                "paused" in expected_states
                and (predicate is None or predicate(prog))
            )
        ):
            raise AssertionError(f"Job paused with unexpected reason during {label}: {job}")
        sleep(1.5)
    raise TimeoutError(f"Timed out waiting for {label}; last={last_point}")


def main():
    if len(sys.argv) > 1:
        game = Path(sys.argv[1]).resolve()
    else:
        source_inst = resolve_terrain_source()
        game = create_copy(
            source_inst,
            source_inst / "saves" / "m1-construction",
            terrain_fixture=True,
            tag="v1-r4-targeted",
            purpose="V1 Stage R4.1 targeted real Forge + Fake Players 3.0.0 live verification",
        )
    activate_run(
        game,
        purpose="V1 Stage R4.1 targeted real Forge + Fake Players 3.0.0 live verification",
        scripts=["tests/live/v1_r4_targeted_live.py"],
    )
    marker = synthetic_copy(game)
    source_world = Path(marker["source_world"])
    baseline = file_manifest(source_world, world=True)
    evidence_path = game / "v1-r4-targeted-evidence.json"
    trace = {"passed": False, "game": str(game), "site": SITE}
    provider = TargetedR4Provider()

    try:
        (game / ".mcaibuilder-stop").unlink(missing_ok=True)
        (game / ".mcaibuilder-test-confirm-fix").write_text("1\n", encoding="utf-8")
        with TargetedGame(game, PORT) as run:
            print(f"Booted isolated BMC4 copy at {game}", flush=True)
            fixture(run.child, "field", position=SITE["player"])
            sleep(6)
            freeze_mob_edits(run)
            run.chat.submit(run.child, "/gamerule randomTickSpeed 0")

            auth = run.bridge.health()["site_authorization"]
            if not auth.get("approved"):
                auth = grant(run, SITE, "terrain", minutes=480)
            trace["authorization"] = auth

            if not auth.get("warehouse_approved"):
                fixture(run.child, "field", position=SITE["stance"])
                sleep(2)
                stock_receipt = stock(run, SITE, place=True, items=INITIAL_CHEST_ITEMS)
                run.chat.submit(run.child, "/architect supply " + fmt(SITE["chest"]))
                wait_for(
                    run.child,
                    lambda: run.bridge.health()["site_authorization"].get("warehouse_approved"),
                    "warehouse authorization",
                    seconds=30,
                )
                trace["initial_stock"] = stock_receipt
            # Stand at SITE["stance"] (verified safe footing 10m north of tower) so player does not block doorway
            fixture(run.child, "field", position=SITE["stance"])
            record(evidence_path, trace)

            with agent(run, provider):
                # 1. Submit V1 design & verify casual check-in ("@Builder 好了吗") does NOT abort in-flight turn!
                start_idx = len(run.chat.messages())
                run.chat.submit(run.child, V1_PROMPT)
                require(provider.design_entered.wait(timeout=60), "Runtime entered terrain design handler")
                checkin_idx = len(run.chat.messages())
                run.chat.submit(run.child, "@Builder 好了吗")
                checkin_lines = wait_for(
                    run.child,
                    lambda: [ln for ln in run.chat.messages()[checkin_idx:] if "正在" in ln and "取消方案" in ln] or None,
                    "deterministic casual check-in reply without aborting turn",
                    seconds=30,
                )
                trace["casual_checkin_reply"] = checkin_lines
                print("Verified casual check-in reply:", checkin_lines[-1], flush=True)
                provider.release_design.set()

                def v1_staged():
                    msgs = run.chat.messages()[start_idx:]
                    if not any("Blender 最终预览" in ln for ln in msgs):
                        return None
                    folders = [
                        p for p in (game / "architect-previews").iterdir()
                        if p.is_dir() and (p / "preview-manifest.json").is_file()
                    ]
                    return max(folders, key=lambda p: p.stat().st_mtime_ns) if folders else None

                v1_folder = wait_for(run.child, v1_staged, "V1 Blender preview & Forge stage", seconds=240)
                v1_plan = read(v1_folder / "construction-plan.json")
                v1_report = read(v1_folder / "review.json")
                require(v1_report["counts"]["conflict"] == 0, f"V1 had conflicts: {v1_report['counts']}")
                trace["v1_plan_id"] = v1_plan["plan_id"]
                trace["v1_counts"] = v1_report["counts"]
                record(evidence_path, trace)

                # 2. Approve V1 -> verify cross-tick scaffold dirt fetch, elevated roof, 0 scaffolds, shortage pause!
                run.chat.send(run.child, "/architect approve " + v1_plan["plan_id"], "已批准 V1")
                shortage_prog = wait_job_state(
                    run,
                    {"paused"},
                    predicate=lambda p: p["job"].get("reason") == "awaiting_materials",
                    seconds=600,
                    label="V1_shortage_topout",
                )
                s_job = shortage_prog["job"]
                s_npc = shortage_prog["npc"]
                expected_v1_places = v1_report["counts"]["add"] + v1_report["counts"]["replace"]
                require(s_job["placed"] == expected_v1_places - 1,
                        f"Expected {expected_v1_places - 1}/{expected_v1_places} placed at bookshelf shortage, got {s_job['placed']}")
                require(s_job.get("deferred_shortage_count", 0) >= 1,
                        f"Expected deferred_shortage_count >= 1 at shortage pause, got {s_job}")
                require(s_job.get("temporary_blocks", 0) == 0,
                        f"Expected 0 remaining scaffolds at shortage pause, got {s_job.get('temporary_blocks')}")
                require(s_npc.get("walked_blocks", 0) > 4,
                        f"Worker walked to warehouse & worksite: {s_npc}")
                trace["v1_shortage_pause"] = {
                    "placed": s_job["placed"],
                    "expected_places": expected_v1_places,
                    "deferred_shortage_count": s_job.get("deferred_shortage_count", 0),
                    "target_count": s_job["target_count"],
                    "reason": s_job.get("reason"),
                    "active_scaffolds": s_job.get("temporary_blocks", 0),
                    "npc": s_npc,
                }
                record(evidence_path, trace)
                print("Verified shortage top-out:", trace["v1_shortage_pause"], flush=True)

                # 3. Restock missing quark:spruce_bookshelf -> resume -> verify sneak placement & completion!
                fixture(run.child, "field", position=SITE["stance"])
                sleep(1)
                restock_receipt = stock(
                    run, SITE, place=False, items=[("quark:spruce_bookshelf", 4)]
                )
                trace["bookshelf_restock"] = restock_receipt
                run.chat.send(run.child, "/architect resume " + v1_plan["plan_id"], "已继续施工")
                v1_done = wait_job_state(run, {"completed"}, seconds=300, label="V1_restock_complete")
                require(v1_done["job"]["verification"]["passed"],
                        f"V1 world verification failed: {v1_done['job']['verification']}")
                require(v1_done["job"].get("temporary_blocks", 0) == 0, "0 scaffolds after V1 completion")

                placed_actions = [a for a in v1_done["job"]["actions"] if a.get("status") == "placed"]
                bookshelf_action = next(
                    (a for a in placed_actions if a.get("expected", {}).get("id") == "quark:spruce_bookshelf"), None
                )
                stair_actions = [
                    a for a in placed_actions if a.get("expected", {}).get("id", "").endswith("_stairs")
                ]
                require(bookshelf_action is not None, "Bookshelf placement action recorded")
                require(
                    bookshelf_action["interaction_evidence"].get("secondary_use") is True,
                    f"Bookshelf on Handcrafted table must use sneak secondary_use=True: {bookshelf_action}",
                )
                require(len(stair_actions) >= 9, "All directional stairs placed via real actor.gameMode.useItemOn")
                trace["v1_completed"] = {
                    "placed": v1_done["job"]["placed"],
                    "verification_passed": v1_done["job"]["verification"]["passed"],
                    "bookshelf_evidence": bookshelf_action["interaction_evidence"],
                    "stair_count": len(stair_actions),
                    "npc": v1_done["npc"],
                }
                record(evidence_path, trace)
                print("Verified V1 full completion & sneak placement!", flush=True)

                # 4. Submit natural-language @Builder V2 geometric revision (add + remove + replace + keep)!
                rev_idx = len(run.chat.messages())
                run.chat.submit(run.child, V2_PROMPT)

                def v2_staged():
                    msgs = run.chat.messages()[rev_idx:]
                    if not any("Blender 最终预览" in ln for ln in msgs):
                        return None
                    folders = [
                        p for p in (game / "architect-previews").iterdir()
                        if p.is_dir() and p != v1_folder and (p / "preview-manifest.json").is_file()
                    ]
                    return max(folders, key=lambda p: p.stat().st_mtime_ns) if folders else None

                v2_folder = wait_for(run.child, v2_staged, "V2 revision Blender preview & Forge stage", seconds=240)
                v2_plan = read(v2_folder / "construction-plan.json")
                v2_report = read(v2_folder / "review.json")
                counts = v2_report["counts"]
                require(
                    counts["conflict"] == 0
                    and counts["keep"] >= 75
                    and counts["add"] == 2
                    and counts["remove"] == 1
                    and counts["replace"] == 1,
                    f"Expected keep>=75, add=2, remove=1, replace=1, conflict=0; got {counts}",
                )
                trace["v2_plan_id"] = v2_plan["plan_id"]
                trace["v2_counts"] = counts
                record(evidence_path, trace)
                print("Verified V2 ChangeReview counts:", counts, flush=True)

                run.chat.send(run.child, "/architect approve " + v2_plan["plan_id"], "已批准 V2")
                v2_done = wait_job_state(run, {"completed"}, seconds=420, label="V2_revision_complete")
                require(v2_done["job"]["verification"]["passed"],
                        f"V2 world verification failed: {v2_done['job']['verification']}")
                require(v2_done["job"].get("temporary_blocks", 0) == 0, "0 scaffolds after V2 completion")
                trace["v2_completed"] = {
                    "placed": v2_done["job"]["placed"],
                    "removed": v2_done["job"].get("removed"),
                    "verification_passed": v2_done["job"]["verification"]["passed"],
                    "npc": v2_done["npc"],
                }
                record(evidence_path, trace)
                print("Verified V2 geometric add/remove/replace revision completed cleanly!", flush=True)

        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        require(trace["source_unchanged"], "Source terrain world must remain 100% untouched")
        trace["passed"] = True
        record(evidence_path, trace)
        print("STAGE R4.1 TARGETED LIVE VERIFICATION: PASS", flush=True)
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        record(evidence_path, trace)
        raise


if __name__ == "__main__":
    main()
