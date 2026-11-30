"""Run the night acceptance in one marked BMC4 client, using the normal Architect runtime."""
from collections import Counter
from hashlib import sha256
import json
import os
from os import environ
from pathlib import Path
import socket
from subprocess import CREATE_NO_WINDOW, DEVNULL, Popen, STDOUT, TimeoutExpired, run as run_process
import sys
from tempfile import TemporaryDirectory, gettempdir, mkdtemp
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_paths import BMC4_PACK, RUNS  # noqa: E402

from medieval_house_acceptance import capture, pack_stock, record, spectator, stop_client
from src.architect.codex_budget import CodexBudget
from src.architect.codex_sdk import auth_summary, inspect_config, require_safe_config, sdk_config
from src.architect.runtime import SessionStore
from src.construction.client import BridgeClient
from src.core.building import Building
from src.renderers.views import preview_for
from tests.builder_upgrade_smoke import projection, world
from tests.companion_smoke import fixture, items
from tests.m1_smoke import require, wait_for
from tests.m5_a_smoke import PlayerChat
from tools.m1_client import ROOT, TEST_ROOT, BRIDGE_JAR, PLAYERS_JAR, configure_world, launch_client

QUERY = "@Builder 请查一下现场的任务、NPC 和材料状态。这里正在建什么，Builder 现在能开工吗？"
PROMPT = ("@Builder 帮我在这块地上建一栋漂亮的中世纪风格小屋。要有完整的人字屋顶、入口、窗户和简单室内装饰。"
          "以云杉木和深色木材为主，可以合理使用 BMC4 中已有的建筑材料。你根据现场空间自己确定布局，先给我看预览，确认以后再施工。")


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sdk_check(run):
    from openai_codex import Codex
    from openai_codex.generated.v2_all import ThreadStartParams
    from src.architect.codex_provider import CodexProvider
    from src.architect.codex_sdk import safe_failure
    try:
        with Codex(sdk_config(run)) as codex:
            auth = auth_summary(codex.account(refresh_token=False))
            require(auth.get("mode") == "chatgpt", "A ChatGPT login is required by the existing Codex provider")
            require_safe_config(inspect_config(codex._client, run))
            provider = CodexProvider()
            started = codex._client.thread_start(ThreadStartParams(
                cwd=str(run), ephemeral=True, model=provider.model, model_provider="openai",
                config={"model_reasoning_effort": provider.effort}, sandbox="read-only", approval_policy="never",
            ))
            facts = {}
            provider.verify_thread(started, facts)
            print(f"SDK thread verified with {facts['effective']['instruction_sources']} inherited files.", flush=True)
            return auth
    except Exception as error:
        print(f"SDK preflight failed {safe_failure(error)}", flush=True)
        raise RuntimeError("Codex SDK account/config preflight failed") from None


def runtime(run, source):
    with (run / "runtime.log").open("ab") as log:
        return Popen(
            [sys.executable, "-B", "-m", "src.architect",
             "--provider", "codex", "--timeout", "100", "--config", str(run / "config/mcaibuilder-architect.json"),
             "--instance", str(source), "--project-root", str(ROOT),
             "--codex-max-turns", "65", "--codex-max-tokens", "230000",
             "--codex-budget-log", str(run / "codex-turns.sqlite3"),
             "--stop-file", str(run / "runtime-stop")],
            cwd=ROOT, env={**environ, "MC_AI_BUILDER_PROFILE": "1"},
            stdin=DEVNULL, stdout=log, stderr=STDOUT, creationflags=CREATE_NO_WINDOW,
        )


def player_reply(child, chat, text, predicate, seconds):
    offset = len(chat.messages())
    chat.submit(child, text)

    def check():
        lines = chat.messages()[offset:]
        for line in lines:
            if any(word in line for word in ("模型服务", "模型输出未", "模型额度", "Agent 未连接")):
                raise RuntimeError(f"Architect replied with a model error: {line}")
            if "收到，正在处理" not in line and predicate(line):
                return lines
        return None

    return wait_for(child, check, f"Builder reply to {text}", seconds=seconds)


def prep_stock(child, run, plan, report):
    stock = Counter({name: row["required"] for name, row in report["supply"]["requirements"].items() if row["required"]})
    require(stock, "Forge provided a physical bill of materials")
    cells = [world(plan, row["local"]) for row in plan["actions"]]
    lo_x, hi_z = min(p[0] for p in cells), max(p[2] for p in cells)
    receipts = []
    for i, cargo in enumerate(pack_stock(stock)):
        pos = [max(2, lo_x) + i * 3, -60, hi_z + 4]
        contents = fixture(child, run, "mod_chest", pos, block_id="quark:spruce_chest", items=items(cargo))
        require(contents["stock"] == cargo, "The Quark container holds the precise required materials")
        receipts.append({"position": pos, "stock": dict(cargo)})
    return receipts


def follow(child, run, bridge):
    previous = None
    last_advance = monotonic()
    last_log = 0
    highest = 0
    while child.poll() is None:
        status = bridge.status()
        job = status["job"]
        cursor = (job["processed"], job["state"], job.get("reason"))
        highest = max(highest, job["temporary_blocks"])
        now = monotonic()
        if cursor != previous:
            if previous is None or previous[0] != cursor[0]:
                last_advance = now
            if now - last_log >= 35 or previous is None or previous[1:] != cursor[1:]:
                print(f"Build {cursor[0]}/{job['total']} {cursor[1:]} temporary={job['temporary_blocks']}", flush=True)
                last_log = now
            record(run / "progress.json", status)
            previous = cursor
        if job["state"] in {"completed", "failed", "cancelled"} or (run / "stop-after-checkpoint").exists():
            return bridge.progress(), highest
        if now - last_advance >= 450:
            return bridge.progress(), highest
        sleep(2)
    raise RuntimeError(f"Minecraft exited during construction ({child.returncode})")


def exercise(run, *, resume=False):
    source = Path(environ["USERPROFILE"]) / "Desktop/PCL2-214-Test/.minecraft/versions/BMC4"
    pack = BMC4_PACK
    java = Path(environ["APPDATA"]) / ".minecraft/runtime/java-runtime-gamma-snapshot"
    require((pack / ".mcaibuilder-test").is_file(), "Expected the existing isolated BMC4 pack")
    count = sum(not jar.name.startswith("mcaibuilder-bridge-") and jar.name != PLAYERS_JAR.name for jar in (pack / "mods").glob("*.jar"))
    require(count == 387, f"Expected the full 387-mod mirror, found {count}")
    trace = read(run / "construction-acceptance.json") or read(run / "acceptance.json") or {"passed": False, "pack_jars": count, "provider": "codex"}
    trace.pop("error", None)
    trace["account"] = sdk_check(run)
    print(f"Official SDK account and tool restrictions verified. Test world {run}", flush=True)
    if (run / "config/mcaibuilder.json").is_file():
        config = run / "config/mcaibuilder.json"
        port = read(config)["port"]
    else:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        config = configure_world(run, port, architect=True, survival=True)
        settings = read(config)
        settings.update(area={"min": [0, -64, 0], "max": [63, -32, 63]}, npc_spawn=[30, -60, 33])
        record(config, settings)
    child = agent = None
    try:
        child = launch_client(java, source, run, port, bmc4=True, pack_source=pack, smoke=True, m4_smoke=True,
                              m5_smoke=True, managed=True, project_root=ROOT, hide_console=True)
        bridge = BridgeClient(config, timeout=10)
        first_status = wait_for(child, bridge.status, "full BMC4 integrated server", seconds=630)
        print("BMC4 integrated server ready.", flush=True)
        agent = runtime(run, source)
        chat = PlayerChat(run)
        wait_for(child, lambda: bridge.health().get("architect_runtime_online") and bridge.health().get("architect_player_online"), "Architect runtime and test player")
        if "approval_chat" not in trace:
            fixture(child, run, "camera", [20, -60, 30], look=[25, -60, 20])
            trace["initial_world"] = bridge.status()
            trace["status_question"] = QUERY
            trace["status_reply"] = player_reply(child, chat, QUERY, lambda line: "Builder" in line, 190)
            ledger = CodexBudget(run / "codex-turns.sqlite3", 65, 230000)
            recent = ledger.records()
            require(any(row["status"] == "completed" for row in recent), "A real Codex turn answered the live query")
            print(f"Live status answer {trace['status_reply']}", flush=True)
            trace["building_request"] = PROMPT
            record(run / "acceptance.json", trace)
            trace["review_chat"] = player_reply(child, chat, PROMPT, lambda line: "[批准]" in line, 340)
            paths = list((run / "architect-previews").glob("*/construction-plan.json"))
            require(len(paths) == 1, f"Expected a single new model-authored candidate, found {len(paths)}")
            plan = read(paths[0])
            plan_id = plan["plan_id"]
            store = SessionStore(run / "architect-previews")
            project = store.design(plan_id)["project_name"]
            require(project, "The model's new building was archived as a project")
            folder = paths[0].parent
            report = wait_for(child, lambda: read(folder / "review.json"), "Forge review report")
            require(not report["counts"]["conflict"] and not bridge.status().get("job"), "The review is legal and pending approval")
            archive = ROOT / "projects" / project / "building.json"
            model = Building.read(archive)
            plan_cells = {tuple(row["local"]): (row["id"], row["properties"]) for row in plan["actions"]}
            require(plan_cells == {pos: (block.state.block_id, dict(block.state.properties))
                                   for pos, block in model.blocks.items()}, "Approved proposal and archive describe the same blocks")
            output = ROOT / "previews" / project
            preview = preview_for(project, model, name=project)
            record(run / "construction-plan.json", plan)
            trace.update(project=project, review_sha256=report["review_sha256"],
                         project_blueprint=str(archive), preview=str(output), target_cells=len(model.blocks),
                         origin=plan["origin"], rotation=plan["rotation"])
            record(run / "acceptance.json", trace)
            print(f"Forge staged {len(model.blocks)} target cells. Rendering {output}", flush=True)
            ghost = projection(child, run, world(plan, list(model.blocks)[len(model.blocks) // 2]))
            require(ghost["ghost_cells"] == len(model.blocks) and ghost["projection"] and not ghost["collides"],
                    "The real client projected the reviewed states without collision")
            trace["ghost"] = ghost
            check = wait_for(child, lambda: read(output / "verification.json"), "the real multi-view Blender render", seconds=340)
            require(check["building_sha256"] == sha256(archive.read_bytes()).hexdigest()
                    and all((output / name).is_file() for name in preview.files),
                    "The preview is verified against the exact archived blueprint")
            trace["blender_verification"] = check
            record(run / "acceptance.json", trace)
            print(f"Preview ready for visual review. Test session {run}", flush=True)
            # The controller visually reviews the Blender views before signaling this plan ID.
            wait_for(child, lambda: (run / "approve-reviewed.txt").is_file(), "local authorized review decision", seconds=1500)
            require((run / "approve-reviewed.txt").read_text(encoding="utf-8-sig").strip() == plan_id,
                    "The review decision must match the current candidate")
            trace["stock"] = prep_stock(child, run, plan, report)
            trace["stock_chat"] = chat.send(child, "材料齐了", "附近库存够用", timeout=65)
            require(not bridge.status().get("job"), "Stocking does not approve construction")
            trace["approval_chat"] = chat.send(child, "/architect approve " + plan_id, "已批准 V1", timeout=65)
            require(bridge.status()["job"]["job_id"] == plan_id, "Forge started the reviewed candidate through the player approval")
            trace["ghost_after_approval"] = projection(child, run, world(plan, list(model.blocks)[len(model.blocks) // 2]))
            require(trace["ghost_after_approval"]["ghost_cells"] == 0, "The approved preview cleared on the actual client")
            record(run / "acceptance.json", trace)
            spectator(child, chat, run)
        else:
            resume_job = first_status.get("job")
            trace["resumed_from"] = resume_job
            require(resume_job, "The previous checkpoint must be loaded")
            if resume_job["state"] == "paused" and resume_job.get("reason") in {"paused_by_request", "server_stopping", "restart_verification"}:
                chat.submit(child, "/architect resume")
        finished, highest = follow(child, run, bridge)
        record(run / "forge-final.json", finished)
        job = finished["job"]
        trace.update(state=job["state"], processed=job["processed"], total=job["total"],
                     placed=job["placed"], reason=job.get("reason"), peak_scaffolds=max(highest, trace.get("peak_scaffolds", 0)),
                     temporary_blocks=job["temporary_blocks"], supply_trips=job["supply"]["trips"])
        if job["state"] == "completed":
            verification = job["verification"]
            trace["passed"] = (verification["passed"] and verification["matched"] == trace["target_cells"]
                               and len(verification["target_states"]) == trace["target_cells"] and not job["temporary_blocks"])
            trace["forge_matched"] = verification["matched"]
            from night_builder_finish import verify_consumption
            stock = Counter()
            for chest in trace["stock"]:
                stock.update(chest["stock"])
                remaining = fixture(child, run, "read", chest["position"])
                require(not remaining.get("stock"), "The real Quark chest is empty after construction")
            trace["material_audit"] = verify_consumption(job, stock)
            plan = read(run / "construction-plan.json")
            center = [int(x) for x in plan["origin"]]
            fixture(child, run, "camera", [center[0] - 10, center[1] + 4, center[2] - 11],
                    look=[center[0], center[1] + 3, center[2]])
            try:
                capture(child, run, run / "finished-cottage.png")
            except TimeoutError:
                pass
        print(f"Build stopped at {job['processed']}/{job['total']} {job['state']} {job.get('reason')}", flush=True)
    except Exception as error:
        trace["error"] = f"{type(error).__name__}: {error}"
        record(run / "acceptance.json", trace)
        print(trace["error"], flush=True)
        if child and child.poll() is None and (run / "saves/m1-construction/level.dat").is_file():
            print("Holding the isolated session for diagnosis.", flush=True)
            deadline = monotonic() + 900
            while child.poll() is None and not (run / "stop-after-checkpoint").is_file() and monotonic() < deadline:
                sleep(2)
        raise
    finally:
        if agent and agent.poll() is None:
            (run / "runtime-stop").touch()
            try:
                agent.wait(timeout=14)
            except TimeoutExpired:
                agent.terminate()
        if child:
            trace["client_exit"] = stop_client(child, run)
        record(run / "acceptance.json", trace)


if __name__ == "__main__":
    if len(sys.argv) >= 2:
        game = Path(sys.argv[1]).resolve(strict=True)
        require(game.is_relative_to(TEST_ROOT.resolve()) and (game / ".mcaibuilder-test").is_file(),
                "Only a marked test world in mc-test can be resumed")
        (game / "runtime-stop").unlink(missing_ok=True)
        (game / "stop-after-checkpoint").unlink(missing_ok=True)
        if "--isolated-profile" in sys.argv:
            exercise(game, resume=True)
        else:
            source_profile = Path(environ.get("CODEX_HOME") or Path.home() / ".codex")
            existing_sign_in = (source_profile / "auth.json").resolve(strict=True)
            # The temporary SDK profile excludes UI instructions. The SDK follows the
            # access-controlled credential link. This runner never reads its contents.
            with TemporaryDirectory(prefix="mc-builder-codex-") as directory:
                profile = Path(directory).resolve(strict=True)
                require(profile.parent == Path(gettempdir()).resolve(strict=True), "Expected a private temporary profile")
                (profile / "auth.json").symlink_to(existing_sign_in)
                result = run_process([sys.executable, "-B", "-u", __file__, str(game), "--isolated-profile"],
                                     env={**environ, "CODEX_HOME": str(profile)})
                raise SystemExit(result.returncode)
    else:
        exercise(Path(mkdtemp(prefix="llm-cottage-", dir=RUNS)))


