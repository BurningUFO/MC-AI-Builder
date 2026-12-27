"""Layer-5 Real 387-Mod BMC4 + Gemini + ObstacleAdvisor Mid-Build Geometric Self-Healing Acceptance.

Exercises in a fresh isolated BMC4 survival world copy (ZERO cheats, ZERO setBlock shortcuts):
1. Player asks @Builder (backed by real GeminiProvider) to design an open 5x5 stone-brick & spruce
   pavilion featuring a centered standing `minecraft:lantern` on the floor (`[2, 1, 2]`);
2. FakePlayersWorker builds the stone-brick floor, pillars, and roof from survival chest stock;
   mid-build (once the floor is laid), the human player places a personal chest (`minecraft:chest`)
   on the pavilion floor at the lantern's planned coordinate via real player right-click interaction;
3. FakePlayersWorker safely pauses live on `protected_facility` rather than destroying the player's
   personal chest; `ObstacleAdvisor.advise_construction_obstacle` deterministically classifies the
   live Forge pause as `protected_or_out_of_bounds` and `Runtime` injects `context["obstacle_advice"]`;
4. Player asks `@Builder` in natural language to surgically revise the blueprint around the personal
   chest while preserving already-placed blocks; Gemini produces a 1-shot surgical V2 revision
   (`keep > 0`, `conflict == 0`), finishing 100% verified survival construction with the chest intact!
"""

from __future__ import annotations

from pathlib import Path
from time import monotonic, sleep
import sys

import live_paths  # noqa: F401
from m10_live import read, record
from src.architect import obstacle_advisor
from src.architect.gemini_provider import (
    DEFAULT_GEMINI_DEEP_MODEL,
    DEFAULT_GEMINI_FAST_MODEL,
    GeminiProvider,
)
from src.architect.runtime import Runtime, SessionStore
from src.assets.projects import ProjectLibrary
from tests.m1_smoke import require, wait_for
from tests.m5_b_smoke import choose_site, fixture, fmt
from tests.m6_c_smoke import CopyGame, ROOT, synthetic_copy
from tests.m6_d_smoke import agent
from tests.m7_a_smoke import freeze_mob_edits
from tests.m7_q_smoke import grant, stock
from tools.mc_paths import TERRAIN_SOURCE_PARENTS, resolved
from tools.world_copy import activate_run, create_copy, file_manifest

PORT = 18939


class ObstacleHealGame(CopyGame):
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


def wait_proposal(run, game: Path, seen_folders: set[str], msg_start: int, *, seconds=480, label="LLM proposal") -> Path:
    def ready():
        msgs = run.chat.messages()[msg_start:]
        for ln in msgs:
            if any(err in ln for err in ("未通过 Forge 场地检查", "模型输出未通过", "模型服务", "模型额度", "没能整理出", "当前方案需要进一步调整")):
                raise RuntimeError(f"{label} aborted with chat message: {ln}")
        if not any("Blender 最终预览" in ln for ln in msgs):
            return None
        root = game / "architect-previews"
        if not root.is_dir():
            return None
        candidates = [
            p for p in root.iterdir()
            if p.is_dir() and p.name not in seen_folders and (p / "preview-manifest.json").is_file()
        ]
        return max(candidates, key=lambda p: p.stat().st_mtime_ns) if candidates else None

    folder = wait_for(run.child, ready, label, seconds=seconds)
    seen_folders.add(folder.name)
    return folder


def wait_job_state(run, target_states: set[str], *, seconds=480, label="job state"):
    deadline = monotonic() + seconds
    last_point = None
    while monotonic() < deadline:
        if run.child.poll() is not None:
            raise RuntimeError(f"BMC4 client exited ({run.child.returncode}) during {label}")
        prog = run.bridge.progress()
        job = prog.get("job") or {}
        point = (job.get("state"), job.get("processed"), job.get("placed"), job.get("reason"))
        if point != last_point:
            print(f"[{label}] {point}", flush=True)
            last_point = point
        if job.get("state") in target_states:
            return prog
        if job.get("state") == "failed":
            raise AssertionError(f"{label} failed ({job.get('reason')}): {job}")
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
            tag="v1-3-obstacle-heal",
            purpose="V1.3 Real Gemini + ObstacleAdvisor Mid-Build Geometric Self-Healing Live Verification",
        )
    activate_run(
        game,
        purpose="V1.3 Real Gemini + ObstacleAdvisor Mid-Build Geometric Self-Healing Live Verification",
        scripts=["tests/live/v1_obstacle_self_heal_live.py"],
    )
    marker = synthetic_copy(game)
    source_world = Path(marker["source_world"])
    baseline = file_manifest(source_world, world=True)
    evidence_path = game / "v1-3-obstacle-heal-evidence.json"
    trace: dict = {"passed": False, "game": str(game)}

    provider = GeminiProvider(
        fast_model=DEFAULT_GEMINI_FAST_MODEL,
        deep_model=DEFAULT_GEMINI_DEEP_MODEL,
        timeout=110,
        max_turns=40,
        max_tokens=2_000_000,
        budget_log=game / "v1-3-obstacle-heal-gemini.sqlite3",
    )

    try:
        (game / ".mcaibuilder-stop").unlink(missing_ok=True)
        (game / ".mcaibuilder-test-confirm-fix").write_text("1\n", encoding="utf-8")
        with ObstacleHealGame(game, PORT) as run:
            print(f"Booted isolated BMC4 copy for ObstacleAdvisor Self-Healing at {game}", flush=True)
            terrain, player_pos = run.terrain()
            freeze_mob_edits(run)
            run.chat.submit(run.child, "/gamerule randomTickSpeed 0")
            run.chat.submit(run.child, "/gamerule doMobSpawning false")

            site = choose_site(terrain, player_pos)
            site["player"] = site["origin"]
            site["direction"] = "north"
            trace["site"] = site
            fixture(run.child, "field", position=site["player"])
            sleep(2)
            grant(run, site, "terrain", minutes=480)
            fixture(run.child, "field", position=site["stance"])
            sleep(2)

            chest_items = [
                ("minecraft:dirt", 64),
                ("minecraft:stone_bricks", 64),
                ("minecraft:stone_bricks", 64),
                ("minecraft:stone_brick_stairs", 64),
                ("minecraft:stone_brick_slab", 64),
                ("minecraft:spruce_planks", 64),
                ("minecraft:spruce_planks", 64),
                ("minecraft:spruce_log", 64),
                ("minecraft:stripped_spruce_log", 64),
                ("minecraft:spruce_stairs", 64),
                ("minecraft:spruce_slab", 64),
                ("minecraft:barrel", 8),
                ("minecraft:lantern", 8),
                ("minecraft:iron_pickaxe", 1),
                ("minecraft:iron_axe", 1),
                ("minecraft:iron_shovel", 1),
            ]
            stock(run, site, place=True, items=chest_items)
            run.chat.submit(run.child, "/architect supply " + fmt(site["chest"]))
            wait_for(
                run.child,
                lambda: run.bridge.health()["site_authorization"].get("warehouse_approved"),
                "obstacle self-heal warehouse authorization",
                seconds=30,
            )
            fixture(run.child, "field", position=site["stance"])

            seen_folders: set[str] = set()
            with agent(run, provider):
                msg_v1 = len(run.chat.messages())
                v1_prompt = (
                    "/architect design 在原点建一座四面敞开的5x5石砖底板(Y=0)与四角云杉原木柱平顶凉亭（高4格），"
                    "正中央底板上方[2,1,2]单独放1盏落座minecraft:lantern（四周均留空不摆其他方块），先出预览。"
                )
                assert len(v1_prompt) <= 240, len(v1_prompt)
                run.chat.submit(run.child, v1_prompt)
                v1_folder = wait_proposal(run, game, seen_folders, msg_v1, seconds=480, label="V1 lantern pavilion")
                v1_plan = read(v1_folder / "construction-plan.json")
                v1_rep = read(v1_folder / "review.json")
                require(v1_rep["counts"]["conflict"] == 0, f"V1 conflicts: {v1_rep['counts']}")
                require(v1_plan.get("rotation", 0) == 0, f"Expected north rotation 0, got {v1_plan.get('rotation')}")
                lantern_acts = [a for a in v1_plan["actions"] if "lantern" in str(a.get("id", ""))]
                require(bool(lantern_acts), f"Expected V1 blueprint to include minecraft:lantern, got {[a.get('id') for a in v1_plan['actions']]}")
                lantern_local = list(lantern_acts[-1]["local"])
                ox, oy, oz = v1_plan["origin"]
                obs_world = [ox + lantern_local[0], oy + lantern_local[1], oz + lantern_local[2]]
                obs_stance = [obs_world[0], obs_world[1], obs_world[2] + 1]

                run.chat.send(run.child, "/architect approve " + v1_plan["plan_id"], "已批准 V")
                fixture(run.child, "field", position=site["stance"])

                # Wait until the Y=0 stone-brick floor is placed, then have the human player place a personal chest at lantern_local!
                wait_for(
                    run.child,
                    lambda: True if ((run.bridge.progress().get("job") or {}).get("placed") or 0) >= 20 else None,
                    "V1 floor laid before player places personal chest",
                    seconds=240,
                )
                player_chest_res = stock(
                    run,
                    {"chest": obs_world, "stance": obs_stance},
                    place=True,
                    items=[("minecraft:apple", 1)],
                )
                trace["player_personal_chest"] = {
                    "local": lantern_local,
                    "world": obs_world,
                    "result": player_chest_res,
                }
                fixture(run.child, "field", position=site["stance"])

                paused_prog = wait_job_state(run, {"paused", "completed"}, seconds=360, label="V1 obstacle pause")
                paused_job = paused_prog["job"]
                require(
                    paused_job.get("state") == "paused" and paused_job.get("reason") != "awaiting_materials",
                    f"Expected non-supply obstacle pause on player personal chest, got: {paused_job}",
                )

                # Deterministically verify ObstacleAdvisor diagnosis on the live Forge pause payload!
                live_advice = obstacle_advisor.advise_construction_obstacle(paused_prog, plan=v1_plan)
                trace["v1_paused_obstacle"] = {
                    "plan_id": v1_plan["plan_id"],
                    "state": paused_job.get("state"),
                    "reason": paused_job.get("reason"),
                    "placed_before_obstacle": paused_job.get("placed"),
                    "total_targets": len(v1_plan["actions"]),
                    "last_failure": paused_job.get("last_failure"),
                    "obstacle_advice": live_advice.to_dict(),
                }
                record(evidence_path, trace)
                require(
                    live_advice.has_obstacle and live_advice.category == "protected_or_out_of_bounds",
                    f"Expected protected_or_out_of_bounds diagnosis, got: {live_advice.to_dict()}",
                )
                print(f"Verified live ObstacleAdvisor diagnosis: {live_advice.category} -> {live_advice.diagnosis_zh}", flush=True)

                # Ask @Builder in natural language to surgically heal the obstacle around the player's chest!
                turns_before_heal = len(provider.budget.records())
                msg_heal = len(run.chat.messages())
                heal_prompt = (
                    f"@Builder 凉亭内{lantern_local}处我刚放了私人箱子别拆它，请根据受阻诊断微创改图去掉{lantern_local}的灯笼（可改挂顶棚下方或直接移除），保留已建好的凉亭完成收尾！"
                )
                assert len(heal_prompt) <= 240, len(heal_prompt)
                run.chat.submit(run.child, heal_prompt)
                v2_folder = wait_proposal(run, game, seen_folders, msg_heal, seconds=480, label="V2 surgical obstacle self-heal")
                v2_plan = read(v2_folder / "construction-plan.json")
                v2_rep = read(v2_folder / "review.json")
                heal_turns = len(provider.budget.records()) - turns_before_heal
                require(v2_rep["counts"]["conflict"] == 0, f"V2 conflicts: {v2_rep['counts']}")
                require(
                    v2_rep["counts"]["keep"] >= max(1, int(paused_job.get("placed", 1)) - 2),
                    f"Expected surgical V2 keep inheritance, got counts={v2_rep['counts']} vs placed={paused_job.get('placed')}",
                )

                run.chat.send(run.child, "/architect approve " + v2_plan["plan_id"], "已批准 V")
                fixture(run.child, "field", position=site["stance"])
                v2_done = wait_job_state(run, {"completed"}, seconds=360, label="V2 healed completion")
                require(v2_done["job"]["verification"]["passed"] is True, f"V2 verification failed: {v2_done['job']}")
                trace["v2_surgical_self_heal"] = {
                    "v2_plan_id": v2_plan["plan_id"],
                    "v2_counts": v2_rep["counts"],
                    "heal_llm_turns": heal_turns,
                    "completed_placed": v2_done["job"]["placed"],
                    "verification_passed": v2_done["job"]["verification"]["passed"],
                    "total_turns": len(provider.budget.records()),
                }
                record(evidence_path, trace)

        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        require(trace["source_unchanged"], "Source world must remain 100% untouched")
        trace["passed"] = True
        record(evidence_path, trace)
        print(
            f"OBSTACLE ADVISOR LIVE SURGICAL SELF-HEALING VERIFICATION: PASS "
            f"(category={live_advice.category}, keep={v2_rep['counts']['keep']}, heal_turns={heal_turns})!",
            flush=True,
        )
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        record(evidence_path, trace)
        raise


if __name__ == "__main__":
    main()
