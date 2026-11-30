"""Exercise M11 in one new isolated BMC4 copy using the actual player and worker."""
from pathlib import Path
import json
import os
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from m10_live import choose, chests, fixture, record, read
from src.architect.codex_provider import CodexProvider
from src.architect.runtime import Runtime, SessionStore
from src.assets.projects import ProjectLibrary
from src.core.building import write_json
from tests.m1_smoke import require, wait_for
from tests.m6_c_smoke import CopyGame, synthetic_copy
from tests.m6_d_smoke import agent
from tests.m7_a_smoke import freeze_mob_edits
from tests.m7_q_smoke import grant
from tools.world_copy import file_manifest

ROOT = Path(__file__).resolve().parents[2]
GAME = Path(sys.argv[1]).resolve()
PORT = 18921
DESIGN = ("/architect design 在这里自主设计一座原创山地庄园，要有庭院、圆形或曲线塔楼、分层屋顶、"
          "两层以上空间、实际楼梯、通向地面的入口以及随自然坡地变化的永久基础。"
          "规模超过4096格且尽量达到8000格，勿用实体填充凑数。充分使用曲线或field表达不规则形体。"
          "选用实际可施工材料；先主动请求Blender preview观察试稿并根据图决定是否改进，然后提交供我审批。")


class RecoveryRuntime(Runtime):
    def _handle(self, request):
        previous = os.environ.get("M11_RECOVER_PREVIEW")
        if previous and request.get("terrain_design") == "new" and request.get("message") == DESIGN.split(" ", 2)[2]:
            folder = self.store.directory(self.proposal_id(request["request_id"]))
            journal = folder / "design-decisions.json"
            if not journal.exists():
                rows = read(Path(previous) / "design-decisions.json")
                report = read(Path(previous) / "model-preview-3" / "review.json")
                require(rows and rows[-1]["decision"]["action"] == "preview"
                        and report["counts"]["conflict"] == 0, "Recover only the model-authored Forge-checked trial")
                write_json(journal, rows)
        return super()._handle(request)


class Game(CopyGame):
    def runtime(self, provider):
        return RecoveryRuntime(self.client, provider, SessionStore(self.world / "architect-previews"),
                       self.settings["instance"], self.settings["blender"], projects=ProjectLibrary(ROOT),
                       parallel_planning=True)


def evidence(game, data):
    record(game / "m11-evidence.json", data)


def prepare():
    marker = synthetic_copy(GAME)
    baseline = file_manifest(Path(marker["source_world"]), world=True)
    provider = CodexProvider(timeout=110, budget_log=GAME / "m11-codex.sqlite3")
    trace = read(GAME / "m11-evidence.json") or {"passed": False, "game": str(GAME), "source_unchanged": False}
    try:
        with Game(GAME, PORT) as run:
            print("Isolated BMC4 ready", flush=True)
            terrain, player = run.terrain()
            site = trace.get("site") or choose(terrain, player)
            trace["site"] = site
            fixture(run.child, "field", position=site["player"])
            freeze_mob_edits(run)
            run.chat.submit(run.child, "/gamerule randomTickSpeed 0")
            current = run.bridge.health()["site_authorization"]
            if current.get("approved"):
                require(current["area"] == site["area"] and current["origin"] == site["origin"],
                        "Reuse only the previously approved test site")
                trace["authorization"] = current
            else:
                trace["authorization"] = grant(run, site, "terrain", minutes=480)
            evidence(GAME, trace)
            with agent(run, provider):
                start = len(run.chat.messages())
                run.chat.submit(run.child, DESIGN)
                def ready():
                    messages = run.chat.messages()[start:]
                    if any(term in line for line in messages for term in
                           ("未通过 Forge 场地检查", "模型输出未通过", "模型服务", "模型额度", "没能整理出")):
                        raise RuntimeError(messages[-1])
                    if not any("Blender 最终预览" in line for line in messages):
                        return None
                    folders = [p for p in (GAME / "architect-previews").iterdir()
                               if p.is_dir() and (p / "preview-manifest.json").is_file()]
                    return max(folders, key=lambda p: p.stat().st_mtime_ns) if folders else None
                folder = wait_for(run.child, ready, "real model's Blender review", seconds=3600)
                plan, report = read(folder / "construction-plan.json"), read(folder / "review.json")
                decisions = read(folder / "design-decisions.json")
                sections = [s for row in decisions for s in (row["decision"].get("sections") or [])]
                modes = {m.get("mode") for s in sections for m in s["modules"]}
                trace.update(folder=str(folder), plan_id=plan["plan_id"], blocks=len(plan["actions"]),
                             modes=sorted(modes), reflection=read(folder / "reflection.json"),
                             model_decisions=len(decisions), counts=report["counts"])
                evidence(GAME, trace)
                print(f"Design ready: {len(plan['actions'])} blocks, modes {sorted(modes)}", flush=True)
                require(len(plan["actions"]) > 4096, "M11 needs an approved blueprint larger than 4096")
                require(bool(modes & {"curve", "field"}), "The model chose parameterized geometry")
                require(any(row["decision"]["action"] == "preview" for row in decisions), "The model requested a Blender preview")
                require(report["counts"]["conflict"] == 0, "Forge checked the entire site")
                trace["warehouses"] = chests(run, terrain, site, plan, report)
                run.chat.send(run.child, "/architect approve " + plan["plan_id"], "已批准 V")
                evidence(GAME, trace)
                print("Approved; observing actual worker", flush=True)
                start_time = monotonic()
                last = None
                while monotonic() - start_time < 1800:
                    state = run.bridge.status()
                    job = state.get("job") or {}
                    point = (job.get("state"), job.get("processed"), job.get("placed"), job.get("reason"))
                    if point != last:
                        print("Progress", point, flush=True)
                        last = point
                    if job.get("placed", 0) >= 100:
                        break
                    if job.get("state") in {"failed", "cancelled", "completed"}:
                        break
                    sleep(5)
                trace["before_pause"] = run.bridge.progress()
                evidence(GAME, trace)
                require(trace["before_pause"]["job"].get("placed", 0) > 0, "Fake Player placed real blocks")
                run.chat.submit(run.child, "/architect pause")
                paused = wait_for(run.child, lambda: s if (s := run.bridge.progress())["job"]["state"] == "paused" else None,
                                  "native pause", seconds=90)
                trace["paused"] = paused
                evidence(GAME, trace)
        print("Reopening same isolated copy", flush=True)
        with Game(GAME, PORT) as run:
            with agent(run, provider):
                reopened = run.bridge.progress()
                trace["reopened"] = reopened
                require(reopened["job"]["job_id"] == trace["plan_id"], "Same approved plan after restart")
                run.chat.submit(run.child, "/architect resume " + trace["plan_id"])
                before = reopened["job"].get("placed", 0)
                progressed = wait_for(run.child, lambda: s if (s := run.bridge.progress())["job"].get("placed", 0) > before else None,
                                      "placement after restart", seconds=600)
                trace["resumed"] = progressed
                run.chat.submit(run.child, "/architect pause")
                trace["final"] = wait_for(run.child, lambda: s if (s := run.bridge.progress())["job"]["state"] == "paused" else None,
                                          "final pause", seconds=90)
                evidence(GAME, trace)
    finally:
        trace["source_unchanged"] = file_manifest(Path(marker["source_world"]), world=True) == baseline
        evidence(GAME, trace)


if __name__ == "__main__":
    prepare()
