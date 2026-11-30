"""Resume a copy of the 507-step Medieval House checkpoint using the production Codex runtime."""
import json
from os import environ
from pathlib import Path
from shutil import copytree, ignore_patterns
import socket
from subprocess import run as run_process
import sys
from tempfile import TemporaryDirectory, gettempdir, mkdtemp
from time import monotonic, sleep

from live_paths import BMC4_PACK, RUNS, legacy
from night_builder_live import (
    ROOT, TEST_ROOT, BridgeClient, PlayerChat, configure_world, launch_client, fixture, read, record,
    require, runtime, sdk_check, stop_client, wait_for,
)

CHECKPOINT = legacy("medieval-house-full-bmc4-h62bp7sh") / "checkpoint/m1-construction"


def exercise(game):
    trace = {"checkpoint": "medieval-house-full-bmc4-h62bp7sh", "historical_cursor": 507, "reached": False}
    trace["account"] = sdk_check(game)
    root = TEST_ROOT.resolve(strict=True)
    checkpoint = CHECKPOINT.resolve(strict=True)
    require(checkpoint.is_relative_to(root) and game.is_relative_to(root), "Use only the dedicated test save")
    baseline = read(checkpoint / "data/mcaibuilder-journal.json")["current"]
    require((baseline["processed"], baseline["source_project"], baseline["total"]) == (507, "medieval_house", 1478),
            "The 507-step Medieval House checkpoint is the only source")
    beam = baseline["queue"][507:509]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    config = configure_world(game, port, architect=True, survival=True)
    settings = read(config)
    settings.update(area={"min": [0, -64, 0], "max": [63, -32, 63]}, npc_spawn=[30, -60, 33])
    record(config, settings)
    copytree(checkpoint, game / "saves/m1-construction", ignore=ignore_patterns("session.lock"))
    java = Path(environ["APPDATA"]) / ".minecraft/runtime/java-runtime-gamma-snapshot"
    source = Path(environ["USERPROFILE"]) / "Desktop/PCL2-214-Test/.minecraft/versions/BMC4"
    pack = BMC4_PACK
    child = agent = None
    try:
        print(f"Opening the 507-step checkpoint copy at {game}.", flush=True)
        child = launch_client(java, source, game, port, bmc4=True, pack_source=pack, smoke=True, m4_smoke=True,
                              m5_smoke=True, managed=True, project_root=ROOT, hide_console=True)
        bridge = BridgeClient(config, timeout=10)
        current = wait_for(child, bridge.status, "full BMC4 session with the old checkpoint", seconds=630)["job"]
        require(current["job_id"] == baseline["job_id"] and current["processed"] == 507 and current["state"] == "paused",
                "Forge should restore the exact unfinished job at 507")
        trace["restored"] = current
        record(game / "medieval-result.json", trace)
        agent = runtime(game, source)
        wait_for(child, lambda: bridge.health()["architect_runtime_online"] and bridge.health()["architect_player_online"],
                 "the Codex agent and isolated test player", seconds=70)
        chat = PlayerChat(game)
        trace["resume_chat"] = chat.send(child, "/architect resume", "已继续施工", timeout=55)
        previous = (507, current["state"], current.get("reason"))
        advanced_at = monotonic()
        deadline = advanced_at + 740
        furthest = 507
        while child.poll() is None and monotonic() < deadline:
            status = bridge.status()
            job = status["job"]
            current = job["processed"], job["state"], job.get("reason")
            if current != previous:
                record(game / "progress.json", status)
                if current[0] > furthest:
                    furthest = current[0]
                    advanced_at = monotonic()
                if current[1:] != previous[1:] or current[0] in (509, 520, 550):
                    print(f"Medieval House {current[0]}/{job['total']} {current[1:]} scaffolds={job['temporary_blocks']}", flush=True)
                previous = current
            if furthest >= 550 or job["state"] in ("completed", "failed", "cancelled") or monotonic() - advanced_at >= 300:
                break
            sleep(2)
        result = bridge.progress()
        record(game / "forge-checkpoint.json", result)
        job = result["job"]
        trace.update(checked_at=job["processed"], placed=job["placed"], state=job["state"], reason=job.get("reason"))
        if furthest > 507:
            trace["rear_beam"] = []
            for item in beam:
                received = fixture(child, game, "read", item["world"])["block"]
                trace["rear_beam"].append({"world": item["world"], "expected": item["expected"], "actual": received})
            trace["reached"] = furthest >= 509 and all(row["actual"] == row["expected"] for row in trace["rear_beam"])
        print(f"Historical cursor {trace['checked_at']}/{job['total']}, both rear beam segments matched: {trace['reached']}", flush=True)
    except Exception as error:
        trace["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        if agent and agent.poll() is None:
            (game / "runtime-stop").touch()
        if child:
            trace["client_exit"] = stop_client(child, game)
        if agent and agent.poll() is None:
            agent.terminate()
        record(game / "medieval-result.json", trace)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        run = Path(sys.argv[1]).resolve(strict=True)
        require(run.is_relative_to(TEST_ROOT.resolve()) and run.name.startswith("llm-medieval-") and not list(run.iterdir()),
                "Expected a new isolated copy")
        exercise(run)
    else:
        cottage = read(legacy("llm-cottage-voho1hw8") / "acceptance.json")
        require(cottage["passed"] and cottage["saved_matched"] == 441, "New-cottage acceptance must have passed")
        game = Path(mkdtemp(prefix="llm-medieval-", dir=RUNS))
        profile_root = Path(environ.get("CODEX_HOME") or Path.home() / ".codex")
        with TemporaryDirectory(prefix="mc-builder-codex-") as directory:
            profile = Path(directory).resolve(strict=True)
            require(profile.parent == Path(gettempdir()).resolve(strict=True), "Expected a private temporary profile")
            (profile / "auth.json").symlink_to((profile_root / "auth.json").resolve(strict=True))
            result = run_process([sys.executable, "-B", "-u", __file__, str(game)],
                                 env={**environ, "CODEX_HOME": str(profile)})
            raise SystemExit(result.returncode)

