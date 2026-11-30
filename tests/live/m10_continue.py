"""Continue the live M10 candidate after checking its actual entrance footing."""
from collections import Counter
from itertools import product
from math import dist
from pathlib import Path
import sys
from time import sleep

from live_paths import M10_WORLD
from m10_live import (ROOT, PORT, Run, agent, audit_disk, capture, follow, pack_stock, read, record,
                      require, review, stock, synthetic_copy, world)
from src.architect.codex_provider import CodexProvider
from src.core.building import Building
from tests.m5_b_smoke import fixture, fmt
from tools.world_copy import file_manifest


ENTRY = ("@Builder 保留刚换好的六片浅蓝玻璃和整栋房子。请用 Forge 复核北面入口。"
         "旧的外部落脚点（局部14,-2,-3）下面是空的，左侧（局部13,-3,-3）有连续自然地面。"
         "请修正外部站位，保证能走上入口台阶。必要时仅补接地台阶；开挖空气无效。"
         "保持窗口、门、两层楼梯、建筑原点和其余结构原样。")


def get_case(folder):
    plan = read(folder / "construction-plan.json")
    proof = {"folder": str(folder), "reflection": read(folder / "reflection.json"),
             "plan_id": plan["plan_id"], "model_sha256": plan["model_sha256"]}
    return plan, proof


def fill_warehouse(run, site, plan, report):
    bill = {key: row["required"] for key, row in report["supply"]["requirements"].items()
            if row["required"] and row["unit"] != "durability"}
    cargo = Counter(bill)
    cargo.update({"minecraft:dirt": 576, "minecraft:crafting_table": 1})
    bins = pack_stock(cargo)
    protected = {tuple(world(plan, row)) for row in plan["terrain"]["excavation"]}
    protected.update(tuple(row["world"]) for row in report["changes"])
    protected.update(tuple(world(plan, row)) for row in plan["terrain"]["landings"])
    protected.add(tuple(site["spawn"]))
    source = [256, 81, 24]
    facts = fixture(run.child, "survey")["terrain"]
    terrain = tuple(tuple(r["p"]) for r in facts if r["anchor"] and r["stand"] and r["clear"])
    available = set(terrain)
    site_box = site["area"]
    slots = [(source, [256, 81, 25])]
    for chest in sorted(terrain, key=lambda pos: dist(pos, source)):
        if len(slots) >= len(bins):
            break
        if not all(a + 1 <= v <= b - 1 for a, b, v in zip(site_box["min"], site_box["max"], chest)):
            continue
        if dist(chest, source) > 11 or any(dist(chest, pos) <= 2.5 for pos in protected):
            continue
        if any(dist(chest, owned) < 3 or dist(chest, stance) < 1.5 for owned, stance in slots):
            continue
        x, y, z = chest
        for px, pz in ((0, 1), (-1, 0), (1, 0), (0, -1)):
            stance = (x + px, y, z + pz)
            if stance in available and all(stance != tuple(own) for own, _ in slots) and stance not in protected:
                slots.append((chest, stance))
                break
    require(len(slots) == len(bins), f"Expected {len(bins)} safe containers near the site entrance")
    receipts = []
    for index, ((chest, stance), batch) in enumerate(zip(slots, bins, strict=True)):
        if index:
            # This places only the test player's empty supply container, never a construction target.
            run.chat.submit(run.child, "/setblock " + fmt(chest) + " minecraft:chest keep")
        items = [(item, min(64, count - i)) for item, count in batch.items() for i in range(0, count, 64)]
        if not index:
            items.extend((tool, 1) for tool in ("minecraft:diamond_pickaxe", "minecraft:diamond_shovel", "minecraft:diamond_axe"))
        receipt = stock(run, {"chest": chest, "stance": stance}, place=False, items=items)
        receipts.append({"chest": chest, "receipt": receipt})
        print(f"Stocked native test container {index + 1}/{len(bins)} at {list(chest)}", flush=True)
    run.chat.send(run.child, "/architect supply " + fmt(source), "附近库存够用")
    return receipts


def main():
    game = Path(read(M10_WORLD)["game"])
    marker = synthetic_copy(game)
    source = Path(marker["source_world"])
    source_before = file_manifest(source, world=True)
    trace_file = game / "m10-acceptance.json"
    trace = read(trace_file)
    trace.pop("error", None)
    root = game / "architect-previews"
    p1 = root / "3afdfc98-d9a5-5d21-98e6-57e90df9e5c8"
    p2 = root / "89798b55-7d2a-5853-abf0-d79e57b6d62d"
    plan1, trace["initial"] = get_case(p1)
    plan2, trace["player_edit"] = get_case(p2)
    old, new = (Building.read(folder / "building.json").blocks for folder in (p1, p2))
    glass = [cell for cell in old.keys() | new.keys() if old.get(cell) != new.get(cell)]
    require(len(glass) == 6 and all(new[cell].state.block_id == "minecraft:light_blue_stained_glass" for cell in glass)
            and all(plan1[field] == plan2[field] for field in ("origin", "rotation", "terrain")),
            "The real player revision changed precisely six upper front window blocks")
    trace["player_edit_cells"] = sorted(glass)
    provider = CodexProvider(timeout=117, max_turns=100, max_tokens=3_000_000, budget_log=game / "m10-codex.sqlite3")
    record(trace_file, trace)
    try:
        with Run(game, PORT, int(sys.argv[1])) as run:
            with agent(run, provider):
                before = run.bridge.status()
                require(not before.get("job"), "The entrance correction precedes any construction")
                if "--stocked" in sys.argv:
                    final_folder = Path(trace["final"]["folder"])
                    plan, report = (read(final_folder / name) for name in ("construction-plan.json", "review.json"))
                    require(before["site_authorization"].get("warehouse_approved"), "The saved player already shared the native chests")
                else:
                    final_folder, plan, report, trace["final"] = review(run, ENTRY, old_id=plan2["plan_id"])
                    trace["final"]["folder"] = str(final_folder)
                access = report["terrain"]["landings"][0]["local"]
                print(f"Checked entrance landing {access}", flush=True)
                require(access != [14, -2, -3], "The invalid earlier standing cell must change")
                require(report["terrain"]["landings"][0]["initially_standable"]
                        or any(row["local"] == [access[0], access[1] - 1, access[2]]
                               and row["desired"]["id"] not in {"minecraft:air", "minecraft:cave_air"}
                               for row in report["changes"]),
                        "The landing stands on the observed natural ground or its approved permanent support")
                record(trace_file, trace)
                if "--stocked" not in sys.argv:
                    trace["warehouse"] = fill_warehouse(run, trace["site"], plan, report)
                record(trace_file, trace)
                trace["approval"] = run.chat.send(run.child, "/architect approve " + plan["plan_id"], "已批准 V")
                trace["job_id"] = plan["plan_id"]
                record(trace_file, trace)
                print(f"Approved V{plan['building_version']} with {len(plan['actions'])} permanent targets", flush=True)
                run.chat.submit(run.child, "/gamemode spectator")
                status = follow(run, plan["plan_id"], trace, provider)
                trace["completed"] = status["job"]["state"] == "completed"
        trace["source_unchanged"] = source_before == file_manifest(source, world=True)
        trace["disk_audit"] = audit_disk(game, trace)
    except Exception as err:
        trace["error"] = f"{type(err).__name__}: {err}"
        raise
    finally:
        record(trace_file, trace)


if __name__ == "__main__":
    main()
