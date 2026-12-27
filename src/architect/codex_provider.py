"""Interpret bounded Architect context through the official Codex SDK."""

import asyncio
from base64 import b64encode
from contextlib import aclosing
from contextlib import contextmanager
from contextvars import ContextVar
from collections import Counter
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import perf_counter
from uuid import UUID

from src.architect.codex_budget import DEFAULT_MAX_TOKENS, DEFAULT_MAX_TURNS, CodexBudget, validate_limits
from src.architect.codex_sdk import (
    WORK_ROOT, auth_summary, config_request, require_safe_config, safe_failure,
    safety_options, sdk_config, summarize_config,
)
from src.architect.design import (COTTAGE_ROOFS, COTTAGE_SIZES, DESIGNS, ENTRIES, GLASS, INTERIORS,
                                  MASONRY, MODULE_MODES, ROOFS, ROOF_FORMS, STYLES, WINDOW_LAYOUTS, WOODS)
from src.architect.observations import rgb_png
from src.architect.telemetry import model_turn
from src.architect.providers import (ACTIONS, PROMPT, TASK_TOPICS, WORK_STRATEGIES, InvalidOutput,
                                     ModelBudgetExhausted, ModelCancelled, ModelError, ModelRateLimited, ModelTimeout, parse_intent)
from src.architect.providers import _bad_constant, _unique_pairs
from src.architect.grammar import LIGHTING, ROOF_STYLES
from src.architect.scene import SCENE_SCHEMA, VISION_PROMPT, decode_scene, scene_context_message
from src.architect import feedback, survey, terrain_design
from src.core.roof import COURSE_STYLES
from src.renderers.revision_preview import resolve_render_mode

DEFAULT_MODEL = "gpt-6.2-sol"
DEFAULT_EFFORT = "medium"
REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
MAX_CONTEXT_BYTES = 20000
MAX_RESPONSE_BYTES = 32768
SLIDING_WINDOW_RECENT = 4
MAX_RECENT_MESSAGE_CHARS = 600
MAX_RECENT_REPLY_CHARS = 180
CONTEXT_KEYS = (
    "message", "dimension", "position", "facing", "suggested_origin", "approved_area",
    "ground_near_anchor", "fixed_site", "construction", "design", "supply", "available_mod_blocks",
    "phase", "event", "sites", "gaze", "workspace_projects", "task", "work", "tool_results",
    "world_digest", "inventory_guidance", "shortage_advice", "situational_digest",
    "history_summary", "validation",
)
NON_TOOL_ITEMS = {"userMessage", "agentMessage", "reasoning", "functionCallOutput", "contextCompaction"}

WALL_FIELDS = {
    **{key: {"type": ["integer", "null"]} for key in ("width", "height", "window_width", "window_height")},
    **{key: {"type": ["string", "null"], "enum": [*values, None]}
       for key, values in (("style", STYLES), ("wood", WOODS), ("masonry", MASONRY), ("glass", GLASS), ("roof", ROOFS))},
    "porch": {"type": ["boolean", "null"]},
}
DESIGN_FIELDS = {
    **WALL_FIELDS,
    "depth": {"type": ["integer", "null"], "enum": [*COTTAGE_SIZES, None]},
    **{key: {"type": ["string", "null"], "enum": [*values, None]}
       for key, values in (("entry", ENTRIES), ("windows", WINDOW_LAYOUTS), ("roof_form", ROOF_FORMS),
                           ("interior", INTERIORS), ("roof", tuple(dict.fromkeys((*ROOFS, *COTTAGE_ROOFS)))))},
}
POINT = {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3}
NULLABLE_POINT = {"anyOf": [POINT, {"type": "null"}]}
STRING_OR_ARRAY = {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}, {"type": "null"}]}
ALL_ROOF_STYLES = tuple(dict.fromkeys((*ROOF_STYLES, *COURSE_STYLES)))
BLOCK_PROPERTY_FIELDS = {
    key: {"type": ["string", "null"]}
    for key in ("axis", "facing", "half", "type", "hanging", "hinge", "open", "powered", "shape", "waterlogged")
}
BLOCK_PROPERTIES_SCHEMA = {
    "type": ["object", "null"],
    "properties": BLOCK_PROPERTY_FIELDS,
    "required": list(BLOCK_PROPERTY_FIELDS),
    "additionalProperties": False,
}
MODULE_FIELDS = {
    "mode": {"type": "string", "enum": list(MODULE_MODES)},
    "from": NULLABLE_POINT,
    "to": NULLABLE_POINT,
    "block": {"type": ["string", "null"]},
    "properties": BLOCK_PROPERTIES_SCHEMA,
    "style": {"type": ["string", "null"], "enum": [*ALL_ROOF_STYLES, None]},
    "overhang": {"type": ["integer", "null"], "enum": [0, 1, 2, None]},
    "ridge_axis": {"type": ["string", "null"], "enum": ["x", "z", None]},
    "pitch": {"type": ["integer", "null"], "enum": [1, 2, 3, 4, None]},
    "spacing": {"type": ["integer", "null"]},
    "hollow": {"type": ["boolean", "null"]},
    "connect_steps": {"type": ["boolean", "null"]},
    "drop_to_ground": {"type": ["boolean", "null"]},
    "facing": {"type": ["string", "null"], "enum": ["north", "east", "south", "west", None]},
    "hinge": {"type": ["string", "null"], "enum": ["left", "right", None]},
    "backing_block": {"type": ["string", "null"]},
    "height_expr": {"type": ["string", "null"]},
    "where": {"type": ["string", "null"]},
    "control_a": NULLABLE_POINT,
    "control_b": NULLABLE_POINT,
    "width": {"type": ["integer", "null"], "enum": [1, 2, 3, 4, 5, 6, 7, 8, None]},
    "height": {"type": ["integer", "null"], "enum": [1, 2, 3, 4, 5, 6, 7, 8, None]},
    "vertical_spacing": {"type": ["integer", "null"], "enum": [*range(2, 17), None]},
    "margin": {"type": ["integer", "null"], "enum": [*range(0, 9), None]},
    "sill_block": {"type": ["string", "null"]},
    "lintel_block": {"type": ["string", "null"]},
    "match": STRING_OR_ARRAY,
    "from_block": {"type": ["string", "null"]},
    "section": STRING_OR_ARRAY,
}
INTENT_DESIGN_FIELDS = {
    **DESIGN_FIELDS,
    "name": {"type": ["string", "null"]},
    "overlay": {"type": ["boolean", "null"]},
    "lighting": {"type": ["string", "null"], "enum": [*LIGHTING, None]},
    "modules": {"type": ["array", "null"], "items": {
        "type": "object", "properties": MODULE_FIELDS,
        "required": list(MODULE_FIELDS), "additionalProperties": False,
    }},
}
EDIT_BOX = {
    "anyOf": [
        {"type": "object", "properties": {"from": POINT, "to": POINT},
         "required": ["from", "to"], "additionalProperties": False},
        {"type": "null"},
    ]
}
EDIT_FIELDS = {
    "surface": {"type": "string", "enum": ["wall", "window", "roof", "replace_blocks"]},
    "material": {"type": ["string", "null"]},
    "to_block": {"type": ["string", "null"]},
    "match": STRING_OR_ARRAY,
    "from_block": {"type": ["string", "null"]},
    "where": {"type": ["string", "null"]},
    "section": STRING_OR_ARRAY,
    "box": EDIT_BOX,
    "properties": BLOCK_PROPERTIES_SCHEMA,
    "width": {"type": ["integer", "null"], "enum": [1, 2, 3, 4, 5, None]},
    "height": {"type": ["integer", "null"], "enum": [1, 2, 3, 4, 5, None]},
    "floor_to_ceiling": {"type": ["boolean", "null"]},
}
FIELDS = {
    "action": {"type": "string", "enum": sorted(ACTIONS)},
    "project_name": {"type": ["string", "null"]},
    "kind": {"type": ["string", "null"], "enum": [*DESIGNS, None]},
    "changes": {
        "type": ["object", "null"], "properties": INTENT_DESIGN_FIELDS,
        "required": list(INTENT_DESIGN_FIELDS), "additionalProperties": False,
    },
    "base_version": {"type": ["integer", "null"]},
    "edit": {"type": ["object", "null"], "properties": EDIT_FIELDS,
             "required": list(EDIT_FIELDS), "additionalProperties": False},
    "origin": {"anyOf": [
        {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3},
        {"type": "string", "enum": ["here"]}, {"type": "null"},
    ]},
    "rotation": {"anyOf": [
        {"type": "integer", "enum": [0, 90, 180, 270]},
        {"type": "string", "enum": ["here"]}, {"type": "null"},
    ]},
    "message": {"type": ["string", "null"]},
    "topic": {"type": ["string", "null"], "enum": [*TASK_TOPICS, None]},
    "strategy": {"type": ["string", "null"], "enum": [*WORK_STRATEGIES, None]},
    "group": {"type": ["string", "null"]},
    "stance": {"type": ["array", "null"], "items": {"type": "integer"}},
    "current_subgoal": {"type": ["string", "null"]},
    "pending_subgoals": {"type": ["array", "null"], "items": {"type": "string"}},
}
INTENT_SCHEMA = {
    "type": "object", "properties": FIELDS,
    "required": list(FIELDS), "additionalProperties": False,
}


def _clean_recent_row(row: dict, *, include_reply: bool = True) -> dict:
    cleaned = {"message": str(row["message"])[:MAX_RECENT_MESSAGE_CHARS]}
    if "action" in row:
        cleaned["action"] = str(row["action"])[:48]
    if include_reply and row.get("reply"):
        cleaned["reply"] = str(row["reply"])[:MAX_RECENT_REPLY_CHARS]
    return cleaned


def compress_dialog_history(older_turns: list[dict], *, max_decisions: int = 6) -> dict:
    """Summarize older multi-turn history outside the live sliding window into a bounded digest."""
    counts = Counter(str(turn.get("action", "chat"))[:32] for turn in older_turns)
    significant_actions = {
        "create_design", "revise_design", "surgical_edit", "load_project",
        "terrain_design", "terrain_edit", "get_material_status", "pause_construction",
    }
    milestones: list[str] = []
    seen_snippets: set[str] = set()
    for idx, turn in enumerate(older_turns, 1):
        act = str(turn.get("action", "chat"))
        msg = str(turn.get("message", "")).strip()
        snippet = msg[:56] + ("…" if len(msg) > 56 else "")
        if act in significant_actions or idx == 1 or idx == len(older_turns):
            entry = f"#{idx}[{act}] {snippet}"
            if snippet not in seen_snippets:
                seen_snippets.add(snippet)
                milestones.append(entry)
    if len(milestones) > max_decisions:
        milestones = [milestones[0], *milestones[-(max_decisions - 1):]]
    first_msg = str(older_turns[0].get("message", "")).strip()
    return {
        "compressed_turns": len(older_turns),
        "initial_goal": first_msg[:100] + ("…" if len(first_msg) > 100 else ""),
        "key_decisions": milestones,
        "action_counts": dict(sorted(counts.items())),
    }


def compact_terrain_payload(payload: dict, *, max_bytes: int = 120_000) -> str:
    """Bound multi-turn terrain design payloads so prompts never bloat toward 230s timeouts."""
    working = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    while True:
        encoded = json.dumps(working, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) <= max_bytes:
            return encoded
        terrain = working.get("terrain")
        if isinstance(terrain, dict) and len(terrain.get("low_plants", ())) > 32:
            terrain["low_plants"] = terrain["low_plants"][:max(32, len(terrain["low_plants"]) // 2)]
        elif isinstance(terrain, dict) and len(terrain.get("features", ())) > 64:
            terrain["features"] = terrain["features"][:max(64, len(terrain["features"]) // 2)]
        elif len(working.get("material_palette", ())) > 96:
            working["material_palette"] = working["material_palette"][:max(96, len(working["material_palette"]) // 2)]
        elif isinstance(working.get("inventory_guidance"), dict) and "stocked_highlights" in working["inventory_guidance"]:
            items = list(working["inventory_guidance"]["stocked_highlights"].items())
            if len(items) > 6:
                working["inventory_guidance"]["stocked_highlights"] = dict(items[:6])
            else:
                working.pop("inventory_digest", None)
                break
        elif "inventory_digest" in working:
            working.pop("inventory_digest", None)
        else:
            return encoded


def context_message(context: dict) -> str:
    payload = {
        key: json.loads(json.dumps(context[key], ensure_ascii=False, allow_nan=False))
        for key in CONTEXT_KEYS
        if key in context
    }
    raw_recent = [
        row for row in context.get("recent", [])
        if isinstance(row, dict) and 0 < len(str(row.get("message", ""))) <= MAX_RECENT_MESSAGE_CHARS
    ]
    if len(raw_recent) > SLIDING_WINDOW_RECENT:
        older = raw_recent[:-SLIDING_WINDOW_RECENT]
        window = raw_recent[-SLIDING_WINDOW_RECENT:]
        if "history_summary" not in payload:
            payload["history_summary"] = compress_dialog_history(older)
        payload["recent"] = [_clean_recent_row(row) for row in window]
    else:
        payload["recent"] = [_clean_recent_row(row) for row in raw_recent]

    stripped_replies = False
    while True:
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) <= MAX_CONTEXT_BYTES:
            return encoded
        if not stripped_replies and any("reply" in row for row in payload.get("recent", ())):
            payload["recent"] = [_clean_recent_row(row, include_reply=False) for row in payload["recent"]]
            stripped_replies = True
        elif isinstance(payload.get("history_summary"), dict) and len(payload["history_summary"].get("key_decisions", ())) > 2:
            payload["history_summary"]["key_decisions"] = payload["history_summary"]["key_decisions"][-2:]
        elif len(payload.get("recent", ())) > 1:
            payload["recent"].pop(0)
        elif payload.get("workspace_projects"):
            step = max(1, len(payload["workspace_projects"]) // 3)
            payload["workspace_projects"] = payload["workspace_projects"][:-step]
        elif len(payload.get("tool_results", ())) > 1:
            payload["tool_results"] = payload["tool_results"][1:]
        elif len(payload.get("available_mod_blocks", ())) > 24:
            half = max(24, len(payload["available_mod_blocks"]) // 2)
            payload["available_mod_blocks"] = payload["available_mod_blocks"][:half]
        elif (isinstance(payload.get("world_digest"), dict)
              and isinstance(payload["world_digest"].get("inventory_digest"), dict)
              and len(payload["world_digest"]["inventory_digest"].get("stocked_totals", {})) > 8):
            stocked = payload["world_digest"]["inventory_digest"]["stocked_totals"]
            top = dict(sorted(stocked.items(), key=lambda kv: (-kv[1], kv[0]))[:8])
            payload["world_digest"]["inventory_digest"]["stocked_totals"] = top
        elif isinstance(payload.get("task"), dict) and len(payload["task"].get("memory", ())) > 2:
            payload["task"]["memory"] = payload["task"]["memory"][-2:]
        elif (isinstance(payload.get("design"), dict)
              and isinstance(payload["design"].get("parameters"), dict)
              and isinstance(payload["design"]["parameters"].get("modules"), list)
              and len(payload["design"]["parameters"]["modules"]) > 12):
            mods = payload["design"]["parameters"]["modules"]
            payload["design"]["parameters"] = {
                **{k: v for k, v in payload["design"]["parameters"].items() if k != "modules"},
                "module_count": len(mods),
                "modules_sample": mods[:12],
            }
        elif payload.get("recent"):
            payload["recent"].pop(0)
        elif "history_summary" in payload:
            payload.pop("history_summary", None)
        elif "inventory_guidance" in payload:
            payload.pop("inventory_guidance", None)
        else:
            raise ModelError("Codex Architect context exceeds the input limit")


def decode_intent(output: str) -> dict:
    if len(output.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise InvalidOutput("Codex intent exceeds the output limit")
    try:
        raw = json.loads(output, parse_constant=_bad_constant, object_pairs_hook=_unique_pairs)
        if not isinstance(raw, dict) or set(raw) - FIELDS.keys():
            raise ValueError("Unexpected intent fields")
        normalized = {key: value for key, value in raw.items() if value is not None}
        if isinstance(normalized.get("changes"), dict):
            if set(normalized["changes"]) - INTENT_DESIGN_FIELDS.keys():
                raise ValueError("Unexpected building fields")
            normalized["changes"] = {key: value for key, value in normalized["changes"].items() if value is not None}
            if "modules" in normalized["changes"]:
                raw_modules = normalized["changes"]["modules"]
                if type(raw_modules) is not list:
                    raise ValueError("Modules must be a list")
                cleaned_modules = []
                for raw_mod in raw_modules:
                    if not isinstance(raw_mod, dict) or set(raw_mod) - MODULE_FIELDS.keys():
                        raise ValueError("Unexpected module fields")
                    mod = {key: value for key, value in raw_mod.items() if value is not None}
                    if "properties" in mod:
                        if not isinstance(mod["properties"], dict) or set(mod["properties"]) - BLOCK_PROPERTY_FIELDS.keys():
                            raise ValueError("Unexpected module property fields")
                        props = {key: value for key, value in mod["properties"].items() if value is not None}
                        if props:
                            mod["properties"] = props
                        else:
                            mod.pop("properties", None)
                    cleaned_modules.append(mod)
                normalized["changes"]["modules"] = cleaned_modules
        if isinstance(normalized.get("edit"), dict):
            if set(normalized["edit"]) - EDIT_FIELDS.keys():
                raise ValueError("Unexpected edit fields")
            edit_clean = {key: value for key, value in normalized["edit"].items() if value is not None}
            if "properties" in edit_clean:
                if not isinstance(edit_clean["properties"], dict) or set(edit_clean["properties"]) - BLOCK_PROPERTY_FIELDS.keys():
                    raise ValueError("Unexpected edit property fields")
                props = {key: value for key, value in edit_clean["properties"].items() if value is not None}
                if props:
                    edit_clean["properties"] = props
                else:
                    edit_clean.pop("properties", None)
            normalized["edit"] = edit_clean
        return parse_intent(normalized)
    except (AttributeError, TypeError, ValueError, RecursionError):
        raise InvalidOutput("Invalid structured Codex intent") from None


def scene_input(payload, image):
    from openai_codex import ExternalMessage

    return ExternalMessage(tool_name="architect_scene", content=[
        {"type": "input_text", "text": payload},
        {"type": "input_image", "image_url": "data:image/png;base64," + b64encode(image).decode("ascii"), "detail": "low"},
    ])


class CodexProvider:
    """One short-lived, read-only Codex thread per bounded M3 request."""

    def __init__(self, *, model=None, effort=DEFAULT_EFFORT, timeout=30.0, max_turns=DEFAULT_MAX_TURNS,
                 budget_log=None, max_tokens=DEFAULT_MAX_TOKENS):
        if find_spec("openai_codex") is None:
            raise ValueError("Install the optional openai-codex package before selecting the Codex provider.")
        if not 0 < timeout <= 120:
            raise ValueError("Codex timeout must be in (0, 120] seconds.")
        validate_limits(max_turns, max_tokens)
        if effort not in REASONING_EFFORTS:
            raise ValueError("Unsupported Codex reasoning effort.")
        self.model = model or DEFAULT_MODEL
        self.effort = effort
        self.timeout = timeout
        self.max_turns = max_turns
        self.turns_started = 0
        self._lock = Lock()
        self.should_stop = lambda: False
        self.request_cancelled = ContextVar("architect_request_cancelled", default=lambda: False)
        self.budget = CodexBudget(budget_log, max_turns, max_tokens) if budget_log is not None else None

    def decide(self, context: dict) -> dict:
        intent, _ = self.decide_with_metrics(context)
        return intent

    def decide_with_view(self, context, image, *, observation_id, allow_upload=False):
        result, _ = self._vision_decision(context_message(context), image, observation_id, allow_upload,
                                          self._intent_view_turn, "intent")
        return result

    def decide_with_metrics(self, context: dict) -> tuple[dict, dict]:
        payload = context_message(context)
        metrics = {
            "requested_model": self.model, "requested_effort": self.effort, "status": "reserved",
            "context_bytes": len(payload.encode("utf-8")),
            "message_sha256": sha256(context["message"].encode("utf-8")).hexdigest(),
        }
        return self._metered(metrics, lambda: self._turn(payload, metrics), "intent")

    def analyze_scene_with_metrics(self, context, image, *, observation_id, allow_upload=False):
        return self._vision_decision(scene_context_message(context), image, observation_id, allow_upload,
                                     self._scene_turn, "scene")

    def survey_with_metrics(self, payload, image, *, observation_id, allow_upload=False):
        message = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(message.encode("utf-8")) > 7600:
            raise ValueError("Survey prompt exceeds its input limit")
        return self._vision_decision(message, image, observation_id, allow_upload, self._survey_turn, "survey")

    def survey_text_with_metrics(self, payload):
        if payload.get("worksite") is not True:
            raise InvalidOutput("The structured-only survey is for an authorized worksite")
        message = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(message.encode("utf-8")) > 7600:
            raise InvalidOutput("Survey prompt exceeds its input limit")
        metrics = {"requested_model": self.model, "requested_effort": self.effort,
                   "status": "reserved", "context_bytes": len(message.encode("utf-8"))}
        return self._metered(metrics, lambda: self._survey_turn(message, None, metrics), "worksite_survey")

    def feedback_with_metrics(self, payload, image, *, observation_id, allow_upload=False):
        message = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(message.encode("utf-8")) > 7600:
            raise ValueError("Feedback prompt exceeds its input limit")
        return self._vision_decision(message, image, observation_id, allow_upload, self._feedback_turn, "feedback")

    def terrain_with_metrics(self, purpose, payload, *, observation=None, previews=()):
        from openai_codex import ExternalMessage

        message = compact_terrain_payload(payload)
        if len(message.encode("utf-8")) > 140_000:
            raise InvalidOutput("Terrain design context exceeds its input limit")
        metrics = {"requested_model": self.model, "requested_effort": self.effort, "status": "reserved",
                   "context_bytes": len(message.encode("utf-8")), "context_sha256": sha256(message.encode()).hexdigest()}
        images = []
        skip_render = purpose == "reflect" and not previews and resolve_render_mode() == "skip"
        if (purpose == "reflect" and not skip_render) or (purpose == "design" and previews):
            if observation is not None or not 1 <= len(previews) <= 3 or (purpose == "reflect" and len(previews) < 2):
                raise ValueError("A Blender review needs authorized candidate images.")
            for name, image in previews:
                png, width, height = rgb_png(image, max_bytes=2_000_000, max_width=1024, max_height=768)
                images.append((name, png, width, height))
            metrics["purpose"] = "blender_design_review" if purpose == "reflect" else "blender_design_preview"
        elif skip_render:
            metrics["purpose"] = "blender_design_review_skipped"
        elif purpose == "correct":
            if observation is not None or previews:
                raise ValueError("Patch correction uses the original issue and its verification report.")
            metrics["purpose"] = "blender_patch_correction"
        elif observation is not None:
            observation_id, image = observation
            if str(UUID(observation_id)) != observation_id:
                raise ValueError("A paired NPC observation is required.")
            png, width, height = rgb_png(image)
            images.append(("NPC first-person observation", png, width, height))
            metrics["observation_id"] = observation_id
        content = [{"type": "input_text", "text": message}]
        for name, png, _, _ in images:
            content.extend((
                {"type": "input_text", "text": name},
                {"type": "input_image", "image_url": "data:image/png;base64," + b64encode(png).decode("ascii"),
                 "detail": "auto"},
            ))
        if images:
            metrics["images"] = [{"name": name, "sha256": sha256(png).hexdigest(), "size": [width, height]}
                                 for name, png, width, height in images]
        inputs = ExternalMessage(tool_name="blender_design" if purpose == "reflect" else "terrain_design",
                                 content=content if images else message)
        instructions = terrain_design.instructions(purpose)
        schema = terrain_design.schema(purpose, MODULE_FIELDS)
        # Each terrain design, preview review or correction is an independent
        # turn; the persisted task budget still limits their combined use.
        timeout = max(self.timeout, 1200)
        return self._metered(metrics, lambda: self._sdk_turn(inputs, instructions, schema,
                             lambda output: terrain_design.decode(output, purpose), metrics, timeout=timeout),
                             f"terrain_{purpose}")

    def _vision_decision(self, payload, image, observation_id, allow_upload, invoke, kind):
        if allow_upload is not True:
            raise ValueError("Explicit image-sharing approval is required.")
        if type(observation_id) is not str or str(UUID(observation_id)) != observation_id:
            raise ValueError("A selected observation ID is required for image sharing.")
        png, width, height = rgb_png(image)
        metrics = {
            "purpose": "vision", "requested_model": self.model, "requested_effort": self.effort,
            "status": "reserved", "observation_id": observation_id,
            "context_bytes": len(payload.encode("utf-8")), "context_sha256": sha256(payload.encode("utf-8")).hexdigest(),
            "image_sha256": sha256(png).hexdigest(), "image_bytes": len(png), "image_size": [width, height],
        }
        return self._metered(metrics, lambda: invoke(payload, png, metrics), kind)

    def _metered(self, metrics, invoke, kind):
        if self.should_stop() or self.request_cancelled.get()():
            raise ModelCancelled("Codex request cancelled")
        with self._lock:
            if self.turns_started >= self.max_turns:
                raise ModelBudgetExhausted("Codex turn budget exhausted")
            sequence = self.budget.reserve(metrics) if self.budget else None
            self.turns_started += 1
        started = perf_counter()
        try:
            result = asyncio.run(self._cancellable(invoke))
            if kind == "intent":
                metrics["intent"] = {key: value for key, value in result.items() if key != "message"}
            elif kind == "scene":
                metrics["scene"] = {"consistency": result["consistency"],
                                    "center_color": result["focal_surface"]["color"],
                                    "center_material": result["focal_surface"]["material"]}
            else:
                metrics["decision"] = {key: value for key, value in result.items() if key != "reason"}
            metrics["status"] = "completed"
        except ModelCancelled:
            metrics.update(status="cancelled", error={"kind": "cancelled"})
            raise
        except TimeoutError:
            metrics.update(status="timeout", error={"kind": "timeout"})
            raise ModelTimeout("Codex turn timed out") from None
        except ModelError as error:
            metrics.update(status="rejected", error=metrics.get("error", {"kind": type(error).__name__}))
            if metrics["error"]["kind"] == "rate_or_usage_limit":
                raise ModelRateLimited("ChatGPT service rate or usage limit reached") from None
            raise
        except Exception as error:
            metrics.update(status="failed", error=safe_failure(error))
            if metrics["error"]["kind"] == "rate_or_usage_limit":
                raise ModelRateLimited("ChatGPT service rate or usage limit reached") from None
            raise ModelError(f"Codex {metrics['error']['kind']}") from None
        finally:
            metrics["elapsed_ms"] = round((perf_counter() - started) * 1000)
            model_turn(kind, metrics)
            if self.budget and not self.budget.finish(sequence, metrics):
                raise ModelBudgetExhausted("Codex token budget exceeded")
        return result, metrics

    async def _cancellable(self, invoke):
        task = asyncio.create_task(invoke())
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=0.5)
                if self.should_stop() or self.request_cancelled.get()():
                    if not task.done():
                        task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        pass
                    raise ModelCancelled("Codex request cancelled")
            return await task
        finally:
            if not task.done():
                task.cancel()

    @contextmanager
    def bind_cancel(self, cancelled):
        token = self.request_cancelled.set(cancelled)
        try:
            yield
        finally:
            self.request_cancelled.reset(token)

    async def _turn(self, payload: str, metrics: dict) -> dict:
        from openai_codex import ExternalMessage

        return await self._intent_turn(ExternalMessage(tool_name="architect_context", content=payload), metrics)

    async def _intent_view_turn(self, payload, image, metrics):
        return await self._intent_turn(scene_input(payload, image), metrics)

    async def _intent_turn(self, inputs, metrics):
        instructions = PROMPT + "\nReturn the next typed decision using the supplied data. " \
            "Use JSON null for schema fields that are not part of this intent."
        return await self._sdk_turn(inputs, instructions, INTENT_SCHEMA, decode_intent, metrics)

    async def _scene_turn(self, payload, image, metrics):
        return await self._sdk_turn(scene_input(payload, image), VISION_PROMPT, SCENE_SCHEMA, decode_scene, metrics)

    async def _survey_turn(self, payload, image, metrics):
        from openai_codex import ExternalMessage

        instructions = survey.PROMPT
        worksite = json.loads(payload).get("worksite") is True
        if worksite:
            instructions += "\n" + survey.WORKSITE_PROMPT
        inputs = scene_input(payload, image) if image is not None else ExternalMessage(
            tool_name="worksite_survey", content=payload)
        if image is None:
            instructions += "\nUse the bounded Forge facts. No image is provided; avoid visual claims."
        return await self._sdk_turn(inputs, instructions, survey.schema(INTENT_DESIGN_FIELDS, worksite=worksite),
                                    lambda output: survey.decode(output, INTENT_DESIGN_FIELDS, worksite=worksite), metrics)

    async def _feedback_turn(self, payload, image, metrics):
        return await self._sdk_turn(scene_input(payload, image), feedback.PROMPT, feedback.schema(DESIGN_FIELDS),
                                    lambda output: feedback.decode(output, DESIGN_FIELDS), metrics)

    async def _sdk_turn(self, inputs, instructions, schema, decode, metrics, *, timeout=None):
        from openai_codex import AsyncCodex, AsyncThread
        from openai_codex._run import _collect_async_turn_result
        from openai_codex.generated.v2_all import ConfigReadResponse

        WORK_ROOT.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="intent-", dir=WORK_ROOT) as folder:
            async with asyncio.timeout(timeout or self.timeout):
                async with AsyncCodex(sdk_config(Path(folder))) as codex:
                    metrics["account"] = auth_summary(await codex.account(refresh_token=False))
                    if metrics["account"]["mode"] != "chatgpt":
                        raise ModelError("Codex requires an existing ChatGPT login")
                    config_reply = await codex._client.request(
                        "config/read", config_request(Path(folder)), response_model=ConfigReadResponse,
                    )
                    metrics["tools"] = summarize_config(config_reply)
                    require_safe_config(metrics["tools"])
                    # The SDK's high-level thread_start drops the protocol reply.
                    # Check the actual model, effort and permissions before running.
                    started = await codex._client.thread_start(self.thread_params(folder, instructions))
                    self.verify_thread(started, metrics)
                    thread = AsyncThread(codex, started.thread.id)
                    turn = await thread.turn(
                        inputs, output_schema=schema, model=self.model, effort=self.effort,
                        turn_service_tier="default", **safety_options(),
                    )
                    try:
                        async with aclosing(turn.stream()) as stream:
                            result = await _collect_async_turn_result(self.checked_events(stream, metrics), turn_id=turn.id)
                    except asyncio.CancelledError:
                        try:
                            await asyncio.wait_for(turn.interrupt(), timeout=5)
                        except Exception:
                            pass
                        raise
                    metrics["sdk_duration_ms"] = result.duration_ms
                    if result.error:
                        metrics["error"] = safe_failure(result.error)
                        raise ModelError("Codex turn failed")
                    status = getattr(result.status, "value", result.status)
                    item_types = [getattr(getattr(item, "root", item), "type", "unknown") for item in result.items]
                    metrics["item_types"] = item_types
                    if status != "completed" or not result.final_response or set(item_types) - NON_TOOL_ITEMS:
                        raise InvalidOutput("Codex did not return a text-only completed result")
                    return decode(result.final_response)

    def thread_params(self, workspace, instructions):
        from openai_codex.generated.v2_all import ThreadStartParams

        return ThreadStartParams(cwd=str(workspace), ephemeral=True, model=self.model, model_provider="openai",
                                 config={"model_reasoning_effort": self.effort},
                                 sandbox="read-only", approval_policy="never", base_instructions=instructions)

    def verify_thread(self, started, metrics):
        sandbox = started.sandbox.root
        approval = started.approval_policy.root
        effort = started.reasoning_effort
        metrics["effective"] = {
            "model": started.model, "model_provider": started.model_provider,
            "effort": effort.value if effort else None,
            "sandbox": sandbox.type, "sandbox_network": getattr(sandbox, "network_access", None),
            "approval": getattr(approval, "value", None), "ephemeral": started.thread.ephemeral,
            "instruction_sources": len(started.instruction_sources or []),
        }
        if started.model != self.model or effort is None or effort.value != self.effort:
            metrics["error"] = {"kind": "requested_model_or_effort_mismatch"}
            raise ModelError("Codex did not apply the requested model and effort")
        if (started.model_provider != "openai" or sandbox.type != "readOnly" or sandbox.network_access is not False
                or getattr(approval, "value", None) != "never" or not started.thread.ephemeral
                or started.instruction_sources):
            raise ModelError("Codex thread isolation settings failed validation")

    async def checked_events(self, stream, metrics):
        from openai_codex.generated.v2_all import ModelReroutedNotification, ThreadTokenUsageUpdatedNotification

        async for event in stream:
            if isinstance(event.payload, ModelReroutedNotification) and event.payload.to_model != self.model:
                metrics["error"] = {"kind": "model_rerouted", "model": event.payload.to_model}
                raise ModelError("Codex rerouted the requested model")
            if isinstance(event.payload, ThreadTokenUsageUpdatedNotification):
                metrics["tokens"] = event.payload.token_usage.total.model_dump(exclude_none=True)
            yield event
