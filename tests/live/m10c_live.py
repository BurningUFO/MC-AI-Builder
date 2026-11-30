"""Continue only the already approved V4 on the isolated BMC4 checkpoint."""

from pathlib import Path
import re
import sqlite3
import sys
from time import monotonic, sleep, time

from live_paths import M10_WORLD
from m10_live import (PORT, ROOT, Run, agent, audit_disk, capture, file_manifest, fixture,
                      read, record, require, sdk_check, synthetic_copy)
from src.architect.codex_provider import CodexProvider


JOB = "9723d278-e773-5c83-a4e3-c5b504e58d5d"
SCAFFOLD = (253, 80, 29)
CHEST = (254, 80, 29)
BOOTSTRAP = ('/architect plan 请按新 Forge 给出的合法恢复操作清理旧检查点中的脚手架，等实际回执。'
             '然后直接以 execute_group 执行已批准的 next 屋顶及收尾工序，遇到新的真实问题再调整。')


def shot(run, output):
    run.chat.submit(run.child, "/gamemode spectator")
    run.chat.submit(run.child, "/weather clear 300")
    run.chat.submit(run.child, "/time set noon")
    run.chat.submit(run.child, "/tp @s 269 101 21 facing 255 89 37")
    sleep(12)
    capture(run.child, run.world, output)


def nearby(run):
    rows = fixture(run.child, "snapshot", area={"min": [248, 78, 21], "max": [270, 102, 33]})["blocks"]
    actual = {tuple(row["pos"]): {"id": row["id"], "properties": row["properties"]} for row in rows}
    return {name: actual.get(pos, {"id": "minecraft:air", "properties": {}})
            for name, pos in (("scaffold", SCAFFOLD), ("chest", CHEST), ("chest_floor", (254, 79, 29)))}


def renew(run, job):
    before = run.bridge.health()["site_authorization"]
    if before["worksite"]["expires_at_ms"] - time() * 1000 > 2 * 60 * 60 * 1000:
        return None
    run.chat.send(run.child, "/architect site autonomy terrain 480", "已标记自主权限")
    choices = run.chat.send(run.child, "/architect site review", "[批准施工区 ")
    nonce = next(re.search(r"\[批准施工区 ([a-f0-9-]{36})\]", row)[1] for row in choices if "[批准施工区 " in row)
    require(nonce != before["authorization"], "renewal uses a fresh review challenge")
    run.chat.send(run.child, "/architect site confirm " + before["authorization"], "施工区确认已过期")
    run.chat.send(run.child, "/architect site confirm " + nonce, "施工区已批准续期")
    after = run.bridge.health()["site_authorization"]
    reopened = run.bridge.status()["job"]
    require(all(after[k] == before[k] for k in ("authorization", "area", "origin", "spawn", "warehouse_approved"))
            and after["worksite"]["expires_at_ms"] > before["worksite"]["expires_at_ms"]
            and all(reopened[k] == job[k] for k in ("job_id", "checkpoint_npc", "building_version", "processed")),
            "signed same-scope expiry renewal preserved the approved job and checkpoint")
    return {"scope_preserved": True, "rejected_old_confirmation": True,
            "before_expiry": before["worksite"]["expires_at_ms"], "after_expiry": after["worksite"]["expires_at_ms"],
            "processed": job["processed"], "warehouse_preserved": after["warehouse_approved"]}


def follow(run, trace, provider):
    start = last_change = monotonic()
    before = last = None
    while run.child.poll() is None:
        state = run.bridge.status()
        job = state["job"]
        require(job["job_id"] == JOB and job["checkpoint_npc"] == trace["checkpoint_npc"], "same task and Fake Player")
        now = monotonic()
        key = (job["processed"], job["state"], job.get("reason"), job["temporary_blocks"])
        if key != before:
            if before is None or key[0] != before[0] or key[3] != before[3]:
                last_change = now
            before = key
        old_recovery = trace.get("historical_scaffold", {})
        outcome = job.get("planning", {}).get("last_action", {})
        if "before" in old_recovery and "after" not in old_recovery and outcome.get("strategy") == "scaffold_descent" and outcome.get("status") == "completed":
            old_recovery["after"] = nearby(run)
            old_recovery["outcome"] = outcome
            require(old_recovery["after"]["scaffold"]["id"] == "minecraft:air"
                    and old_recovery["before"]["chest"] == old_recovery["after"]["chest"],
                    "native cleanup cleared the tracked dirt and left its neighbor intact")
            record(run.world / "m10c-acceptance.json", trace)
        if last is None or now - last >= 40 or (job["state"] in {"failed", "completed", "cancelled"}):
            last = now
            print(f'{job["processed"]}/{job["total"]} {job["state"]} {job.get("reason")} '
                  f'+{provider.turns_started} turns temporary={job["temporary_blocks"]} ({now-start:.0f}s)', flush=True)
            record(run.world / "m10c-progress.json", state)
        if job["state"] in {"completed", "failed", "cancelled"} or now - last_change > 520 or (run.world / '.m10c-save').is_file():
            return run.bridge.progress()
        sleep(2)
    raise RuntimeError("The isolated Minecraft client exited before recording a checkpoint.")


def exercise(p, attach=None):
    marker = synthetic_copy(p)
    source = Path(marker["source_world"])
    baseline = file_manifest(source, world=True)
    original = read(p / "m10-acceptance.json")
    trace = read(p / "m10c-acceptance.json") or {"job_id": JOB, "checkpoint_npc": original["last_job"]["checkpoint_npc"]}
    provider = CodexProvider(timeout=110, budget_log=p / "m10-codex.sqlite3")
    before = provider.budget.records()
    require(len(before) >= 100 and before[99]["sequence"] == 100, "retained the original 100-turn ledger")
    print('Reusing ledger', len(before), sum(row['charged_tokens'] for row in before),
          'limits', provider.max_turns, provider.budget.max_tokens, flush=True)
    (p / ".m10c-save").unlink(missing_ok=True)
    if attach is None:
        (p / ".mcaibuilder-stop").unlink(missing_ok=True)
    try:
        with Run(p, PORT, attach) as run:
            s = run.bridge.progress()
            j = s["job"]
            require(j["job_id"] == JOB and j["building_version"] == 4 and j["processed"] >= 1652
                    and j["checkpoint_npc"] == trace["checkpoint_npc"], "restored only the approved V4")
            trace["reopened_at"] = {k: j.get(k) for k in ("state", "processed", "placed", "reason", "temporary_blocks")}
            trace["start_turns"] = len(before)
            if j["reason"] == "protected_facility" and j["temporary_blocks"] == 1 and "historical_scaffold" not in trace:
                trace["historical_scaffold"] = {"before": nearby(run)}
            if "after" in trace.get("historical_scaffold", {}) and "guard_checks" not in trace:
                adjacent = fixture(run.child, "scaffold_guard", position=SCAFFOLD)
                supporting = fixture(run.child, "scaffold_guard", position=(254, 79, 29))
                require(adjacent["actual"]["id"] == "minecraft:air" and adjacent["new_scaffold_risk"] == "protected_facility"
                        and not adjacent.get("owned_scaffold_risk"), "reject a new scaffold where historical cleanup was proved safe")
                require(supporting["actual"]["id"] == "minecraft:grass_block"
                        and supporting["owned_scaffold_risk"] == "protected_facility" and supporting["blocker"] == list(CHEST),
                        "the existing chest and its underlying support remain protected")
                trace["guard_checks"] = {"adjacent": adjacent, "supporting": supporting}
            if len(sys.argv) > 1 and sys.argv[1] == "--renew" and (permit := renew(run, j)):
                trace["permit_renewal"] = permit
            record(p / "m10c-acceptance.json", trace)
            with agent(run, provider):
                if j["state"] == "paused":
                    if j.get("reason") == "paused_by_request":
                        run.chat.submit(run.child, "/architect resume " + JOB)
                    hint = BOOTSTRAP if j["temporary_blocks"] and (j.get("reason") == "protected_facility"
                            or str(j.get("reason")).startswith("scaffold_cleanup")) else (
                        "/architect plan 继续已批准的 V4。旧供料箱邻位的脚手架已核对拆除。请执行 execute_group next，"
                        "新版 Forge 会在当前批准层与分组内优先利用同一站位。遇到新回执再调整。")
                    run.chat.submit(run.child, hint)
                final = follow(run, trace, provider)
                record(p / "m10c-forge.json", final)
                trace["stopped"] = {key: final["job"].get(key) for key in ("state", "processed", "placed", "reason", "temporary_blocks")}
                trace["forge_passed"] = bool(final["job"].get("verification", {}).get("passed"))
                if not (p / '.m10c-save').is_file() or trace["forge_passed"]:
                    try:
                        shot(run, p / "m10c-gameplay.png")
                    except (AssertionError, TimeoutError):
                        pass
        trace["source_unchanged"] = baseline == file_manifest(source, world=True)
        trace["disk_audit"] = audit_disk(p, original)
        record(p / "m10c-disk-audit.json", trace["disk_audit"])
        after = provider.budget.records()
        require(after[:len(before)] == before, "previous ledger entries were retained byte-for-byte in stored fields")
        trace["turns"] = len(after)
        trace["tokens"] = sum(row["charged_tokens"] for row in after)
    finally:
        record(p / "m10c-acceptance.json", trace)


if __name__ == "__main__":
    game = Path(read(M10_WORLD)["game"])
    attach = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] != "--renew" else None
    if attach is None:
        sdk_check(game)
    exercise(game, attach)
