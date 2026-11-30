"""Run the complete repository house through chat, Forge survival, and an Anvil save audit."""

from argparse import ArgumentParser
from collections import Counter
from gzip import decompress as decompress_gzip
from itertools import product
import json
from pathlib import Path
import shutil
import socket
from struct import iter_unpack
from subprocess import TimeoutExpired
import sys
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic, sleep
from zlib import decompress as decompress_zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.construction.client import BridgeClient, BridgeError
from src.core.building import Building, write_json
from tests.builder_upgrade_smoke import projection, world
from tests.companion_smoke import fixture, items, speak
from tests.m1_smoke import require, wait_for
from tests.m5_a_smoke import PlayerChat
from tests.project_library_smoke import plans, start, stop_agent
from tools.m1_client import BRIDGE_JAR, PLAYERS_JAR, ROOT, TEST_ROOT, configure_world, launch_client
from tools.save_nbt import _Reader


NAME = "medieval_house"
CHEST = "quark:spruce_chest"
ORIGIN = [22, -60, 15]
CAMERA = [41, -60, 36]
LOOK_AT = [29, -53, 21]


def record(path, content):
    temporary = path.with_suffix(".tmp")
    write_json(temporary, content)
    temporary.replace(path)


def capture(child, run, output):
    path = run / "screenshots" / "m1-wall-built.png"
    path.unlink(missing_ok=True)
    (run / ".mcaibuilder-capture").touch()

    def ready():
        try:
            data = path.read_bytes()
        except (FileNotFoundError, PermissionError):
            return None
        return data if data.endswith(b"IEND\xaeB`\x82") else None

    output.write_bytes(wait_for(child, ready, "isolated in-game screenshot", seconds=40))


def pack_stock(stock):
    bins = [Counter()]
    slots = 0
    for name, total in sorted(stock.items()):
        for amount in range(0, total, 64):
            if slots >= 16:
                bins.append(Counter())
                slots = 0
            bins[-1][name] += min(64, total - amount)
            slots += 1
    return bins


def spectator(child, chat, run):
    console = run / "console.log"
    offset = console.stat().st_size
    chat.submit(child, "/gamemode spectator")

    def confirmed():
        with console.open("rb") as log:
            log.seek(offset)
            return b"Set own game mode to Spectator Mode" in log.read()

    wait_for(child, confirmed, "isolate the observing player from the builder", seconds=25)


def chat_and_stock(child, run, workspace, bridge, model, trace):
    chat = PlayerChat(run)
    fixture(child, run, "camera", CAMERA, look=LOOK_AT)
    speak(child, chat, "@Builder 把 medieval_house 朝北建在 22 -60 15", "[批准]")
    plan, = plans(run, NAME)
    model_cells = {where: (block.state.block_id, dict(block.state.properties)) for where, block in model.blocks.items()}
    plan_cells = {tuple(action["local"]): (action["id"], action["properties"]) for action in plan["actions"]}
    require(plan["origin"] == ORIGIN and plan["rotation"] == 0 and model_cells == plan_cells
            and len(plan["actions"]) == len(model_cells), "The approved plan must contain the source's exact local block states")
    require(any("共 1478 个方块" in line for line in chat.messages()),
            "Chat must identify this project's complete blueprint")
    record(workspace / "construction-plan.json", plan)
    require(not bridge.status().get("job"), "Review must leave construction unstarted")
    probes = []
    for block_id in ("chipped:stacked_spruce_planks", "quark:red_shingles_stairs", "handcrafted:spruce_chair"):
        pos = world(plan, next(action["local"] for action in plan["actions"] if action["id"] == block_id))
        probe = projection(child, run, pos)
        require(probe["ghost_cells"] == len(model_cells) and probe["projection"]["id"] == block_id
                and not probe["collides"] and probe["block"]["id"] == "minecraft:air",
                f"Expected all ghost cells and a real air block underneath the preview of {block_id}: {probe}")
        probes.append({"world": pos, **probe})
    trace["projection"] = probes
    print("Chat loaded the 1,478 source blocks. The unapproved private ghost shows Chipped, Quark and Handcrafted blocks.", flush=True)
    try:
        capture(child, run, workspace / "ghost-preview.png")
    except TimeoutError as error:
        trace["preview_capture_error"] = str(error)
    review_file = run / "architect-previews" / plan["plan_id"] / "review.json"
    review = wait_for(child, lambda: json.loads(review_file.read_text(encoding="utf-8")) if review_file.is_file() else None,
                      "review and material report", seconds=45)
    counts = review["counts"]
    require(counts["add"] == len(model_cells) and not any(counts.get(k) for k in ("keep", "remove", "replace", "conflict")),
            f"The world must start with an empty building site: {counts}")
    rows = review["supply"]["requirements"]
    require(all(row["unit"] == "items" for row in rows.values()), "Only physical building materials should be required")
    stock = Counter({name: row["required"] for name, row in rows.items()})
    require(stock and not any(row["npc"] or row["warehouse"] for row in rows.values()),
            "The worker must start with no building stock, and no other warehouses may provide it")
    trace["materials"] = dict(stock)
    trace["chests"] = []
    for number, cargo in enumerate(pack_stock(stock)):
        pos = [26 + 4 * number, -60, 30]
        stocked = fixture(child, run, "mod_chest", pos, block_id=CHEST, items=items(cargo))
        require(stocked["block"]["id"] == CHEST and stocked["stock"] == cargo, "Stock each real Quark chest exactly")
        trace["chests"].append({"position": pos, "block": CHEST, "stock": dict(cargo)})
    line = speak(child, chat, "材料齐了", "附近库存够用")
    trace["inventory_chat"] = line
    record(workspace / "acceptance.json", trace)
    print(f"Stocked {sum(stock.values())} placement items of {len(stock)} types in {len(trace['chests'])} Quark chests.", flush=True)
    require(not bridge.status().get("job"), "Supply scouting must leave review unapproved")
    trace["approval_chat"] = speak(child, chat, "建吧", "已批准 V1")
    cleared = projection(child, run, probes[0]["world"])
    require(cleared["ghost_cells"] == 0, "Approval must clear the private ghost")
    print("The public chat approval started the FakePlayer job and cleared the ghost.", flush=True)
    spectator(child, chat, run)
    trace["observer_mode"] = "spectator_after_survival_approval"
    print("The player can observe freely in spectator mode. The NPC still builds in survival.", flush=True)
    return plan


def follow(child, bridge, workspace, minutes):
    deadline = monotonic() + minutes * 60
    last_report = 0.0
    last_progress = -1
    while monotonic() < deadline:
        require(child.poll() is None, "Forge exited before the NPC completed the house")
        try:
            status = bridge.status()
        except (OSError, BridgeError):
            sleep(2)
            continue
        job = status.get("job")
        if job is None:
            sleep(1)
            continue
        record(workspace / "progress.json", status)
        if job["state"] in {"completed", "failed", "cancelled", "paused"}:
            return bridge.progress()
        now = monotonic()
        if now - last_report >= 45 or job["processed"] >= last_progress + 100:
            last_report = now
            last_progress = job["processed"]
            print(f"Build {job['processed']}/{job['total']} steps, {job['placed']} placed, "
                  f"{job['temporary_blocks']} temporary, {job.get('reason', job['state'])}, "
                  f"{job['supply']['trips']} trips, doors open/restore "
                  f"{status['npc'].get('doors_opened', 0)}/{status['npc'].get('doors_restored', 0)}.", flush=True)
        sleep(2)
    raise TimeoutError(f"The full house did not finish within {minutes} minutes.")


class RegionReader(_Reader):
    def value(self, tag, depth):
        if tag == 12:
            return tuple(word for word, in iter_unpack(">q", self.take(self.number(3) * 8)))
        return super().value(tag, depth)


def sections(region, cx, cz):
    path = region / f"r.{cx // 32}.{cz // 32}.mca"
    with path.open("rb") as stream:
        stream.seek(4 * ((cx & 31) + (cz & 31) * 32))
        pointer = stream.read(4)
        sector = int.from_bytes(pointer[:3], "big")
        require(sector > 0, f"No saved chunk {(cx, cz)} in {path.name}")
        stream.seek(sector * 4096)
        length = int.from_bytes(stream.read(4), "big")
        codec, = stream.read(1)
        encoded = stream.read(length - 1)
    decoded = {1: decompress_gzip, 2: decompress_zlib, 3: bytes}[codec](encoded)
    reader = RegionReader(decoded)
    require(reader.number(1) == 10, "Saved chunk must have a compound root")
    reader.string()
    chunk = reader.value(10, 0)
    require((chunk["xPos"], chunk["zPos"]) == (cx, cz), "Saved chunk coordinates must match the region header")
    return {section["Y"]: section["block_states"] for section in chunk["sections"] if "block_states" in section}


def audit_saved_world(run, model, plan, target_states):
    region = run / "saves" / "m1-construction" / "region"
    expected = {tuple(row["world"]): row["expected"] for row in target_states}
    raw = {tuple(world(plan, local)): block.state for local, block in model.blocks.items()}
    require(expected.keys() == raw.keys(), "All original source cells must be represented in the Forge report")
    for pos, state in raw.items():
        require(expected[pos]["id"] == state.block_id
                and dict(state.properties).items() <= expected[pos]["properties"].items(),
                f"The live expected state diverges from the source blueprint at {pos}")
    minimum, maximum = model.bounds()
    low, high = world(plan, minimum), world(plan, maximum)
    cached = {}
    mismatches = []
    cells = []
    air = 0
    for pos in product(*(range(lo, hi + 1) for lo, hi in zip(low, high, strict=True))):
        x, y, z = pos
        chunk = x // 16, z // 16
        if chunk not in cached:
            cached[chunk] = sections(region, *chunk)
        section = cached[chunk].get(y // 16)
        target = expected.get(pos)
        if section is None:
            saved = {"id": "minecraft:air", "properties": {}}
        else:
            palette = section["palette"]
            index = 0
            if len(palette) > 1:
                bits = max(4, (len(palette) - 1).bit_length())
                per_long = 64 // bits
                offset = ((y & 15) * 16 + (z & 15)) * 16 + (x & 15)
                row, lane = divmod(offset, per_long)
                index = (section["data"][row] >> (bits * lane)) & ((1 << bits) - 1)
            cell = palette[index]
            saved = {"id": cell["Name"], "properties": cell.get("Properties", {})}
        if target is None and saved["id"] in {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}:
            air += 1
            continue
        detail = {"world": pos, "expected": target or {"id": "minecraft:air", "properties": {}}, "saved": saved}
        if target is not None:
            cells.append(detail)
        if saved != target:
            mismatches.append(detail)
    return {"source_cells": len(raw), "expected_air_cells": air, "saved_chunks": len(cached),
            "matched_source_cells": sum(row["expected"] == row["saved"] for row in cells),
            "mismatches": mismatches, "saved_source_states": cells}


def stop_client(child, run):
    if child.poll() is None:
        (run / ".mcaibuilder-stop").touch()
        try:
            child.wait(timeout=160)
        except TimeoutExpired:
            child.kill()
            child.wait(timeout=30)
            raise
    return child.returncode


def exercise(options):
    root = TEST_ROOT.resolve(strict=True)
    pack = options.bmc4_pack.resolve(strict=True)
    require(pack.is_relative_to(root) and (pack / ".mcaibuilder-test").is_file(), "Use the marked full BMC4 mirror in mc-test")
    count = sum(jar.name not in {BRIDGE_JAR.name, PLAYERS_JAR.name} for jar in (pack / "mods").glob("*.jar"))
    require(count == 387, f"Expected the full 387-JAR BMC4 mirror, got {count}")
    options.source_instance = options.source_instance.resolve(strict=True)
    workspace = Path(mkdtemp(prefix="medieval-house-full-bmc4-", dir=root / "runs"))
    print(f"Workspace {workspace} with the full {count}-JAR BMC4 pack.", flush=True)
    source = ROOT / "projects" / NAME / "building.json"
    model = Building.read(source)
    require(len(model.blocks) == 1478, "Expected the unchanged repository house")
    archive = workspace / "projects" / NAME / "building.json"
    archive.parent.mkdir(parents=True)
    shutil.copyfile(source, archive)
    shutil.copyfile(Path(__file__), workspace / "run-script.py")
    trace = {"passed": False, "project": NAME, "source_block_count": len(model.blocks),
             "pack_jars": count, "steps": "ChatScreen -> GhostPreview -> Quark -> FakePlayer -> Forge + Anvil"}
    with TemporaryDirectory(prefix="client-", dir=workspace) as directory:
        run = Path(directory)
        config = configure_world(run, options.port, architect=True, survival=True)
        site = json.loads(config.read_text(encoding="utf-8"))
        site["area"] = {"min": [0, -64, 0], "max": [63, -32, 63]}
        site["npc_spawn"] = [30, -60, 33]
        write_json(config, site)
        child = None
        agent = None
        try:
            child = launch_client(options.java_home, options.source_instance, run, options.port, smoke=True,
                                  m4_smoke=True, m5_smoke=True, bmc4=True, pack_source=pack,
                                  project_root=workspace, copy_pack_defaults=True, hide_console=True)
            bridge = BridgeClient(config, timeout=8)
            wait_for(child, bridge.status, "full BMC4 integrated Forge server", seconds=660)
            print("Integrated Forge server ready.", flush=True)
            agent = start(run, workspace, options, workspace / "absent-blender.exe", "architect")
            plan = chat_and_stock(child, run, workspace, bridge, model, trace)
            finished = follow(child, bridge, workspace, options.minutes)
            record(workspace / "forge-finished.json", finished)
            job = finished["job"]
            require(job["source_project"] == NAME and job["state"] == "completed",
                    f"House job stopped {job['state']} at {job['processed']}/{job['total']}: {job.get('reason')}")
            verification = job["verification"]
            require(verification["passed"] and verification["matched"] == len(model.blocks)
                    and len(verification["target_states"]) == len(model.blocks) and job["temporary_blocks"] == 0,
                    "Forge must compare every source state and clean all scaffolding")
            record(workspace / "forge-verification.json", verification)
            chests = {tuple(row["position"]): row for row in trace["chests"]}
            moved = Counter()
            for transfer in job["supply"]["transfers"]:
                pos = tuple(transfer["warehouse_position"])
                require(pos in chests and transfer["reach"] <= 4.5, "Only NPC transfers within reach of the Quark chests count")
                moved.update(transfer["items"])
            require(moved == trace["materials"], f"NPC fetched different placement materials: {moved}")
            for pos in chests:
                remain = fixture(child, run, "read", list(pos))
                require(remain["block"]["id"] == CHEST and not remain.get("stock"), "Each Quark chest must match its trip receipts")
            trace.update({"forge_matched": verification["matched"], "npc_transfers": len(job["supply"]["transfers"]),
                          "npc_items_moved": dict(moved), "temporary_blocks_remaining": job["temporary_blocks"]})
            trace["door_activity"] = {name: finished["npc"].get(name, 0)
                                      for name in ("doors_opened", "doors_restored")}
            if options.expect_door_activity:
                require(trace["door_activity"]["doors_opened"] > 0
                        and trace["door_activity"]["doors_restored"] > 0,
                        f"The NPC must open and restore doors during this build: {trace['door_activity']}")
            print(f"Forge matched {verification['matched']} full states after {trace['npc_transfers']} Quark transfers.", flush=True)
            try:
                fixture(child, run, "camera", CAMERA, look=LOOK_AT)
                capture(child, run, workspace / "completed-house.png")
            except TimeoutError as error:
                trace["completed_capture_error"] = str(error)
            stop_agent(agent)
            agent = None
            require(stop_client(child, run) == 0, "The isolated client did not save and exit cleanly")
            saved = audit_saved_world(run, model, plan, verification["target_states"])
            record(workspace / "saved-world-verification.json", saved)
            trace.update({"passed": not saved["mismatches"] and saved["matched_source_cells"] == len(model.blocks),
                          "saved_matched": saved["matched_source_cells"], "air_matches": saved["expected_air_cells"]})
            require(trace["passed"], f"Saved world has {len(saved['mismatches'])} differences")
            print(f"Saved region files match {saved['matched_source_cells']} block states and "
                  f"{saved['expected_air_cells']} intended air cells.", flush=True)
        except Exception as error:
            trace["error"] = f"{type(error).__name__}: {error}"
            raise
        finally:
            stop_agent(agent)
            if child is not None:
                trace["client_exit"] = stop_client(child, run)
            for relative, name in (("logs/latest.log", "game.log"), ("console.log", "console.log"),
                                   ("architect-chat.jsonl", "chat.jsonl"), ("public-chat.jsonl", "builder-chat.jsonl")):
                file = run / relative
                if file.is_file():
                    shutil.copyfile(file, workspace / name)
            record(workspace / "acceptance.json", trace)
    print("Closed and removed the temporary client and world under mc-test.", flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--source-instance", type=Path, required=True)
    parser.add_argument("--bmc4-pack", type=Path, required=True)
    parser.add_argument("--minutes", type=int, default=50)
    parser.add_argument("--expect-door-activity", action="store_true")
    args = parser.parse_args()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        args.port = listener.getsockname()[1]
    exercise(args)


if __name__ == "__main__":
    main()
