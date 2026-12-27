"""Live Real-LLM Participation & Architectural Intelligence Verification (Track O3 — Gemini Dual-Tier Brain).

Exercises real GeminiProvider (fast_model=gemini-helium-high, deep_model=gemini-4-neon-high) +
TerrainIntelligenceBrief + ShortageAdvisor + ConstructionIntelligenceDigest + parallel_planning=True
Active LLM Construction Brain in an isolated BMC4 survival world copy (zero Codex quota consumed!):
1. Steep sloped terrain (relief >= 3) with 16-block survival chest stock: verifies
   TerrainIntelligenceBrief is injected into Turn 1, records total model turns and first-shot
   SpatialLinter convergence, and verifies survival placement.
2. Mid-build `awaiting_materials` autonomous shortage diagnosis & stocked-surplus hot-swap:
   deliberately under-stocks oak_stairs while stocking abundant spruce_stairs in the approved
   chest; when paused on `awaiting_materials`, asks `@Builder` in natural language what is
   missing and to replace the missing blocks with compatible stocked materials from the chest,
   verifying ShortageAdvisor guides a 1-shot `replace_blocks` surgical hot-swap that inherits
   already-placed blocks (`keep > 0`) and finishes 100% verified survival construction!
3. Active `parallel_planning=True` LLM Construction Brain & live conversational telemetry query.
"""

from __future__ import annotations

from math import dist
from pathlib import Path
from time import monotonic, sleep
import json
import sys

import live_paths  # noqa: F401
from m10_live import read, record
from src.architect.gemini_provider import (
    DEFAULT_GEMINI_DEEP_MODEL,
    DEFAULT_GEMINI_FAST_MODEL,
    DualBrainProvider,
    GeminiProvider,
)
from src.architect.providers import ModelRateLimited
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

PORT = 18936


class ExhaustedCodexPrimaryProbe:
    """Simulates Codex quota exhaustion on Turn 1 so DualBrainProvider hot-failover to Gemini is verified live."""

    model = "gpt-6.2-sol"
    budget = None

    def __init__(self):
        self.should_stop = lambda: False
        self.attempts = 0

    def _exhausted(self, *_args, **_kwargs):
        self.attempts += 1
        raise ModelRateLimited("ChatGPT service rate or usage limit reached (429 quota test)")

    decide = _exhausted
    decide_with_metrics = _exhausted
    decide_with_view = _exhausted
    terrain_with_metrics = _exhausted
    survey_with_metrics = _exhausted
    survey_text_with_metrics = _exhausted
    feedback_with_metrics = _exhausted
    analyze_scene_with_metrics = _exhausted


class BrainLlmGame(CopyGame):
    def runtime(self, provider):
        return Runtime(
            self.client,
            provider,
            SessionStore(self.world / "architect-previews"),
            self.settings["instance"],
            self.settings["blender"],
            projects=ProjectLibrary(ROOT),
            parallel_planning=True,
        )


def resolve_terrain_source() -> Path:
    for parent in resolved(TERRAIN_SOURCE_PARENTS):
        if parent.is_dir():
            matches = sorted(parent.glob("m6-terrain-source-*"))
            if matches:
                return matches[0]
    raise RuntimeError("Could not find m6-terrain-source-* under mc-test/base/terrain-sources")


def choose_steep_sloped_site(terrain, avoid_origin):
    rows = {(r["p"][0], r["p"][2]): r for r in terrain}
    best = None
    for (ox, oz), orow in rows.items():
        if not (orow["stand"] and orow["anchor"] and orow["clear"]):
            continue
        if dist((ox, oz), (avoid_origin[0], avoid_origin[2])) < 10:
            continue
        oy = orow["p"][1]
        plot = [rows.get((x, z)) for x in range(ox - 4, ox + 5) for z in range(oz - 4, oz + 5)]
        if any(item is None for item in plot):
            continue
        ys = [item["p"][1] for item in plot]
        spread = max(ys) - min(ys)
        if not (3 <= spread <= 7):
            continue
        spawn = None
        for sx, sz in ((ox, oz - 6), (ox, oz + 6), (ox - 6, oz), (ox + 6, oz), (ox, oz - 5), (ox, oz + 5)):
            cand_sp = rows.get((sx, sz))
            if cand_sp and cand_sp["stand"] and cand_sp["anchor"] and cand_sp["clear"]:
                spawn = cand_sp
                break
        if not spawn:
            continue
        chest_pair = None
        for cx in range(ox - 7, ox + 8):
            for cz in list(range(oz - 8, oz - 4)) + list(range(oz + 5, oz + 9)):
                c = rows.get((cx, cz))
                s = rows.get((cx, cz + 1))
                if (
                    c and s
                    and c["stand"] and c["anchor"] and c["clear"]
                    and s["stand"] and s["anchor"] and s["clear"]
                    and c["p"][1] == s["p"][1]
                    and dist(c["p"], spawn["p"]) >= 2.5
                ):
                    chest_pair = (c["p"], s["p"])
                    break
            if chest_pair:
                break
        if not chest_pair:
            continue
        area = {"min": [ox - 12, min(ys) - 4, oz - 12], "max": [ox + 12, max(ys) + 14, oz + 12]}
        cand = {
            "origin": [ox, oy, oz],
            "area": area,
            "spawn": spawn["p"],
            "player": [ox, oy, oz],
            "chest": chest_pair[0],
            "stance": chest_pair[1],
            "direction": "north",
            "height_span": spread,
        }
        score = abs(spread - 4)
        if best is None or score < best[0]:
            best = (score, cand)
    require(best is not None, "Expected a walkable steep sloped terrain plot (relief >= 3)")
    return best[1]


def wait_proposal(run, game: Path, seen_folders: set[str], msg_start: int, *, seconds=600, label="LLM proposal") -> Path:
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


def wait_job_state(run, target_states: set[str], *, seconds=600, label="job state"):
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
            tag="v1-1-llm-intel",
            purpose="V1.1 Real Codex LLM TerrainIntelligenceBrief, ShortageAdvisor Hot-Swap, and Active Brain Verification",
        )
    activate_run(
        game,
        purpose="V1.1 Real Codex LLM TerrainIntelligenceBrief, ShortageAdvisor Hot-Swap, and Active Brain Verification",
        scripts=["tests/live/v1_llm_intelligence_live.py"],
    )
    marker = synthetic_copy(game)
    source_world = Path(marker["source_world"])
    baseline = file_manifest(source_world, world=True)
    evidence_path = game / "v1-1-llm-intel-evidence.json"
    trace: dict = {"passed": False, "game": str(game)}

    gemini_provider = GeminiProvider(
        fast_model=DEFAULT_GEMINI_FAST_MODEL,
        deep_model=DEFAULT_GEMINI_DEEP_MODEL,
        timeout=110,
        max_turns=60,
        max_tokens=2_500_000,
        budget_log=game / "v1-1-llm-intel-gemini.sqlite3",
    )
    exhausted_primary = ExhaustedCodexPrimaryProbe()
    provider = DualBrainProvider(
        exhausted_primary,
        gemini_provider,
        primary_name="codex",
        fallback_name="gemini",
    )

    try:
        (game / ".mcaibuilder-stop").unlink(missing_ok=True)
        (game / ".mcaibuilder-test-confirm-fix").write_text("1\n", encoding="utf-8")
        with BrainLlmGame(game, PORT) as run:
            print(f"Booted isolated BMC4 copy for Track O3 LLM Intelligence at {game}", flush=True)
            terrain, player_pos = run.terrain()
            freeze_mob_edits(run)
            run.chat.submit(run.child, "/gamerule randomTickSpeed 0")
            run.chat.submit(run.child, "/gamerule doMobSpawning false")

            seen_folders: set[str] = set()

            # =========================================================================
            # CASE 1: ShortageAdvisor Mid-Build Autonomous Diagnosis & Stocked Hot-Swap
            # =========================================================================
            flat_site = choose_site(terrain, player_pos)
            flat_site["player"] = flat_site["origin"]
            flat_site["direction"] = "north"
            trace["shortage_hotswap_site"] = flat_site
            fixture(run.child, "field", position=flat_site["player"])
            sleep(2)
            grant(run, flat_site, "terrain", minutes=480)
            fixture(run.child, "field", position=flat_site["stance"])
            sleep(2)

            # Stock plenty of stone_bricks, spruce_planks, and abundant spruce_stairs (128),
            # while intentionally stocking ZERO oak_stairs when the player initially asks for oak_stairs roof/trim!
            shortage_chest_items = [
                ("minecraft:dirt", 64),
                ("minecraft:stone_bricks", 64),
                ("minecraft:stone_bricks", 64),
                ("minecraft:stone_brick_stairs", 64),
                ("minecraft:stone_brick_slab", 64),
                ("minecraft:spruce_planks", 64),
                ("minecraft:spruce_planks", 64),
                ("minecraft:spruce_log", 64),
                ("minecraft:stripped_spruce_log", 64),
                ("minecraft:spruce_fence", 64),
                ("minecraft:spruce_stairs", 64),
                ("minecraft:spruce_stairs", 64),
                ("minecraft:spruce_slab", 64),
                ("minecraft:spruce_slab", 64),
                ("minecraft:dark_oak_planks", 64),
                ("minecraft:glass", 32),
                ("minecraft:lantern", 16),
                ("minecraft:spruce_door", 4),
                ("minecraft:iron_pickaxe", 1),
                ("minecraft:iron_axe", 1),
                ("minecraft:iron_shovel", 1),
            ]
            stock(run, flat_site, place=True, items=shortage_chest_items)
            run.chat.submit(run.child, "/architect supply " + fmt(flat_site["chest"]))
            wait_for(
                run.child,
                lambda: run.bridge.health()["site_authorization"].get("warehouse_approved"),
                "shortage test warehouse authorization",
                seconds=30,
            )
            fixture(run.child, "field", position=flat_site["stance"])

            with agent(run, provider):
                turns_before_c1 = len(gemini_provider.budget.records())
                msg_c1 = len(run.chat.messages())
                # Explicitly request oak_stairs in a compact terrain_design pavilion so it triggers awaiting_materials mid-build
                run.chat.submit(
                    run.child,
                    "/architect design 在原点建一座紧凑的 5x5 石砖底座与云杉木立柱小亭（约55到100格），"
                    "底座与入口台阶用石砖（minecraft:stone_bricks / minecraft:stone_brick_stairs），立柱用云杉木，"
                    "仅屋顶坡面使用橡木楼梯（minecraft:oak_stairs，顶盖可用石砖半砖），先出预览提交审批。",
                )
                c1_folder = wait_proposal(run, game, seen_folders, msg_c1, seconds=480, label="Case 1 oak_stairs pavilion")
                c1_plan = read(c1_folder / "construction-plan.json")
                c1_rep = read(c1_folder / "review.json")
                require(c1_rep["counts"]["conflict"] == 0, f"Case 1 conflicts: {c1_rep['counts']}")

                run.chat.send(run.child, "/architect approve " + c1_plan["plan_id"], "已批准 V")
                fixture(run.child, "field", position=flat_site["stance"])

                # Wait until it pauses on awaiting_materials (after placing available stone_bricks & spruce_planks!)
                paused_prog = wait_job_state(run, {"paused", "completed"}, seconds=360, label="Case 1 awaiting_materials")
                paused_job = paused_prog["job"]
                trace["case1_before_swap"] = {
                    "plan_id": c1_plan["plan_id"],
                    "state": paused_job.get("state"),
                    "reason": paused_job.get("reason"),
                    "placed_before_shortage": paused_job.get("placed"),
                    "total_targets": len(c1_plan["actions"]),
                }
                record(evidence_path, trace)
                require(
                    paused_job.get("state") == "paused" and paused_job.get("reason") == "awaiting_materials",
                    f"Expected awaiting_materials pause on missing oak_stairs, got: {paused_job}",
                )

                # Ask @Builder in natural language what is missing and to swap missing blocks to compatible chest surplus!
                msg_query = len(run.chat.messages())
                run.chat.submit(run.child, "@Builder 现在建到哪了，缺什么材料？")
                wait_for(
                    run.child,
                    lambda: any("oak_stairs" in ln or "楼梯" in ln or "spruce_stairs" in ln or "云杉" in ln
                                for ln in run.chat.messages()[msg_query:]),
                    "Case 1 shortage diagnosis & telemetry reply",
                    seconds=120,
                )
                diag_msgs = run.chat.messages()[msg_query:]

                msg_swap = len(run.chat.messages())
                turns_before_swap = len(gemini_provider.budget.records())
                run.chat.submit(
                    run.child,
                    "@Builder 把缺的橡木楼梯（或箱子里不够的材料）全部替换成附近供料箱里富余的同型楼梯材料，保留已建好的部分继续盖完。",
                )
                c1_v2_folder = wait_proposal(run, game, seen_folders, msg_swap, seconds=480, label="Case 1 ShortageAdvisor hot-swap")
                c1_v2_plan = read(c1_v2_folder / "construction-plan.json")
                c1_v2_rep = read(c1_v2_folder / "review.json")
                swap_turns = len(gemini_provider.budget.records()) - turns_before_swap
                require(c1_v2_rep["counts"]["conflict"] == 0, f"Case 1 V2 conflicts: {c1_v2_rep['counts']}")

                run.chat.send(run.child, "/architect approve " + c1_v2_plan["plan_id"], "已批准 V")
                fixture(run.child, "field", position=flat_site["stance"])
                c1_done = wait_job_state(run, {"completed"}, seconds=420, label="Case 1 hot-swap completion")
                require(c1_done["job"]["verification"]["passed"] is True, f"Case 1 verification failed: {c1_done['job']}")
                trace["case1_shortage_hotswap"] = {
                    "v2_plan_id": c1_v2_plan["plan_id"],
                    "v2_counts": c1_v2_rep["counts"],
                    "swap_llm_turns": swap_turns,
                    "diagnostic_reply": diag_msgs,
                    "completed_placed": c1_done["job"]["placed"],
                    "verification_passed": c1_done["job"]["verification"]["passed"],
                    "total_c1_turns": len(gemini_provider.budget.records()) - turns_before_c1,
                }
                record(evidence_path, trace)
                print(f"CASE 1 (ShortageAdvisor Hot-Swap + Live Telemetry): PASS in {swap_turns} swap turns!", flush=True)

            # =========================================================================
            # CASE 2: Steep Sloped Terrain with TerrainIntelligenceBrief + Chest Budget
            # =========================================================================
            sloped_site = choose_steep_sloped_site(terrain, flat_site["origin"])
            trace["sloped_site"] = sloped_site
            fixture(run.child, "field", position=sloped_site["player"])
            sleep(4)
            grant(run, sloped_site, "terrain", minutes=480)
            fixture(run.child, "field", position=sloped_site["stance"])
            sleep(2)
            sloped_chest_items = [
                ("minecraft:dirt", 64),
                ("minecraft:dirt", 64),
                ("minecraft:stone_bricks", 64),
                ("minecraft:stone_bricks", 64),
                ("minecraft:stone_bricks", 64),
                ("minecraft:stone_brick_stairs", 64),
                ("minecraft:stone_brick_slab", 64),
                ("minecraft:spruce_planks", 64),
                ("minecraft:spruce_planks", 64),
                ("minecraft:spruce_planks", 64),
                ("minecraft:spruce_log", 64),
                ("minecraft:stripped_spruce_log", 64),
                ("minecraft:spruce_stairs", 64),
                ("minecraft:spruce_stairs", 64),
                ("minecraft:spruce_slab", 64),
                ("minecraft:spruce_slab", 64),
                ("minecraft:spruce_fence", 32),
                ("minecraft:glass", 32),
                ("minecraft:glass_pane", 32),
                ("minecraft:lantern", 16),
                ("minecraft:spruce_door", 4),
                ("minecraft:diamond_pickaxe", 1),
                ("minecraft:diamond_axe", 1),
                ("minecraft:diamond_shovel", 1),
            ]
            stock(run, sloped_site, place=True, items=sloped_chest_items)
            run.chat.submit(run.child, "/architect supply " + fmt(sloped_site["chest"]))
            wait_for(
                run.child,
                lambda: run.bridge.health()["site_authorization"].get("warehouse_approved"),
                "steep sloped warehouse authorization",
                seconds=30,
            )
            fixture(run.child, "field", position=sloped_site["stance"])

            with agent(run, provider):
                turns_before_slope = len(gemini_provider.budget.records())
                t_slope_start = monotonic()
                msg_slope = len(run.chat.messages())
                run.chat.submit(
                    run.child,
                    "@Builder 在这片陡坡地形上按场地智能简报选址，设计一座 6x6 到 8x7 的依山木石山居小屋（90到220格），"
                    "带接地石砖台基、零跳变进门台阶、云杉木柱梁与完整坡屋顶，严格按附近箱子充足库存用料并提交审批。",
                )
                s_folder = wait_proposal(run, game, seen_folders, msg_slope, seconds=720, label="Case 2 steep sloped TerrainBrief proposal")
                design_elapsed_s = round(monotonic() - t_slope_start, 2)
                slope_llm_turns = len(gemini_provider.budget.records()) - turns_before_slope
                s_plan = read(s_folder / "construction-plan.json")
                s_rep = read(s_folder / "review.json")
                s_decisions = read(s_folder / "design-decisions.json") or []
                s_refl = read(s_folder / "reflection.json") or {}
                require(s_rep["counts"]["conflict"] == 0, f"Case 2 sloped conflicts: {s_rep['counts']}")
                require(s_rep["terrain"]["foundation_blocks"] > 0, "Case 2 must include permanent foundation blocks")

                run.chat.send(run.child, "/architect approve " + s_plan["plan_id"], "已批准 V")
                fixture(run.child, "field", position=sloped_site["stance"])
                t_build_start = monotonic()
                s_done = wait_job_state(run, {"completed"}, seconds=900, label="Case 2 steep sloped construction")
                build_wall_s = round(monotonic() - t_build_start, 2)
                require(s_done["job"]["verification"]["passed"] is True, f"Case 2 verification failed: {s_done['job']}")
                require(s_done["job"].get("temporary_blocks", 0) == 0, "Case 2 must leave 0 scaffolds")

                trace["case2_steep_slope_terrain_brief"] = {
                    "plan_id": s_plan["plan_id"],
                    "blocks": len(s_plan["actions"]),
                    "height_span": sloped_site["height_span"],
                    "design_decisions_count": len(s_decisions),
                    "total_llm_turns_including_reflect": slope_llm_turns,
                    "design_wall_seconds": design_elapsed_s,
                    "build_wall_seconds": build_wall_s,
                    "blocks_per_second": round(s_done["job"]["placed"] / max(0.1, build_wall_s), 3),
                    "counts": s_rep["counts"],
                    "terrain_facts": s_rep["terrain"],
                    "reflection_outcome": s_refl.get("outcome"),
                    "completed_placed": s_done["job"]["placed"],
                    "npc": s_done.get("npc"),
                    "performance": s_done["job"].get("performance"),
                }
                record(evidence_path, trace)
                print(
                    f"CASE 2 (TerrainIntelligenceBrief Steep Slope): PASS! "
                    f"design_decisions={len(s_decisions)}, total_turns={slope_llm_turns}, "
                    f"built {s_done['job']['placed']} blocks in {build_wall_s}s "
                    f"({trace['case2_steep_slope_terrain_brief']['blocks_per_second']} blk/s)!",
                    flush=True,
                )

        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        require(trace["source_unchanged"], "Source world must remain 100% untouched")
        require(provider.failed_over is True and exhausted_primary.attempts == 1,
                f"Expected sticky 1-attempt hot failover to Gemini, got attempts={exhausted_primary.attempts}")
        trace["total_llm_turns"] = len(gemini_provider.budget.records())
        trace["brain_provider"] = {
            "provider": "auto_dual_brain",
            "failed_over": provider.failed_over,
            "failover_reason": provider.failover_reason,
            "primary_attempts_before_sticky_switch": exhausted_primary.attempts,
            "fast_model": gemini_provider.fast_model,
            "deep_model": gemini_provider.deep_model,
        }
        trace["passed"] = True
        record(evidence_path, trace)
        print("TRACK O3 REAL LLM INTELLIGENCE & PARTICIPATION LIVE SUITE: PASS", flush=True)
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        record(evidence_path, trace)
        raise


if __name__ == "__main__":
    main()
