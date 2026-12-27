"""Keep the Builder conversation, stage plans, and render optional previews."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import asdict
from functools import wraps
from hashlib import sha256
import json
from pathlib import Path
import re
from queue import Empty, Full, Queue
import sqlite3
import subprocess
from threading import Event, Lock, Thread
from time import monotonic, perf_counter_ns, sleep
from uuid import NAMESPACE_URL, UUID, uuid5
from zipfile import BadZipFile

from src.__main__ import render_project
from src.architect.design import DESIGNS, ROTATION, DesignError, SpatialLintError, fitted_origin, placement, voxel_footings
from src.architect.diagnostics import diagnose
from src.architect.providers import DESIGN, FixtureProvider, ModelCancelled, ModelError
from src.architect.spatial_linter import SpatialLinter
from src.assets.projects import ProjectError
from src.construction.client import BridgeClient, BridgeError
from src.construction.plan import PLAN_SCHEMA_V2, infer_step_contracts, make_plan
from src.construction.review_preview import preview_review
from src.core.building import Building, write_json
from src.core.contracts import ChatActionButton, ChatActionEnvelope
from src.renderers.revision_preview import resolve_render_mode
from src.renderers.views import preview_for
from src.architect import construction_intel, feedback, obstacle_advisor, persona, planning, shortage_advisor, surgical, survey, terrain_design
from src.architect.telemetry import Trace, timed

PREVIEW_ACTIONS = {"preview_design", "review_changes", "request_approval"}
STATUS_ACTIONS = {"get_build_status", "get_construction_progress"}
READ_ONLY_OR_CONTROL_RE = re.compile(
    r"(?is)^(?:你好|您好|哈喽|嗨|在吗|hi|hello)[!！。？? ]*$"
    r"|^(?:暂停|停工|停一下|继续|恢复施工|取消|取消施工|pause|resume|cancel)[!！。 ]*$"
    r"|(?:能做什么|介绍一下|what can you|capabilities|有哪些.*(?:项目|建筑)|项目库|list projects)"
)
PURE_QUERY_RE = re.compile(
    r"(?is)(?:进度|施工状态|建到哪|做到哪|到哪了|好了吗|建好了吗|建完了吗|完工了吗|完成了吗|多少步|多少格|progress|status"
    r"|还缺|缺多少|缺什么|还差多少|还差什么|差多少材料|缺不缺|够不够|材料够|盘点.*箱子|material shortage)"
)
SHORTAGE_CONSULT_RE = re.compile(
    r"(?is)(?:跳过.*软装|还没做够|材料还没|能不能先跳过|skip.*shortage)"
)
RESCAN_SUPPLY_CUE_RE = re.compile(
    r"(?is)(?:材料齐了|补好了|补齐了|放进.*箱|重新盘点|重扫|rescan)"
)
REVISION_INTENT_RE = re.compile(
    r"(?is)(?:改|换|替换|调整|换成|改成|设为|改用|换用|重做|拓宽|加宽|加高|降低|去掉|删掉|移开|补上|增加|加上"
    r"|(?:窗户|玻璃|屋顶|外墙|墙面|墙壁|地板|地面|台阶|楼梯|入口|大门|房门|圆塔|塔楼|阳台|栏杆|烟囱)\S{0,8}(?:用|铺|砌|装)"
    r"|replace|swap|change|revise|modify|adjust)"
)
TERRAIN_EVAL_REVISION_RE = re.compile(
    r"(?is)(?:太(?:浅|深|高|低|窄|宽|陡|暗|亮|挤|小|大|密|矮|厚|薄)"
    r"|偏(?:浅|深|高|低|窄|宽|陡|暗|亮|小|大)"
    r"|(?:深|浅|高|低|宽|窄|大|小|缓|亮|暗)一点"
    r"|更(?:深|浅|高|低|宽|窄|缓|亮|暗)"
    r"|多(?:开|加|留|设|做)|少(?:开|放|做)|打通|封上|开扇窗|开个窗|开道门|加扇门|加个窗)"
)
MAX_SPATIAL_LINT_RETRIES = 2
NEW_BUILD_INTENT_RE = re.compile(
    r"(?is)(?:建|盖|造|修|搭|设计|规划|来一(?:座|栋|间|个)|想要一(?:座|栋|间|个)"
    r"|庄园|别墅|木屋|小屋|住宅|房子|民居|城堡|塔楼|哨塔|圆塔|钟楼|凉亭|阁楼|院落|山居|工坊|仓库|书院"
    r"|manor|villa|house|cabin|cottage|tower|pavilion|castle|build|design)"
)
PRIVATE_TEXT = re.compile(
    r'''(?ix)
       (?:[A-Z]:[\\/]|\\\\[^\\\s]+\\)[^\r\n,，;；。"'<>]*
     | /(?:home|Users|mnt|private|tmp)/[^\r\n,，;；。"'<>]*
     | \b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{15,}|github_pat_[A-Za-z0-9_]{15,}|AIza[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b
     | \b[A-Fa-f0-9]{64}\b
     | \b(?:bearer|api[_ -]?key|token)\s*[:= ]\s*[A-Za-z0-9_./+=-]{12,}
    '''
)


class ArchitectClient(BridgeClient):
    def observation(self):
        return self._call("architect/observation")

    def observe_world(self):
        return self._call("architect/observe_world")

    def survey(self, request_id, *, step=None, action=None, offset=None):
        body = {"request_id": request_id}
        if action is not None:
            body["action"] = action
        if step is not None:
            body["step"] = step
        if offset is not None:
            body["offset"] = offset
        return self._call("architect/survey", body)

    def planning(self, operation, **data):
        return self._call("architect/planning", {"operation": operation, **data})

    def inbox(self, *, task_brain=False):
        endpoint = "architect/inbox?task_brain=1" if task_brain else "architect/inbox"
        return self._call(endpoint)["requests"]

    def stage(self, request_id, mode, plan=None, *, design_review=None):
        body = {"request_id": request_id, "mode": mode}
        if plan is not None:
            body["plan"] = plan
        if design_review is not None:
            body["design_review"] = design_review
        return self._call("architect/stage", body, timeout=max(self.timeout, 60))

    def answer(self, request_id, message=None, *, review=False, control=None, visual=False,
               material_lines=(), chat_actions=(), envelope=None):
        if envelope is not None:
            parsed = ChatActionEnvelope.from_dict(envelope)
            message = parsed.reply_text if message is None else message
            if not material_lines and parsed.material_lines:
                material_lines = parsed.material_lines
            if not chat_actions and parsed.buttons:
                chat_actions = parsed.buttons
        if message is None:
            raise ValueError("answer requires message or envelope.")
        body = {"request_id": request_id, "message": message}
        if review:
            body["review"] = True
        if control is not None:
            body["control"] = control
        if visual:
            body["visual_answer"] = True
        if material_lines:
            body["material_lines"] = list(material_lines)
        if chat_actions:
            body["chat_actions"] = [ChatActionButton.from_dict(btn).to_dict() for btn in chat_actions]
        if envelope is not None:
            body["envelope"] = ChatActionEnvelope.from_dict(envelope).to_dict()
        return self._call("architect/answer", body)

    def preview_ready(self, plan_id, player_id, *, project=None):
        body = {"plan_id": plan_id, "player_id": player_id}
        if project is not None:
            body["project"] = project
        return self._call("architect/preview", body)

    def pause(self, request_id):
        return self._call("architect/pause", {"request_id": request_id})


def local_db(method):
    @wraps(method)
    def call(store, *args, **kwargs):
        with closing(sqlite3.connect(store.database, timeout=4)) as connection, connection:
            return method(store, connection, *args, **kwargs)
    return call


class SessionStore:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.database = root / "architect.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS designs (
                    plan_id TEXT PRIMARY KEY, building TEXT NOT NULL, version INTEGER NOT NULL,
                    spec TEXT NOT NULL, UNIQUE(building, version)
                );
                CREATE TABLE IF NOT EXISTS turns (
                    request_id TEXT PRIMARY KEY, player TEXT NOT NULL, message TEXT NOT NULL,
                    action TEXT NOT NULL, reply TEXT
                );
                CREATE TABLE IF NOT EXISTS task_memory (
                    session TEXT NOT NULL, job TEXT NOT NULL, decisions TEXT NOT NULL, PRIMARY KEY (session, job)
                );
                CREATE TABLE IF NOT EXISTS blocker_alerts (
                    session TEXT NOT NULL, job TEXT NOT NULL, cursor INTEGER NOT NULL,
                    category TEXT NOT NULL, count INTEGER NOT NULL, message TEXT,
                    PRIMARY KEY (session, job, cursor, category)
                );
            """)
            if not any(row[1] == "reply" for row in db.execute("PRAGMA table_info(turns)")):
                db.execute("ALTER TABLE turns ADD COLUMN reply TEXT")
            if not any(row[1] == "subgoals" for row in db.execute("PRAGMA table_info(task_memory)")):
                db.execute("ALTER TABLE task_memory ADD COLUMN subgoals TEXT")

    @local_db
    def design(self, db, plan_id):
        row = db.execute("SELECT spec FROM designs WHERE plan_id = ?", (plan_id,)).fetchone()
        return json.loads(row[0]) if row else None

    @local_db
    def latest_building_design(self, db, building_id, version=None):
        if version is not None:
            exact = db.execute(
                "SELECT spec FROM designs WHERE building = ? AND version = ?",
                (building_id, version),
            ).fetchone()
            if exact:
                return json.loads(exact[0])
        row = db.execute(
            "SELECT spec FROM designs WHERE building = ? ORDER BY version DESC LIMIT 1",
            (building_id,),
        ).fetchone()
        return json.loads(row[0]) if row else None

    @local_db
    def next_version(self, db, building_id, from_version):
        largest, = db.execute("SELECT max(version) FROM designs WHERE building = ?", (building_id,)).fetchone()
        return max(largest or 0, from_version) + 1

    @local_db
    def reserve(self, db, plan_id, building_id, from_version, model, origin, rotation, parameters, action, *,
                kind="window_wall", footing=None, worksite_order=None, edits=(), project_name=None, source_project=None,
                goal="", player_update="", terrain=None, terrain_design=None,
                schema_version=None, step_contracts=None):
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT spec FROM designs WHERE plan_id = ?", (plan_id,)).fetchone()
        if row:
            return json.loads(row[0])
        largest, = db.execute("SELECT max(version) FROM designs WHERE building = ?", (building_id,)).fetchone()
        version = max(largest or 0, from_version) + 1
        params = parameters if isinstance(parameters, dict) else asdict(parameters)
        effective_schema = PLAN_SCHEMA_V2 if schema_version is None else schema_version
        effective_contracts = step_contracts
        if effective_contracts is None and isinstance(effective_schema, int) and effective_schema >= PLAN_SCHEMA_V2:
            foundation_arg = (terrain or {}).get("foundation") or footing or ()
            effective_contracts = infer_step_contracts(
                model,
                foundation=foundation_arg,
                modules=params.get("modules") if kind == "voxel" else None,
                sections=(terrain_design or {}).get("sections") if isinstance(terrain_design, dict) else None,
                kind=kind,
            )
        plan = make_plan(model, building_id=building_id, version=version, origin=origin, rotation=rotation,
                         lighting=params.get("lighting", "none") != "none",
                         localized=action == "surgical_edit" and terrain is None,
                         source_project=source_project, schema_version=effective_schema, step_contracts=effective_contracts)
        plan["plan_id"] = plan_id
        if worksite_order is not None:
            plan["worksite_order"] = worksite_order
        spec = {"kind": kind, "parameters": params, "plan": plan, "action": action, "name": model.name}
        if terrain is not None:
            plan["terrain"] = terrain
            spec["terrain_design"] = terrain_design
        if goal:
            spec["goal"] = goal
        if player_update:
            spec["player_update"] = player_update
        if project_name is not None:
            spec["project_name"] = project_name
        if edits:
            spec["edits"] = edits
        if footing is not None:
            spec["footing"] = footing
        folder = self.directory(plan_id)
        model.write(folder / "building.json")
        write_json(folder / "construction-plan.json", plan)
        db.execute("INSERT INTO designs VALUES (?, ?, ?, ?)", (plan_id, building_id, version, json.dumps(spec)))
        return spec

    @local_db
    def dialog(self, db, player_id, limit=32):
        rows = db.execute("SELECT rowid, message, action, reply FROM turns WHERE player = ? ORDER BY rowid DESC LIMIT ?",
                          (player_id, limit)).fetchall()
        ordered = list(reversed(rows))
        if len(ordered) == limit:
            first = db.execute("SELECT rowid, message, action, reply FROM turns WHERE player = ? ORDER BY rowid ASC LIMIT 1",
                               (player_id,)).fetchone()
            if first and first[0] != ordered[0][0]:
                ordered = [first, *ordered[1:]]
        return [{"message": message, "action": action, **({"reply": reply} if reply else {})}
                for _, message, action, reply in ordered]

    @local_db
    def remember(self, db, request_id, player_id, message, action, reply=None):
        db.execute("INSERT OR IGNORE INTO turns (request_id, player, message, action, reply) VALUES (?, ?, ?, ?, ?)",
                   (request_id, player_id, message, action, reply))

    @local_db
    def record_blocker_alert(self, db, session, job, cursor, category, message=""):
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT count FROM blocker_alerts WHERE session = ? AND job = ? AND cursor = ? AND category = ?",
            (session, job, cursor, category),
        ).fetchone()
        if row is None:
            db.execute(
                "INSERT INTO blocker_alerts (session, job, cursor, category, count, message) VALUES (?, ?, ?, ?, 1, ?)",
                (session, job, cursor, category, message),
            )
            return True
        db.execute(
            "UPDATE blocker_alerts SET count = count + 1 WHERE session = ? AND job = ? AND cursor = ? AND category = ?",
            (session, job, cursor, category),
        )
        return False

    @local_db
    def blocker_alert_count(self, db, session, job, cursor, category):
        if "@" in category:
            row = db.execute(
                "SELECT count FROM blocker_alerts WHERE session = ? AND job = ? AND cursor = ? AND category = ?",
                (session, job, cursor, category),
            ).fetchone()
            return int(row[0]) if row else 0
        row = db.execute(
            "SELECT COALESCE(SUM(count), 0) FROM blocker_alerts WHERE session = ? AND job = ? AND cursor = ? AND (category = ? OR category LIKE ?)",
            (session, job, cursor, category, category + "@%"),
        ).fetchone()
        return int(row[0]) if row else 0

    @local_db
    def clear_blocker_alerts(self, db, session, job=None):
        db.execute("BEGIN IMMEDIATE")
        if job is None:
            db.execute("DELETE FROM blocker_alerts WHERE session = ?", (session,))
        else:
            db.execute("DELETE FROM blocker_alerts WHERE session = ? AND job = ?", (session, job))

    @local_db
    def task_memory(self, db, session, job):
        row = db.execute("SELECT decisions, subgoals FROM task_memory WHERE session = ? AND job = ?",
                         (session, job)).fetchone()
        return (json.loads(row[0]), json.loads(row[1]) if row[1] else {}) if row else ([], {})

    @local_db
    def save_work(self, db, session, job, decision=None, *, subgoals=None):
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT decisions, subgoals FROM task_memory WHERE session = ? AND job = ?",
                         (session, job)).fetchone()
        recent, saved = row if row else ("[]", None)
        if decision is not None:
            decisions = json.loads(recent)
            if decision not in decisions:
                recent = json.dumps([*decisions[-5:], decision], ensure_ascii=False)
        if subgoals is not None:
            saved = json.dumps(subgoals, ensure_ascii=False)
        if not row or (recent, saved) != row:
            db.execute("INSERT OR REPLACE INTO task_memory (session, job, decisions, subgoals) VALUES (?, ?, ?, ?)",
                       (session, job, recent, saved))
            db.execute("DELETE FROM task_memory WHERE session = ? AND rowid NOT IN "
                       "(SELECT rowid FROM task_memory WHERE session = ? ORDER BY rowid DESC LIMIT 8)", (session, session))

    def directory(self, plan_id):
        return self.root / str(UUID(plan_id))


def scrub(text: str | None, redactions=()) -> str:
    if not text:
        return ""
    for secret in redactions:
        if secret:
            text = text.replace(secret, "[已隐去]")
    return PRIVATE_TEXT.sub("[已隐去]", text)


def safe_message(text: str, redactions=()) -> str:
    return "".join(" " if ord(char) < 32 or ord(char) == 127 else char
                   for char in scrub(text, redactions)).strip()[:580]


def describe_supply(supply, *, approval=False):
    if not supply or supply.get("mode") != "survival":
        return "当前使用隔离测试材料。"
    rows = supply.get("requirements", {})

    def quantities(key):
        return "、".join(f"{item.removeprefix('minecraft:')} ×{row[key]}"
                        + (" 耐久" if row["unit"] == "durability" else "")
                        for item, row in sorted(rows.items()) if row.get(key, 0))

    required = quantities("required") or "无剩余材料需求"
    short = quantities("missing")
    crafted = quantities("craftable")
    inputs = "、".join(f"{item.removeprefix('minecraft:')} ×{count}"
                      for item, count in sorted(supply.get("recipe_inputs", {}).items()))
    production = f"我会{'用附近的 ' + inputs if inputs else '用手头的原料'}做出 {crafted}。" if crafted else ""
    if not rows and not supply.get("warehouse_approved"):
        return "准备好后，把材料放进附近箱子或木桶，再叫我来盘点。"
    if not supply.get("warehouse_approved") and rows:
        return f"需要 {required}。把材料放进附近箱子或木桶，跟我说「材料齐了」，我就去盘点。"
    if approval:
        return required + (f"。还差 {short}。" if short else "。附近库存够用。") + production
    if supply.get("reason") == "warehouse_unreachable":
        return "我暂时走不到存放下一批材料的容器。能把材料挪到附近容易走到的箱子吗？"
    if supply.get("reason") == "workstation_unreachable":
        return "我需要附近一处可以走到的工位或空地，才能接着处理原料。"
    if supply.get("reason") == "workshop_inventory":
        return "我需要再盘一遍背包和箱子里的原料或工具。"
    return production + (f"还差 {short}。补到附近的箱子后告诉我一声。" if short else "附近库存够用。")



def project_material_lines(supply, blocks):
    rows = supply.get("requirements", {}) if supply else {}
    if rows:
        entries = []
        for item, row in sorted(rows.items()):
            name = item.removeprefix("minecraft:")
            units = " 耐久" if row["unit"] == "durability" else ""
            shortage = f"（还差 {row['missing']}）" if supply.get("warehouse_approved") and row["missing"] else ""
            entries.append(f"{name} ×{row['required']}{units}{shortage}")
    else:
        entries = [f"{item} ×{count}" for item, count in sorted(blocks.items())]
    lines = []
    current = ""
    for item in entries:
        if current and len(current) + len(item) > 235:
            lines.append(current)
            current = ""
        current += ("、" if current else "") + item
    if current:
        lines.append(current)
    if len(lines) > 16:
        lines = [*lines[:15], "完整清单已随本次审阅记录保存。"]
    return [f"用料 {index}/{len(lines)}  {line}" for index, line in enumerate(lines, 1)]


def project_origin(model, context, rotation):
    low, high = model.bounds()

    def rotate(x, z):
        return ((x, z), (-z, x), (-x, -z), (z, -x))[rotation // 90]

    corners = [rotate(x, z) for x in (low[0], high[0]) for z in (low[2], high[2])]
    horizontal_min = tuple(map(min, zip(*corners)))
    horizontal_max = tuple(map(max, zip(*corners)))
    minimum = (horizontal_min[0], low[1], horizontal_min[1])
    maximum = (horizontal_max[0], high[1], horizontal_max[1])
    allowed = context["approved_area"]
    first = tuple(a - b for a, b in zip(allowed["min"], minimum, strict=True))
    last = tuple(a - b for a, b in zip(allowed["max"], maximum, strict=True))
    if any(a > b for a, b in zip(first, last, strict=True)):
        raise ProjectError("这份原始工程放不进当前施工区。请为它标记一块更大的区域。")
    front_x, front_z = rotate((low[0] + high[0]) // 2, low[2])
    x, y, z = context["suggested_origin"]
    origin = x - front_x, y, z - front_z
    return tuple(max(a, min(b, value)) for a, b, value in zip(first, last, origin, strict=True))

class _InventoryAwareStoreProxy:
    def __init__(self, store: SessionStore, fallback_id: str | None, fallback_spec: dict | None):
        self._store = store
        self._fallback_id = fallback_id
        self._fallback_spec = fallback_spec

    def design(self, plan_id):
        found = self._store.design(plan_id)
        if found is not None:
            return found
        if self._fallback_spec is not None and (
            (self._fallback_id and plan_id == self._fallback_id)
            or plan_id == (self._fallback_spec.get("plan") or {}).get("plan_id")
        ):
            return self._fallback_spec
        return None

    def __getattr__(self, name):
        return getattr(self._store, name)


class _InventoryAwareProviderProxy:
    """Inject 16m chest inventory_digest & '看米下锅' guidance into terrain design contexts pre-generation."""

    def __init__(self, provider, request: dict):
        self._provider = provider
        self._request = request

    def terrain_with_metrics(self, purpose, payload, **kwargs):
        if purpose in ("design", "edit") and isinstance(payload, dict):
            inv = persona.resolve_inventory_digest(self._request)
            guidance = persona.inventory_design_guidance(inv, self._request.get("available_mod_blocks", ()))
            extra = {}
            if inv is not None and "inventory_digest" not in payload:
                extra["inventory_digest"] = inv.to_dict()
            if guidance is not None and "inventory_guidance" not in payload:
                extra["inventory_guidance"] = guidance
            if "world_digest" in self._request and self._request["world_digest"] is not None and "world_digest" not in payload:
                extra["world_digest"] = self._request["world_digest"]
            if extra:
                payload = {**payload, **extra}
        return self._provider.terrain_with_metrics(purpose, payload, **kwargs)

    def __getattr__(self, name):
        return getattr(self._provider, name)


class _InventoryAwareRuntimeProxy:
    def __init__(self, runtime: "Runtime", request: dict, fallback_id: str | None = None, fallback_spec: dict | None = None):
        self._runtime = runtime
        self._request = request
        self.fallback_id = fallback_id
        self.fallback_spec = fallback_spec
        self.provider = _InventoryAwareProviderProxy(runtime.provider, request)
        self.store = _InventoryAwareStoreProxy(runtime.store, fallback_id, fallback_spec)

    def review(self, *args, **kwargs):
        kwargs.setdefault("request", self._request)
        return self._runtime.review(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._runtime, name)


class Runtime:
    def __init__(self, client, provider, store, instance, blender, *, render=preview_review, projects=None,
                 project_render=render_project, share_observations=False, parallel_planning=False,
                 render_mode: str | None = None):
        self.client = client
        self.provider = provider
        self.store = store
        self.instance = instance
        self.blender = blender
        self.render = render
        self.projects = projects
        self.project_render = project_render
        self.share_observations = share_observations
        self.parallel_planning = parallel_planning
        self.render_mode = render_mode
        self.observation_cache = Path(__file__).resolve().parents[2] / ".cache" / "observations" / store.root.parent.name
        self.preview_queue = Queue(maxsize=8)
        self.preview_lock = Lock()
        self.preview_thread = None
        self.trace = Trace(store.root / "performance.jsonl")
        self.redactions = (client.token, getattr(provider, "key", None))
        self.emitted_blocker_envelopes: list[ChatActionEnvelope] = []
        self.suppressed_blocker_count: int = 0

    @staticmethod
    def conversation_key(request):
        player = request["player_id"]
        return player + "/" + request["site_authorization"] if "site_authorization" in request else player

    def clean(self, text):
        return safe_message(text, self.redactions)

    def task_context(self, owner, facts):
        if not facts or "job_id" not in facts:
            return {}
        job_id = facts["job_id"]
        task = {key: facts[key] for key in (
            "state", "activity", "building_version", "processed", "total", "placed", "remaining", "target_count",
            "reason", "source_project", "next_step", "recent_steps", "last_failure", "npc", "strategy", "supply_phase",
            "temporary_blocks", "preparation", "revision_approved", "blueprint", "last_action", "deferred_shortage_count",
        ) if key in facts}
        spec = self.store.design(job_id) or {}
        source = facts.get("source_project")
        title = spec.get("name") or spec.get("parameters", {}).get("name")
        if source and self.projects is not None:
            title = next((project.title for project in self.projects.catalog() if project.name == source), title)
        task["name"] = self.clean(title or source or {
            "cottage": "木石小屋", "window_wall": "窗墙",
        }.get(spec.get("kind"), "当前建筑"))[:100]
        task["goal"] = self.clean(spec.get("goal") or f"完成已批准的{task['name']}")[:240]
        if "terrain_design" in spec:
            task["approved_terrain"] = terrain_design.task_facts(self.store.directory(job_id))
        elif spec.get("player_update"):
            task["approved_player_update"] = self.clean(spec["player_update"])[:240]
        task["memory"], subgoals = self.store.task_memory(self.conversation_key(owner), job_id)
        if task.get("state") != "completed":
            task.update(subgoals)
        if "remaining" not in task and "total" in task and "processed" in task:
            task["remaining"] = task["total"] - task["processed"]
        return task

    def remember_work(self, offer, intent, result):
        entry = None
        if intent["action"] != "set_subgoals":
            entry = {"event": offer["event"], "action": intent["action"], "result": result["result"]}
            entry.update({key: intent[key] for key in ("strategy", "group", "stance") if key in intent})
            if "code" in result:
                entry["code"] = result["code"]
            if intent.get("message"):
                entry["reason"] = self.clean(intent["message"])[:140]
        subgoals = None
        if "current_subgoal" in intent and result["result"] in {"accepted", "completed"}:
            subgoals = {"current_subgoal": self.clean(intent["current_subgoal"])[:140],
                        "pending_subgoals": [self.clean(goal)[:140] for goal in intent.get("pending_subgoals", [])]}
            self.trace.emit("brain_subgoals", pending=len(subgoals["pending_subgoals"]))
        self.store.save_work(self.conversation_key(offer), offer["job_id"], entry, subgoals=subgoals)

    def remember_outcome(self, offer):
        outcome = offer["task"].get("last_action")
        if outcome and outcome["status"] in {"completed", "failed"}:
            self.store.save_work(self.conversation_key(offer), offer["job_id"], outcome)
            self.trace.emit("brain_outcome", **outcome)

    def remember_observation(self, offer, scene):
        frame = scene["scene_to_building"]
        self.store.save_work(self.conversation_key(offer), offer["job_id"], {
            "event": offer["event"], "observation": frame, "at_step": offer["task"]["processed"],
            "focus": scene.get("focus_sample"),
            "nearby_blocks": [{"offset": cell["offset"], "id": cell["id"]} for cell in scene["cells"][:4]],
        })

    def resolve_active_spec(self, request: dict) -> tuple[str | None, dict | None]:
        """Resolve active draft or mid-construction job spec, eliminating the post-approval draft==null cliff."""
        for candidate in (request.get("draft"), request.get("job")):
            if not isinstance(candidate, dict):
                continue
            ident = candidate.get("plan_id") or candidate.get("job_id")
            if ident:
                spec = self.store.design(ident)
                if spec is not None:
                    return ident, spec
            building_id = candidate.get("building_id")
            if building_id:
                spec = self.store.latest_building_design(building_id, candidate.get("building_version"))
                if spec is not None:
                    resolved_id = ident or (spec.get("plan") or {}).get("plan_id")
                    return resolved_id, spec
        return None, None

    @staticmethod
    def _extract_blocker_step_tag(merged_task: dict) -> str:
        for container_key in ("last_failure", "next_step"):
            container = merged_task.get(container_key)
            if not isinstance(container, dict):
                continue
            for pos_key in ("local", "target", "position"):
                raw_pos = container.get(pos_key)
                if isinstance(raw_pos, dict):
                    raw_pos = raw_pos.get("local")
                if (
                    isinstance(raw_pos, (list, tuple))
                    and len(raw_pos) == 3
                    and all(type(axis) is int for axis in raw_pos)
                ):
                    return f"@{raw_pos[0]},{raw_pos[1]},{raw_pos[2]}"
        return ""

    def clear_blocker_alerts(self, session: str, job: str | None = None) -> None:
        self.store.clear_blocker_alerts(session, job)

    def _reset_request_blocker_alerts(self, request: dict) -> None:
        session = self.conversation_key(request)
        job_id = (
            (request.get("job") or {}).get("job_id")
            or (request.get("task") or {}).get("job_id")
        )
        self.clear_blocker_alerts(session, job_id)

    def coalesce_blocker_alert(self, offer: dict, task: dict | None, ending: str) -> tuple[bool, str, dict]:
        """Circuit breaker: emit at most 1 player alert per (job_id, cursor, reason_category, step_target)."""
        session = self.conversation_key(offer)
        raw_offer_task = offer.get("task") if isinstance(offer.get("task"), dict) else {}
        merged_task = {**raw_offer_task, **(task if isinstance(task, dict) else {})}
        job_id = str(offer.get("job_id") or merged_task.get("job_id") or "unknown")
        cursor = int(merged_task.get("processed", 0) or 0)
        total = int(merged_task.get("total", 0) or 0)
        category = persona.normalize_blocker_category({**offer, "task": merged_task})
        alert_key = category + self._extract_blocker_step_tag(merged_task)
        cleaned_ending = self.clean(ending)[:235]
        first_alert = self.store.record_blocker_alert(session, job_id, cursor, alert_key, cleaned_ending)
        inv_digest = persona.resolve_inventory_digest(offer) if isinstance(offer, dict) else None
        wd = (offer.get("world_digest") if isinstance(offer, dict) else None) or {}
        wd_inv = (wd.get("inventory_digest") if isinstance(wd, dict) else None) or {}
        wd_prog = (wd.get("progress") if isinstance(wd, dict) else None) or {}
        has_deferrable = bool(
            merged_task.get("deferred_shortage_count")
            or (offer.get("deferred_shortage_count") if isinstance(offer, dict) else 0)
            or (wd_prog.get("deferred_shortage_count") if isinstance(wd_prog, dict) else 0)
            or (inv_digest and inv_digest.deferrable_shortages)
            or (wd_inv.get("deferrable_shortages") if isinstance(wd_inv, dict) else ())
        )
        envelope = persona.compose_blocker_envelope(
            job_id if job_id != "unknown" else None,
            category,
            cleaned_ending,
            processed=cursor,
            total=total,
            has_deferrable_shortage=has_deferrable,
        )
        final_reason = self.clean(envelope.reply_text)[:235]
        if first_alert:
            self.emitted_blocker_envelopes.append(envelope)
            self.trace.emit("blocker_alert_emitted", job_id=job_id, cursor=cursor, category=category, alert_key=alert_key)
            return True, final_reason, {
                "chat_actions": [btn.to_dict() for btn in envelope.buttons],
                "envelope": envelope.to_dict(),
            }
        self.suppressed_blocker_count += 1
        self.trace.emit("blocker_alert_suppressed", job_id=job_id, cursor=cursor, category=category, alert_key=alert_key)
        return False, final_reason, {}

    @staticmethod
    def _is_active_terrain_project(request: dict, active_spec: dict | None) -> bool:
        for key in ("draft", "job"):
            item = request.get(key)
            if isinstance(item, dict) and item.get("terrain") is True:
                return True
        if isinstance(active_spec, dict):
            if "terrain_design" in active_spec:
                return True
            if (active_spec.get("plan") or {}).get("terrain") is not None:
                return True
        return False

    @staticmethod
    def _is_read_only_or_control_message(message: str) -> bool:
        if READ_ONLY_OR_CONTROL_RE.search(message) or SHORTAGE_CONSULT_RE.search(message):
            return True
        if PURE_QUERY_RE.search(message) and not (
            REVISION_INTENT_RE.search(message) or TERRAIN_EVAL_REVISION_RE.search(message)
        ):
            return True
        return False

    def _can_run_terrain_pipeline(self) -> bool:
        return (
            callable(getattr(self.provider, "terrain_with_metrics", None))
            and (self.blender is not None or resolve_render_mode(self.render_mode) in ("skip", "mock"))
        )

    def _infer_terrain_route(self, request: dict, message: str, active_spec: dict | None) -> str | None:
        if any(request.get(flag) for flag in ("survey", "feedback", "retry_worksite", "event", "terrain_design")):
            return None
        if self.projects is not None and self.projects.conversation_intent(message) is not None:
            return None
        if self._is_read_only_or_control_message(message):
            return None
        if "site_authorization" not in request or not self._can_run_terrain_pipeline():
            return None
        if self._is_active_terrain_project(request, active_spec) and (
            REVISION_INTENT_RE.search(message) or TERRAIN_EVAL_REVISION_RE.search(message)
        ):
            return "revise"
        if active_spec is None and request.get("draft") is None and request.get("job") is None:
            digest = persona.parse_world_digest(request.get("world_digest"))
            relief = digest.elevation.relief if (digest is not None and digest.elevation is not None) else 0
            if relief == 0 and isinstance(request.get("sites"), list):
                for option in request["sites"]:
                    for gap in option.get("foundation_gaps", ()):
                        if isinstance(gap, list) and len(gap) == 3 and isinstance(gap[1], int):
                            relief = max(relief, abs(gap[1]))
            sloped = relief >= persona.SLOPED_RELIEF_THRESHOLD or (
                relief >= 2 and bool(re.search(r"(?is)山|坡|错层|依山|台地|悬挑|slope|hill|mountain", message))
            )
            if sloped and NEW_BUILD_INTENT_RE.search(message):
                return "new"
        return None

    def language_context(self, request: dict, message: str) -> dict:
        context = {key: request[key] for key in ("dimension", "position", "facing", "suggested_origin",
                                                 "approved_area", "ground_near_anchor")}
        context["message"] = message
        if self.projects is not None:
            context["workspace_projects"] = [project.context() for project in self.projects.catalog()[:40]]
        for key in ("phase", "event", "sites", "gaze"):
            if key in request:
                context[key] = request[key]
        context["recent"] = self.store.dialog(self.conversation_key(request))
        if "available_mod_blocks" in request:
            context["available_mod_blocks"] = sorted(request["available_mod_blocks"])
        if "supply" in request:
            supply = request["supply"]
            context["supply"] = {key: supply[key] for key in ("mode", "warehouse_approved", "containers",
                                                               "reason") if key in supply}
            rows = supply.get("requirements", {})
            context["supply"]["requirements"] = dict(sorted(rows.items(), key=lambda row: not row[1].get("missing"))[:16])
            context["supply"]["requirements_count"] = len(rows)
            if isinstance(supply, dict):
                shortage_plan = shortage_advisor.advise_material_shortages(
                    supply, available_mod_blocks=request.get("available_mod_blocks", ())
                )
                if shortage_plan.has_shortage:
                    context["shortage_advice"] = {
                        "pitch": shortage_plan.player_pitch_zh,
                        "replace_blocks": shortage_plan.replace_blocks_rules,
                        "fully_resolvable": shortage_plan.fully_resolvable_by_substitution,
                    }
        if "world_digest" in request and request["world_digest"] is not None:
            digest = persona.parse_world_digest(request["world_digest"])
            context["world_digest"] = digest.to_dict() if digest is not None else request["world_digest"]
            inv = digest.inventory_digest if digest is not None else persona.resolve_inventory_digest(request)
            guidance = persona.inventory_design_guidance(inv, request.get("available_mod_blocks", ()))
            if guidance is not None:
                context["inventory_guidance"] = guidance
        elif "supply" in request and isinstance(request["supply"], dict) and request["supply"].get("warehouse_items"):
            inv = persona.inventory_digest_from_supply(request["supply"])
            guidance = persona.inventory_design_guidance(inv, request.get("available_mod_blocks", ()))
            if guidance is not None:
                context["inventory_guidance"] = guidance
        job = request.get("job")
        _, spec = self.resolve_active_spec(request)
        if job is not None:
            context["construction"] = {key: job[key] for key in ("state", "building_version", "processed", "total") if key in job}
            if "placed" in job:
                context["construction"]["placed"] = job["placed"]
            if "supply" in job:
                context["construction"]["supply_phase"] = job["supply"]["phase"]
            context["task"] = self.task_context(request, request.get("task") or job)
            context["situational_digest"] = construction_intel.build_situational_digest(request)
            if (
                context["situational_digest"].get("regime") == "paused_obstacle"
                or job.get("state") in ("paused", "failed")
            ):
                obs_advice = obstacle_advisor.advise_construction_obstacle(
                    request,
                    plan=spec["plan"] if spec else None,
                )
                if obs_advice.has_obstacle:
                    context["obstacle_advice"] = obs_advice.to_dict()
        if spec is not None:
            plan = spec["plan"]
            context["design"] = {"kind": spec.get("kind", "window_wall"), "version": plan["building_version"],
                                 "parameters": spec["parameters"], "origin": plan["origin"],
                                 "rotation": plan["rotation"]}
            if self._is_active_terrain_project(request, spec):
                td = spec.get("terrain_design") or {}
                td_sections = [
                    {"id": sec.get("id"), "role": sec.get("role"), "module_count": len(sec.get("modules", ()))}
                    for sec in td.get("sections", ())[:24]
                    if isinstance(sec, dict)
                ]
                td_materials = sorted({
                    mod.get("block")
                    for sec in td.get("sections", ()) if isinstance(sec, dict)
                    for mod in sec.get("modules", ()) if isinstance(mod, dict) and isinstance(mod.get("block"), str)
                })[:32]
                context["design"]["is_terrain"] = True
                context["design"]["name"] = td.get("name") or spec.get("name", "当前地形建筑")
                if td_sections:
                    context["design"]["terrain_sections"] = td_sections
                if td_materials:
                    context["design"]["key_materials"] = td_materials
        if "site_authorization" in request:
            anchor = request["suggested_origin"]

            def relative(position):
                return [axis - origin for axis, origin in zip(position, anchor, strict=True)]

            context["fixed_site"] = True
            context["position"] = relative(context["position"])
            context["suggested_origin"] = [0, 0, 0]
            context["approved_area"] = {key: relative(position) for key, position in context["approved_area"].items()}
            if "sites" in context:
                context["sites"] = [{**option, "origin": relative(option["origin"])} for option in context["sites"]]
            if "design" in context:
                context["design"]["origin"] = relative(context["design"]["origin"])
            if "gaze" in context:
                context["gaze"] = {**context["gaze"], "position": relative(context["gaze"]["position"])}
        return context

    def handle(self, request, queued=None, cancelled=None):
        job = request.get("job", {})
        with ExitStack() as stack:
            stack.enter_context(self.trace.bind(request_id=request["request_id"], job_id=job.get("job_id"),
                                                building_version=job.get("building_version")))
            if cancelled is not None and hasattr(self.provider, "bind_cancel"):
                stack.enter_context(self.provider.bind_cancel(cancelled))
            if queued is not None:
                self.trace.emit("runtime_queue", duration_ms=(perf_counter_ns() - queued) / 1e6,
                                bridge_queue_ms=request.get("bridge_queue_ms"))
            with timed("runtime_request"):
                self._handle(request)

    def _route_active_terrain_revision(self, request, active_id, active_spec, message, prepared):
        if "site_authorization" not in request:
            raise DesignError("当前地形建筑需要在已授权的施工区（site_authorization）内才能勘测地形并提交改图审阅，请先确认施工区授权。")
        terrain_req = {**request, "terrain_design": "revise"}
        view = _InventoryAwareRuntimeProxy(self, terrain_req, active_id, active_spec)
        return terrain_design.handle(view, terrain_req, message, prepared)

    def _handle(self, request):
        request_id = request["request_id"]
        message = scrub(request["message"], self.redactions)
        action = "error"
        reply = None
        try:
            if request.get("event") in ("supply_update", "resume") or request.get("control") == "resume" or RESCAN_SUPPLY_CUE_RE.search(message):
                self._reset_request_blocker_alerts(request)
            prepared = self.store.design(self.proposal_id(request_id))
            active_id, active_spec = self.resolve_active_spec(request)
            is_active_terrain = self._is_active_terrain_project(request, active_spec)
            if (
                is_active_terrain
                and "site_authorization" not in request
                and not any(request.get(flag) for flag in ("survey", "feedback", "retry_worksite", "event", "terrain_design"))
                and not self._is_read_only_or_control_message(message)
                and (REVISION_INTENT_RE.search(message) or TERRAIN_EVAL_REVISION_RE.search(message))
            ):
                raise DesignError("当前地形建筑需要在已授权的施工区（site_authorization）内才能勘测地形并提交改图审阅，请先确认施工区授权。")
            inferred_terrain = self._infer_terrain_route(request, message, active_spec)
            if inferred_terrain is not None:
                request = {**request, "terrain_design": inferred_terrain}
            if request.get("terrain_design"):
                view = _InventoryAwareRuntimeProxy(self, request, active_id, active_spec)
                reply = terrain_design.handle(view, request, message, prepared)
                action = "terrain_edit" if request["terrain_design"] == "revise" else "terrain_design"
            elif request.get("event") == "supply_update":
                reply = self.material_reply(request, message)
                action = "get_material_status"
            elif request.get("retry_worksite"):
                self.review(request_id, "review", player_id=request["player_id"], request=request)
                action = "preview_design"
            elif request.get("feedback"):
                action = feedback.check(self, request, message, prepared=prepared,
                                        safe=lambda value: safe_message(value, self.redactions))
            elif request.get("survey"):
                if prepared is None:
                    if request.get("worksite"):
                        recent = self.store.dialog(self.conversation_key(request))
                        if recent and recent[-1]["action"] == "worksite_question":
                            request = {**request, "pending_worksite_goal": recent[-1]["message"][:240]}
                    intent, reason = survey.suggest(self, request, message)
                    if intent is None:
                        self.client.answer(request_id, safe_message(reason, self.redactions))
                        action = "worksite_question" if request.get("worksite") else "unsuitable"
                    else:
                        spec = self.design(request, intent)
                        self.review(request_id, "new", spec["plan"], observation_reason=reason,
                                    player_id=request["player_id"], request=request)
                        action = intent["action"]
                else:
                    self.review(request_id, "new", prepared["plan"], player_id=request["player_id"], request=request)
                    action = prepared["action"]
            elif prepared is None:
                base_context = self.language_context(request, message)
                max_retries = 0 if isinstance(self.provider, FixtureProvider) else MAX_SPATIAL_LINT_RETRIES
                retry_context = base_context
                for lint_attempt in range(max_retries + 1):
                    with timed("intent_provider"):
                        library_intent = (
                            self.projects.conversation_intent(message)
                            if lint_attempt == 0 and self.projects is not None and isinstance(self.provider, FixtureProvider)
                            else None
                        )
                        intent = library_intent or planning.decide(self, retry_context, request=request)
                    action = intent["action"]
                    if is_active_terrain and action in {"revise_design", "surgical_edit"}:
                        reply = self._route_active_terrain_revision(request, active_id, active_spec, message, prepared)
                        action = "terrain_edit"
                        break
                    try:
                        reply = self.dispatch(request, intent, prepared)
                        break
                    except SpatialLintError as lint_err:
                        if lint_attempt < max_retries:
                            retry_context = {**base_context, "validation": str(lint_err)}
                            continue
                        raise
            else:
                action = prepared["action"]
                intent = {"action": action}
                if is_active_terrain and action in {"revise_design", "surgical_edit"}:
                    reply = self._route_active_terrain_revision(request, active_id, active_spec, message, prepared)
                    action = "terrain_edit"
                else:
                    reply = self.dispatch(request, intent, prepared)
        except BridgeError as error:
            code = error.body.get("error") or "bridge_error"
            diagnostic = self.record_diagnostic(code)
            if code == "stale_request":
                return
            message = (error.body.get("message", diagnostic.recovery)
                       if code.startswith("project_") or request.get("terrain_design") else diagnostic.recovery)
            self.client.answer(request_id, safe_message(message, self.redactions))
            action = code
        except (DesignError, ProjectError) as error:
            self.client.answer(request_id, safe_message(str(error), self.redactions))
            action = "design_error"
            self.record_diagnostic(action)
        except ModelCancelled:
            return
        except ModelError as error:
            action = planning.error_code(error)
            self.client.answer(request_id, self.record_diagnostic(action).recovery)
        except (subprocess.SubprocessError, BadZipFile, FileNotFoundError, ValueError):
            action = "design_error"
            reply = "这次没能整理出可施工的方案。可以再说一下你想保留的尺寸、材料或位置。"
            self.client.answer(request_id, reply)
        self.store.remember(request_id, self.conversation_key(request), message, action, reply)

    def material_reply(self, request, message):
        supply = request.get("supply", {})
        inv = persona.resolve_inventory_digest(request)
        avail_mods = request.get("available_mod_blocks", ())
        opening = ""
        try:
            intent = planning.decide(self, self.language_context(request, message), request=request)
            if intent["action"] in {"get_material_status", "chat", "clarify"}:
                opening = safe_message(intent.get("message", ""), self.redactions)
        except ModelCancelled:
            raise
        except ModelError as error:
            opening = self.record_diagnostic(planning.error_code(error)).recovery
        target_id, _ = self.resolve_active_spec(request)
        if target_id is None:
            digest = persona.parse_world_digest(request.get("world_digest"))
            target_id = digest.progress.job_id if (digest and digest.progress) else None
        annotation = persona.format_inventory_annotation(supply, inv, avail_mods)
        shortage_plan = (
            shortage_advisor.advise_material_shortages(supply, target_id=target_id, available_mod_blocks=avail_mods)
            if isinstance(supply, dict)
            else None
        )
        sub_note = shortage_plan.player_pitch_zh if (shortage_plan is not None and shortage_plan.substitutions) else ""
        reply = safe_message(" ".join(filter(None, (opening, describe_supply(supply), annotation, sub_note))), self.redactions)[:580]
        base_lines = project_material_lines(supply, {}) if supply.get("requirements") else ()
        mat_lines = [safe_message(line, self.redactions)[:300]
                     for line in persona.annotated_material_lines(base_lines, supply, inv)]
        envelope = persona.build_supply_envelope(
            reply, target_id=target_id, supply=supply, inventory=inv,
            available_mod_blocks=avail_mods, material_lines=mat_lines,
        )
        if envelope is not None and shortage_plan is not None and shortage_plan.suggested_buttons:
            existing_cmds = {b.architect_command() for b in envelope.buttons}
            extra_btns = [b for b in shortage_plan.suggested_buttons if b.architect_command() not in existing_cmds]
            if extra_btns:
                merged_btns = (*envelope.buttons, *extra_btns)[:6]
                envelope = ChatActionEnvelope(
                    reply_text=envelope.reply_text,
                    buttons=merged_btns,
                    material_lines=envelope.material_lines,
                )
        if envelope is not None:
            self.client.answer(
                request["request_id"], reply,
                material_lines=list(envelope.material_lines),
                chat_actions=envelope.buttons,
                envelope=envelope,
            )
        else:
            self.client.answer(request["request_id"], reply)
        return reply

    def record_diagnostic(self, code):
        info = diagnose(code)
        self.trace.emit("diagnostic", code=code, component=info.component, kind=info.kind)
        return info

    @staticmethod
    def proposal_id(request_id):
        return str(uuid5(NAMESPACE_URL, "minecraft-architect:" + str(UUID(request_id))))

    def design(self, request, intent):
        with timed("building_generation"):
            return self._design(request, intent)

    def _load_or_rebuild_prior_model(self, prior: dict, available_mod_blocks=()) -> Building | None:
        plan_id = (prior.get("plan") or {}).get("plan_id")
        if plan_id:
            saved_path = self.store.directory(plan_id) / "building.json"
            if saved_path.is_file():
                return Building.read(saved_path)
        kind = prior.get("kind")
        if kind in DESIGNS and isinstance(prior.get("parameters"), dict):
            params = DESIGNS[kind].edit(prior["parameters"])
            if kind == "cottage":
                model = params.building(prior.get("footing") or ())
            elif kind == "voxel":
                model = params.building(available_mod_blocks or {})
                voxel_footings(model, (), (0, 0, 0), 0, prior=prior.get("footing", []))
            else:
                model = params.building()
            for row in prior.get("edits", ()):
                surgical.apply_edit(model, prior, row["edit"], row["gaze"], available_mod_blocks=available_mod_blocks)
            return model
        return None

    def _enforce_spatial_lint(
        self,
        building: Building,
        *,
        modules=None,
        sections=None,
        prior: dict | None = None,
        prior_model: Building | None = None,
        available_mod_blocks=(),
    ) -> None:
        with timed("spatial_linter"):
            lint_report = SpatialLinter.lint(building, modules=modules, sections=sections)
        if lint_report.ok:
            return
        if prior is None and prior_model is None:
            raise SpatialLintError(lint_report.format_feedback())
        ref_model = prior_model or (self._load_or_rebuild_prior_model(prior, available_mod_blocks) if prior else None)
        if ref_model is None:
            raise SpatialLintError(lint_report.format_feedback())
        prior_modules = (prior.get("parameters") or {}).get("modules") if prior and prior.get("kind") == "voxel" else None
        prior_sections = (prior.get("terrain_design") or {}).get("sections") if prior and isinstance(prior.get("terrain_design"), dict) else None
        prior_lint = SpatialLinter.lint(ref_model, modules=prior_modules, sections=prior_sections)
        old_keys = {(d.code, d.position) for d in prior_lint.errors}
        new_errors = tuple(d for d in lint_report.errors if (d.code, d.position) not in old_keys)
        if new_errors:
            filtered = type(lint_report)(False, new_errors, lint_report.elapsed_ms)
            raise SpatialLintError(filtered.format_feedback())

    def _design(self, request, intent):
        action = intent["action"]
        if action == "surgical_edit":
            return self.local_edit(request, intent)
        if action == "load_project":
            return self.load_project(request, intent)
        prior = None
        old_version = 0
        kind = intent.get("kind", "window_wall")
        factory = DESIGNS[kind]
        prefix = "wall" if kind == "window_wall" else kind
        building_id = prefix + "_" + UUID(request["request_id"]).hex
        if action == "revise_design":
            visible = request.get("draft") or request.get("job")
            if visible is None:
                raise DesignError("请先告诉我你想从哪一份建筑方案开始。")
            _, prior = self.resolve_active_spec(request)
            if prior is None:
                raise DesignError("找不到本地设计参数，请重新发起设计。")
            if kind != prior.get("kind", "window_wall"):
                raise DesignError("原建筑和本次改图的类型必须一致。")
            plan = prior["plan"]
            old_version = plan["building_version"]
            if old_version != intent["base_version"]:
                raise DesignError("引用的建筑版本已过期。请描述对当前版本的改动。")
            building_id = plan["building_id"]
        base = factory.edit(prior["parameters"]) if prior else None
        parameters = factory.edit(intent["changes"], base)
        footing = None
        if kind == "cottage":
            footing = prior.get("footing") if prior else intent.get("_survey_footing") if request.get("survey") else None
            if footing is not None and base and (parameters.width, parameters.depth) != (base.width, base.depth):
                raise DesignError("更改已勘察住宅的占地需要重新观察地基。")
            building = parameters.building(footing or ())
        elif kind == "voxel":
            building = parameters.building(request.get("available_mod_blocks", {}))
        else:
            building = parameters.building()
        blocks = {block.state.block_id for block in building.blocks.values()}
        missing = sorted(block for block in blocks if not block.startswith("minecraft:")
                         and block not in request.get("available_mod_blocks", {}))
        if missing:
            raise DesignError("当前世界未启用这些受支持的模组材料 " + "、".join(missing) + "。")
        draft = request.get("draft")
        locked = draft["revision"] if draft is not None else "job" in request
        if request.get("survey"):
            origin = tuple(base + offset for base, offset in zip(request["suggested_origin"], intent["origin"], strict=True))
            rotation = intent["rotation"]
        elif kind == "voxel" and prior is None:
            site_context = request
            if "site_authorization" in request and isinstance(intent.get("origin"), list):
                intent = {**intent, "origin": [a + b for a, b in zip(request["suggested_origin"], intent["origin"], strict=True)]}
            origin, rotation = placement(intent, site_context, None, False)
            if "origin" not in intent:
                origin = fitted_origin(building, request, rotation)
        elif kind == "voxel":
            origin, rotation = placement({"origin": prior["plan"]["origin"], "rotation": prior["plan"]["rotation"]},
                                         request, prior["plan"], True)
        elif "site_authorization" in request:
            rotation = request["site_rotation"]
            if intent.get("origin") not in (None, "here", [0, 0, 0]) or intent.get("rotation") not in (None, "here", rotation):
                raise DesignError("副本使用玩家已授权的原点和朝向。更换位置时请重新审阅施工区。")
            origin = tuple(request["suggested_origin"])
            if prior:
                origin, rotation = tuple(prior["plan"]["origin"]), prior["plan"]["rotation"]
        else:
            origin, rotation = placement(intent, request, prior["plan"] if prior else None,
                                         action == "revise_design" and locked)
        if kind == "voxel":
            footing = voxel_footings(building, request.get("sites", ()), origin, rotation,
                                     prior=prior.get("footing", []) if prior else None)
        avail_mods = request.get("available_mod_blocks")
        edits = prior.get("edits", []) if prior else []
        for edit in edits:
            surgical.apply_edit(
                building,
                {"kind": kind, "parameters": asdict(parameters)},
                edit["edit"],
                edit["gaze"],
                available_mod_blocks=avail_mods,
            )
        self._enforce_spatial_lint(
            building,
            modules=parameters.modules if kind == "voxel" else None,
            prior=prior,
            available_mod_blocks=avail_mods or {},
        )
        worksite_order = intent.get("_worksite_order") if request.get("worksite") else None
        plan_id = self.proposal_id(request["request_id"])
        archive = self.projects.archive(building, plan_id, kind) if self.projects is not None and action == "create_design" else None
        contracts = infer_step_contracts(
            building,
            foundation=footing or (),
            modules=parameters.modules if kind == "voxel" else None,
            kind=kind,
        )
        spec = self.store.reserve(plan_id, building_id, old_version,
                                  building, origin, rotation, parameters, action, kind=kind, footing=footing,
                                  worksite_order=worksite_order, edits=edits, project_name=archive,
                                  goal=prior.get("goal", "") if prior else self.clean(
                                      request.get("pending_worksite_goal") or request.get("message", "")),
                                  player_update=self.clean(request.get("message", "")) if prior else "",
                                  schema_version=PLAN_SCHEMA_V2, step_contracts=contracts)
        return spec

    def load_project(self, request, intent):
        if self.projects is None:
            raise ProjectError("当前 Architect 会话没有工作区项目库。")
        name, model, _, _ = self.projects.load_building_project(intent["project_name"])
        place = dict(intent)
        if "site_authorization" in request and isinstance(place.get("origin"), list):
            place["origin"] = [base + offset for base, offset in zip(request["suggested_origin"], place["origin"], strict=True)]
        place.setdefault("rotation", request.get("site_rotation", (ROTATION[request["facing"]] + 180) % 360))
        origin, rotation = placement(place, request, None, False)
        if "origin" not in place:
            origin = project_origin(model, request, rotation)
        plan_id = self.proposal_id(request["request_id"])
        contracts = infer_step_contracts(model, kind="project")
        try:
            return self.store.reserve(plan_id, "project_" + UUID(plan_id).hex, 0, model, origin, rotation, {},
                                      "load_project", kind="project", project_name=name, source_project=name,
                                      goal=self.clean(request.get("message", "")),
                                      schema_version=PLAN_SCHEMA_V2, step_contracts=contracts)
        except ValueError as error:
            raise ProjectError(str(error)) from error

    def local_edit(self, request, intent):
        plan_id, prior = self.resolve_active_spec(request)
        if prior is None or plan_id is None:
            raise DesignError("我需要一份已有的方案，才能找出要改的那一处。")
        plan = prior["plan"]
        if intent["base_version"] != plan["building_version"]:
            raise DesignError("方案已经更新。请重新指一下你想改的地方。")
        model = Building.read(self.store.directory(plan_id) / "building.json")
        gaze = surgical.local_gaze(request.get("gaze"), plan)
        edit = intent["edit"]
        avail_mods = request.get("available_mod_blocks")
        before = model.blocks.copy()
        surgical.apply_edit(model, prior, edit, gaze, available_mod_blocks=avail_mods)
        if model.blocks == before:
            raise DesignError("这处已经用上了你选择的材料。")
        prior_model = Building(model.name)
        prior_model.blocks = before
        prior_modules = (prior.get("parameters") or {}).get("modules") if prior.get("kind") == "voxel" else None
        prior_sections = (prior.get("terrain_design") or {}).get("sections") if isinstance(prior.get("terrain_design"), dict) else None
        self._enforce_spatial_lint(
            model,
            modules=prior_modules,
            sections=prior_sections,
            prior=prior,
            prior_model=prior_model,
            available_mod_blocks=avail_mods or {},
        )
        terrain_meta = plan.get("terrain")
        foundation_arg = (terrain_meta or {}).get("foundation") or prior.get("footing") or ()
        contracts = infer_step_contracts(
            model,
            foundation=foundation_arg,
            modules=prior_modules,
            sections=prior_sections,
            kind=prior.get("kind"),
        )
        return self.store.reserve(self.proposal_id(request["request_id"]), plan["building_id"], plan["building_version"],
                                  model, plan["origin"], plan["rotation"], prior["parameters"], intent["action"],
                                  kind=prior["kind"], footing=prior.get("footing"),
                                  source_project=plan.get("source_project"), edits=[*prior.get("edits", []), {"edit": edit, "gaze": gaze}],
                                  goal=prior.get("goal", ""), player_update=self.clean(request.get("message", "")),
                                  terrain=terrain_meta, terrain_design=prior.get("terrain_design"),
                                  schema_version=PLAN_SCHEMA_V2, step_contracts=contracts)

    def review(self, request_id, mode, plan=None, *, observation_reason="", player_id=None, proposal_message="",
               report=None, ready=False, request=None):
        if report is None:
            with timed("bridge_review"):
                report = self.client.stage(request_id, mode, plan)
        version = report["new_version"]
        plan_id = version["plan_id"]
        self.trace.emit("proposal", request_id=request_id, plan_id=plan_id, building_version=version["building_version"])
        counts = report["counts"]
        materials = {}
        for row in report["changes"]:
            if row["category"] in ("add", "replace"):
                material = row["desired"]["id"].removeprefix("minecraft:")
                materials[material] = materials.get(material, 0) + 1
        details = "、".join(f"{kind} ×{count}" for kind, count in sorted(materials.items())) or "无需新增材料"
        reasons = {"protected_facility": "保护设施", "protected_area": "玩家保护区",
                   "outside_effect": "可能影响范围外方块", "outside_worksite": "超出施工区",
                   "hazardous_terrain": "液体或危险地形", "site_not_loaded": "区块尚未加载",
                   "terrain_effect_outside_scope": "会覆盖区域外的草方块"}
        conflicts = [str(tuple(row["world"])) + reasons.get(row.get("reason"), "")
                     for row in report["changes"] if row["category"] == "conflict"][:3]
        supply = report.get("supply") or (request.get("supply") if isinstance(request, dict) else None)
        inv = persona.resolve_inventory_digest(request) if isinstance(request, dict) else persona.inventory_digest_from_supply(supply)
        avail_mods = request.get("available_mod_blocks", ()) if isinstance(request, dict) else ()
        if supply:
            details = describe_supply(supply, approval=True)
            inv_note = persona.format_inventory_annotation(supply, inv, avail_mods)
            if inv_note:
                details = details.rstrip("。") + "。" + inv_note
        project = version.get("source_project") or (plan or {}).get("source_project")
        has_deferrable = bool(inv and inv.deferrable_shortages)
        raw_lines = project_material_lines(supply, materials) if ((project or ready or has_deferrable) and (len(details) > 235 or has_deferrable)) else ()
        material_lines = persona.annotated_material_lines(raw_lines, supply, inv) if raw_lines else ()
        if material_lines:
            inv_summary = persona.format_inventory_annotation(supply, inv, avail_mods) if has_deferrable else ""
            details = ("明细见下方。" + inv_summary).rstrip("。") if inv_summary else "明细见下方"
            if supply and not supply.get("warehouse_approved"):
                details += "。把材料放进附近箱子，再告诉我「材料齐了」"
        reason = f"。冲突位置 {'、'.join(conflicts)}，请先处理" if conflicts else ""
        if grass := report.get("covered_grass"):
            reason += f"。建筑覆盖的 {len(grass)} 处区域内草方块可能自然变为泥土，位置见审阅报告"
        if preparation := report.get("preparation"):
            summary = preparation["counts"]
            labels = {"vegetation": "草木", "soil": "泥土", "stone": "天然石块", "logs": "原木", "leaves": "树叶",
                      "wood": "木料", "masonry": "砌块", "hand": "其他可清理障碍"}
            groups = "、".join(f"{labels[kind]} {count}" for kind, count in summary.items())
            reason += "。现场准备 " + (groups or "无需清理")
        observed = safe_message(observation_reason, self.redactions)[:160].rstrip("。.!！")
        site_note = persona.describe_site_grounding(request) if isinstance(request, dict) and not proposal_message else ""
        opening = safe_message(proposal_message or site_note, self.redactions)
        prefix = f"{opening} " if opening else ""
        if observed:
            prefix += f"现场判断 {observed}。 "
        reply = safe_message(prefix + f"候选 V{version['building_version']}。保留 {counts['keep']}，"
                             f"补建 {counts['add']}，拆除 {counts['remove']}，替换 {counts['replace']}，"
                             f"保护对象 {counts['conflict']}。材料 {details.rstrip('。')}{reason}。", self.redactions)
        clean_lines = [safe_message(line, self.redactions)[:300] for line in material_lines]
        envelope = persona.build_review_envelope(
            reply,
            plan_id=plan_id,
            mode=mode,
            material_lines=clean_lines,
            supply=supply,
            inventory=inv,
            available_mod_blocks=avail_mods,
        )
        answer_kwargs = {"review": True, "chat_actions": envelope.buttons, "envelope": envelope}
        if clean_lines:
            answer_kwargs["material_lines"] = clean_lines
        self.client.answer(request_id, reply, **answer_kwargs)
        if ready:
            self.client.preview_ready(plan_id, player_id)
        else:
            self.queue_preview(report, player_id)
        return reply

    def queue_preview(self, report, player_id):
        with self.preview_lock:
            try:
                self.preview_queue.put_nowait((report, player_id))
            except Full:
                return
            if self.preview_thread is None:
                self.preview_thread = Thread(target=self.render_previews, name="architect-preview", daemon=True)
                self.preview_thread.start()

    def render_previews(self):
        while True:
            with self.preview_lock:
                try:
                    report, player_id = self.preview_queue.get_nowait()
                except Empty:
                    self.preview_thread = None
                    return
            plan_id = report["new_version"]["plan_id"]
            try:
                folder = self.store.directory(plan_id)
                report_file = folder / "review.json"
                write_json(report_file, report)
                spec = self.store.design(plan_id)
                project = spec.get("project_name") if spec else None
                if project is not None:
                    self.render_archived(plan_id, project, player_id)
                elif self.blender is not None or resolve_render_mode(self.render_mode) in ("skip", "mock"):
                    with self.trace.bind(plan_id=plan_id), timed("blender_review"):
                        if not (folder / "proposed.png").is_file():
                            kwargs = {"multi_angle": True}
                            if self.render_mode is not None:
                                kwargs["render_mode"] = self.render_mode
                            self.render(report_file, self.instance, folder, self.blender, **kwargs)
                    if player_id is not None and (folder / "proposed.png").is_file():
                        self.client.preview_ready(plan_id, player_id)
            except Exception as error:
                self.trace.emit("preview_background_failure", plan_id=plan_id, error_type=type(error).__name__)

    def render_archived(self, plan_id, name, player_id):
        _, model, data, output = self.projects.load_building_project(name)
        snapshot = Building.read(self.store.directory(plan_id) / "building.json")
        if model != snapshot or output.resolve() != output:
            return
        preview = preview_for(name, model, name=name)
        verification = output / "verification.json"
        try:
            ready = (json.loads(verification.read_text(encoding="utf-8")).get("building_sha256")
                     == sha256(data.read_bytes()).hexdigest() and all((output / file).is_file() for file in preview.files))
        except (OSError, ValueError, AttributeError):
            ready = False
        if not ready and (self.blender is not None or resolve_render_mode(self.render_mode) in ("skip", "mock")):
            with self.trace.bind(plan_id=plan_id), timed("blender_project"):
                kwargs = {"quality": "draft", "instance": self.instance, "timeout": 300}
                if self.render_mode is not None:
                    kwargs["render_mode"] = self.render_mode
                self.project_render(self.blender, data, output, name, **kwargs)
            ready = all((output / file).is_file() for file in preview.files)
        if ready and player_id is not None:
            self.client.preview_ready(plan_id, player_id, project={
                "name": name, "image": preview.views[0].image, "scene": preview.scene_file,
            })

    def dispatch(self, request, intent, prepared):
        request_id = request["request_id"]
        action = intent["action"]
        if action in DESIGN:
            _, active_spec = self.resolve_active_spec(request)
            if action in {"revise_design", "surgical_edit"} and self._is_active_terrain_project(request, active_spec):
                active_id, _ = self.resolve_active_spec(request)
                return self._route_active_terrain_revision(
                    request, active_id, active_spec, scrub(request.get("message", ""), self.redactions), prepared
                )
            spec = prepared or self.design(request, intent)
            message = intent.get("message", "")
            if action == "load_project":
                name = spec["project_name"]
                project = self.projects.resolve(name)
                title = project.title if project else name
                message = (f"已载入《{title}》（共 {len(spec['plan']['actions'])} 个方块）。"
                           f"全息虚影就在施工区，预览工程位于 previews/{name}/。")
            return self.review(request_id, "new" if action in {"create_design", "load_project"} else "revise",
                               spec["plan"], player_id=request["player_id"], proposal_message=message, request=request)
        elif action in PREVIEW_ACTIONS:
            return self.review(request_id, "review", player_id=request["player_id"], request=request)
        if action in STATUS_ACTIONS and not intent.get("message"):
            job = request.get("job")
            digest = persona.parse_world_digest(request.get("world_digest"))
            diag_text = diagnose(job["reason"]).recovery if job and job.get("reason") and job["reason"] != "awaiting_materials" else ""
            text = persona.compose_progress_reply(job, digest, diag_text)
        elif action == "list_projects":
            projects = self.projects.catalog() if self.projects is not None else ()
            entries = "、".join(f"{project.title}（{project.name}）" for project in projects[:8])
            more = f"一共 {len(projects)} 份。" if len(projects) > 8 else ""
            text = (f"现成项目有 {entries}。{more}报个名字，我就能在施工区投影给你看。"
                    if projects else "项目库里还没有可用的建筑。你可以先告诉我想设计什么。")
        elif action == "get_capabilities":
            text = "我是你的随行建筑搭档：不用记繁琐子命令，直接 @Builder 跟我聊就行——我会自动看地形坡度选址、按附近箱子库存用料、出全息预览，施工中途也能随时局部改图或后置缺料软装。"
        elif action == "get_material_status":
            supply = request.get("supply", {})
            inv = persona.resolve_inventory_digest(request)
            avail_mods = request.get("available_mod_blocks", ())
            annotation = persona.format_inventory_annotation(supply, inv, avail_mods)
            shortage_plan = shortage_advisor.advise_material_shortages(supply, available_mod_blocks=avail_mods) if isinstance(supply, dict) else None
            sub_note = shortage_plan.player_pitch_zh if (shortage_plan is not None and shortage_plan.substitutions) else ""
            text = " ".join(filter(None, (describe_supply(supply), annotation, sub_note)))
        elif action == "get_world_context":
            site_grounding = persona.describe_site_grounding(request)
            prefix = f"{site_grounding}。" if site_grounding else ""
            text = f"{prefix}我建议从 {tuple(request['suggested_origin'])} 开始勘察。"
        elif action == "pause_construction":
            self.client.pause(request_id)
            text = "我先在当前工序停稳，等你下一步安排。"
        elif action in ("request_resume", "request_cancel"):
            verb = action.removeprefix("request_")
            if verb == "resume":
                self._reset_request_blocker_alerts(request)
            self.client.answer(request_id, "请点击按钮确认。", control=verb)
            return "请点击按钮确认。"
        else:
            text = ""
        reply = safe_message(" ".join(filter(None, (intent.get("message"), text))), self.redactions)
        inv = persona.resolve_inventory_digest(request)
        supply = request.get("supply")
        if action == "get_material_status" or (
            action in ("chat", "clarify")
            and inv is not None
            and bool(inv.deferrable_shortages)
            and bool(re.search(r"(?is)书架|软装|家具|缺|材料|bookshelf|shortage|furnish", request.get("message", "") + " " + reply))
        ):
            avail_mods = request.get("available_mod_blocks", ())
            if action in ("chat", "clarify"):
                annotation = persona.format_inventory_annotation(supply, inv, avail_mods)
                if annotation and "紧缺" not in reply:
                    reply = safe_message(f"{reply} {annotation}", self.redactions)
            target_id, _ = self.resolve_active_spec(request)
            if target_id is None:
                digest = persona.parse_world_digest(request.get("world_digest"))
                target_id = digest.progress.job_id if (digest and digest.progress) else None
            base_lines = project_material_lines(supply, {}) if isinstance(supply, dict) and supply.get("requirements") else ()
            mat_lines = [safe_message(line, self.redactions)[:300]
                         for line in persona.annotated_material_lines(base_lines, supply, inv)]
            envelope = persona.build_supply_envelope(
                reply, target_id=target_id, supply=supply, inventory=inv,
                available_mod_blocks=avail_mods, material_lines=mat_lines,
            )
            if envelope is not None:
                self.client.answer(
                    request_id, reply,
                    material_lines=list(envelope.material_lines),
                    chat_actions=envelope.buttons,
                    envelope=envelope,
                )
                return reply
        self.client.answer(request_id, reply)
        return reply

    def run(self, should_stop=lambda: False):
        if hasattr(self.provider, "should_stop"):
            self.provider.should_stop = should_stop
        self.trace.start()
        try:
            self._poll(should_stop)
        finally:
            self.trace.close()

    def _poll(self, should_stop):
        pending = {}
        failures = {}
        disconnected = False
        planner_task = None
        next_planner_poll = 0
        with ExitStack() as stack:
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=2, thread_name_prefix="architect"))
            planner_pool = stack.enter_context(ThreadPoolExecutor(max_workers=1, thread_name_prefix="architect-plan")) \
                if self.parallel_planning else None
            while not should_stop():
                for request_id, (future, _) in list(pending.items()):
                    if not future.done():
                        continue
                    del pending[request_id]
                    try:
                        future.result()
                    except (OSError, BridgeError, sqlite3.Error, ValueError) as error:
                        self.trace.emit("runtime_delivery", request_id=request_id, error_type=type(error).__name__)
                        failures[request_id] = monotonic() + 1
                try:
                    requests = self.client.inbox(task_brain=True) if self.parallel_planning else self.client.inbox()
                except (OSError, BridgeError, ValueError):
                    if not disconnected:
                        self.record_diagnostic("bridge_unavailable")
                        disconnected = True
                    sleep(1)
                    continue
                if disconnected:
                    self.trace.emit("bridge_restored")
                    disconnected = False
                if planner_pool is not None and monotonic() >= next_planner_poll:
                    if planner_task is not None and planner_task.done():
                        try:
                            planner_task.result()
                        except BridgeError as error:
                            self.record_diagnostic(error.body.get("error", "bridge_unavailable"))
                        except (OSError, ValueError, KeyError):
                            self.record_diagnostic("bridge_unavailable")
                        planner_task = None
                    if planner_task is None and not requests and not pending:
                        planner_task = planner_pool.submit(planning.run_once, self)
                        next_planner_poll = monotonic() + 1.25
                live = {request["request_id"] for request in requests}
                for request_id, (_, cancelled) in pending.items():
                    if request_id not in live:
                        cancelled.set()
                failures = {key: value for key, value in failures.items() if key in live and value > monotonic()}
                for request in requests:
                    request_id = request["request_id"]
                    if len(pending) < 2 and request_id not in pending and request_id not in failures:
                        cancelled = Event()
                        pending[request_id] = (pool.submit(self.handle, request, perf_counter_ns(), cancelled.is_set), cancelled)
                sleep(0.2)
