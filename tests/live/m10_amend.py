"""Review an in-place material compatibility correction and continue the saved work."""
from pathlib import Path
import sys

from live_paths import M10_WORLD
from m10_live import (ROOT, PORT, Run, agent, audit_disk, follow, read, record, require, review, stock, synthetic_copy)
from src.architect.codex_provider import CodexProvider
from src.core.building import Building
from tests.m5_b_smoke import fixture
from tools.world_copy import file_manifest


REQUEST = ("/architect design 只修正原来获准建筑里的8块 Handcrafted 云杉餐桌。相邻餐桌会在 BMC4 "
           "原生放置后联动改变形状，无法按原蓝图的 single 状态验收。请把这8格原地换成云杉木半砖上半块，"
           "保留桌面轮廓、椅子、窗户、其他目标坐标、入口、地基及原开挖范围。先用 Blender 复核，再让我批准继续。")


def main():
    game = Path(read(M10_WORLD)["game"])
    source = Path(synthetic_copy(game)["source_world"])
    safe = file_manifest(source, world=True)
    evidence = game / "m10-acceptance.json"
    trace = read(evidence)
    trace.pop("error", None)
    (game / ".m10-save").unlink(missing_ok=True)
    (game / ".mcaibuilder-stop").unlink(missing_ok=True)
    provider = CodexProvider(timeout=117, max_turns=100, max_tokens=3_000_000, budget_log=game / "m10-codex.sqlite3")
    attach = int(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--attach" else None
    print(f"Reopening {game} to amend materials on the same placement", flush=True)
    try:
        with Run(game, PORT, attach) as run:
            with agent(run, provider):
                active = run.bridge.progress()
                base = active["job"]
                require(base["job_id"] == trace["job_id"] and base["preparation"]["cleared"] == 30,
                        "The existing active checkpoint preserved all initial terrain clearance")
                old_folder = Path((trace["pre_amendment"] if attach else trace["final"])["folder"])
                previous = read(old_folder / "construction-plan.json")
                if attach is None:
                    trace["pre_amendment"] = trace["final"]
                    record(game / "m10-v3-checkpoint.json", active)
                    folder, plan, report, proof = review(run, REQUEST, old_id=base["job_id"], prior_job=base["job_id"])
                else:
                    proof = trace["final"]
                    folder = Path(proof["folder"])
                    plan, report = (read(folder / item) for item in ("construction-plan.json", "review.json"))
                before, after = (Building.read(p / "building.json").blocks for p in (old_folder, folder))
                changed = [p for p in before.keys() | after.keys() if before.get(p) != after.get(p)]
                require(len(changed) == 8 and all(before[p].state.block_id == "handcrafted:spruce_table"
                                                  and after[p].state.block_id == "minecraft:spruce_slab"
                                                  and dict(after[p].state.properties)["type"] == "top" for p in changed),
                        "Only the eight BMC4 tables were replaced by native spruce slabs")
                require(all(previous[k] == plan[k] for k in ("terrain", "origin", "rotation", "building_id"))
                        and report["counts"]["keep"] >= base["placed"],
                        "The candidate keeps the already placed blocks, scope and NPC checkpoint")
                trace["final"] = {**proof, "folder": str(folder), "plan_id": plan["plan_id"]}
                trace["amendment_cells"] = sorted(changed)
                record(evidence, trace)
                fixture(run.child, "field", position=[256, 81, 25])
                stock(run, {"chest": [256, 81, 24], "stance": [256, 81, 25]}, place=False,
                      items=[("minecraft:spruce_slab", 8)])
                trace["approval"] = run.chat.send(run.child, "/architect approve " + plan["plan_id"], "已批准 V")
                trace["job_id"] = plan["plan_id"]
                after_approval = run.bridge.status()["job"]
                require(after_approval["checkpoint_npc"] == base["checkpoint_npc"]
                        and after_approval["previous_job_id"] == base["job_id"],
                        "The material amendment keeps the same actual NPC and approved predecessor")
                trace["amended_checkpoint"] = {"already_built": report["counts"]["keep"],
                                               "preserved_clearance": after_approval["preparation"],
                                               "same_npc": True}
                record(evidence, trace)
                print(f"Approved V{plan['building_version']} of the same house, retained {report['counts']['keep']} placements", flush=True)
                run.chat.submit(run.child, "/gamemode spectator")
                final = follow(run, plan["plan_id"], trace, provider)
                trace["completed"] = final["job"]["state"] == "completed"
        trace["source_unchanged"] = safe == file_manifest(source, world=True)
        trace["disk_audit"] = audit_disk(game, trace)
        if trace.get("completed"):
            with Run(game, PORT) as run:
                reopened = run.bridge.progress()
                record(game / "m10-reopened.json", reopened)
                trace["passed"] = (trace["source_unchanged"] and trace["disk_audit"]["mismatch_count"] == 0
                                   and reopened["job"]["job_id"] == trace["job_id"]
                                   and reopened["job"]["state"] == "completed"
                                   and reopened["job"]["verification"]["passed"])
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        raise
    finally:
        record(evidence, trace)


if __name__ == "__main__":
    main()
