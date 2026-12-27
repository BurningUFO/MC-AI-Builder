"""Stage R4.2: Real Codex LLM end-to-end live verification (flatland + sloped terrain).

Exercises real CodexProvider (gpt-6.2-sol) + SpatialLinter + Blender + Forge + Fake Players 3.0.0
in an isolated BMC4 world copy:
1. Flatland natural-language @Builder window-wall design -> SpatialLinter -> Blender preview ->
   approval -> survival chest fetch & construction completion -> natural-language @Builder surgical
   glass swap revision -> approval -> revision completion & world verification;
2. Sloped-terrain natural-language @Builder pavilion/cabin design on a 3-4m natural hillside ->
   WorldDigest (elevation + 16m authorized chest stock) -> SpatialLinter -> multi-angle Blender
   preview & real LLM visual reflection -> approval -> survival clearance & construction completion.
"""

from math import dist
from pathlib import Path
from time import monotonic, sleep
import json
import sys

import live_paths  # noqa: F401
from m10_live import read, record
from src.architect.codex_provider import CodexProvider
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

PORT = 18932

FLAT_SITE = {
    "origin": [255, 82, 33],
    "area": {"min": [244, 76, 21], "max": [266, 94, 39]},
    "spawn": [254, 81, 25],
    "player": [255, 82, 36],
    "chest": [252, 82, 23],
    "stance": [252, 82, 24],
    "direction": "north",
}

SLOPED_SITE = {
    "origin": [256, 79, 43],
    "area": {"min": [246, 73, 39], "max": [266, 96, 52]},
    "spawn": [256, 81, 40],
    "player": [256, 81, 40],
    "chest": [250, 77, 42],
    "stance": [250, 77, 43],
    "direction": "north",
}

FLAT_DESIGN_PROMPT = (
    "@Builder 请在已批准的原点设计一面 6 格宽 3 格高的中世纪窗墙，"
    "用深色橡木、石砖和透明玻璃，不加门廊台阶。"
)
FLAT_EDIT_PROMPT = "@Builder 把这面窗墙的透明玻璃换成蓝色染色玻璃，保留其他已经建好的部分不变。"

SLOPED_DESIGN_PROMPT = (
    "@Builder 在这片有高差的自然坡地上设计一座紧凑的约 5x5 单层木石小亭或小屋（总块数控制在 60 到 160 格左右），"
    "要有贴合坡地的石砖或圆石永久基础、连接自然地面的真实石砖或云杉木楼梯、云杉木结构与完整屋顶，"
    "只选用附近获准供料箱里充足的材料；先做 Blender 预览自检再提交给我审批。"
)

FLAT_STOCK = [
    ("minecraft:dirt", 64),
    ("minecraft:dark_oak_planks", 64),
    ("minecraft:spruce_planks", 64),
    ("minecraft:stone_bricks", 64),
    ("minecraft:stone_brick_slab", 64),
    ("minecraft:stone_brick_stairs", 32),
    ("minecraft:spruce_stairs", 32),
    ("minecraft:glass", 32),
    ("minecraft:blue_stained_glass", 32),
    ("minecraft:oak_stairs", 16),
    ("minecraft:iron_pickaxe", 1),
    ("minecraft:iron_axe", 1),
    ("minecraft:iron_shovel", 1),
]

SLOPED_STOCK = [
    ("minecraft:dirt", 64),
    ("minecraft:cobblestone", 64),
    ("minecraft:cobblestone", 64),
    ("minecraft:stone_bricks", 64),
    ("minecraft:stone_bricks", 64),
    ("minecraft:stone_brick_stairs", 64),
    ("minecraft:stone_brick_slab", 64),
    ("minecraft:spruce_planks", 64),
    ("minecraft:spruce_planks", 64),
    ("minecraft:stripped_spruce_log", 64),
    ("minecraft:spruce_stairs", 64),
    ("minecraft:spruce_slab", 64),
    ("minecraft:spruce_fence", 32),
    ("minecraft:glass", 32),
    ("minecraft:lantern", 16),
    ("minecraft:spruce_door", 4),
    ("minecraft:diamond_pickaxe", 1),
    ("minecraft:diamond_axe", 1),
    ("minecraft:diamond_shovel", 1),
]


class LlmGame(CopyGame):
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


def choose_sloped_site(terrain, avoid_origin):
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
        if not (2 <= spread <= 7):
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
        score = abs(spread - 3)
        if best is None or score < best[0]:
            best = (score, cand)
    require(best is not None, "Expected a walkable sloped terrain plot with clear chest stance")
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


def wait_job_done(run, seconds=600, label="LLM job"):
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
        if job.get("state") == "completed":
            return prog
        if job.get("state") in {"failed", "paused"} and job.get("reason") not in {None, "visual_checkpoint"}:
            raise AssertionError(f"{label} stopped with {job.get('state')} ({job.get('reason')}): {job}")
        sleep(2.0)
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
            tag="v1-r4-llm",
            purpose="V1 Stage R4.2 real Codex LLM flatland and sloped terrain live verification",
        )
    activate_run(
        game,
        purpose="V1 Stage R4.2 real Codex LLM flatland and sloped terrain live verification",
        scripts=["tests/live/v1_r4_llm_live.py"],
    )
    marker = synthetic_copy(game)
    source_world = Path(marker["source_world"])
    baseline = file_manifest(source_world, world=True)
    evidence_path = game / "v1-r4-llm-evidence.json"
    trace = read(evidence_path) or {"passed": False, "game": str(game)}
    trace["passed"] = False
    trace.pop("error", None)

    provider = CodexProvider(
        timeout=110,
        max_turns=50,
        max_tokens=1_500_000,
        budget_log=game / "v1-r4-llm-codex.sqlite3",
    )

    try:
        (game / ".mcaibuilder-stop").unlink(missing_ok=True)
        (game / ".mcaibuilder-test-confirm-fix").write_text("1\n", encoding="utf-8")
        with LlmGame(game, PORT) as run:
            print(f"Booted isolated BMC4 copy for Stage R4.2 at {game}", flush=True)
            terrain, player_pos = run.terrain()
            freeze_mob_edits(run)
            run.chat.submit(run.child, "/gamerule randomTickSpeed 0")

            # --- PART A: Real Codex LLM Flatland @Builder Design + Surgical Revision ---
            existing_job = run.bridge.status().get("job") or {}
            already_part_a_done = (
                bool(trace.get("flat_site"))
                and bool(trace.get("flatland_v1", {}).get("completed_placed"))
                and bool(trace.get("flatland_v2", {}).get("completed_placed"))
            )
            already_v1_done = (
                not already_part_a_done
                and bool(trace.get("flat_site"))
                and bool(trace.get("flatland_v1", {}).get("completed_placed"))
                and existing_job.get("state") == "completed"
                and existing_job.get("job_id") == trace["flatland_v1"]["plan_id"]
            )
            if already_part_a_done:
                flat_site = trace["flat_site"]
                print(f"Part A already completed in {game}; proceeding directly to Part B sloped terrain...", flush=True)
            elif already_v1_done:
                flat_site = trace["flat_site"]
                fixture(run.child, "field", position=flat_site["stance"])
                sleep(2)
                print(f"Resuming Stage R4.2 after completed flatland_v1 ({flat_site['origin']})...", flush=True)
            else:
                flat_site = choose_site(terrain, player_pos)
                flat_site["player"] = flat_site["origin"]
                flat_site["direction"] = "north"
                trace["flat_site"] = flat_site
                fixture(run.child, "field", position=flat_site["stance"])
                sleep(3)
                fixture(run.child, "field", position=flat_site["player"])
                sleep(2)
                grant(run, flat_site, "terrain", minutes=480)
                fixture(run.child, "field", position=flat_site["stance"])
                sleep(2)
                stock(run, flat_site, place=True, items=FLAT_STOCK)
                run.chat.submit(run.child, "/architect supply " + fmt(flat_site["chest"]))
                wait_for(
                    run.child,
                    lambda: run.bridge.health()["site_authorization"].get("warehouse_approved"),
                    "flatland warehouse authorization",
                    seconds=30,
                )
                fixture(run.child, "field", position=flat_site["stance"])

            seen_folders: set[str] = (
                {p.name for p in (game / "architect-previews").iterdir() if p.is_dir()}
                if (game / "architect-previews").is_dir()
                else set()
            )

            if not already_part_a_done:
                with agent(run, provider):
                    if not already_v1_done:
                        print("Submitting Part A flatland @Builder design to real Codex LLM...", flush=True)
                        msg_start = len(run.chat.messages())
                        run.chat.submit(run.child, FLAT_DESIGN_PROMPT)
                        f1_folder = wait_proposal(run, game, seen_folders, msg_start, seconds=420, label="flatland V1 proposal")
                        f1_plan = read(f1_folder / "construction-plan.json")
                        rep1 = read(f1_folder / "review.json")
                        require(rep1["counts"]["conflict"] == 0 and (rep1["counts"]["add"] + rep1["counts"]["replace"]) >= 10,
                                f"Unexpected flatland V1 counts: {rep1['counts']}")
                        trace["flatland_v1"] = {
                            "plan_id": f1_plan["plan_id"],
                            "blocks": len(f1_plan["actions"]),
                            "counts": rep1["counts"],
                        }
                        record(evidence_path, trace)

                        run.chat.send(run.child, "/architect approve " + f1_plan["plan_id"], "已批准 V")
                        fixture(run.child, "field", position=flat_site["stance"])
                        flat_v1_done = wait_job_done(run, seconds=420, label="flatland_v1")
                        require(flat_v1_done["job"]["verification"]["passed"], "Flatland V1 world verification passed")
                        trace["flatland_v1"]["completed_placed"] = flat_v1_done["job"]["placed"]
                        record(evidence_path, trace)

                    fixture(run.child, "field", position=flat_site["stance"])
                    sleep(1)
                    print("Submitting Part A flatland @Builder surgical revision to real Codex LLM...", flush=True)
                    msg_start2 = len(run.chat.messages())
                    run.chat.submit(run.child, FLAT_EDIT_PROMPT)
                    f2_folder = wait_proposal(run, game, seen_folders, msg_start2, seconds=420, label="flatland V2 surgical revision")
                    f2_plan = read(f2_folder / "construction-plan.json")
                    rep2 = read(f2_folder / "review.json")
                    require(
                        rep2["counts"]["conflict"] == 0
                        and rep2["counts"]["replace"] >= 1
                        and rep2["counts"]["keep"] >= 8,
                        f"Unexpected flatland V2 surgical counts: {rep2['counts']}",
                    )
                    trace["flatland_v2"] = {
                        "plan_id": f2_plan["plan_id"],
                        "blocks": len(f2_plan["actions"]),
                        "counts": rep2["counts"],
                    }
                    record(evidence_path, trace)

                    run.chat.send(run.child, "/architect approve " + f2_plan["plan_id"], "已批准 V")
                    fixture(run.child, "field", position=flat_site["stance"])
                    flat_v2_done = wait_job_done(run, seconds=360, label="flatland_v2")
                    require(flat_v2_done["job"]["verification"]["passed"], "Flatland V2 world verification passed")
                    trace["flatland_v2"]["completed_placed"] = flat_v2_done["job"]["placed"]
                    record(evidence_path, trace)
                    print("Part A (Real LLM Flatland + Surgical Revision): PASS", flush=True)

            # --- PART B: Real Codex LLM Sloped-Terrain @Builder Design & Construction ---
            sloped_site = trace.get("sloped_site") or choose_sloped_site(terrain, flat_site["origin"])
            trace["sloped_site"] = sloped_site
            active_auth = run.bridge.health()["site_authorization"]
            if not (active_auth.get("approved") and active_auth.get("area") == sloped_site["area"]):
                fixture(run.child, "field", position=sloped_site["player"])
                sleep(5)
                grant(run, sloped_site, "terrain", minutes=480)
                fixture(run.child, "field", position=sloped_site["stance"])
                sleep(2)
                stock(run, sloped_site, place=True, items=SLOPED_STOCK)
                run.chat.submit(run.child, "/architect supply " + fmt(sloped_site["chest"]))
                wait_for(
                    run.child,
                    lambda: run.bridge.health()["site_authorization"].get("warehouse_approved"),
                    "sloped warehouse authorization",
                    seconds=30,
                )
            fixture(run.child, "field", position=sloped_site["stance"])

            with agent(run, provider):
                msg_start3 = len(run.chat.messages())
                print("Submitting Part B sloped-terrain @Builder design to real Codex LLM...", flush=True)
                run.chat.submit(run.child, SLOPED_DESIGN_PROMPT)
                t_folder = wait_proposal(run, game, seen_folders, msg_start3, seconds=900, label="sloped-terrain V1 proposal")
                t_plan = read(t_folder / "construction-plan.json")
                t_report = read(t_folder / "review.json")
                t_reflection = read(t_folder / "reflection.json")
                require(t_report["counts"]["conflict"] == 0, f"Sloped terrain had conflicts: {t_report['counts']}")
                require(t_report["terrain"]["foundation_blocks"] > 0, "Sloped build must include permanent foundation")
                trace["sloped_terrain"] = {
                    "plan_id": t_plan["plan_id"],
                    "blocks": len(t_plan["actions"]),
                    "counts": t_report["counts"],
                    "terrain_facts": t_report["terrain"],
                    "reflection": t_reflection,
                }
                record(evidence_path, trace)
                print(f"Sloped design ready: {len(t_plan['actions'])} blocks, approving...", flush=True)

                run.chat.send(run.child, "/architect approve " + t_plan["plan_id"], "已批准 V")
                fixture(run.child, "field", position=sloped_site["stance"])
                sloped_done = wait_job_done(run, seconds=900, label="sloped_terrain_v1")
                require(sloped_done["job"]["verification"]["passed"], "Sloped terrain world verification passed")
                require(sloped_done["job"].get("temporary_blocks", 0) == 0, "0 scaffolds left on sloped site")
                trace["sloped_terrain"]["completed_placed"] = sloped_done["job"]["placed"]
                trace["sloped_terrain"]["npc"] = sloped_done["npc"]
                record(evidence_path, trace)
                print("Part B (Real LLM Sloped-Terrain): PASS", flush=True)

        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        require(trace["source_unchanged"], "Source world must remain 100% untouched")
        trace["codex_turns"] = len(provider.budget.records())
        trace["passed"] = True
        record(evidence_path, trace)
        print("STAGE R4.2 REAL LLM LIVE VERIFICATION: PASS", flush=True)
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        trace["source_unchanged"] = file_manifest(source_world, world=True) == baseline
        record(evidence_path, trace)
        raise


if __name__ == "__main__":
    main()
