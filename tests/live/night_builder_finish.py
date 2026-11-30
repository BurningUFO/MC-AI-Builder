"""Continue the approved live candidate in the already running test client."""
import ctypes
from collections import Counter
from hashlib import sha256
from pathlib import Path
import sys
from time import monotonic, sleep

from night_builder_live import (
    ROOT, TEST_ROOT, BridgeClient, Building, PlayerChat, SessionStore, capture, follow, fixture, prep_stock,
    projection, read, record, require, spectator, world,
)
from medieval_house_acceptance import audit_saved_world


class Client:
    def __init__(self, pid):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.restype = ctypes.c_void_p
        self.kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        self.handle = self.kernel.OpenProcess(0x100000, False, pid)
        require(self.handle, "Unable to attach to the isolated client's process")
        self.returncode = None

    def poll(self):
        if self.kernel.WaitForSingleObject(self.handle, 0) != 258:
            self.returncode = 0
        return self.returncode


def verify_consumption(job, planned_stock):
    moved = Counter()
    for trip in job["supply"]["transfers"]:
        require(trip["reach"] <= 4.5, "Each authorized chest transfer was inside native reach")
        moved.update(trip["items"])
    require(moved == planned_stock, f"Container transfer totals diverged from the bill of materials {moved}")
    used = Counter()
    for row in job["actions"]:
        proof = row.get("interaction_evidence")
        if proof and proof.get("method") == "ServerPlayerGameMode.useItemOn":
            used[row["item_id"]] += proof["item_before"] - proof["item_after"]
    require(used == planned_stock, f"Placement interactions did not consume the expected items {used}")
    return {"fetched": dict(moved), "consumed": dict(used)}


def exercise(run, child, plan_id):
    path = run / "architect-previews" / plan_id / "construction-plan.json"
    review = path.parent / "review.json"
    plan, report = read(path), read(review)
    require(plan["plan_id"] == plan_id and report["new_version"]["plan_id"] == plan_id, "Review binding")
    trace = read(run / "acceptance.json")
    trace["earlier_driver_error"] = trace.pop("error", None)
    project = SessionStore(run / "architect-previews").design(plan_id)["project_name"]
    archive = ROOT / "projects" / project / "building.json"
    output = ROOT / "previews" / project
    model = Building.read(archive)
    expected = {tuple(row["local"]): (row["id"], row["properties"]) for row in plan["actions"]}
    require(expected == {pos: (block.state.block_id, dict(block.state.properties))
                         for pos, block in model.blocks.items()}, "Game candidate matches the exact workspace blueprint")
    rendered = read(output / "verification.json")
    require(rendered["building_sha256"] == sha256(archive.read_bytes()).hexdigest()
            and rendered["geometry"]["Building"]["source_blocks"] == len(model.blocks),
            "The real Blender scene uses the archived blueprint")
    require(not report["counts"]["conflict"] and report["counts"]["add"] == len(model.blocks), "Legal empty site")
    record(run / "construction-plan.json", plan)
    trace.update(project=project, project_blueprint=str(archive), preview=str(output), target_cells=len(model.blocks),
                 review_file_sha256=sha256(review.read_bytes()).hexdigest(), blender_verification=rendered,
                 origin=plan["origin"], rotation=plan["rotation"])
    bridge = BridgeClient(run / "config/mcaibuilder.json")
    require(not bridge.status().get("job"), "The player has not yet approved a job")
    chat = PlayerChat(run)
    local = next(p for p, b in model.blocks.items() if b.state.block_id == "minecraft:dark_oak_stairs")
    pos = world(plan, local)
    ghost = projection(child, run, pos)
    require(ghost["ghost_cells"] == len(model.blocks) and ghost["projection"]["id"] == "minecraft:dark_oak_stairs"
            and ghost["block"]["id"] == "minecraft:air" and not ghost["collides"],
            "The game shows the staged roof without placing anything")
    trace["ghost"] = ghost
    try:
        capture(child, run, run / "ghost-preview.png")
    except TimeoutError:
        pass
    trace["stock"] = prep_stock(child, run, plan, report)
    trace["stock_chat"] = chat.send(child, "材料齐了", "附近库存够用", timeout=65)
    require(not bridge.status().get("job"), "Material checks preserve the approval gate")
    trace["approval_chat"] = chat.send(child, "/architect approve " + plan_id, "已批准 V1", timeout=65)
    require(bridge.status()["job"]["job_id"] == plan_id, "Forge began exactly the approved candidate")
    trace["ghost_after_approval"] = projection(child, run, pos)
    require(trace["ghost_after_approval"]["ghost_cells"] == 0, "Approval removed the hologram")
    record(run / "construction-acceptance.json", trace)
    print("Approved by the isolated survival test player after visual review. Real Quark stock is available.", flush=True)
    spectator(child, chat, run)
    result, highest = follow(child, run, bridge)
    record(run / "forge-final.json", result)
    job = result["job"]
    trace.update(state=job["state"], processed=job["processed"], total=job["total"], placed=job["placed"],
                 reason=job.get("reason"), peak_scaffolds=highest, temporary_blocks=job["temporary_blocks"])
    record(run / "construction-acceptance.json", trace)
    if job["state"] != "completed":
        print(f"Stopped at {job['processed']}/{job['total']}: {job['reason']}", flush=True)
        return
    verification = job["verification"]
    require(verification["passed"] and verification["matched"] == len(model.blocks)
            and len(verification["target_states"]) == len(model.blocks) and job["temporary_blocks"] == 0,
            "Forge verified every planned state and removed temporary blocks")
    trace["forge_matched"] = verification["matched"]
    stock = Counter()
    for chest in trace["stock"]:
        stock.update(chest["stock"])
        remaining = fixture(child, run, "read", chest["position"])
        require(not remaining.get("stock"), "The real Quark chest is empty after construction")
    trace["material_audit"] = verify_consumption(job, stock)
    center = plan["origin"]
    fixture(child, run, "camera", [center[0] - 10, center[1] + 4, center[2] - 11], look=[center[0], center[1] + 3, center[2]])
    try:
        capture(child, run, run / "finished-cottage.png")
    except TimeoutError:
        pass
    record(run / "construction-acceptance.json", trace)
    (run / "stop-after-checkpoint").touch()
    deadline = monotonic() + 150
    while child.poll() is None and monotonic() < deadline:
        sleep(2)
    require(child.poll() is not None, "The isolated game must finish its normal save flow")
    require("All dimensions are saved" in (run / "console.log").read_text(encoding="utf-8", errors="replace"),
            "Minecraft logged a successful world save")
    saved = audit_saved_world(run, model, plan, verification["target_states"])
    record(run / "saved-world-verification.json", saved)
    trace["saved_matched"] = saved["matched_source_cells"]
    trace["passed"] = not saved["mismatches"] and trace["saved_matched"] == len(model.blocks)
    record(run / "construction-acceptance.json", trace)
    require(trace["passed"], f"Saved world differs at {len(saved['mismatches'])} positions")
    print(f"Verified all {trace['saved_matched']} states in Forge and the saved Anvil region files.", flush=True)


if __name__ == "__main__":
    game = Path(sys.argv[1]).resolve(strict=True)
    require(game.is_relative_to(TEST_ROOT.resolve()) and (game / ".mcaibuilder-test").is_file(), "Isolated test session")
    exercise(game, Client(int(sys.argv[2])), sys.argv[3])

