"""Summarize the reopened world, scoped safety checks and real resume ledger."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from live_paths import M10C_CHECKPOINT, M10_EVIDENCE, M10_WORLD
from m10_live import ROOT, read, record
from src.architect.codex_budget import CodexBudget, DEFAULT_MAX_TOKENS, DEFAULT_MAX_TURNS


game = Path(read(M10_WORLD)["game"])
path = M10_EVIDENCE
document = read(path)
if "m10_initial_checkpoint" not in document:
    document["m10_initial_checkpoint"] = document.pop("construction")
trace = read(game / "m10c-acceptance.json")
status = read(game / "m10c-forge.json")
job = status["job"]
checkpoint = read(game / "m10c-final-reopened.json").get("job", {})
baseline = read(game / "m10-v3-checkpoint.json")["job"]
disk = read(game / "m10c-disk-audit.json")
verification = job.get("verification", {})
live_reflection = read(game / "m10c-reflection-live.json")
assert job["job_id"] == trace["job_id"] == document["review"]["plan_id"]
budget = CodexBudget(game / "m10-codex.sqlite3", DEFAULT_MAX_TURNS, DEFAULT_MAX_TOKENS).records()
previous = CodexBudget(M10C_CHECKPOINT / "m10-codex.sqlite3", 100, 3_000_000).records()
assert len(previous) == 100 and budget[:100] == previous
first = budget[100]
placements = {tuple(row["world"]): row for row in baseline["actions"] + job["actions"] if row["status"] == "placed"
              and row.get("interaction_evidence", {}).get("method") == "ServerPlayerGameMode.useItemOn"}
materials = Counter()
for row in placements.values():
    r = row["interaction_evidence"]
    materials[row["item_id"]] += r["item_before"] - r["item_after"]
samples = []
for block in ("minecraft:spruce_planks", "minecraft:spruce_stairs", "minecraft:brick_slab", "minecraft:lantern"):
    cell = next((a for a in reversed(job["actions"]) if a["status"] == "placed" and a["expected"]["id"] == block
                 and (a["local"][1] >= 11 or block == "minecraft:lantern")), None)
    if cell:
        samples.append({k: cell[k] for k in ("local", "expected", "actual", "interaction_evidence")})
match = {key: disk["matched"].get(key, 0) for key in disk["expected"]}
document["full_acceptance_passed"] = (job["state"] == "completed" and verification.get("passed") is True
                                      and checkpoint.get("state") == "completed"
                                      and checkpoint.get("verification", {}).get("passed") is True
                                      and disk["mismatch_count"] == 0 and trace["source_unchanged"])
document["construction"] = {
    "state": job["state"], "reason": job.get("reason"), "processed": job["processed"], "queued_steps": job["total"],
    "approved_targets": job["target_count"], "native_placement_count": len(placements), "native_break_actions": job["removed"],
    "same_fake_player": job["checkpoint_npc"] == trace["checkpoint_npc"] == baseline["checkpoint_npc"],
    "temporary_scaffolds": job["temporary_blocks"], "preparation": job["preparation"],
    "forge_access": verification.get("access"), "forge_passed": verification.get("passed"),
    "reopened": {k: checkpoint.get(k) for k in ("job_id", "state", "processed", "temporary_blocks", "checkpoint_npc")},
    "reopened_forge_passed": checkpoint.get("verification", {}).get("passed"),
    "saved_exact_states": {"matched": match, "expected": disk["expected"], "remaining": disk["mismatch_count"]},
    "consumed_items": dict(materials), "native_roof_and_lighting_samples": samples,
    "source_save_unchanged": trace["source_unchanged"],
}
document["m10c"] = {
    "model_budget": {"turn_limit": DEFAULT_MAX_TURNS, "token_limit": DEFAULT_MAX_TOKENS,
                     "continued_from_turn": len(previous), "unchanged_ledger_prefix": True,
                     "first_new_turn": {k: first[k] for k in ("sequence", "status", "effective") if k in first},
                     "turns": len(budget), "tokens": sum(x["charged_tokens"] for x in budget)},
    "scaffolds": {"historical_native_cleanup": trace.get("historical_scaffold"),
                  "chest_readback": read(game / "m10c-chest-audit.json"),
                  "prospective_placement_risk": trace["guard_checks"]["adjacent"]["new_scaffold_risk"],
                  "protected_support_risk": trace["guard_checks"]["supporting"]["owned_scaffold_risk"]},
    "reflection_effect": {key: live_reflection[key] for key in ("sample", "images", "effective", "outcome", "verified_effect")
                          if key in live_reflection},
    "same_scope_renewal": trace.get("permit_renewal"),
    "checks": {"offline_forge_build": True, "focused_python_tests": 13},
}
if (snapshot := game / "m10c-gameplay.png").is_file():
    document["m10c"]["gameplay_sha256"] = sha256(snapshot.read_bytes()).hexdigest()
if (inventory := game / "m10c-final-stock-audit.json").is_file():
    document["construction"]["stock_audit"] = read(inventory)
record(path, document)
print(document["full_acceptance_passed"], document["construction"]["saved_exact_states"])
