"""Stage 2 end-to-end headless acceptance suite for M11《折岚庄园》across Track A, Track B, and Track C.

Constraints enforced throughout:
- MC_AI_BUILDER_RENDER_MODE=skip (0 Blender/GPU launches, 'bpy' never imported)
- 0 Minecraft launches, 0 external LLM API calls, 0 network sockets
- Real stateful Python <-> Java offline linkage via M11SimReportMain --interactive
"""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from src.architect import planning
from src.architect.persona import inventory_digest_from_supply
from src.architect.runtime import ArchitectClient, Runtime, SessionStore
from src.architect.terrain_design import infer_step_contracts, json_hash
from src.construction.plan import (
    PLAN_SCHEMA_V2,
    canonical_model_sha256,
    make_plan,
    read_action_contracts,
)
from src.core.building import Building, write_json
from src.core.contracts import (
    BuildPhase,
    ChatActionEnvelope,
    ChatActionKind,
    CursorProgress,
    ElevationDigest,
    InventoryDigest,
    StepContract,
    WorldDigest,
)
from src.renderers.revision_preview import RENDER_MODE_ENV
from tools.java_offline_test import (
    CACHE,
    FALLBACK_MAIN_CLASSES,
    MAIN_CLASSES,
    ROOT,
    find_java_home,
    offline_classpath_jars,
    offline_pure_sources,
)

FIXTURES = ROOT / "tests" / "fixtures" / "m11_manor"
FORBIDDEN_BINARIES = ("blender", "codex", "gradlew", "gradle", "curl", "wget")


def _assert_allowed_java_command(cmd) -> None:
    parts = [str(part) for part in (cmd if isinstance(cmd, (list, tuple)) else [cmd])]
    joined_lower = " ".join(parts).lower()
    exe_name = Path(parts[0]).stem.lower() if parts else ""
    if exe_name not in ("java", "javac"):
        raise AssertionError(f"Offline/No-GPU guardrail violated: forbidden subprocess {parts!r}")
    for token in FORBIDDEN_BINARIES:
        if token in exe_name:
            raise AssertionError(f"Forbidden binary {token!r} invoked in {parts!r}")
    if exe_name == "java" and "dev.mcaibuilder.bridge." not in " ".join(parts):
        raise AssertionError(f"Java subprocess must only run offline bridge classes, got {parts!r}")
    if "http://" in joined_lower or "https://" in joined_lower:
        raise AssertionError(f"Network URL forbidden in headless subprocess: {parts!r}")


def _resolve_offline_java_runtime(*, raw_run) -> tuple[Path, str]:
    """Locate JDK 17 and ensure pure-CPU contract/simulator classes are up-to-date."""
    jdk = find_java_home()
    exe_suffix = ".exe" if os.name == "nt" else ""
    javac = jdk / "bin" / f"javac{exe_suffix}"
    java = jdk / "bin" / f"java{exe_suffix}"
    jars = offline_classpath_jars()
    pure_sources = offline_pure_sources()

    sim_main = MAIN_CLASSES / "dev" / "mcaibuilder" / "bridge" / "sim" / "M11SimReportMain.class"
    newest_src = max(src.stat().st_mtime for src in pure_sources)
    use_main = sim_main.is_file() and sim_main.stat().st_mtime >= newest_src

    if use_main:
        classes_dir = MAIN_CLASSES
    else:
        classes_dir = FALLBACK_MAIN_CLASSES
        fallback_sim = classes_dir / "dev" / "mcaibuilder" / "bridge" / "sim" / "M11SimReportMain.class"
        if not fallback_sim.is_file() or fallback_sim.stat().st_mtime < newest_src:
            classes_dir.mkdir(parents=True, exist_ok=True)
            cp = os.pathsep.join(str(j) for j in jars)
            compile_cmd = [
                str(javac),
                "-encoding",
                "UTF-8",
                "--release",
                "17",
                "-cp",
                cp,
                "-d",
                str(classes_dir),
                *(str(src) for src in pure_sources),
            ]
            _assert_allowed_java_command(compile_cmd)
            raw_run(compile_cmd, cwd=ROOT, check=True)

    run_cp = os.pathsep.join([str(classes_dir), *(str(j) for j in jars)])
    return java, run_cp


class LiveJavaSimDaemon:
    """Stateful NDJSON client driving Java's CpuConstructionSimulator across V1 -> V2 hot-swap & restock."""

    def __init__(self, *, raw_popen, raw_run):
        java, run_cp = _resolve_offline_java_runtime(raw_run=raw_run)
        tmp_dir = CACHE / "tmp"
        home_dir = CACHE / "home"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        home_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.pop("JAVA_TOOL_OPTIONS", None)
        cmd = [
            str(java),
            "-ea",
            "-Dfile.encoding=UTF-8",
            "-Dsun.stdout.encoding=UTF-8",
            "-Dsun.stderr.encoding=UTF-8",
            f"-Duser.home={home_dir}",
            f"-Djava.io.tmpdir={tmp_dir}",
            "-cp",
            run_cp,
            "dev.mcaibuilder.bridge.sim.M11SimReportMain",
            "--interactive",
        ]
        _assert_allowed_java_command(cmd)
        self._proc = raw_popen(
            cmd,
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )

    def request(self, payload: dict) -> dict:
        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            stderr_out = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"Java simulator exited unexpectedly. stderr:\n{stderr_out}")
        resp = json.loads(line)
        if not resp.get("ok"):
            raise AssertionError(f"Java simulator error on op={payload.get('op')}: {resp.get('error')}")
        return resp

    def close(self) -> None:
        try:
            if self._proc.poll() is None:
                try:
                    self.request({"op": "quit"})
                except Exception:
                    self._proc.kill()
                finally:
                    self._proc.wait(timeout=5)
        finally:
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()


class HeadlessM11Provider:
    """Offline deterministic provider exercising:
    1) First-attempt north-gate 1-block stair step gap -> SpatialLinter interception -> repaired 5,973-block V1;
    2) Mid-construction Track B `replace_blocks` selector patch -> 24-cell stained-glass V2 revision.
    """

    model = "headless-m11-provider-v2"
    key = None

    def __init__(self, manor_blueprint: dict, *, inject_broken_first_attempt: bool = True):
        self.manor_blueprint = manor_blueprint
        self.inject_broken_first_attempt = inject_broken_first_attempt
        self.decide_calls: list[dict] = []
        self.terrain_calls: list[tuple[str, dict]] = []
        self._design_attempt = 0

    def decide(self, context: dict) -> dict:
        self.decide_calls.append(deepcopy(context))
        msg = context.get("message", "")
        if context.get("event") == "construction":
            return {
                "action": "chat",
                "message": "主体与蓝瓦坡顶均已封顶，仅剩书房 62 格云杉书架待补料后自动收尾。",
            }
        if any(tok in msg for tok in ("建到哪", "进度", "多少步")):
            return {"action": "get_construction_progress"}
        return {"action": "chat", "message": "收到，我在工地随时待命。"}

    def terrain_with_metrics(self, purpose: str, payload: dict, *, observation=None, previews=()):
        self.terrain_calls.append((purpose, deepcopy(payload)))
        effective = {"effective": {"model": self.model}}

        if purpose == "design":
            self._design_attempt += 1
            guidance = payload.get("inventory_guidance") or {}
            stocked = guidance.get("stocked_highlights") or {}
            assert "看米下锅" in guidance.get("policy", ""), "Missing 看米下锅 policy in pre-design guidance"
            assert stocked.get("quark:limestone_bricks", 0) >= 1081
            assert stocked.get("minecraft:spruce_planks", 0) >= 1225
            assert stocked.get("quark:blue_shingles", 0) >= 930
            assert "quark:spruce_bookshelf" in (guidance.get("deferrable_furnishings") or ())

            if self.inject_broken_first_attempt and self._design_attempt == 1:
                # Deliberately omit entry_stair_grade so north-gate last step at z=-8 has a 1-block jump gap!
                broken_sections = [
                    deepcopy(sec)
                    for sec in self.manor_blueprint["sections"]
                    if sec["id"] != "entry_stair_grade"
                ]
                return (
                    {
                        "action": "design",
                        "reason": "初稿：顺应 11 格高差布置灰岩台基与蓝瓦坡顶（故意漏掉北门末级踏步抬升）。",
                        "name": self.manor_blueprint["name"],
                        "placement": {
                            "origin": [0, 0, 0],
                            "rotation": self.manor_blueprint["rotation"],
                            "footprint": deepcopy(self.manor_blueprint["footprint"]),
                        },
                        "sections": broken_sections,
                        "excavation": deepcopy(self.manor_blueprint["excavation"]),
                        "landings": deepcopy(self.manor_blueprint["landings"]),
                        "observe": None,
                        "views": None,
                    },
                    effective,
                )

            if self.inject_broken_first_attempt:
                # Attempt 2: verify SpatialLinter structured feedback arrived, then return repaired 5,973-block manor
                validation_text = str(payload.get("validation") or "")
                assert "空间与结构预检未通过" in validation_text, f"Expected SpatialLinter header, got: {validation_text}"
                assert "entry_step_gap" in validation_text, f"Expected entry_step_gap defect, got: {validation_text}"
            return (
                {
                    "action": "design",
                    "reason": "已补齐北门 entry_stair_grade 踏步消除 1 格高差，灰岩台基、圆塔与蓝瓦屋顶随坡落位。",
                    "name": self.manor_blueprint["name"],
                    "placement": {
                        "origin": [0, 0, 0],
                        "rotation": self.manor_blueprint["rotation"],
                        "footprint": deepcopy(self.manor_blueprint["footprint"]),
                    },
                    "sections": deepcopy(self.manor_blueprint["sections"]),
                    "excavation": deepcopy(self.manor_blueprint["excavation"]),
                    "landings": deepcopy(self.manor_blueprint["landings"]),
                    "observe": None,
                    "views": None,
                },
                effective,
            )

        if purpose == "edit":
            # Track B surgical selector: swap round_tower light_blue_stained_glass -> blue_stained_glass
            return (
                {
                    "action": "edit",
                    "reason": "仅通过选择器将圆塔西侧与南侧窗玻璃更换为蓝色染色玻璃，保留已建结构与地形台基。",
                    "name": None,
                    "placement": None,
                    "sections": None,
                    "replace_blocks": [
                        {
                            "section": "round_tower",
                            "box": None,
                            "match": "*light_blue_stained_glass",
                            "where": None,
                            "block": "minecraft:blue_stained_glass",
                            "properties": None,
                        }
                    ],
                    "seam_override": None,
                    "excavation": None,
                    "landings": None,
                    "observe": None,
                    "views": None,
                },
                effective,
            )

        if purpose == "reflect":
            return (
                {
                    "action": "pass",
                    "reason": "北门踏步平顺衔接门槛，圆塔与主楼体量均衡。",
                    "name": None,
                    "placement": None,
                    "sections": None,
                    "excavation": None,
                    "landings": None,
                    "observe": None,
                    "views": None,
                    "issue": None,
                },
                effective,
            )

        raise AssertionError(f"Unexpected terrain_with_metrics purpose: {purpose}")


class HeadlessForgeBridge(ArchitectClient):
    """In-memory Forge bridge verifying Python <-> Java wire schema parity during design, revision, and stall polls."""

    def __init__(self, terrain_snapshot: dict, supply_snapshot: dict):
        self.token = "f" * 64
        self.timeout = 5.0
        self.terrain_snapshot = terrain_snapshot
        self.supply_snapshot = supply_snapshot
        self.calls: list[tuple[str, dict | None]] = []
        self.check_plans: list[dict] = []
        self.published_stages: list[tuple[str, dict, dict | None]] = []
        self.answers: list[dict] = []
        self.planning_finishes: list[dict] = []
        self.stall_offer: dict | None = None
        self.inherited_keep_on_revise: int = 0

    def _call(self, endpoint: str, body: dict | None = None, timeout: float | None = None):
        self.calls.append((endpoint, deepcopy(body)))
        if endpoint == "architect/survey":
            assert body and body.get("action") == "terrain_map"
            return {
                "site_origin": deepcopy(self.terrain_snapshot["site"]["origin"]),
                "min": deepcopy(self.terrain_snapshot["min"]),
                "max": deepcopy(self.terrain_snapshot["max"]),
                "surface_y": deepcopy(self.terrain_snapshot["surface_y"]),
                "surface_block": deepcopy(self.terrain_snapshot["surface_block"]),
                "features": deepcopy(self.terrain_snapshot["features"]),
                "relief": self.terrain_snapshot["relief"],
            }

        if endpoint == "architect/stage":
            assert body is not None
            mode = body["mode"]
            plan = body["plan"]
            assert plan.get("schema_version") == PLAN_SCHEMA_V2, "Expected Plan Contract v2 on terrain stage"
            if mode == "check":
                self.check_plans.append(deepcopy(plan))
            else:
                self.published_stages.append((mode, deepcopy(plan), deepcopy(body.get("design_review"))))

            total_targets = len(plan.get("actions", ()))
            keep_count = self.inherited_keep_on_revise if mode == "revise" else 0
            add_count = total_targets - keep_count
            foundation_count = len(plan.get("terrain", {}).get("foundation", ()))
            rot_steps = ((plan.get("rotation", 0) // 90) % 4)

            def _world_from_local(loc: list[int]) -> list[int]:
                lx, ly, lz = loc
                rx, rz = ((lx, lz), (-lz, lx), (-lx, -lz), (lz, -lx))[rot_steps]
                return [plan["origin"][0] + rx, plan["origin"][1] + ly, plan["origin"][2] + rz]

            changes = [
                {
                    "local": action["local"],
                    "world": _world_from_local(action["local"]),
                    "category": "keep" if idx < keep_count else "add",
                    "actual": (
                        {"id": action["id"], "properties": action.get("properties", {})}
                        if idx < keep_count
                        else {"id": "minecraft:air", "properties": {}}
                    ),
                    "desired": {"id": action["id"], "properties": action.get("properties", {})},
                }
                for idx, action in enumerate(plan.get("actions", ()))
            ]
            return {
                "new_version": {
                    "plan_id": plan["plan_id"],
                    "building_id": plan["building_id"],
                    "building_version": plan["building_version"],
                    "origin": plan["origin"],
                    "rotation": plan["rotation"],
                    "model_sha256": plan["model_sha256"],
                },
                "counts": {
                    "keep": keep_count,
                    "add": add_count,
                    "remove": 0,
                    "replace": 0,
                    "conflict": 0,
                },
                "changes": changes,
                "supply": deepcopy(self.supply_snapshot),
                "terrain_sha256": json_hash(plan.get("terrain", {})),
                "terrain": {
                    "relief": self.terrain_snapshot["relief"],
                    "foundation_blocks": foundation_count,
                    "structure_blocks": total_targets - foundation_count,
                    "foundation_contacts": [],
                    "landings": [
                        {"local": pos, "initially_standable": True, "planned_standable": True}
                        for pos in plan.get("terrain", {}).get("landings", ())
                    ],
                },
            }

        if endpoint == "architect/preview":
            return {"ok": True}

        if endpoint == "architect/answer":
            assert body is not None
            self.answers.append(deepcopy(body))
            return {"ok": True}

        if endpoint == "architect/planning":
            assert body is not None
            op = body["operation"]
            if op == "claim":
                return deepcopy(self.stall_offer) if self.stall_offer else {}
            if op == "thinking":
                return {"state": "thinking"}
            if op == "finish":
                self.planning_finishes.append(deepcopy(body))
                return {"state": "finished"}

        raise AssertionError(f"Unexpected bridge endpoint: {endpoint}")


def _build_m11_stage2_inventory(raw_inventory: dict) -> dict:
    """Prepare chest snapshot with 24 blue_stained_glass for V2 and 62 missing quark:spruce_bookshelf
    so shortage top-out places 5,911 (5,900+) blocks before restocking to 5,973 / 5,973.
    """
    inv = deepcopy(raw_inventory)
    chest0 = inv["containers"][0]["items"]
    chest1 = inv["containers"][1]["items"]
    chest0["quark:dark_oak_bookshelf"] = 30
    chest0["quark:spruce_bookshelf"] = 50
    chest1["minecraft:blue_stained_glass"] = 24

    inv["warehouse_items"]["quark:dark_oak_bookshelf"] = 30
    inv["warehouse_items"]["quark:spruce_bookshelf"] = 50
    inv["warehouse_items"]["minecraft:blue_stained_glass"] = 24

    inv["requirements"]["quark:dark_oak_bookshelf"]["available"] = 30
    inv["requirements"]["quark:dark_oak_bookshelf"]["missing"] = 0
    inv["requirements"]["quark:spruce_bookshelf"]["available"] = 50
    inv["requirements"]["quark:spruce_bookshelf"]["missing"] = 62

    inv["shortages"] = {"quark:spruce_bookshelf": 62}
    inv["deliberate_furnishing_shortages"] = ["quark:spruce_bookshelf"]
    return inv


class HeadlessM11FullLoopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.terrain_snapshot = json.loads((FIXTURES / "terrain_snapshot.json").read_text(encoding="utf-8"))
        cls.manor_blueprint = json.loads((FIXTURES / "manor_blueprint.json").read_text(encoding="utf-8"))
        cls.raw_inventory = json.loads((FIXTURES / "inventory_snapshot.json").read_text(encoding="utf-8"))
        cls.tower_ctx = json.loads(
            (FIXTURES / "revision_repros" / "round_tower_revision_context.json").read_text(encoding="utf-8")
        )

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work_dir = Path(self._tmp.name)

        self.env_patcher = patch.dict(os.environ, {RENDER_MODE_ENV: "skip"})
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)

        self._raw_run = subprocess.run
        self._raw_popen = subprocess.Popen

        def guarded_run(cmd, *args, **kwargs):
            _assert_allowed_java_command(cmd)
            return self._raw_run(cmd, *args, **kwargs)

        def guarded_popen(cmd, *args, **kwargs):
            _assert_allowed_java_command(cmd)
            return self._raw_popen(cmd, *args, **kwargs)

        self.run_patcher = patch("subprocess.run", side_effect=guarded_run)
        self.popen_patcher = patch("subprocess.Popen", side_effect=guarded_popen)
        self.run_patcher.start()
        self.popen_patcher.start()
        self.addCleanup(self.run_patcher.stop)
        self.addCleanup(self.popen_patcher.stop)

    def _make_world_digest(self, supply: dict, *, progress: CursorProgress | None = None) -> dict:
        elev = ElevationDigest(
            area_size=tuple(self.terrain_snapshot["site"]["area_size"]),
            min_surface_y=self.terrain_snapshot["min_surface_y"],
            max_surface_y=self.terrain_snapshot["max_surface_y"],
            relief=self.terrain_snapshot["relief"],
            standable_ratio=0.85,
            unknown_columns=self.terrain_snapshot["unknown_columns"],
            feature_counts=self.terrain_snapshot["feature_counts"],
        )
        inv = inventory_digest_from_supply(supply)
        return WorldDigest(elevation=elev, progress=progress, inventory_digest=inv).to_dict()

    def test_m11_full_lifecycle_headless_loop_python_to_java(self):
        """End-to-end M11《折岚庄园》lifecycle (a -> b -> c -> d -> e) across Python & live Java simulator."""
        self.assertNotIn("bpy", sys.modules)
        supply = _build_m11_stage2_inventory(self.raw_inventory)
        supply_path = self.work_dir / "stage2_inventory_snapshot.json"
        write_json(supply_path, supply)

        player_id = str(uuid4())
        site_auth = str(uuid4())
        bridge = HeadlessForgeBridge(self.terrain_snapshot, supply)
        provider = HeadlessM11Provider(self.manor_blueprint)
        store = SessionStore(self.work_dir / "session")
        runtime = Runtime(
            bridge,
            provider,
            store,
            self.work_dir / "instance",
            None,
            render_mode="skip",
        )

        site_origin = list(self.terrain_snapshot["site"]["origin"])  # [254, 82, 37]
        offset_player_gaze = [254, 81, 29]  # Deliberately 8m north of site_origin to test origin alignment

        # =====================================================================
        # (a) + (b) Pure @Builder natural-language manor request + SpatialLinter
        #     catching 1-block north-gate step gap at z=-8 before repairing to 5,973 blocks
        # =====================================================================
        create_req = {
            "request_id": str(uuid4()),
            "player_id": player_id,
            "site_authorization": site_auth,
            "site_origin": site_origin,
            "site_rotation": 0,
            "dimension": "minecraft:overworld",
            "position": [254, 81, 25],
            "facing": "south",
            "suggested_origin": offset_player_gaze,
            "approved_area": {"min": [236, 70, 19], "max": [272, 110, 55]},
            "ground_near_anchor": {"minecraft:grass_block": 20},
            "available_mod_blocks": deepcopy(self.manor_blueprint["available_mod_blocks"]),
            "supply": deepcopy(supply),
            "phase": "DESIGNING",
            "world_digest": self._make_world_digest(supply),
            "message": "在这片山坡上帮我建一座带圆塔的错层折岚庄园",
        }
        self.assertNotIn("terrain_design", create_req)

        t0 = time.perf_counter()
        runtime.handle(create_req)
        design_turn_ms = (time.perf_counter() - t0) * 1000.0

        # Track C assertions: routed to sloped terrain without flat decide(), with 看米下锅 guidance & envelope
        self.assertEqual(provider.decide_calls, [], "Sloped manor request must not fall into flat decide()")
        self.assertEqual([purpose for purpose, _ in provider.terrain_calls], ["design", "design", "reflect"])
        # Attempt 1 was intercepted by SpatialLinter BEFORE stage('check') -> only 1 'check' + 1 'new' stage!
        self.assertEqual(len(bridge.check_plans), 1, "Broken north-gate stair attempt must be blocked before stage(check)")
        self.assertEqual(len(bridge.published_stages), 1)
        self.assertLess(design_turn_ms, 5000.0)

        v1_mode, v1_staged_plan, v1_design_review = bridge.published_stages[-1]
        self.assertEqual(v1_mode, "new")
        self.assertIsNotNone(v1_design_review)
        self.assertEqual(v1_staged_plan["origin"], site_origin, "Origin must lock onto site_origin, not player gaze")
        self.assertEqual(v1_staged_plan["schema_version"], PLAN_SCHEMA_V2)
        self.assertEqual(v1_staged_plan["model_sha256"], self.manor_blueprint["model_sha256"])
        self.assertEqual(len(v1_staged_plan["actions"]), 5973)

        v1_answer = bridge.answers[-1]
        self.assertTrue(v1_answer["review"])
        v1_envelope = ChatActionEnvelope.from_dict(v1_answer["envelope"])
        self.assertIn("箱内已备齐", v1_envelope.reply_text)
        self.assertIn("spruce_bookshelf ×62", v1_envelope.reply_text)
        v1_btn_kinds = {btn.kind for btn in v1_envelope.buttons}
        self.assertIn(ChatActionKind.APPROVE_BUILD, v1_btn_kinds)
        self.assertIn(ChatActionKind.SKIP_SHORTAGE_FURNISHING, v1_btn_kinds)
        self.assertIn(ChatActionKind.APPROVE_MATERIAL_SWAP, v1_btn_kinds)
        self.assertIn(ChatActionKind.REJECT_DRAFT, v1_btn_kinds)

        v1_plan_id = v1_staged_plan["plan_id"]
        v1_folder = store.directory(v1_plan_id)
        v1_building_path = v1_folder / "building.json"
        v1_plan_path = v1_folder / "construction-plan.json"
        v1_manifest = json.loads((v1_folder / "preview-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(v1_manifest["render_mode"], "skip")
        self.assertTrue(v1_building_path.is_file())
        self.assertTrue(v1_plan_path.is_file())

        # =====================================================================
        # (c) Feed V1 building.json & construction-plan.json into live Java
        #     CpuConstructionSimulator and advance to 1,165 processed steps
        # =====================================================================
        sim_daemon = LiveJavaSimDaemon(raw_popen=self._raw_popen, raw_run=self._raw_run)
        self.addCleanup(sim_daemon.close)

        # Cross-verify Python's WorldDigest, ChatActionEnvelope, preview-manifest.json & plan_sha256 in real Java!
        v1_java_contracts = sim_daemon.request(
            {
                "op": "verify_contracts",
                "world_digest": create_req["world_digest"],
                "envelope": v1_answer["envelope"],
                "folder": str(v1_folder),
                "plan_path": str(v1_plan_path),
                "design_review": v1_design_review,
            }
        )
        self.assertEqual(v1_java_contracts["verified_plan_sha256"], v1_design_review["plan_sha256"])
        self.assertEqual(v1_java_contracts["verified_manifest_sha256"], v1_design_review["manifest_sha256"])
        self.assertIn(f"/architect approve {v1_plan_id}", v1_java_contracts["architect_commands"])
        self.assertIn(f"/architect skip_shortage {v1_plan_id}", v1_java_contracts["architect_commands"])

        start_resp = sim_daemon.request(
            {
                "op": "start",
                "terrain_path": str(FIXTURES / "terrain_snapshot.json"),
                "building_path": str(v1_building_path),
                "plan_path": str(v1_plan_path),
                "inventory_path": str(supply_path),
                "max_processed": 1165,
            }
        )
        self.assertEqual(start_resp["plan_schema_version"], PLAN_SCHEMA_V2)
        self.assertEqual(start_resp["validated_step_contracts_count"], 5973)

        mid_metrics = start_resp["metrics"]
        self.assertEqual(mid_metrics["status"], "PAUSED")
        self.assertEqual(mid_metrics["cleared_blocks"], 49)
        self.assertEqual(mid_metrics["placed_blocks"], 1116)
        self.assertEqual(mid_metrics["duplicate_placements"], 0)
        self.assertEqual(mid_metrics["llm_rescue_turns"], 0)
        self.assertEqual(mid_metrics["furniture_swallowed_events"], 0)

        # Verify Java -> Python CursorProgress wire deserialization with live phase & cluster_id
        live_progress = CursorProgress.from_dict(start_resp["cursor_progress"])
        self.assertEqual(live_progress.job_id, v1_plan_id)
        self.assertEqual(live_progress.processed, 1165)
        self.assertEqual(live_progress.placed, 1116)
        self.assertEqual(live_progress.removed, 49)
        self.assertIsNotNone(live_progress.current_phase)
        self.assertIsNotNone(live_progress.current_cluster_id)

        # =====================================================================
        # (d) Mid-construction @Builder localized round-tower stained-glass swap
        #     (draft == None, active job running at 1,116 placed blocks) -> V2 hot-swap
        # =====================================================================
        bridge.inherited_keep_on_revise = 1116
        active_job = {
            "job_id": v1_plan_id,
            "building_id": v1_staged_plan["building_id"],
            "building_version": 1,
            "origin": v1_staged_plan["origin"],
            "rotation": v1_staged_plan["rotation"],
            "model_sha256": v1_staged_plan["model_sha256"],
            "state": "running",
            "processed": live_progress.processed,
            "placed": live_progress.placed,
            "total": live_progress.total,
            "current_phase": live_progress.current_phase.value,
            "current_cluster_id": live_progress.current_cluster_id,
        }
        # Guardrail check: mid-build progress question mentioning '圆塔' & '屋顶' must NOT hijack into terrain revise!
        progress_query_req = {
            "request_id": str(uuid4()),
            "player_id": player_id,
            "site_authorization": site_auth,
            "site_origin": site_origin,
            "site_rotation": 0,
            "dimension": "minecraft:overworld",
            "position": [248, 84, 34],
            "facing": "east",
            "suggested_origin": [248, 84, 34],
            "approved_area": {"min": [236, 70, 19], "max": [272, 110, 55]},
            "ground_near_anchor": {"minecraft:grass_block": 16},
            "available_mod_blocks": deepcopy(self.manor_blueprint["available_mod_blocks"]),
            "supply": deepcopy(supply),
            "phase": "BUILDING",
            "job": active_job,
            "world_digest": self._make_world_digest(supply, progress=live_progress),
            "message": "圆塔和屋顶现在建到哪了？进度多少步？",
        }
        runtime.handle(progress_query_req)
        self.assertEqual(len(bridge.published_stages), 1, "Progress query mentioning parts must not trigger revise!")
        self.assertEqual(len(provider.decide_calls), 1)
        self.assertIn("1165/6022", bridge.answers[-1]["message"])
        provider.decide_calls.clear()

        revise_req = {
            "request_id": str(uuid4()),
            "player_id": player_id,
            "site_authorization": site_auth,
            "site_origin": site_origin,
            "site_rotation": 0,
            "dimension": "minecraft:overworld",
            "position": [248, 84, 34],
            "facing": "east",
            "suggested_origin": [248, 84, 34],  # Player walked near round tower while building!
            "approved_area": {"min": [236, 70, 19], "max": [272, 110, 55]},
            "ground_near_anchor": {"minecraft:grass_block": 16},
            "available_mod_blocks": deepcopy(self.manor_blueprint["available_mod_blocks"]),
            "supply": deepcopy(supply),
            "phase": "BUILDING",
            "job": active_job,
            "world_digest": self._make_world_digest(supply, progress=live_progress),
            "message": "把圆塔的窗玻璃换成染色玻璃",
        }
        self.assertIsNone(revise_req.get("draft"))

        t_rev = time.perf_counter()
        runtime.handle(revise_req)
        revise_turn_ms = (time.perf_counter() - t_rev) * 1000.0
        self.assertLess(revise_turn_ms, 2000.0)

        self.assertEqual(provider.decide_calls, [], "Mid-build localized revision must not fall into flat decide()")
        self.assertEqual([purpose for purpose, _ in provider.terrain_calls[-2:]], ["edit", "reflect"])
        self.assertEqual(len(bridge.published_stages), 2)

        v2_mode, v2_staged_plan, v2_design_review = bridge.published_stages[-1]
        self.assertEqual(v2_mode, "revise")
        self.assertEqual(v2_staged_plan["building_id"], v1_staged_plan["building_id"])
        self.assertEqual(v2_staged_plan["building_version"], 2)
        self.assertEqual(v2_staged_plan["origin"], site_origin)
        self.assertEqual(v2_staged_plan["rotation"], v1_staged_plan["rotation"])
        self.assertEqual(v2_staged_plan["terrain"], v1_staged_plan["terrain"])
        self.assertEqual(v2_staged_plan["schema_version"], PLAN_SCHEMA_V2)
        self.assertEqual(v2_staged_plan["model_sha256"], self.tower_ctx["candidate_model_sha256"])

        v2_answer = bridge.answers[-1]
        self.assertTrue(v2_answer["review"])
        self.assertIn("局部改图改动 24 格", v2_answer["message"])
        v2_envelope = ChatActionEnvelope.from_dict(v2_answer["envelope"])
        self.assertEqual(v2_envelope.buttons[0].kind, ChatActionKind.APPROVE_REVISION)

        v2_plan_id = v2_staged_plan["plan_id"]
        v2_folder = store.directory(v2_plan_id)
        v2_building_path = v2_folder / "building.json"
        v2_plan_path = v2_folder / "construction-plan.json"
        self.assertTrue(v2_building_path.is_file())
        self.assertTrue(v2_plan_path.is_file())

        v2_java_contracts = sim_daemon.request(
            {
                "op": "verify_contracts",
                "world_digest": revise_req["world_digest"],
                "envelope": v2_answer["envelope"],
                "folder": str(v2_folder),
                "plan_path": str(v2_plan_path),
                "design_review": v2_design_review,
            }
        )
        self.assertEqual(v2_java_contracts["verified_plan_sha256"], v2_design_review["plan_sha256"])
        self.assertIn(f"/architect approve {v2_plan_id}", v2_java_contracts["architect_commands"])

        # Hot-swap V2 into the live Java simulator at 1,116 placed blocks and run until shortage pause
        swap_resp = sim_daemon.request(
            {
                "op": "hot_swap_and_run",
                "building_path": str(v2_building_path),
                "plan_path": str(v2_plan_path),
            }
        )
        self.assertEqual(swap_resp["plan_schema_version"], PLAN_SCHEMA_V2)
        self.assertEqual(swap_resp["validated_step_contracts_count"], 5973)

        hot_swap = swap_resp["hot_swap"]
        self.assertEqual(hot_swap["total_targets"], 5973)
        self.assertEqual(hot_swap["inherited_keep_count"], 1116, "All 1,116 placed blocks must be inherited!")
        self.assertEqual(hot_swap["remaining_add_count"], 4857)
        self.assertEqual(hot_swap["replace_count"], 0)
        self.assertEqual(hot_swap["remove_count"], 0)

        # =====================================================================
        # (e) Verify 5,900+ (5,911) shortage top-out with deferred spruce_bookshelf,
        #     0 duplicate rescue spam, then chest restock -> 5,973 / 5,973 (100%) match!
        # =====================================================================
        self.assertTrue(swap_resp["topped_out_under_shortage"])
        shortage_metrics = swap_resp["metrics"]
        self.assertEqual(shortage_metrics["status"], "PAUSED")
        self.assertEqual(shortage_metrics["pause_reason"], "awaiting_materials")
        self.assertGreaterEqual(shortage_metrics["placed_blocks"], 5900)
        self.assertEqual(shortage_metrics["placed_blocks"], 5911)
        self.assertEqual(shortage_metrics["deferred_shortage_count"], 62)
        self.assertEqual(shortage_metrics["duplicate_placements"], 0)
        self.assertEqual(shortage_metrics["llm_rescue_turns"], 0)
        self.assertEqual(shortage_metrics["furniture_swallowed_events"], 0)
        self.assertEqual(shortage_metrics["active_scaffolds_remaining"], 0)

        # Verify blocker circuit-breaker suppresses repeated stall/shortage polls (0 rescue spam)
        bridge.stall_offer = {
            "job_id": v2_plan_id,
            "lease": str(uuid4()),
            "player_id": player_id,
            "site_authorization": site_auth,
            "building_version": 2,
            "brain": False,
            "event": "failure:5911",
            "strategies": [],
            "groups": [],
            "task": {
                "job_id": v2_plan_id,
                "building_version": 2,
                "state": "paused",
                "reason": "awaiting_materials",
                "processed": 5911,
                "total": 5973,
                "last_failure": {
                    "operation": "place",
                    "reason": "awaiting_materials",
                },
            },
        }
        for _ in range(4):
            planning.run_once(runtime)
        notified = [f for f in bridge.planning_finishes if f.get("notify") is True]
        suppressed = [f for f in bridge.planning_finishes if f.get("notify") is False]
        self.assertEqual(len(notified), 1, "At most 1 alert may be emitted for a paused cursor")
        self.assertEqual(len(suppressed), 3, "Repeated polls at the same cursor must be suppressed")
        self.assertEqual(runtime.suppressed_blocker_count, 3)

        # Restock the missing 62 quark:spruce_bookshelf into chest [256, 81, 24] and complete all 5,973 blocks!
        final_resp = sim_daemon.request(
            {
                "op": "restock_and_complete",
                "chest": [256, 81, 24],
                "items": {"quark:spruce_bookshelf": 62},
                "inspect_locals": self.tower_ctx["changed_cells"],
            }
        )
        final_metrics = final_resp["metrics"]
        self.assertEqual(final_metrics["status"], "COMPLETED")
        self.assertEqual(final_metrics["total_targets"], 5973)
        self.assertEqual(final_metrics["placed_blocks"], 5973)
        self.assertEqual(final_metrics["deferred_shortage_count"], 0)
        self.assertTrue(final_metrics["world_verified"])
        self.assertEqual(final_metrics["duplicate_placements"], 0)
        self.assertEqual(final_metrics["llm_rescue_turns"], 0)
        self.assertEqual(final_metrics["furniture_swallowed_events"], 0)
        self.assertEqual(final_metrics["active_scaffolds_remaining"], 0)

        final_progress = CursorProgress.from_dict(final_resp["cursor_progress"])
        self.assertEqual(final_progress.state, "completed")
        self.assertEqual(final_progress.placed, 5973)
        self.assertEqual(final_progress.deferred_shortage_count, 0)

        inspected = final_resp["inspected_blocks"]
        self.assertEqual(len(inspected), 24)
        for cell_row in inspected:
            self.assertEqual(cell_row["id"], "minecraft:blue_stained_glass")

        self.assertNotIn("bpy", sys.modules)

    def test_cross_track_contract_seams_and_edge_cases(self):
        """Explicit edge-case tests for cross-end Plan v2 omit_defaults, survey-only site_origin, and wire bounds."""
        building = Building.read(FIXTURES / "manor_blueprint.json")
        foundation_cells = [tuple(pos) for pos in self.manor_blueprint["terrain"]["foundation"]]
        inferred = infer_step_contracts(building, foundation=foundation_cells)
        v2_plan = make_plan(
            building,
            building_id=self.manor_blueprint["building_id"],
            version=1,
            origin=tuple(self.manor_blueprint["origin"]),
            rotation=0,
            schema_version=PLAN_SCHEMA_V2,
            step_contracts=inferred,
        )

        # 1. Default STRUCTURE actions must NOT emit redundant 'phase' keys (preserving Java topological promotions)
        default_actions = [a for a in v2_plan["actions"] if "phase" not in a]
        annotated_actions = [a for a in v2_plan["actions"] if "phase" in a]
        self.assertGreater(len(default_actions), 2500)
        self.assertGreater(len(annotated_actions), 2500)
        self.assertEqual(canonical_model_sha256(v2_plan["actions"]), self.manor_blueprint["model_sha256"])

        parsed = read_action_contracts(v2_plan)
        self.assertEqual(len(parsed), 5973)
        for pos, blk in building.blocks.items():
            sc = parsed[pos]
            self.assertIsInstance(sc, StepContract)
            if blk.state.block_id in (
                "quark:spruce_bookshelf",
                "quark:dark_oak_bookshelf",
                "handcrafted:spruce_chair",
                "handcrafted:spruce_table",
                "minecraft:lantern",
            ):
                self.assertEqual(sc.phase, BuildPhase.FURNISHING)
                self.assertTrue(sc.defer_on_shortage)
            elif blk.state.block_id in (
                "minecraft:spruce_door",
                "minecraft:glass",
                "minecraft:light_blue_stained_glass",
            ):
                self.assertEqual(sc.phase, BuildPhase.FURNISHING)
                self.assertFalse(sc.defer_on_shortage, f"Envelope closure {blk.state.block_id} must not defer!")
            elif "shingles" in blk.state.block_id:
                self.assertEqual(sc.phase, BuildPhase.ROOF)
                self.assertFalse(sc.defer_on_shortage)

        # 2. Survey-only site_origin fallback: even if request omits site_origin, survey.site_origin overrides gaze
        supply = _build_m11_stage2_inventory(self.raw_inventory)
        bridge = HeadlessForgeBridge(self.terrain_snapshot, supply)
        provider = HeadlessM11Provider(self.manor_blueprint, inject_broken_first_attempt=False)
        store = SessionStore(self.work_dir / "edge_session")
        runtime = Runtime(bridge, provider, store, self.work_dir / "edge_instance", None, render_mode="skip")

        req_no_site_origin = {
            "request_id": str(uuid4()),
            "player_id": str(uuid4()),
            "site_authorization": str(uuid4()),
            "site_rotation": 0,
            "dimension": "minecraft:overworld",
            "position": [254, 81, 25],
            "facing": "south",
            "suggested_origin": [240, 80, 20],  # Far from [254, 82, 37]
            "approved_area": {"min": [236, 70, 19], "max": [272, 110, 55]},
            "ground_near_anchor": {"minecraft:grass_block": 20},
            "available_mod_blocks": deepcopy(self.manor_blueprint["available_mod_blocks"]),
            "supply": deepcopy(supply),
            "phase": "DESIGNING",
            "world_digest": self._make_world_digest(supply),
            "message": "在这片山坡上建折岚庄园",
        }
        runtime.handle(req_no_site_origin)
        _, staged, _ = bridge.published_stages[-1]
        self.assertEqual(staged["origin"], [254, 82, 37])

        # 3. Boundary checks on WorldDigest / InventoryDigest / CursorProgress empty & strict enum casing
        empty_inv = InventoryDigest(scan_radius=16, containers=0, warehouse_approved=False)
        self.assertEqual(InventoryDigest.from_dict(empty_inv.to_dict()), empty_inv)

        valid_phase_cp = CursorProgress.from_dict(
            {
                "job_id": "job-1",
                "state": "running",
                "processed": 0,
                "total": 5973,
                "placed": 0,
                "removed": 0,
                "deferred_shortage_count": 0,
                "current_phase": "FOUNDATION_STAIRS",
                "current_cluster_id": None,
            }
        )
        self.assertEqual(valid_phase_cp.current_phase, BuildPhase.FOUNDATION_STAIRS)
        self.assertIsNone(valid_phase_cp.current_cluster_id)

        with self.assertRaises(ValueError):
            CursorProgress.from_dict(
                {
                    "job_id": "job-1",
                    "state": "running",
                    "processed": 0,
                    "total": 5973,
                    "placed": 0,
                    "removed": 0,
                    "deferred_shortage_count": 0,
                    "current_phase": "foundation_stairs",
                    "current_cluster_id": None,
                }
            )


if __name__ == "__main__":
    unittest.main()
