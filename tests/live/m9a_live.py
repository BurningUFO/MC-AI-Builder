"""Exercise an approved Medieval House save with the real Builder Runtime."""
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copy2, copytree, ignore_patterns
import socket
import sqlite3
from subprocess import TimeoutExpired
import sys
from tempfile import mkdtemp
from time import monotonic, sleep

from live_paths import RUNS, legacy
from night_builder_live import (ROOT, TEST_ROOT, BridgeClient, configure_world, launch_client,
                                read, record, require, runtime, sdk_check, stop_client, wait_for)
from tools.m1_client import BRIDGE_JAR, PLAYERS_JAR


def saved_current(game):
    return read(game / "saves/m1-construction/data/mcaibuilder-journal.json")["current"]


def task_memory(game):
    with sqlite3.connect(game / "architect-previews/architect.sqlite3") as db:
        rows = db.execute("SELECT decisions, subgoals FROM task_memory WHERE job = ?", (JOB_ID,)).fetchall()
        return [{"decisions": json.loads(decisions), "subgoals": json.loads(subgoals or "{}")}
                for decisions, subgoals in rows]


def stop_runtime(agent, game):
    (game / "runtime-stop").touch()
    try:
        return agent.wait(timeout=110)
    except TimeoutExpired:
        return None


def turns(game):
    with sqlite3.connect(game / "codex-turns.sqlite3") as db:
        return [json.loads(value) for value, in db.execute("SELECT record FROM turns ORDER BY sequence")]


def structural_queries(game):
    log = game / "architect-previews/performance.jsonl"
    if not log.is_file():
        return []
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.endswith("}")]
    return [row for row in rows if row.get("event") == "brain_skill" and row.get("sampled_cells", 0) > 0]


JOB_ID = "b00dc72c-943d-5c06-b5d9-cc7a2aeed482"
SOURCE_GAME = legacy("llm-medieval-l3cs_7of")


def main():
    reuse = len(sys.argv) == 2
    game = Path(sys.argv[1] if reuse else mkdtemp(prefix="m9a-medieval-", dir=RUNS)).resolve(strict=True)
    require(game.is_relative_to(TEST_ROOT.resolve()) and game.name.startswith("m9a-medieval-"), "Use only the M9-A test copy")
    print(f"BMC4 work directory {game}", flush=True)
    baseline = saved_current(SOURCE_GAME)
    require(baseline["job_id"] == JOB_ID and baseline["state"] == "paused", "Expected the approved Medieval House")
    result = {"provider": "codex", "source": SOURCE_GAME.name, "passed": False,
              "checkpoint": {key: baseline[key] for key in ("job_id", "checkpoint_npc", "processed", "placed", "total", "reason")},
              "actions": [], "restart": {}, "vision_shared": False, "account": sdk_check(game)}
    opening = saved_current(game) if reuse else baseline
    source = Path(os.environ["USERPROFILE"]) / "Desktop/PCL2-214-Test/.minecraft/versions/BMC4"
    java = Path(os.environ["APPDATA"]) / ".minecraft/runtime/java-runtime-gamma-snapshot"
    if reuse:
        require((game / ".mcaibuilder-test").is_file() and opening["job_id"] == JOB_ID
                and opening["checkpoint_npc"] == baseline["checkpoint_npc"], "Expected the same isolated checkpoint job and NPC")
        old = read(game / "acceptance.json") or {}
        result.update(actions=old.get("actions", []), restart=old.get("restart", {}))
        result["reopened_at"] = opening["processed"]
        config = game / "config/mcaibuilder.json"
        port = read(config)["port"]
        (game / "runtime-stop").unlink(missing_ok=True)
        (game / ".mcaibuilder-stop").unlink(missing_ok=True)
    else:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        config = configure_world(game, port, pack_source=SOURCE_GAME, architect=True, survival=True)
        settings = read(config)
        settings.update(area={"min": [0, -64, 0], "max": [63, -32, 63]}, npc_spawn=[30, -60, 33])
        record(config, settings)
        copytree(SOURCE_GAME / "saves/m1-construction", game / "saves/m1-construction", ignore=ignore_patterns("session.lock"))
        (game / "architect-previews").mkdir()
        copy2(SOURCE_GAME / "architect-previews/architect.sqlite3", game / "architect-previews/architect.sqlite3")
    result["bmc4_mods"] = sum(jar.name not in {BRIDGE_JAR.name, PLAYERS_JAR.name} for jar in (game / "mods").glob("*.jar"))
    result["bridge_sha256"] = sha256(BRIDGE_JAR.read_bytes()).hexdigest()
    require(result["bmc4_mods"] == 387, "Expected the entire isolated BMC4 pack")
    record(game / "acceptance.json", result)
    child = agent = None
    try:
        child = launch_client(java, source, game, port, bmc4=True, pack_source=SOURCE_GAME,
                              smoke=True, m4_smoke=True, m5_smoke=True, managed=True, hide_console=True)
        bridge = BridgeClient(config, timeout=10)
        opened = wait_for(child, bridge.status, "BMC4 checkpoint", seconds=570)["job"]
        require(opened["processed"] == opening["processed"] and opened["checkpoint_npc"] == baseline["checkpoint_npc"],
                "The real saved cursor and NPC must be restored")
        print(f"BMC4 restored {opened['processed']}/{opened['total']}, starting production Codex Provider", flush=True)
        agent = runtime(game, source)
        seen = {(row["id"], row["status"]) for row in result["actions"]}
        groups = [row for row in result["actions"] if row["action"] == "execute_group" and row["status"] == "completed"]
        deadline = monotonic() + 870
        highest = opened["processed"]
        previous_note = None
        prior_lease = opened.get("planning", {}).get("lease")
        while child.poll() is None and monotonic() < deadline and agent.poll() is None:
            status = bridge.status()
            job = status["job"]
            receipt = job.get("planning", {}).get("last_action")
            highest = max(highest, job["processed"])
            if receipt and (key := (receipt["id"], receipt["status"])) not in seen:
                seen.add(key)
                print(json.dumps(receipt, ensure_ascii=True), flush=True)
                result["actions"].append(receipt)
                record(game / "acceptance.json", result)
                if receipt["action"] == "execute_group" and receipt["status"] == "completed":
                    groups.append(receipt)
                    if len(groups) == 1 and not result["restart"]:
                        result["restart"] = {"before": task_memory(game), "at_processed": job["processed"],
                                             "first_group": receipt["id"], "runtime_exit": stop_runtime(agent, game)}
                        require(result["restart"]["runtime_exit"] == 0, "Runtime should exit on its normal stop marker")
                        result["restart"]["saved"] = task_memory(game)
                        (game / "runtime-stop").unlink()
                        agent = runtime(game, source)
                        print("Restarted Runtime against the same ticking BMC4 job and SQLite store", flush=True)
                    if structural_queries(game) and any(row["status"] == "completed" and row["action"] in
                                                        {"move_to", "prepare_materials", "reorder_work"}
                                                        for row in result["actions"]):
                        break
                    if len(groups) >= 12 or highest - baseline["processed"] >= 180:
                        break
            note = (job["state"], job.get("reason"), job.get("planning", {}).get("event"))
            if note != previous_note:
                print(f"{job['processed']}/{job['total']} {note}", flush=True)
                previous_note = note
            if job["state"] in {"failed", "completed", "cancelled"} or (job["state"] == "paused"
                    and job.get("planning", {}).get("state") == "kept" and not job.get("planning", {}).get("brain_event")
                    and job["planning"].get("lease") != prior_lease):
                break
            sleep(.4)
        result["highest"] = highest
        result["final_live"] = bridge.status()["job"]
        result["final_memory"] = task_memory(game)
        result["verified_groups"] = len(groups)
        result["structural_queries"] = structural_queries(game)
        result["passed"] = len(groups) >= 2 and groups[1]["processed_before"] >= groups[0]["processed"]
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        if agent and agent.poll() is None:
            result["runtime_exit"] = stop_runtime(agent, game)
        if child:
            result["client_exit"] = stop_client(child, game)
            saved = saved_current(game)
            result["saved"] = {key: saved[key] for key in ("processed", "placed", "records", "checkpoint_npc")}
            result["saved"]["native_placements_since_checkpoint"] = sum(
                row.get("status") == "placed" and row.get("interaction_evidence", {}).get("method") == "ServerPlayerGameMode.useItemOn"
                for row in saved["records"][len(baseline["records"]):])
            result["saved"]["records"] = len(saved["records"])
        if (game / "codex-turns.sqlite3").is_file():
            result["model_turns"] = len(turns(game))
        record(game / "acceptance.json", result)
        print(f"Evidence {game / 'acceptance.json'}", flush=True)


if __name__ == "__main__":
    main()
