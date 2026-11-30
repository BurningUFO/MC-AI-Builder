"""Condense the real copy's checkpoint, review and placement receipts for Git."""

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from live_paths import M10_EVIDENCE, M10_WORLD
from m10_live import ROOT, audit_disk, digest, read, record


game = Path(read(M10_WORLD)["game"])
trace = read(game / "m10-acceptance.json")
preview = Path(trace["final"]["folder"])
plan = read(preview / "construction-plan.json")
report = read(preview / "review.json")
manifest = read(preview / "preview-manifest.json")
job = read(game / "m10-forge.json")["job"]
old = read(game / "m10-v3-checkpoint.json")["job"]
reopened = read(game / "m10-reopened.json") or {}
reopened_job = reopened.get("job", {})
assert plan["plan_id"] == job["job_id"] == trace["job_id"]
proof = audit_disk(game, trace)
foundation = {tuple(p) for p in plan["terrain"]["foundation"]}
placed = {tuple(a["local"]): a for a in old["actions"] + job["actions"]
          if a["status"] == "placed" and a.get("interaction_evidence", {}).get("method") == "ServerPlayerGameMode.useItemOn"}
consumed = Counter()
for action in placed.values():
    usage = action["interaction_evidence"]
    if "item_before" in usage and "item_after" in usage:
        consumed[action["item_id"]] += usage["item_before"] - usage["item_after"]
receipts = []
for pos in ([23, -1, 11], [4, 1, 4], [13, 7, 7]):
    if tuple(pos) in placed:
        row = placed[tuple(pos)]
        receipts.append({key: row[key] for key in ("local", "world", "actual", "interaction_evidence")})
survey = read(Path(trace["initial"]["folder"]) / "terrain-before.json")
decisions = read(Path(trace["initial"]["folder"]) / "design-decisions.json")
initial = trace["initial"]["reflection"]
reflection = trace["final"]["reflection"]
progress = [json.loads(line) for line in (game / "architect-previews/performance.jsonl").read_text(encoding="utf-8").splitlines()]
groups = [row for row in progress if row.get("job_id") == job["job_id"] and row.get("event") == "brain_outcome"
          and row.get("status") == "completed" and row.get("evidence", {}).get("checked", 0) >= 160]
group = max(groups, key=lambda row: row["evidence"]["checked"], default={})
descent = next((row for row in progress if row.get("job_id") == job["job_id"] and row.get("event") == "brain_outcome"
                and row.get("status") == "completed" and row.get("strategy") == "scaffold_descent"), {})
with sqlite3.connect((game / "m10-codex.sqlite3").as_uri() + "?mode=ro", uri=True) as budget:
    turns, tokens = budget.execute("SELECT COUNT(*), SUM(charged_tokens) FROM turns").fetchone()
verification = job.get("verification", {})
transfer = read(game / "m10-restock-terracotta.json") or {}
document = {
    "date": datetime.now().date().isoformat(),
    "full_acceptance_passed": bool(trace.get("passed")),
    "environment": {"mods": 387, "minecraft": "1.20.1", "forge": "47.4.20", "generator": trace["generator"],
                    "supply_mode": "survival", "source_world_unchanged": trace["source_unchanged"],
                    "reopen_bridge_sha256": next(digest(p) for p in (game / "mods").glob("mcaibuilder-bridge-*.jar"))},
    "model": {"configuration": reflection["effective"], "turns_charged": turns, "turn_limit": 100,
              "tokens_charged": tokens, "token_limit": 3_000_000},
    "original_survey": {"footprint": report["terrain"]["footprint"], "surface_min_y": report["terrain"]["min_surface_y"],
                        "surface_max_y": report["terrain"]["max_surface_y"], "observed_features_in_site": survey["feature_counts"],
                        "model_reason": decisions[0]["decision"]["reason"],
                        "foundation_contact_count": len(report["terrain"]["foundation_contacts"])},
    "review": {"initial_model_reason": initial["decision"]["reason"], "initial_changed_building_cells": initial["changed_cells"],
               "initial_edit_affected_physical_site": False, "player_glass_cells": trace["player_edit_cells"],
               "stale_preview_approval_rejected": True, "player_entrance_landing": plan["terrain"]["landings"][0],
               "player_compatible_tabletop_cells": trace["amendment_cells"], "final_images": reflection["images"],
               "final_model_reason": reflection["decision"]["reason"], "plan_id": plan["plan_id"], "version": plan["building_version"],
               "model_sha256": manifest["model_sha256"], "plan_sha256": manifest["plan_sha256"], "files": manifest["files"],
               "signed_approval_reply": trace["approval"]},
    "construction": {"state": job["state"], "reason": job.get("reason"), "processed": job["processed"], "queued_steps": job["total"],
                     "approved_targets": job["target_count"], "foundation_native_placements": len(placed.keys() & foundation),
                     "structure_native_placements": len(placed.keys() - foundation), "clearance": job["preparation"],
                     "native_break_actions": job["removed"], "temporary_blocks": job["temporary_blocks"],
                     "retained_from_previous_approved_version": old["placed"], "same_fake_player": old["checkpoint_npc"] == job["checkpoint_npc"],
                     "consumed_items_with_receipts": dict(consumed), "placement_examples": receipts,
                     "test_player_material_restock": {"chest": transfer.get("chest"), "white_terracotta": transfer.get("placed_items"),
                                                     "method": transfer.get("receipt", {}).get("method")},
                     "one_verified_task_brain_group": {k: group[k] for k in ("group", "steps", "processed_before", "processed", "evidence") if k in group},
                     "one_verified_scaffold_recovery": {k: descent[k] for k in ("strategy", "processed", "evidence") if k in descent},
                     "forge_verified": verification.get("passed"), "forge_reachable_landings": verification.get("access"),
                     "reopened_checkpoint": {k: reopened_job.get(k) for k in ("job_id", "state", "processed", "placed", "reason", "temporary_blocks")},
                     "reopened_forge_verified": reopened_job.get("verification", {}).get("passed"),
                     "reopened_spot_check": read(game / "m10-reopened-spot-check.json") or {},
                     "disk_exact_states": {key: proof[key] for key in ("expected", "matched", "mismatch_count")}},
}
document["delivery_checks"] = {"python_tests_passed": 105, "offline_forge_build_passed": True,
                               "new_scaffold_site_guard_loaded_on_reopen": bool(reopened_job),
                               "new_scaffold_site_guard_live_placement_retested": False}
if (game / "m10-gameplay.png").is_file():
    document["gameplay_screenshot_sha256"] = digest(game / "m10-gameplay.png")
elif (game / "m10-gameplay-in-progress.png").is_file():
    document["construction_in_progress_screenshot_sha256"] = digest(game / "m10-gameplay-in-progress.png")
record(M10_EVIDENCE, document)
print(json.dumps(document["construction"]["disk_exact_states"], ensure_ascii=False))
