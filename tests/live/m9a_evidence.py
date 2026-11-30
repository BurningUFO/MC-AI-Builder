from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from live_paths import legacy
from medieval_house_acceptance import sections
from tools.m1_client import BRIDGE_JAR


def checkpoint(folder):
    return json.loads((folder / "saves/m1-construction/data/mcaibuilder-journal.json").read_text(encoding="utf-8"))["current"]


def collect():
    folder = legacy("m9a-medieval-ktrhk4dg")
    root = folder.parent
    evidence = json.loads((folder / "acceptance.json").read_text(encoding="utf-8"))
    saved = checkpoint(folder)
    original = checkpoint(root / evidence["source"])
    trace = [json.loads(row) for row in (folder / "architect-previews/performance.jsonl").read_text(encoding="utf-8").splitlines()]
    turns = [row for row in trace if row["event"] == "model_turn" and row["status"] == "completed"]
    spent = sum(row["tokens"]["total_tokens"] for row in turns)
    region = folder / "saves/m1-construction/region"
    read_chunk = lru_cache(maxsize=None)(lambda chunk_x, chunk_z: sections(region, chunk_x, chunk_z))

    def saved_block(pos):
        x, y, z = pos
        section = read_chunk(x // 16, z // 16).get(y // 16)
        if section is None:
            return {"id": "minecraft:air", "properties": {}}
        palette = section["palette"]
        index = 0
        if len(palette) > 1:
            bits = max(4, (len(palette) - 1).bit_length())
            offset = ((y & 15) * 16 + (z & 15)) * 16 + (x & 15)
            row, lane = divmod(offset, 64 // bits)
            index = section["data"][row] >> (bits * lane) & ((1 << bits) - 1)
        cell = palette[index]
        return {"id": cell["Name"], "properties": cell.get("Properties", {})}

    native = [row for row in saved["records"][len(original["records"]):]
              if row["status"] == "placed" and row.get("interaction_evidence", {}).get("method") == "ServerPlayerGameMode.useItemOn"]
    initial_order = {(tuple(row["local"]), row["operation"]): index for index, row in enumerate(original["queue"])}
    reordered = []
    consumed = Counter()
    reread = []
    for row in native:
        item = row["interaction_evidence"]
        used = item["item_before"] - item["item_after"]
        if used > 0:
            consumed[row["item_id"]] += used
        actual = saved_block(row["world"])
        reread.append((row["local"], row["expected"], actual))
        before = initial_order.get((tuple(row["local"]), row["operation"]))
        if before is not None and row["step"] < before:
            reordered.append({"planned_step": before, "actual_step": row["step"], "local": row["local"], "saved": actual})

    actions = [row for row in evidence["actions"] if row["status"] in {"completed", "failed"}]
    for row in actions:
        row["observed_statuses"] = [stage["status"] for stage in evidence["actions"] if stage["id"] == row["id"]]
        if row["action"] == "execute_group" and row["status"] == "completed":
            row["evidence"] = {key: row["evidence"][key] for key in ("checked", "matched")}
    restart = evidence["restart"]
    first_subgoals = restart["before"][0]["subgoals"]
    latest_subgoals = evidence["final_memory"][0]["subgoals"]
    observations = []
    queries = [row for row in trace if row["event"] == "brain_skill" and row.get("topic") in {"world", "supply"}
               and row.get("result") == "completed"]
    for row in queries:
        follow = next((event for event in trace if event["event"] == "brain_dispatch" and
                       event["planning_id"] == row["planning_id"]), None)
        item = {key: row[key] for key in ("topic", "group", "sampled_cells", "candidate_stances")}
        if follow:
            item["chosen_action"] = follow["action"]
            item["receipt_id"] = follow["execution"]["id"]
        cause = next((event["code"] for event in trace if event["event"] == "brain_outcome" and
                      event["planning_id"] == row["planning_id"] and "code" in event), None)
        if cause:
            item["prior_failure"] = cause
        observations.append(item)

    prior_positions = {tuple(row["local"]) for row in original["records"] if row["status"] == "placed"}
    new_positions = {tuple(row["local"]) for row in native}

    return {
        "date": "2026-11-24", "environment": {"bmc4_mods": evidence["bmc4_mods"], "minecraft": "1.20.1",
                                            "forge": "47.4.20", "fake_players": "3.0.0", "survival": True,
                                            "live_bridge_jar_sha256": evidence["bridge_sha256"],
                                            "delivery_offline_jar_sha256": sha256(BRIDGE_JAR.read_bytes()).hexdigest()},
        "codex": {"model": turns[0]["effective"]["model"], "effort": turns[0]["effective"]["effort"],
                  "successful_turns": len(turns), "successful_turn_tokens": spent},
        "job": {"project": original["source_project"], "total": original["total"], "started_from": original["processed"],
                "saved_processed": saved["processed"], "saved_placed": saved["placed"],
                "same_npc": saved["checkpoint_npc"] == original["checkpoint_npc"],
                "first_subgoals": first_subgoals, "latest_subgoals": latest_subgoals},
        "recovery": {"runtime_restart_at": restart["at_processed"], "runtime_exit": restart["runtime_exit"],
                     "last_receipt_before_restart": restart["first_group"], "bmc4_reopened_at": evidence.get("reopened_at"),
                     "no_replayed_placements": len(native) == len(new_positions) and not prior_positions & new_positions,
                     "bmc4_exit": evidence["client_exit"]},
        "native_execution": {"placements": len(native), "consumed": consumed,
                             "saved_matching_block_ids": sum(expected["id"] == actual["id"] for _, expected, actual in reread),
                             "saved_matching_exact_states": sum(expected == actual for _, expected, actual in reread),
                             "reordered_examples": reordered[:3],
                             "warehouse_transfers": [row["items"] for row in saved["supply"]["transfers"][len(original["supply"]["transfers"]):]]},
        "outcomes": actions, "structural_observations": observations, "npc_first_person_shared": False,
    }


if __name__ == "__main__":
    result = collect()
    print(json.dumps(result, ensure_ascii=True, indent=2))
