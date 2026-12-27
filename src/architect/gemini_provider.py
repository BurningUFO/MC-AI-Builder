"""Interpret bounded Architect context through Antigravity Gemini CLI or Gemini REST API."""

from base64 import b64encode
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
import ctypes
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from src.architect import feedback, survey, terrain_design
from src.architect.codex_budget import DEFAULT_MAX_TOKENS, DEFAULT_MAX_TURNS, CodexBudget, validate_limits
from src.architect.codex_provider import (
    ALL_ROOF_STYLES,
    DESIGN_FIELDS,
    INTENT_DESIGN_FIELDS,
    INTENT_SCHEMA,
    MODULE_FIELDS,
    compact_terrain_payload,
    context_message,
    decode_intent,
)
from src.architect.design import MODULE_MODES
from src.architect.observations import rgb_png
from src.architect.providers import (
    PROMPT,
    SKILL_CALLS,
    InvalidOutput,
    ModelBudgetExhausted,
    ModelCancelled,
    ModelError,
    ModelRateLimited,
    ModelTimeout,
)
from src.architect.scene import SCENE_SCHEMA, VISION_PROMPT, decode_scene, scene_context_message
from src.architect.telemetry import model_turn
from src.renderers.revision_preview import resolve_render_mode

DEFAULT_GEMINI_FAST_MODEL = "gemini-helium-low"
DEFAULT_GEMINI_DEEP_MODEL = "gemini-4-neon-low"
DEFAULT_GEMINI_EFFORT = "high"
GEMINI_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_EFFORT_SUFFIXES = tuple(f"-{level}" for level in ("low", "medium", "high", "xhigh", "max", "ultra"))

DEFAULT_API_FAST_MODEL = "gemini-2.5-flash"
DEFAULT_API_DEEP_MODEL = "gemini-2.5-pro"

LARGE_PROMPT_THRESHOLD = 24_000
POLL_INTERVAL_SECONDS = 0.25
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\r?\n?(.*?)\r?\n?```\s*$", re.DOTALL | re.IGNORECASE)
_RATE_LIMIT_TOKENS = (
    "429",
    "resource_exhausted",
    "quota",
    "rate limit",
    "rate_limit",
    "too many requests",
    "usage limit",
    "capacity",
    "overloaded",
)
_AUTH_TOKENS = (
    "401",
    "403",
    "unauthenticated",
    "unauthorized",
    "not logged in",
    "login",
    "sign in",
    "api key",
    "permission_denied",
)
_TIMEOUT_TOKENS = ("timeout", "timed out", "deadline_exceeded", "deadline exceeded", "print_timeout", "print timeout")
_FAILOVER_TOKENS = (
    *_RATE_LIMIT_TOKENS,
    *_AUTH_TOKENS,
    "chatgpt",
    "exhausted",
    "unavailable",
    "not found",
    "connection",
    "stream",
    "access",
)


def _strip_json_fences(text: str) -> str:
    stripped = text.strip()
    match = _FENCE_RE.match(stripped)
    return match.group(1).strip() if match else stripped


def _parse_json_object(text: str) -> dict | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for index, char in enumerate(stripped):
        if char != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(stripped, index)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue
    return None


def _gemini_normalize_schema(node, *, keep_required: set[str] | None = None):
    """Convert OpenAI-strict JSON Schema idioms (type arrays, null enums, nullable anyOf) to Gemini Schema."""
    if isinstance(node, list):
        return [_gemini_normalize_schema(item) for item in node]
    if not isinstance(node, dict):
        return node

    if "anyOf" in node and isinstance(node["anyOf"], list):
        branches = [b for b in node["anyOf"] if not (isinstance(b, dict) and b.get("type") == "null")]
        has_null = len(branches) != len(node["anyOf"])
        if len(branches) == 1:
            normalized = _gemini_normalize_schema(branches[0])
            if has_null and isinstance(normalized, dict):
                normalized = {**normalized, "nullable": True}
            return normalized
        out_any = {"anyOf": [_gemini_normalize_schema(b) for b in branches]}
        if has_null:
            out_any["nullable"] = True
        return out_any

    result: dict = {}
    nullable = bool(node.get("nullable"))
    raw_type = node.get("type")
    if isinstance(raw_type, list):
        non_null_types = [t for t in raw_type if t != "null"]
        if "null" in raw_type:
            nullable = True
        result["type"] = non_null_types[0] if len(non_null_types) == 1 else (non_null_types or "string")
    elif raw_type is not None:
        result["type"] = raw_type

    if "enum" in node and isinstance(node["enum"], list):
        clean_enum = [v for v in node["enum"] if v is not None]
        if len(clean_enum) != len(node["enum"]):
            nullable = True
        if clean_enum:
            result["enum"] = clean_enum

    if "properties" in node and isinstance(node["properties"], dict):
        props = {k: _gemini_normalize_schema(v) for k, v in node["properties"].items()}
        result["properties"] = props
        if keep_required is not None:
            req = [k for k in node.get("required", ()) if k in keep_required and k in props]
            if req:
                result["required"] = req
        elif "required" in node and isinstance(node["required"], list):
            req = [
                k for k in node["required"]
                if k in props and not (isinstance(props[k], dict) and props[k].get("nullable"))
            ]
            if req:
                result["required"] = req

    if "items" in node:
        result["items"] = _gemini_normalize_schema(node["items"])
    for meta_key in ("minItems", "maxItems", "description"):
        if meta_key in node:
            result[meta_key] = node[meta_key]
    if nullable:
        result["nullable"] = True
    return result


def _gemini_terrain_schema(purpose: str) -> dict:
    """Flat, zero-combinatorial-anyOf Gemini JSON Schema for terrain_design turns."""
    point = {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3}
    box = {
        "type": "object",
        "properties": {"from": point, "to": point},
        "required": ["from", "to"],
    }
    block_props = {
        "type": "object",
        "properties": {
            key: {"type": "string", "nullable": True}
            for key in (
                "axis", "facing", "half", "type", "hanging", "hinge", "open",
                "powered", "shape", "waterlogged", "north", "south", "east", "west", "up",
            )
        },
        "nullable": True,
    }
    module_obj = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": list(MODULE_MODES)},
            "from": {**point, "nullable": True},
            "to": {**point, "nullable": True},
            "block": {"type": "string", "nullable": True},
            "properties": block_props,
            "drop_to_ground": {"type": "boolean", "nullable": True},
            "style": {"type": "string", "enum": list(ALL_ROOF_STYLES), "nullable": True},
            "overhang": {"type": "integer", "nullable": True},
            "ridge_axis": {"type": "string", "enum": ["x", "z"], "nullable": True},
            "hollow": {"type": "boolean", "nullable": True},
            "pitch": {"type": "integer", "nullable": True},
            "facing": {"type": "string", "enum": ["north", "east", "south", "west"], "nullable": True},
            "hinge": {"type": "string", "enum": ["left", "right"], "nullable": True},
            "connect_steps": {"type": "boolean", "nullable": True},
            "backing_block": {"type": "string", "nullable": True},
            "height_expr": {"type": "string", "nullable": True},
            "spacing": {"type": "integer", "nullable": True},
            "where": {"type": "string", "nullable": True},
            "width": {"type": "integer", "nullable": True},
            "height": {"type": "integer", "nullable": True},
            "vertical_spacing": {"type": "integer", "nullable": True},
            "margin": {"type": "integer", "nullable": True},
            "sill_block": {"type": "string", "nullable": True},
            "lintel_block": {"type": "string", "nullable": True},
            "section": {"type": "string", "nullable": True},
            "match": {"type": "string", "nullable": True},
            "from_block": {"type": "string", "nullable": True},
            "control_a": {**point, "nullable": True},
            "control_b": {**point, "nullable": True},
        },
        "required": ["mode"],
    }
    section_props: dict = {
        "id": {"type": "string"},
        "role": {"type": "string", "enum": ["foundation", "structure"]},
        "modules": {"type": "array", "items": module_obj},
    }
    if purpose != "design":
        section_props["seam_override"] = {"type": "boolean", "nullable": True}

    fields: dict = {
        "action": {"type": "string", "enum": list(terrain_design.PHASES[purpose])},
        "reason": {"type": "string"},
        "name": {"type": "string", "nullable": True},
        "placement": {
            "type": "object",
            "properties": {
                "origin": point,
                "rotation": {"type": "integer", "enum": [0, 90, 180, 270]},
                "footprint": box,
            },
            "required": ["origin", "rotation", "footprint"],
            "nullable": True,
        },
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": section_props,
                "required": ["id", "role", "modules"],
            },
            "nullable": True,
        },
        "excavation": {"type": "array", "items": box, "nullable": True},
        "landings": {"type": "array", "items": point, "nullable": True},
        "observe": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "observe_here", "look_at", "move_to_observation_point",
                        "inspect_build_site", "compare_viewpoints",
                    ],
                },
                "offset": {**point, "nullable": True},
            },
            "required": ["action"],
            "nullable": True,
        },
        "views": {
            "type": "array",
            "items": {"type": "string", "enum": ["front", "rear", "interior"]},
            "nullable": True,
        },
    }
    if purpose != "design":
        replace_rule = {
            "type": "object",
            "properties": {
                "section": {"type": "string", "nullable": True},
                "box": {**box, "nullable": True},
                "match": {"type": "string", "nullable": True},
                "where": {"type": "string", "nullable": True},
                "block": {"type": "string", "nullable": True},
                "to_block": {"type": "string", "nullable": True},
                "properties": block_props,
            },
        }
        fields["replace_blocks"] = {"type": "array", "items": replace_rule, "nullable": True}
        fields["seam_override"] = {"type": "boolean", "nullable": True}
    if purpose == "reflect":
        state_pair = {
            "type": "object",
            "properties": {"name": {"type": "string"}, "value": {"type": "string"}},
            "required": ["name", "value"],
        }
        effect_obj = {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["blocks", "clearance", "landing"]},
                "box": {**box, "nullable": True},
                "block": {"type": "string", "nullable": True},
                "properties": {"type": "array", "items": state_pair, "nullable": True},
                "at": {**point, "nullable": True},
                "footing": {"type": "string", "enum": ["planned", "existing"], "nullable": True},
            },
            "required": ["kind"],
        }
        fields["issue"] = {
            "type": "object",
            "properties": {
                "finding": {"type": "string"},
                "effect": effect_obj,
            },
            "required": ["finding", "effect"],
            "nullable": True,
        }
    return {
        "type": "object",
        "properties": fields,
        "required": ["action", "reason"],
    }


def _normalize_gemini_terrain_raw(raw_json: str, purpose: str) -> str:
    """Normalize minor non-semantic field differences before strict terrain_design.decode."""
    try:
        data = json.loads(raw_json)
    except ValueError:
        return raw_json
    if not isinstance(data, dict):
        return raw_json

    reason = data.get("reason")
    if isinstance(reason, str):
        trimmed = reason.strip()
        data["reason"] = (trimmed[:680] if len(trimmed) > 680 else trimmed) or "已完成方案核对。"
    elif reason is None and data.get("action") in terrain_design.PHASES.get(purpose, ()):
        data["reason"] = "已完成方案核对。"

    action = data.get("action")
    allowed = {
        "design": {"name", "placement", "sections", "excavation", "landings"},
        "preview": {"name", "placement", "sections", "excavation", "landings", "views"},
        "observe": {"observe"},
        "edit": {"sections", "replace_blocks", "seam_override", "excavation", "landings"},
    }.get(action, set())
    if purpose == "reflect" and action == "edit":
        allowed = set(allowed) | {"issue"}
        issue = data.get("issue")
        if isinstance(issue, dict) and isinstance(issue.get("finding"), str):
            finding = issue["finding"].strip()
            issue["finding"] = (finding[:195] if len(finding) > 195 else finding) or "调整局部构件衔接"
            eff = issue.get("effect")
            if isinstance(eff, dict):
                data["issue"]["effect"] = {k: v for k, v in eff.items() if v is not None}

    if purpose == "design" and action == "preview" and not data.get("views"):
        data["views"] = ["front", "rear"]

    if isinstance(action, str) and action in terrain_design.PHASES.get(purpose, ()):
        for key in list(data.keys()):
            if key in ("action", "reason") or key in allowed:
                continue
            if key == "seam_override" and data[key] is False:
                continue
            data[key] = None

    sections = data.get("sections")
    if isinstance(sections, list):
        used_ids: set[str] = set()
        for idx, sec in enumerate(sections, start=1):
            if not isinstance(sec, dict):
                continue
            raw_id = str(sec.get("id") or f"sec_{idx}").lower()
            clean_id = re.sub(r"[^a-z0-9_]", "_", raw_id).lstrip("0123456789_")
            if not clean_id:
                clean_id = f"sec_{idx}"
            clean_id = clean_id[:20]
            base_id = clean_id
            suffix = 2
            while clean_id in used_ids:
                clean_id = f"{base_id[:17]}_{suffix}"
                suffix += 1
            used_ids.add(clean_id)
            sec["id"] = clean_id

    return json.dumps(data, ensure_ascii=False)


def _normalize_gemini_intent_raw(raw_json: str) -> str:
    """Sanitize optional/extra fields and text length bounds before strict decode_intent."""
    try:
        data = json.loads(raw_json)
    except ValueError:
        return raw_json
    if not isinstance(data, dict):
        return raw_json

    action = data.get("action")
    if not isinstance(action, str):
        return raw_json

    msg = data.get("message")
    if isinstance(msg, str):
        trimmed_msg = msg.strip()
        data["message"] = (trimmed_msg[:235] if len(trimmed_msg) > 235 else trimmed_msg) or None
    if action in ("chat", "clarify", "unsupported") and not data.get("message"):
        data["message"] = "已收到，正在核对现场与材料。"

    allowed: set[str] = {"action", "message"}
    if action == "inspect_task":
        allowed.add("topic")
        if data.get("topic") == "world":
            allowed.add("group")
    if action in ("choose_work", "prepare_materials"):
        allowed.add("strategy")
    if action in ("execute_group", "reorder_work") or (action == "choose_work" and data.get("strategy") == "prioritize"):
        allowed.add("group")
    if action == "move_to":
        allowed.add("stance")
    if action in ("create_design", "revise_design"):
        allowed |= {"kind", "changes", "origin", "rotation"}
        if action == "revise_design":
            allowed.add("base_version")
    if action == "load_project":
        allowed |= {"project_name", "origin", "rotation"}
    if action == "surgical_edit":
        allowed |= {"base_version", "edit"}

    can_have_subgoals = action == "set_subgoals" or (action in SKILL_CALLS and bool(data.get("current_subgoal")))
    if can_have_subgoals and isinstance(data.get("current_subgoal"), str) and data["current_subgoal"].strip():
        allowed |= {"current_subgoal", "pending_subgoals"}
        data["current_subgoal"] = data["current_subgoal"].strip()[:135]
        pending = data.get("pending_subgoals")
        if isinstance(pending, list):
            cleaned_pending = [str(g).strip()[:135] for g in pending if isinstance(g, str) and g.strip()][:3]
            data["pending_subgoals"] = cleaned_pending
    else:
        data["current_subgoal"] = None
        data["pending_subgoals"] = None

    for key in list(data.keys()):
        if key not in allowed:
            data[key] = None

    return json.dumps(data, ensure_ascii=False)


def _classify_failure(text: str, metrics: dict, *, prefix: str = "Gemini") -> ModelError:
    lower = text.lower()
    if any(token in lower for token in _RATE_LIMIT_TOKENS):
        metrics["error"] = {"kind": "rate_or_usage_limit"}
        return ModelRateLimited(f"{prefix} service rate or usage limit reached")
    if any(token in lower for token in _TIMEOUT_TOKENS):
        metrics["error"] = {"kind": "timeout"}
        return ModelTimeout(f"{prefix} turn timed out")
    if any(token in lower for token in _AUTH_TOKENS):
        metrics["error"] = {"kind": "authentication_or_access"}
        return ModelError(f"{prefix} authentication_or_access")
    if any(token in lower for token in ("unavailable", "not found", "connect", "network", "dns", "tls")):
        metrics["error"] = {"kind": "connection_or_unavailable"}
        return ModelError(f"{prefix} model unavailable")
    metrics["error"] = {"kind": "cli_error"}
    return ModelError(f"{prefix} turn failed")


_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _WindowsKillOnCloseJob:
    """Best-effort Windows Job Object that kills the entire child process tree on close."""

    def __init__(self, handle: int) -> None:
        self._handle: int | None = handle

    @classmethod
    def attach(cls, proc) -> "_WindowsKillOnCloseJob | None":
        if os.name != "nt":
            return None
        proc_handle = getattr(proc, "_handle", None)
        pid = getattr(proc, "pid", None)
        if not (isinstance(proc_handle, int) and proc_handle > 0) and not (isinstance(pid, int) and pid > 0):
            return None
        opened_proc_handle: int | None = None
        job_handle: int | None = None
        try:
            from ctypes import wintypes

            class _BasicLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _ExtendedLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimitInfo),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            job_handle = kernel32.CreateJobObjectW(None, None)
            if not job_handle:
                return None

            info = _ExtendedLimitInfo()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(
                job_handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                kernel32.CloseHandle(job_handle)
                return None

            target_handle = proc_handle if (isinstance(proc_handle, int) and proc_handle > 0) else None
            if target_handle is None:
                opened_proc_handle = kernel32.OpenProcess(
                    _PROCESS_SET_QUOTA | _PROCESS_TERMINATE,
                    False,
                    int(pid),
                )
                target_handle = opened_proc_handle
            if not target_handle:
                kernel32.CloseHandle(job_handle)
                return None

            if not kernel32.AssignProcessToJobObject(job_handle, target_handle):
                kernel32.CloseHandle(job_handle)
                return None
            return cls(int(job_handle))
        except Exception:
            if job_handle:
                with suppress(Exception):
                    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                    kernel32.CloseHandle.restype = ctypes.c_int
                    kernel32.CloseHandle(ctypes.c_void_p(job_handle))
            return None
        finally:
            if opened_proc_handle:
                with suppress(Exception):
                    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                    kernel32.CloseHandle.restype = ctypes.c_int
                    kernel32.CloseHandle(ctypes.c_void_p(opened_proc_handle))

    def close(self) -> None:
        handle = self._handle
        self._handle = None
        if not handle or os.name != "nt":
            return
        with suppress(Exception):
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle(ctypes.c_void_p(handle))


def _close_process_streams(proc) -> None:
    for stream_name in ("stdout", "stderr", "stdin"):
        stream = getattr(proc, stream_name, None)
        if stream is not None and callable(getattr(stream, "close", None)):
            with suppress(Exception):
                stream.close()


def _terminate_process(proc, job=None) -> None:
    if os.name == "nt":
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            with suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    check=False,
                )
    if job is not None:
        with suppress(Exception):
            job.close()
    with suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            proc.kill()
        with suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=1.5)
    except OSError:
        pass
    with suppress(Exception):
        proc.communicate(timeout=0.5)
    _close_process_streams(proc)


def _api_model_name(model: str, *, deep: bool) -> str:
    cleaned = model.removeprefix("models/").strip()
    if cleaned.startswith(("gemini-1.", "gemini-2.", "gemini-3.")):
        return cleaned
    return DEFAULT_API_DEEP_MODEL if deep else DEFAULT_API_FAST_MODEL


def _is_failover_error(error: BaseException) -> bool:
    if isinstance(error, (InvalidOutput, ModelCancelled)):
        return False
    if isinstance(error, (ModelRateLimited, ModelBudgetExhausted)):
        return True
    if isinstance(error, ModelError) and not isinstance(error, ModelTimeout):
        message = str(error).lower()
        return any(token in message for token in _FAILOVER_TOKENS)
    return False


class GeminiProvider:
    """Two-tier Gemini Architect provider backed by Antigravity CLI (`agy`) or direct Gemini REST API."""

    def __init__(
        self,
        *,
        fast_model: str = DEFAULT_GEMINI_FAST_MODEL,
        deep_model: str = DEFAULT_GEMINI_DEEP_MODEL,
        model: str | None = None,
        effort: str = DEFAULT_GEMINI_EFFORT,
        timeout: float = 45.0,
        max_turns: int = DEFAULT_MAX_TURNS,
        budget_log: Path | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        backend: str = "auto",
        agy_executable: str | Path | None = None,
        api_key: str | None = None,
    ):
        if not 0 < timeout <= 300:
            raise ValueError("Gemini timeout must be in (0, 300] seconds.")
        validate_limits(max_turns, max_tokens)
        if effort not in GEMINI_EFFORTS:
            raise ValueError("Unsupported Gemini reasoning effort.")
        if backend not in ("auto", "agy", "api"):
            raise ValueError("Unsupported Gemini backend.")

        if model is not None:
            if deep_model == DEFAULT_GEMINI_DEEP_MODEL:
                deep_model = model
            if fast_model == DEFAULT_GEMINI_FAST_MODEL:
                fast_model = model

        self.fast_model = fast_model
        self.deep_model = deep_model
        self.model = self.deep_model
        self.effort = effort
        self.timeout = timeout
        self.max_turns = max_turns
        self.turns_started = 0
        self._lock = Lock()
        self.should_stop = lambda: False
        self.request_cancelled = ContextVar("gemini_request_cancelled", default=lambda: False)
        self.budget = CodexBudget(budget_log, max_turns, max_tokens) if budget_log is not None else None

        resolved_agy = self.find_agy(agy_executable)
        resolved_key = (
            api_key
            if api_key is not None
            else (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "")
        ).strip()

        if backend == "agy":
            if not resolved_agy:
                raise ValueError(
                    "Antigravity CLI (`agy`) was not found. Sign in with `agy login` or set GEMINI_API_KEY."
                )
            self.backend = "agy"
            self.agy_executable = resolved_agy
            self.api_key = ""
        elif backend == "api":
            if not resolved_key:
                raise ValueError("Set GEMINI_API_KEY or GOOGLE_API_KEY to use the direct Gemini API backend.")
            self.backend = "api"
            self.agy_executable = None
            self.api_key = resolved_key
        else:
            if resolved_agy:
                self.backend = "agy"
                self.agy_executable = resolved_agy
                self.api_key = ""
            elif resolved_key:
                self.backend = "api"
                self.agy_executable = None
                self.api_key = resolved_key
            else:
                raise ValueError(
                    "Gemini backend unavailable: neither Antigravity CLI (`agy`) nor GEMINI_API_KEY/GOOGLE_API_KEY "
                    "was found. Sign in with `agy login` or set GEMINI_API_KEY."
                )

    @classmethod
    def find_agy(cls, explicit: str | Path | None = None) -> str | None:
        if explicit is not None and str(explicit).strip():
            candidate = Path(explicit)
            if candidate.is_file():
                return str(candidate)
            found = shutil.which(str(explicit))
            if found:
                return found
            return None
        found = shutil.which("agy")
        if found:
            return found
        default_win = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
        if default_win.is_file():
            return str(default_win)
        return None

    @classmethod
    def agy_available(cls, explicit: str | Path | None = None) -> bool:
        return cls.find_agy(explicit) is not None

    @contextmanager
    def bind_cancel(self, cancelled):
        token = self.request_cancelled.set(cancelled)
        try:
            yield
        finally:
            self.request_cancelled.reset(token)

    def decide(self, context: dict) -> dict:
        intent, _ = self.decide_with_metrics(context)
        return intent

    def decide_with_metrics(self, context: dict) -> tuple[dict, dict]:
        payload = context_message(context)
        metrics = {
            "requested_model": self.fast_model,
            "requested_effort": self.effort,
            "status": "reserved",
            "context_bytes": len(payload.encode("utf-8")),
            "message_sha256": sha256(context["message"].encode("utf-8")).hexdigest(),
        }
        instructions = (
            PROMPT
            + "\nReturn the next typed decision using the supplied data. "
            + "Omit or set null for schema fields that are not part of this intent."
        )
        gem_intent_schema = _gemini_normalize_schema(INTENT_SCHEMA, keep_required={"action"})
        return self._metered(
            metrics,
            lambda: self._run_turn(
                payload,
                instructions,
                gem_intent_schema,
                lambda out: decode_intent(_normalize_gemini_intent_raw(out)),
                metrics,
                model=self.fast_model,
                deep=False,
            ),
            "intent",
        )

    def decide_with_view(self, context, image, *, observation_id, allow_upload=False) -> dict:
        instructions = (
            PROMPT
            + "\nReturn the next typed decision using the supplied data. "
            + "Omit or set null for schema fields that are not part of this intent."
        )
        gem_intent_schema = _gemini_normalize_schema(INTENT_SCHEMA, keep_required={"action"})
        result, _ = self._vision_decision(
            context_message(context),
            image,
            observation_id,
            allow_upload,
            lambda payload, images, metrics: self._run_turn(
                payload,
                instructions,
                gem_intent_schema,
                lambda out: decode_intent(_normalize_gemini_intent_raw(out)),
                metrics,
                model=self.fast_model,
                deep=False,
                images=images,
            ),
            "intent",
        )
        return result

    def analyze_scene_with_metrics(self, context, image, *, observation_id, allow_upload=False):
        gem_scene_schema = _gemini_normalize_schema(SCENE_SCHEMA)
        return self._vision_decision(
            scene_context_message(context),
            image,
            observation_id,
            allow_upload,
            lambda payload, images, metrics: self._run_turn(
                payload,
                VISION_PROMPT,
                gem_scene_schema,
                decode_scene,
                metrics,
                model=self.fast_model,
                deep=False,
                images=images,
            ),
            "scene",
        )

    def survey_with_metrics(self, payload, image, *, observation_id, allow_upload=False):
        message = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(message.encode("utf-8")) > 7600:
            raise ValueError("Survey prompt exceeds its input limit")
        worksite = payload.get("worksite") is True
        instructions = survey.PROMPT + ("\n" + survey.WORKSITE_PROMPT if worksite else "")
        schema = _gemini_normalize_schema(survey.schema(INTENT_DESIGN_FIELDS, worksite=worksite))
        return self._vision_decision(
            message,
            image,
            observation_id,
            allow_upload,
            lambda text, images, metrics: self._run_turn(
                text,
                instructions,
                schema,
                lambda output: survey.decode(output, INTENT_DESIGN_FIELDS, worksite=worksite),
                metrics,
                model=self.fast_model,
                deep=False,
                images=images,
            ),
            "survey",
        )

    def survey_text_with_metrics(self, payload):
        if payload.get("worksite") is not True:
            raise InvalidOutput("The structured-only survey is for an authorized worksite")
        message = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(message.encode("utf-8")) > 7600:
            raise InvalidOutput("Survey prompt exceeds its input limit")
        metrics = {
            "requested_model": self.fast_model,
            "requested_effort": self.effort,
            "status": "reserved",
            "context_bytes": len(message.encode("utf-8")),
        }
        instructions = (
            survey.PROMPT
            + "\n"
            + survey.WORKSITE_PROMPT
            + "\nUse the bounded Forge facts. No image is provided; avoid visual claims."
        )
        schema = _gemini_normalize_schema(survey.schema(INTENT_DESIGN_FIELDS, worksite=True))
        return self._metered(
            metrics,
            lambda: self._run_turn(
                message,
                instructions,
                schema,
                lambda output: survey.decode(output, INTENT_DESIGN_FIELDS, worksite=True),
                metrics,
                model=self.fast_model,
                deep=False,
            ),
            "worksite_survey",
        )

    def feedback_with_metrics(self, payload, image, *, observation_id, allow_upload=False):
        message = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(message.encode("utf-8")) > 7600:
            raise ValueError("Feedback prompt exceeds its input limit")
        schema = _gemini_normalize_schema(feedback.schema(DESIGN_FIELDS))
        return self._vision_decision(
            message,
            image,
            observation_id,
            allow_upload,
            lambda text, images, metrics: self._run_turn(
                text,
                feedback.PROMPT,
                schema,
                lambda output: feedback.decode(output, DESIGN_FIELDS),
                metrics,
                model=self.fast_model,
                deep=False,
                images=images,
            ),
            "feedback",
        )

    def terrain_with_metrics(self, purpose, payload, *, observation=None, previews=()):
        message = compact_terrain_payload(payload)
        if len(message.encode("utf-8")) > 140_000:
            raise InvalidOutput("Terrain design context exceeds its input limit")
        metrics = {
            "requested_model": self.deep_model,
            "requested_effort": self.effort,
            "status": "reserved",
            "context_bytes": len(message.encode("utf-8")),
            "context_sha256": sha256(message.encode("utf-8")).hexdigest(),
        }
        images: list[tuple[str, bytes, int, int]] = []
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

        if images:
            metrics["images"] = [
                {"name": name, "sha256": sha256(png).hexdigest(), "size": [width, height]}
                for name, png, width, height in images
            ]

        instructions = terrain_design.instructions(purpose)
        schema = _gemini_terrain_schema(purpose)
        timeout = max(self.timeout, 180.0)
        return self._metered(
            metrics,
            lambda: self._run_turn(
                message,
                instructions,
                schema,
                lambda output: terrain_design.decode(_normalize_gemini_terrain_raw(output, purpose), purpose),
                metrics,
                model=self.deep_model,
                deep=True,
                images=images,
                timeout=timeout,
            ),
            f"terrain_{purpose}",
        )

    def _vision_decision(self, payload, image, observation_id, allow_upload, invoke, kind):
        if allow_upload is not True:
            raise ValueError("Explicit image-sharing approval is required.")
        if type(observation_id) is not str or str(UUID(observation_id)) != observation_id:
            raise ValueError("A selected observation ID is required for image sharing.")
        png, width, height = rgb_png(image)
        metrics = {
            "purpose": "vision",
            "requested_model": self.fast_model,
            "requested_effort": self.effort,
            "status": "reserved",
            "observation_id": observation_id,
            "context_bytes": len(payload.encode("utf-8")),
            "context_sha256": sha256(payload.encode("utf-8")).hexdigest(),
            "image_sha256": sha256(png).hexdigest(),
            "image_bytes": len(png),
            "image_size": [width, height],
        }
        images = [("NPC first-person observation", png, width, height)]
        return self._metered(metrics, lambda: invoke(payload, images, metrics), kind)

    def _metered(self, metrics: dict, invoke, kind: str):
        if self.should_stop() or self.request_cancelled.get()():
            raise ModelCancelled("Gemini request cancelled")
        with self._lock:
            if self.turns_started >= self.max_turns:
                raise ModelBudgetExhausted("Gemini turn budget exhausted")
            sequence = self.budget.reserve(metrics) if self.budget else None
            self.turns_started += 1
        started = perf_counter()
        active_exc: BaseException | None = None
        try:
            result = invoke()
            if kind == "intent":
                metrics["intent"] = {key: value for key, value in result.items() if key != "message"}
            elif kind == "scene":
                metrics["scene"] = {
                    "consistency": result["consistency"],
                    "center_color": result["focal_surface"]["color"],
                    "center_material": result["focal_surface"]["material"],
                }
            else:
                metrics["decision"] = {key: value for key, value in result.items() if key != "reason"}
            metrics["status"] = "completed"
        except ModelCancelled as error:
            active_exc = error
            metrics.update(status="cancelled", error={"kind": "cancelled"})
            raise
        except ModelTimeout as error:
            active_exc = error
            metrics.update(status="timeout", error={"kind": "timeout"})
            raise
        except ModelRateLimited as error:
            active_exc = error
            metrics.update(status="rate_limited", error={"kind": "rate_or_usage_limit"})
            raise
        except InvalidOutput as error:
            active_exc = error
            metrics.update(status="rejected", error=metrics.get("error", {"kind": "InvalidOutput"}))
            raise
        except ModelError as error:
            active_exc = error
            metrics.update(status="failed", error=metrics.get("error", {"kind": type(error).__name__}))
            raise
        except Exception as error:
            raised = _classify_failure(str(error), metrics)
            active_exc = raised
            metrics["status"] = "rate_limited" if isinstance(raised, ModelRateLimited) else "failed"
            raise raised from None
        finally:
            metrics["elapsed_ms"] = round((perf_counter() - started) * 1000)
            model_turn(kind, metrics)
            if self.budget:
                within_budget = self.budget.finish(sequence, metrics)
                if not within_budget and not isinstance(active_exc, (InvalidOutput, ModelCancelled)):
                    raise ModelBudgetExhausted("Gemini token budget exceeded")
        return result, metrics

    def _run_turn(
        self,
        payload: str,
        instructions: str,
        schema: dict,
        decode,
        metrics: dict,
        *,
        model: str,
        deep: bool,
        images: list[tuple[str, bytes, int, int]] = (),
        timeout: float | None = None,
    ):
        effective_timeout = timeout if timeout is not None else self.timeout
        if self.backend == "api":
            return self._api_turn(
                payload,
                instructions,
                schema,
                decode,
                metrics,
                model=model,
                deep=deep,
                images=images,
                timeout=effective_timeout,
            )
        return self._agy_turn(
            payload,
            instructions,
            schema,
            decode,
            metrics,
            model=model,
            images=images,
            timeout=effective_timeout,
        )

    def _agy_turn(
        self,
        payload: str,
        instructions: str,
        schema: dict,
        decode,
        metrics: dict,
        *,
        model: str,
        images: list[tuple[str, bytes, int, int]] = (),
        timeout: float,
    ):
        # Stage in system temp outside repository root so agy CLI never scans repo git/AGENTS.md.
        tempdir_kwargs: dict = {"prefix": "mcai-gemini-turn-"}
        if sys.version_info >= (3, 10):
            tempdir_kwargs["ignore_cleanup_errors"] = True
        with TemporaryDirectory(**tempdir_kwargs) as folder_str:
            folder = Path(folder_str)
            schema_path = folder / "schema.json"
            schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")

            staged_images: list[tuple[str, str]] = []
            for idx, (label, png_bytes, _, _) in enumerate(images, start=1):
                filename = f"image_{idx}.png"
                (folder / filename).write_bytes(png_bytes)
                staged_images.append((filename, label))

            need_add_dir = bool(staged_images)
            if staged_images:
                file_desc = ", ".join(f"{fname}: {label}" for fname, label in staged_images)
                inline_directive = (
                    f"Inspect the attached PNG image file(s) in the workspace directory ({file_desc}) "
                    "using read_file before producing your final structured JSON decision. "
                    "Do not modify any files or run shell commands."
                )
            else:
                file_desc = ""
                inline_directive = (
                    "Do not call any tools or read any workspace files; produce the structured JSON response "
                    "directly from the provided instructions and input data."
                )

            full_prompt = f"{inline_directive}\n\n{instructions}\n\nINPUT_DATA_JSON:\n{payload}"
            if len(full_prompt) > LARGE_PROMPT_THRESHOLD:
                need_add_dir = True
                (folder / "architect_payload.json").write_text(payload, encoding="utf-8")
                if staged_images:
                    staged_directive = (
                        f"Read architect_payload.json in the workspace for the full Forge site/design JSON payload "
                        f"and inspect the attached PNG image file(s) ({file_desc}) using read_file before returning "
                        "the structured JSON output matching the schema. Do not modify any files or run shell commands."
                    )
                else:
                    staged_directive = (
                        "Read architect_payload.json in the workspace for the full Forge site/design JSON payload, "
                        "then return the structured JSON output matching the schema. "
                        "Do not modify any files or run shell commands."
                    )
                prompt_arg = f"{staged_directive}\n\n{instructions}"
            else:
                prompt_arg = full_prompt

            cmd = [
                self.agy_executable,
                "--print",
                prompt_arg,
                "--model",
                model,
                "--disable-slash-commands",
                "--sandbox",
                "--output-format",
                "json",
                "--json-schema",
                str(schema_path),
                "--print-timeout",
                f"{max(1, int(math.ceil(timeout)))}s",
            ]
            if not model.lower().endswith(_EFFORT_SUFFIXES):
                cmd.extend(["--effort", self.effort])
            if need_add_dir:
                cmd.extend(["--dangerously-skip-permissions", "--add-dir", str(folder)])

            popen_kwargs: dict = {
                "cwd": str(folder),
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
            }
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            proc = subprocess.Popen(cmd, **popen_kwargs)
            job = _WindowsKillOnCloseJob.attach(proc) if os.name == "nt" else None
            deadline = monotonic() + timeout
            stdout_bytes = b""
            stderr_bytes = b""
            try:
                while True:
                    if self.should_stop() or self.request_cancelled.get()():
                        _terminate_process(proc, job)
                        raise ModelCancelled("Gemini request cancelled")
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        _terminate_process(proc, job)
                        raise ModelTimeout("Gemini turn timed out")
                    slice_timeout = min(POLL_INTERVAL_SECONDS, max(0.01, remaining))
                    try:
                        stdout_bytes, stderr_bytes = proc.communicate(timeout=slice_timeout)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if job is not None:
                    with suppress(Exception):
                        job.close()
                _close_process_streams(proc)

            if self.should_stop() or self.request_cancelled.get()():
                metrics["status"] = "cancelled"
                raise ModelCancelled("Gemini request cancelled")

            stdout_text = stdout_bytes.decode("utf-8", errors="replace") if isinstance(stdout_bytes, bytes) else str(stdout_bytes or "")
            stderr_text = stderr_bytes.decode("utf-8", errors="replace") if isinstance(stderr_bytes, bytes) else str(stderr_bytes or "")

            data = _parse_json_object(stdout_text)
            if data is None:
                combined = "\n".join(part for part in (stderr_text, stdout_text) if part).strip()
                if proc.returncode != 0:
                    raise _classify_failure(combined or f"exit {proc.returncode}", metrics)
                raise InvalidOutput("Gemini CLI did not return valid JSON output")

            status = str(data.get("status") or "").upper()
            if proc.returncode != 0 or (status and status != "SUCCESS"):
                detail_parts = [
                    str(data.get("finished_reason") or ""),
                    str(data.get("error") or ""),
                    str(data.get("message") or ""),
                    str(data.get("response") or ""),
                    stderr_text,
                ]
                raise _classify_failure("\n".join(p for p in detail_parts if p), metrics)

            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            input_tokens = int(usage.get("input_tokens") or 0)
            output_tokens = int(usage.get("output_tokens") or 0)
            thinking_tokens = int(usage.get("thinking_tokens") or 0)
            cache_read_tokens = int(usage.get("cache_read_tokens") or 0)
            total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens + thinking_tokens))

            metrics["effective"] = {
                "model": model,
                "model_provider": "gemini_agy",
                "effort": self.effort,
            }
            metrics["sdk_duration_ms"] = round(float(data.get("duration_seconds") or 0.0) * 1000)
            metrics["tokens"] = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "reasoning_output_tokens": thinking_tokens,
                "cached_input_tokens": cache_read_tokens,
                "total_tokens": total_tokens,
            }
            if data.get("conversation_id"):
                metrics["conversation_id"] = str(data["conversation_id"])

            structured = data.get("structured_output")
            if isinstance(structured, dict):
                raw_json = json.dumps(structured, ensure_ascii=False)
            else:
                raw_json = _strip_json_fences(str(data.get("response") or ""))
            if not raw_json.strip():
                raise InvalidOutput("Gemini CLI returned empty structured response")
            return decode(raw_json)

    def _api_turn(
        self,
        payload: str,
        instructions: str,
        schema: dict,
        decode,
        metrics: dict,
        *,
        model: str,
        deep: bool,
        images: list[tuple[str, bytes, int, int]] = (),
        timeout: float,
    ):
        api_model = _api_model_name(model, deep=deep)
        url = f"{GEMINI_API_BASE}/{api_model}:generateContent"
        parts: list[dict] = [{"text": payload}]
        for label, png_bytes, _, _ in images:
            parts.append({"text": label})
            parts.append({"inline_data": {"mime_type": "image/png", "data": b64encode(png_bytes).decode("ascii")}})

        body = {
            "system_instruction": {"parts": [{"text": instructions}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
            },
        }
        request = Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-goog-api-key": self.api_key,
            },
            method="POST",
        )
        def _abort_if_cancelled() -> None:
            if self.should_stop() or self.request_cancelled.get()():
                metrics["status"] = "cancelled"
                raise ModelCancelled("Gemini request cancelled") from None

        started = perf_counter()
        try:
            with build_opener(_NoRedirectHandler).open(request, timeout=timeout) as response:
                raw_body = response.read(2 * 1024 * 1024)
        except HTTPError as error:
            _abort_if_cancelled()
            detail = ""
            with suppress(Exception):
                detail = error.read(8192).decode("utf-8", errors="replace")
            raise _classify_failure(f"HTTP {error.code} {detail}", metrics, prefix="Gemini API") from None
        except URLError as error:
            _abort_if_cancelled()
            if isinstance(error.reason, (TimeoutError, socket.timeout)):
                metrics["error"] = {"kind": "timeout"}
                raise ModelTimeout("Gemini API request timed out") from None
            metrics["error"] = {"kind": "connection_or_unavailable"}
            raise ModelError("Gemini API endpoint unavailable") from None
        except (TimeoutError, socket.timeout):
            _abort_if_cancelled()
            metrics["error"] = {"kind": "timeout"}
            raise ModelTimeout("Gemini API request timed out") from None
        except OSError:
            _abort_if_cancelled()
            metrics["error"] = {"kind": "connection_or_unavailable"}
            raise ModelError("Gemini API endpoint unavailable") from None

        _abort_if_cancelled()

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise InvalidOutput("Gemini API returned invalid JSON envelope") from None

        usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
        input_tokens = int(usage.get("promptTokenCount") or 0)
        output_tokens = int(usage.get("candidatesTokenCount") or 0)
        thinking_tokens = int(usage.get("thoughtsTokenCount") or 0)
        cache_read_tokens = int(usage.get("cachedContentTokenCount") or 0)
        total_tokens = int(usage.get("totalTokenCount") or (input_tokens + output_tokens + thinking_tokens))

        metrics["effective"] = {
            "model": model,
            "api_model": api_model,
            "model_provider": "gemini_api",
            "effort": self.effort,
        }
        metrics["sdk_duration_ms"] = round((perf_counter() - started) * 1000)
        metrics["tokens"] = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_output_tokens": thinking_tokens,
            "cached_input_tokens": cache_read_tokens,
            "total_tokens": total_tokens,
        }

        try:
            candidate_parts = data["candidates"][0]["content"]["parts"]
            text = "".join(part.get("text", "") for part in candidate_parts if isinstance(part, dict))
        except (KeyError, IndexError, TypeError):
            raise InvalidOutput("Gemini API returned no candidate content") from None
        raw_json = _strip_json_fences(text)
        if not raw_json:
            raise InvalidOutput("Gemini API returned empty structured response")
        return decode(raw_json)


class DualBrainProvider:
    """Automatic hot-failover wrapper pairing primary and fallback Architect providers."""

    def __init__(self, primary, fallback, *, primary_name: str = "primary", fallback_name: str = "fallback"):
        self.primary = primary
        self.fallback = fallback
        self.primary_name = primary_name
        self.fallback_name = fallback_name
        self._lock = Lock()
        self.failed_over = False
        self.failover_reason: str | None = None
        self._should_stop = lambda: False
        self._request_cancelled = ContextVar("dual_brain_request_cancelled", default=lambda: False)

    def _is_cancelled(self) -> bool:
        if callable(self._should_stop) and self._should_stop():
            return True
        cancel_fn = self._request_cancelled.get()
        if callable(cancel_fn) and cancel_fn():
            return True
        primary_ctx = getattr(self.primary, "request_cancelled", None)
        if isinstance(primary_ctx, ContextVar):
            fn = primary_ctx.get()
            if callable(fn) and fn():
                return True
        return False

    @property
    def active_provider(self):
        return self.fallback if self.failed_over else self.primary

    @property
    def model(self):
        return getattr(self.active_provider, "model", None)

    @property
    def budget(self):
        return getattr(self.active_provider, "budget", None)

    @property
    def should_stop(self):
        return self._should_stop

    @should_stop.setter
    def should_stop(self, fn):
        self._should_stop = fn
        if hasattr(self.primary, "should_stop"):
            self.primary.should_stop = fn
        if hasattr(self.fallback, "should_stop"):
            self.fallback.should_stop = fn

    @contextmanager
    def bind_cancel(self, cancelled):
        token = self._request_cancelled.set(cancelled)
        try:
            with ExitStack() as stack:
                if hasattr(self.primary, "bind_cancel"):
                    stack.enter_context(self.primary.bind_cancel(cancelled))
                if hasattr(self.fallback, "bind_cancel"):
                    stack.enter_context(self.fallback.bind_cancel(cancelled))
                yield
        finally:
            self._request_cancelled.reset(token)

    def _dispatch(self, method_name: str, *args, **kwargs):
        with self._lock:
            use_fallback = self.failed_over
        if use_fallback:
            return getattr(self.fallback, method_name)(*args, **kwargs)
        try:
            return getattr(self.primary, method_name)(*args, **kwargs)
        except Exception as error:
            if self._is_cancelled():
                if isinstance(error, ModelCancelled):
                    raise
                raise ModelCancelled("Architect request cancelled") from None
            if not _is_failover_error(error):
                raise
            with self._lock:
                if not self.failed_over:
                    self.failed_over = True
                    self.failover_reason = f"{type(error).__name__}: {error}"
            return getattr(self.fallback, method_name)(*args, **kwargs)

    def decide(self, context: dict) -> dict:
        return self._dispatch("decide", context)

    def decide_with_metrics(self, context: dict) -> tuple[dict, dict]:
        return self._dispatch("decide_with_metrics", context)

    def decide_with_view(self, context, image, *, observation_id, allow_upload=False):
        return self._dispatch("decide_with_view", context, image, observation_id=observation_id, allow_upload=allow_upload)

    def analyze_scene_with_metrics(self, context, image, *, observation_id, allow_upload=False):
        return self._dispatch(
            "analyze_scene_with_metrics",
            context,
            image,
            observation_id=observation_id,
            allow_upload=allow_upload,
        )

    def survey_with_metrics(self, payload, image, *, observation_id, allow_upload=False):
        return self._dispatch(
            "survey_with_metrics",
            payload,
            image,
            observation_id=observation_id,
            allow_upload=allow_upload,
        )

    def survey_text_with_metrics(self, payload):
        return self._dispatch("survey_text_with_metrics", payload)

    def feedback_with_metrics(self, payload, image, *, observation_id, allow_upload=False):
        return self._dispatch(
            "feedback_with_metrics",
            payload,
            image,
            observation_id=observation_id,
            allow_upload=allow_upload,
        )

    def terrain_with_metrics(self, purpose, payload, *, observation=None, previews=()):
        return self._dispatch("terrain_with_metrics", purpose, payload, observation=observation, previews=previews)
