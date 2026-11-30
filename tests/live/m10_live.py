"""Drive one signed BMC4 terrain acceptance through the normal player commands."""

from collections import Counter
import ctypes
from ctypes import wintypes
from functools import lru_cache
from itertools import product
from math import dist
from pathlib import Path
import re
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import M10_WORLD  # noqa: E402

from medieval_house_acceptance import pack_stock, sections
from night_builder_live import read, record, require, sdk_check
from src.architect.codex_provider import CodexProvider
from src.architect.runtime import Runtime, SessionStore
from src.architect.terrain_design import digest, json_hash
from src.assets.projects import ProjectLibrary
from src.architect.runtime import ArchitectClient
from src.construction.client import BridgeClient
from src.core.building import Building
from tests.builder_upgrade_smoke import projection, world
from tests.m1_smoke import wait_for
from tests.m5_b_smoke import fixture, fmt
from tests.m5_a_smoke import PlayerChat
from tests.m6_c_smoke import CopyGame, ROOT, synthetic_copy
from tests.m6_d_smoke import agent
from tests.m7_a_smoke import freeze_mob_edits
from tests.m7_q_smoke import grant, stock
from tools.save_nbt import read_nbt
from tools.mcai_launcher import SETUP, find_setup, read_object
from tools.world_copy import WORLD, file_manifest


DESIGN = ("/architect design 在这片自然坡地建一栋原创精致的中世纪双层木石住宅，主体至少1478格有意义方块。"
          "要完整的空心人字顶、深木框架、石基础、真实门窗、可走的两层楼梯和室内装饰。"
          "实际占地保留明显约2到5格高差，尽量保留树木和自然坡面。"
          "请根据实际勘察决定原点、朝向及柱础或局部整地，做好入口与自然地面的通行。"
          "用透明或茶色玻璃，优先易施工材料；完成Blender自检再交给我批准。")
EDIT = ("@Builder 请把二楼正面靠近入口轴线的窗玻璃改成浅蓝色。只改这组窗的玻璃，"
        "保留屋顶、门、窗框、其他窗、两层楼梯、原点、朝向和全部地基。")
PORT = 18910


def capture(child, game, output):
    win = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    win.IsWindowVisible.argtypes = (wintypes.HWND,)
    win.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    win.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    windows = []

    @callback_type
    def find(handle, _):
        owner = wintypes.DWORD()
        name = ctypes.create_unicode_buffer(24)
        win.GetWindowThreadProcessId(handle, ctypes.byref(owner))
        if owner.value == child.pid and win.IsWindowVisible(handle):
            win.GetClassNameW(handle, name, len(name))
            if name.value == "GLFW30":
                windows.append(handle)
        return True

    win.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    win.EnumWindows(find, 0)
    require(len(windows) == 1, "Expected the unique isolated Minecraft window")
    images = game / "screenshots"
    before = set(images.glob("*.png"))
    key = 0x71
    win.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    scan = 1 | (win.MapVirtualKeyW(key, 0) << 16)
    require(win.PostMessageW(windows[0], 0x0100, key, scan), "Minecraft accepted the F2 screenshot key")
    sleep(.2)
    require(win.PostMessageW(windows[0], 0x0101, key, scan | 0xC0000000), "Minecraft accepted the F2 release")

    def ready():
        for path in set(images.glob("*.png")) - before:
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if data.endswith(b"IEND\xaeB`\x82"):
                return data

    output.write_bytes(wait_for(child, ready, "real BMC4 F2 screenshot", seconds=16))


class ExistingClient:
    def __init__(self, pid, session):
        self.pid, self.session, self.returncode = pid, session, None
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.restype = ctypes.c_void_p
        self.kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        self.handle = self.kernel.OpenProcess(0x1000, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def poll(self):
        code = ctypes.c_ulong()
        if not self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return None if code.value == 259 else code.value

    def wait(self, timeout=150):
        deadline = monotonic() + timeout
        while self.poll() is None and monotonic() < deadline:
            sleep(.2)
        require(self.poll() is not None, "The already open client stopped normally")
        return self.poll()


class Run(CopyGame):
    def __init__(self, game, port, attach=None):
        super().__init__(game, port)
        self.attach = attach

    def __enter__(self):
        if self.attach is None:
            return super().__enter__()
        self.child = ExistingClient(self.attach, self)
        self.bridge = BridgeClient(self.world / "config/mcaibuilder-copy.json", timeout=8)
        self.client = ArchitectClient(self.world / "config/mcaibuilder-architect.json", timeout=8)
        self.chat = PlayerChat(self.world)
        require(self.child.poll() is None and self.bridge.health()["architect_player_online"],
                "The signed isolated player remains online in the same copy")
        return self

    def runtime(self, provider):
        return Runtime(self.client, provider, SessionStore(self.world / "architect-previews"),
                       self.settings["instance"], self.settings["blender"], projects=ProjectLibrary(ROOT),
                       parallel_planning=True)

    def __exit__(self, *failure):
        if failure and failure[0] and self.child and self.child.poll() is None:
            print(f"{failure[0].__name__}: {failure[1]} (client {self.child.pid} is open for recovery)", flush=True)
            deadline = monotonic() + 1200
            while self.child.poll() is None and monotonic() < deadline and not (self.world / ".m10-save").is_file():
                sleep(3)
        super().__exit__(*failure)


def choose(terrain, player):
    columns = {(row["p"][0], row["p"][2]): row for row in terrain}
    choices = []
    for (x, z), marker in columns.items():
        if not marker["stand"] or not marker["anchor"]:
            continue
        area = {"min": [x - 16, marker["p"][1] - 9, z - 16],
                "max": [x + 16, marker["p"][1] + 20, z + 16]}
        plot = [columns.get((x + a, z + b)) for a, b in product(range(-9, 10), range(-7, 8))]
        ground = [row["p"][1] for row in plot if row and row["anchor"]]
        if len(ground) < 277 or not 3 <= (relief := max(ground) - min(ground)) <= 7:
            continue
        short = [row for row in plot if row and row["anchor"] and not row["clear"]]
        if not short:
            continue
        approach = [row["p"] for row in columns.values() if row["stand"] and row["anchor"] and row["clear"]
                    and 12 <= max(abs(row["p"][0] - x), abs(row["p"][2] - z)) <= 14
                    and min(ground) - 2 <= row["p"][1] <= max(ground) + 2]
        if not approach:
            continue
        spawn = min(approach, key=lambda point: (dist(point, marker["p"]), point[1]))
        score = (abs(relief - 4), abs(marker["p"][1] - sorted(ground)[len(ground)//2]),
                 -min(len(short), 45), dist(player, marker["p"]))
        choices.append((score, {"origin": marker["p"], "area": area, "spawn": spawn, "player": marker["p"],
                                "direction": "north", "reference_relief": relief}))
    require(choices, "Expected a naturally sloped, vegetated worksite near the generated test spawn")
    return min(choices, key=lambda choice: choice[0])[1]


def review(run, message, old_id=None, pending=None, prior_job=None):
    before = len(run.chat.messages())
    root = run.world / "architect-previews"
    seen = {folder.name for folder in root.iterdir() if folder.is_dir()}
    resumed = Runtime.proposal_id(pending["request_id"]) if pending else None
    if pending is None:
        run.chat.submit(run.child, message)
    if old_id:
        run.chat.send(run.child, "/architect approve " + old_id, "请先审阅当前方案")

    def ready():
        messages = run.chat.messages()[before:]
        for line in messages:
            if any(term in line for term in ("未通过 Forge 场地检查", "模型输出未通过", "模型服务", "模型额度",
                                             "无法连接", "没能整理出", "最终蓝图或 Blender 文件已变化")):
                raise AssertionError(line)
        if not any("Blender 最终预览" in line for line in messages):
            return None
        editions = [folder for folder in root.iterdir() if (folder.name not in seen or folder.name == resumed)
                    and (folder / "preview-manifest.json").is_file()]
        require(len(editions) == 1, "Exactly one final candidate was published for this request")
        return editions[0], messages

    folder, messages = wait_for(run.child, ready, "the design's checked Blender proposal", seconds=810)
    plan = read(folder / "construction-plan.json")
    report = read(folder / "review.json")
    manifest = read(folder / "preview-manifest.json")
    reflection = read(folder / "reflection.json")
    require(plan["plan_id"] == folder.name == manifest["plan_id"]
            and json_hash(plan) == manifest["plan_sha256"] and report["terrain_sha256"] == manifest["terrain_sha256"]
            and digest(folder / "building.json") == manifest["building_sha256"]
            and all(digest(folder / name) == value for name, value in manifest["files"].items()),
            "The player preview, checked native plan and blueprint have the same version")
    require(len(reflection["images"]) >= 2 and reflection["effective"]["model"] == "gpt-6.2-sol",
            "The actual Blender PNGs were reviewed by the requested Codex model")
    require(report["terrain"]["structure_blocks"] >= 1478 and 2 <= report["terrain"]["relief"] <= 8
            and report["terrain"]["foundation_blocks"] > 0 and len(report["terrain"]["landings"]) >= 3
            and report["counts"]["conflict"] == 0, "The actual checked footprint has relief, foundation and a full-sized house")
    ghost = projection(run.child, run.world, world(plan, plan["actions"][len(plan["actions"]) // 2]["local"]))
    job = run.bridge.status().get("job")
    require(ghost["projection"] and ghost["ghost_cells"] > 1400 and
            (not job if prior_job is None else job["job_id"] == prior_job and job["state"] == "paused"),
            "The completed candidate is visibly projected and the worker is waiting for consent")
    return folder, plan, report, {"messages": messages, "ghost": ghost, "reflection": reflection}


def chests(run, terrain, site, plan, report):
    cargo = Counter({key: row["required"] for key, row in report["supply"]["requirements"].items()
                     if row["required"] and row["unit"] != "durability"})
    cargo.update({"minecraft:dirt": 192, "minecraft:crafting_table": 1})
    bins = pack_stock(cargo)
    protected = {tuple(world(plan, row)) for row in plan["terrain"]["excavation"]}
    protected.update(tuple(row["world"]) for row in report["changes"])
    protected.update(tuple(world(plan, row)) for row in plan["terrain"]["landings"])
    protected.add(tuple(site["spawn"]))
    rows = [tuple(row["p"]) for row in terrain if row["anchor"] and row["stand"] and row["clear"]
            and all(a + 1 <= value <= b - 1 for a, value, b in zip(site["area"]["min"], row["p"], site["area"]["max"]))
            and all(dist(row["p"], blocked) >= 2 for blocked in protected)
            and not (abs(row["p"][0] - site["origin"][0]) < 11 and abs(row["p"][2] - site["origin"][2]) < 10)]
    rows.sort(key=lambda p: dist(p, site["spawn"]))
    receipts = []
    for i, batch in enumerate(bins):
        pairs = [(chest, feet) for chest in rows if all(dist(chest, item["chest"]) >= 3 for item in receipts)
                 for feet in rows if 1.5 <= dist(chest, feet) <= 2.5 and chest[1] == feet[1]
                 and chest[0] == feet[0] and chest[2] < feet[2]]
        require(pairs, "Expected safe native warehouse stances outside the footprint")
        chest, feet = pairs[0]
        stacks = [(item, min(64, count - offset)) for item, count in batch.items() for offset in range(0, count, 64)]
        if i == 0:
            stacks.extend((tool, 1) for tool in ("minecraft:diamond_pickaxe", "minecraft:diamond_shovel", "minecraft:diamond_axe"))
        receipt = stock(run, {"chest": chest, "stance": feet}, items=stacks)
        receipts.append({"chest": chest, "receipt": receipt})
    run.chat.send(run.child, "/architect supply " + fmt(receipts[-1]["chest"]), "供料箱已批准")
    return receipts


def follow(run, job_id, trace, provider):
    last, last_change, last_status = None, monotonic(), 0
    while run.child.poll() is None:
        state = run.bridge.status()
        job = state["job"]
        require(job["job_id"] == job_id, "Only the approved candidate may run")
        now = monotonic()
        point = (job["processed"], job["state"], job.get("reason"))
        if point != last and (last is None or point[0] != last[0]):
            last_change = now
        if last is None or now - last_status >= 45 or point[1:] != last[1:]:
            print(f"{point[0]}/{job['total']} {point[1:]} placed={job['placed']} "
                  f"preparation={job.get('preparation', {}).get('cleared')} turns={provider.turns_started}", flush=True)
            record(run.world / "m10-progress.json", state)
            last_status = now
        last = point
        if (job["state"] in {"completed", "failed", "cancelled"} or now - last_change > 520
                or (run.world / ".m10-save").is_file()):
            final = run.bridge.progress()
            record(run.world / "m10-forge.json", final)
            trace["last_job"] = {key: value for key, value in final["job"].items() if key not in {"actions", "verification"}}
            return final
        sleep(3)
    raise RuntimeError(f"Minecraft exited during construction, return code {run.child.returncode}")


def audit_disk(game, trace):
    folder = Path(trace["final"]["folder"])
    report = read(folder / "review.json")
    plan = read(folder / "construction-plan.json")
    region = game / "saves" / WORLD / "region"
    chunk = lru_cache(maxsize=None)(lambda x, z: sections(region, x, z))
    air = {"id": "minecraft:air", "properties": {}}
    foundation = {tuple(pos) for pos in plan["terrain"]["foundation"]}
    wanted = Counter()
    matched = Counter()
    mismatches = []
    def get_state(world_pos):
        x, y, z = world_pos
        section = chunk(x // 16, z // 16).get(y // 16)
        if section is None:
            return air
        palette = section["palette"]
        slot = 0
        if len(palette) > 1:
            bits = max(4, (len(palette) - 1).bit_length())
            position = (y & 15) * 256 + (z & 15) * 16 + (x & 15)
            index, lane = divmod(position, 64 // bits)
            slot = (section["data"][index] >> (lane * bits)) & ((1 << bits) - 1)
        return {"id": palette[slot]["Name"], "properties": palette[slot].get("Properties", {})}

    changes = [row for row in report["changes"] if row["category"] != "remove"]
    targets = {tuple(row["world"]): row["desired"] for row in changes}
    for row in changes:
        saved = get_state(row["world"])
        kind = "foundation" if tuple(row["local"]) in foundation else "structure"
        wanted[kind] += 1
        if saved == row["desired"]:
            matched[kind] += 1
        else:
            mismatches.append({"world": row["world"], "expected": row["desired"], "saved": saved})
    for local in plan["terrain"]["excavation"]:
        position = world(plan, local)
        saved = get_state(position)
        desired = targets.get(tuple(position), air)
        wanted["clearance"] += 1
        if saved == desired or saved["id"] in {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}:
            matched["clearance"] += 1
        else:
            mismatches.append({"world": position, "expected": desired, "saved": saved})
    proof = {"expected": dict(wanted), "matched": dict(matched), "mismatch_count": len(mismatches),
             "first_mismatches": mismatches[:20]}
    record(game / "m10-disk-audit.json", proof)
    return proof


def exercise(game, attach=None):
    marker = synthetic_copy(game)
    source = Path(marker["source_world"])
    source_before = file_manifest(source, world=True)
    level = read_nbt(game / "saves" / WORLD / "level.dat")["Data"]
    generator = level["WorldGenSettings"]["dimensions"]["minecraft:overworld"]["generator"]["type"]
    require(generator == "minecraft:noise" and marker["enabled_jars"] == 389, "Full isolated BMC4 natural world")
    evidence = game / "m10-acceptance.json"
    trace = read(evidence) or {"world": WORLD, "generator": generator, "bmc4_jars": 387, "passed": False}
    trace.pop("error", None)
    (game / ".m10-save").unlink(missing_ok=True)
    if attach is None:
        (game / ".mcaibuilder-stop").unlink(missing_ok=True)
    provider = CodexProvider(timeout=117, max_turns=100, max_tokens=3_000_000, budget_log=game / "m10-codex.sqlite3")
    print(f"Opening natural BMC4 world at {game}", flush=True)
    try:
        with Run(game, PORT, attach) as run:
            print("BMC4 client ready", flush=True)
            pending = next((request for request in run.client.inbox(task_brain=True)
                            if request.get("terrain_design") == "new" and request.get("message") == DESIGN.split(" ", 2)[2]),
                           None) if attach else None
            with agent(run, provider):
                running = run.bridge.status().get("job")
                if running is None:
                    terrain, player = run.terrain()
                    site = trace.get("site") or choose(terrain, player)
                    trace["site"] = site
                    fixture(run.child, "field", position=site["player"])
                    freeze_mob_edits(run)
                    run.chat.submit(run.child, "/gamerule randomTickSpeed 0")
                    authorization = run.bridge.health()["site_authorization"]
                    if not authorization.get("approved"):
                        authorization = grant(run, site, "terrain", minutes=480)
                    trace["site_approval"] = authorization
                    trace["original_plot"] = run.snapshot(site)
                    record(evidence, trace)
                    print(f"Signed natural site {site['origin']} sampled relief {site['reference_relief']}", flush=True)
                    first, plan1, _, trace["initial"] = review(run, DESIGN, pending=pending)
                    trace["initial"]["folder"] = str(first)
                    record(evidence, trace)
                    print(f"Blender reviewed V1 with {len(plan1['actions'])} targets, asking for the local edit", flush=True)
                    second, plan, report, trace["final"] = review(run, EDIT, plan1["plan_id"])
                    trace["final"]["folder"] = str(second)
                    before, after = (Building.read(folder / "building.json").blocks for folder in (first, second))
                    changed = {cell for cell in before.keys() | after.keys() if before.get(cell) != after.get(cell)}
                    require(changed and all(cell in before and cell in after and before[cell].state.block_id.endswith("glass")
                                            and after[cell].state.block_id == "minecraft:light_blue_stained_glass" for cell in changed)
                            and all(plan[key] == plan1[key] for key in ("origin", "rotation", "terrain")),
                            "Only the requested glass changes in the version sent for approval")
                    trace["player_edit_cells"] = sorted(changed)
                    require(run.snapshot(site) == trace["original_plot"], "Design, reflection and player edit left the natural blocks intact")
                    run.chat.send(run.child, "/architect approve " + plan1["plan_id"], "请先审阅当前方案")
                    trace["warehouse"] = chests(run, terrain, site, plan, report)
                    trace["approval"] = run.chat.send(run.child, "/architect approve " + plan["plan_id"], "已批准 V")
                    trace["job_id"] = plan["plan_id"]
                    record(evidence, trace)
                    print(f"Approved V{plan['building_version']} with {len(plan['actions'])} targets", flush=True)
                    run.chat.submit(run.child, "/gamemode spectator")
                else:
                    require(running["job_id"] == trace["job_id"], "Resume the exact same approved design")
                    trace["reopened"] = {key: running.get(key) for key in ("job_id", "state", "processed", "placed", "reason")}
                    record(evidence, trace)
                    if running["state"] == "paused":
                        reason = running.get("reason")
                        if reason in {"planning_blocked", "server_stopping", "restart_verification",
                                      "no_reachable_placement_stance", "placement_stalled", "navigation_timeout"}:
                            version = running["building_version"]
                            run.chat.submit(run.child, f"/architect plan 按 V{version} 和原供料授权继续。请直接用 execute_group 执行"
                                            "当前已批准的 next 组。该组逐格核验，遇到真实失败会安全停下，再按新回执调整。")
                        elif reason == "paused_by_request":
                            run.chat.submit(run.child, "/architect resume " + trace["job_id"])
                final = follow(run, trace["job_id"], trace, provider)
                final_job = final["job"]
                trace["completed"] = final_job["state"] == "completed" and final_job.get("verification", {}).get("passed")
                try:
                    run.chat.submit(run.child, "/gamemode spectator")
                    run.chat.submit(run.child, "/tp @s 269 101 21 facing 255 89 37")
                    sleep(2)
                    capture(run.child, game, game / "m10-gameplay.png")
                except (AssertionError, TimeoutError):
                    pass
        trace["source_unchanged"] = source_before == file_manifest(source, world=True)
        if trace.get("job_id"):
            trace["disk_audit"] = audit_disk(game, trace)
        if trace.get("completed"):
            with Run(game, PORT) as run:
                reopened = run.bridge.progress()
                record(game / "m10-reopened.json", reopened)
                trace["passed"] = (reopened["job"]["job_id"] == trace["job_id"]
                                   and reopened["job"]["state"] == "completed"
                                   and reopened["job"]["verification"]["passed"] and trace["source_unchanged"]
                                   and trace["disk_audit"]["mismatch_count"] == 0)
    except Exception as error:
        trace["error"] = f"{type(error).__name__}: {error}"
        print(trace["error"], flush=True)
        raise
    finally:
        record(evidence, trace)


if __name__ == "__main__":
    game = Path(read(M10_WORLD)["game"])
    attach = int(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--attach" else None
    if attach is None:
        sdk_check(game)
    exercise(game, attach)
