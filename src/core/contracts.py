"""Cross-end public contracts shared between the Python Brain/Planner and Forge Bridge."""

from dataclasses import dataclass, field
from enum import StrEnum
import re
from typing import Any, Mapping, Sequence

SAFE_TOKEN_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
BUTTON_STYLES = frozenset({"primary", "secondary", "danger", "muted"})


def _require_str(value: Any, name: str, *, max_len: int = 600, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string.")
    cleaned = value.strip()
    if (not allow_empty and not cleaned) or len(cleaned) > max_len:
        raise ValueError(f"{name} must be {0 if allow_empty else 1}–{max_len} characters.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{name} must not contain control characters.")
    return cleaned


def _require_safe_token(value: Any, name: str) -> str:
    if not isinstance(value, str) or SAFE_TOKEN_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must match {SAFE_TOKEN_RE.pattern}: {value!r}")
    return value


def _require_int(value: Any, name: str, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer.")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}.")
    return value


def _clean_int_map(raw: Mapping[str, Any] | None, name: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{name} must be a mapping.")
    result: dict[str, int] = {}
    for key, count in sorted(raw.items()):
        token = _require_safe_token(key, f"{name} key")
        result[token] = _require_int(count, f"{name}[{token}]", minimum=0)
    return result


class BuildPhase(StrEnum):
    FOUNDATION_STAIRS = "FOUNDATION_STAIRS"
    STRUCTURE = "STRUCTURE"
    ROOF = "ROOF"
    FURNISHING = "FURNISHING"

    @classmethod
    def parse(cls, value: Any) -> "BuildPhase":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        raise ValueError(f"Unsupported BuildPhase: {value!r}")


@dataclass(frozen=True, slots=True)
class StepContract:
    phase: BuildPhase = BuildPhase.STRUCTURE
    cluster_id: str | None = None
    defer_on_shortage: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "phase", BuildPhase.parse(self.phase))
        if self.cluster_id is not None:
            object.__setattr__(self, "cluster_id", _require_safe_token(self.cluster_id, "cluster_id"))
        if type(self.defer_on_shortage) is not bool:
            raise ValueError("defer_on_shortage must be a boolean.")

    @property
    def is_default(self) -> bool:
        return (
            self.phase == BuildPhase.STRUCTURE
            and self.cluster_id is None
            and not self.defer_on_shortage
        )

    def to_dict(self, *, omit_defaults: bool = False) -> dict[str, Any]:
        if omit_defaults and self.is_default:
            return {}
        out: dict[str, Any] = {"phase": self.phase.value}
        if self.cluster_id is not None:
            out["cluster_id"] = self.cluster_id
        elif not omit_defaults:
            out["cluster_id"] = None
        if self.defer_on_shortage or not omit_defaults:
            out["defer_on_shortage"] = self.defer_on_shortage
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | "StepContract" | None) -> "StepContract":
        if data is None:
            return cls()
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise ValueError("StepContract must be a mapping.")
        phase_raw = data.get("phase", BuildPhase.STRUCTURE.value)
        cluster_raw = data.get("cluster_id")
        defer_raw = data.get("defer_on_shortage", False)
        return cls(
            phase=BuildPhase.parse(phase_raw),
            cluster_id=cluster_raw,
            defer_on_shortage=defer_raw,
        )


DEFAULT_STEP_CONTRACT = StepContract()


@dataclass(frozen=True, slots=True)
class ElevationDigest:
    area_size: tuple[int, int, int]
    min_surface_y: int
    max_surface_y: int
    relief: int
    standable_ratio: float = 0.0
    unknown_columns: int = 0
    feature_counts: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if len(self.area_size) != 3 or any(type(axis) is not int or axis < 1 for axis in self.area_size):
            raise ValueError(f"Invalid area_size: {self.area_size!r}")
        object.__setattr__(self, "area_size", tuple(self.area_size))
        _require_int(self.min_surface_y, "min_surface_y")
        _require_int(self.max_surface_y, "max_surface_y")
        _require_int(self.relief, "relief", minimum=0)
        if self.max_surface_y < self.min_surface_y or self.max_surface_y - self.min_surface_y != self.relief:
            raise ValueError("ElevationDigest relief must equal max_surface_y - min_surface_y.")
        if not isinstance(self.standable_ratio, (int, float)) or not 0.0 <= float(self.standable_ratio) <= 1.0:
            raise ValueError("standable_ratio must be between 0.0 and 1.0.")
        object.__setattr__(self, "standable_ratio", round(float(self.standable_ratio), 4))
        _require_int(self.unknown_columns, "unknown_columns", minimum=0)
        object.__setattr__(self, "feature_counts", _clean_int_map(self.feature_counts, "feature_counts"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "area_size": list(self.area_size),
            "min_surface_y": self.min_surface_y,
            "max_surface_y": self.max_surface_y,
            "relief": self.relief,
            "standable_ratio": self.standable_ratio,
            "unknown_columns": self.unknown_columns,
            "feature_counts": dict(self.feature_counts),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ElevationDigest":
        if not isinstance(data, Mapping):
            raise ValueError("ElevationDigest must be a mapping.")
        size = data.get("area_size")
        if not isinstance(size, Sequence) or isinstance(size, (str, bytes)) or len(size) != 3:
            raise ValueError("area_size must have 3 integers.")
        return cls(
            area_size=(size[0], size[1], size[2]),
            min_surface_y=data["min_surface_y"],
            max_surface_y=data["max_surface_y"],
            relief=data["relief"],
            standable_ratio=data.get("standable_ratio", 0.0),
            unknown_columns=data.get("unknown_columns", 0),
            feature_counts=data.get("feature_counts", {}),
        )


@dataclass(frozen=True, slots=True)
class CursorProgress:
    job_id: str | None
    state: str
    processed: int
    total: int
    placed: int
    removed: int = 0
    deferred_shortage_count: int = 0
    current_phase: BuildPhase | None = None
    current_cluster_id: str | None = None

    def __post_init__(self) -> None:
        if self.job_id is not None:
            object.__setattr__(self, "job_id", _require_safe_token(self.job_id, "job_id"))
        object.__setattr__(self, "state", _require_safe_token(self.state, "state"))
        _require_int(self.processed, "processed", minimum=0)
        _require_int(self.total, "total", minimum=0)
        if self.processed > self.total:
            raise ValueError("processed cannot exceed total.")
        _require_int(self.placed, "placed", minimum=0)
        _require_int(self.removed, "removed", minimum=0)
        _require_int(self.deferred_shortage_count, "deferred_shortage_count", minimum=0)
        if self.current_phase is not None:
            object.__setattr__(self, "current_phase", BuildPhase.parse(self.current_phase))
        if self.current_cluster_id is not None:
            object.__setattr__(self, "current_cluster_id", _require_safe_token(self.current_cluster_id, "current_cluster_id"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "state": self.state,
            "processed": self.processed,
            "total": self.total,
            "placed": self.placed,
            "removed": self.removed,
            "deferred_shortage_count": self.deferred_shortage_count,
            "current_phase": self.current_phase.value if self.current_phase is not None else None,
            "current_cluster_id": self.current_cluster_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CursorProgress":
        if not isinstance(data, Mapping):
            raise ValueError("CursorProgress must be a mapping.")
        deferred_val = data.get("deferred_shortage_count", data.get("deferred", 0))
        return cls(
            job_id=data.get("job_id"),
            state=data["state"],
            processed=data["processed"],
            total=data["total"],
            placed=data["placed"],
            removed=data.get("removed", 0),
            deferred_shortage_count=deferred_val,
            current_phase=data.get("current_phase"),
            current_cluster_id=data.get("current_cluster_id"),
        )


@dataclass(frozen=True, slots=True)
class InventoryDigest:
    scan_radius: int = 16
    containers: int = 0
    warehouse_approved: bool = False
    stocked_totals: dict[str, int] = field(default_factory=dict)
    missing_totals: dict[str, int] = field(default_factory=dict)
    deferrable_shortages: tuple[str, ...] = ()
    scan_scope: str | None = None
    includes_site_area: bool | None = None
    loaded_chunks_only: bool = True
    scan_center: tuple[int, int, int] | None = None

    def __post_init__(self) -> None:
        _require_int(self.scan_radius, "scan_radius", minimum=1)
        _require_int(self.containers, "containers", minimum=0)
        if type(self.warehouse_approved) is not bool:
            raise ValueError("warehouse_approved must be a boolean.")
        object.__setattr__(self, "stocked_totals", _clean_int_map(self.stocked_totals, "stocked_totals"))
        object.__setattr__(self, "missing_totals", _clean_int_map(self.missing_totals, "missing_totals"))
        if isinstance(self.deferrable_shortages, (str, bytes)) or not isinstance(self.deferrable_shortages, Sequence):
            raise ValueError("deferrable_shortages must be a sequence of item IDs.")
        cleaned = tuple(sorted({_require_safe_token(item, "deferrable_shortages item") for item in self.deferrable_shortages}))
        object.__setattr__(self, "deferrable_shortages", cleaned)
        default_scope = "authorized_supply_and_site" if self.warehouse_approved else "nearby_radius"
        resolved_scope = default_scope if self.scan_scope is None else _require_safe_token(self.scan_scope, "scan_scope")
        object.__setattr__(self, "scan_scope", resolved_scope)
        resolved_includes_site = self.warehouse_approved if self.includes_site_area is None else self.includes_site_area
        if type(resolved_includes_site) is not bool:
            raise ValueError("includes_site_area must be a boolean.")
        object.__setattr__(self, "includes_site_area", resolved_includes_site)
        if type(self.loaded_chunks_only) is not bool:
            raise ValueError("loaded_chunks_only must be a boolean.")
        if self.scan_center is not None:
            if isinstance(self.scan_center, (str, bytes)) or not isinstance(self.scan_center, Sequence) or len(self.scan_center) != 3:
                raise ValueError("scan_center must contain 3 integers when present.")
            center = tuple(_require_int(axis, f"scan_center[{idx}]") for idx, axis in enumerate(self.scan_center))
            object.__setattr__(self, "scan_center", center)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scan_radius": self.scan_radius,
            "containers": self.containers,
            "warehouse_approved": self.warehouse_approved,
            "stocked_totals": dict(self.stocked_totals),
            "missing_totals": dict(self.missing_totals),
            "deferrable_shortages": list(self.deferrable_shortages),
            "scan_scope": self.scan_scope,
            "includes_site_area": self.includes_site_area,
            "loaded_chunks_only": self.loaded_chunks_only,
            "scan_center": list(self.scan_center) if self.scan_center is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InventoryDigest":
        if not isinstance(data, Mapping):
            raise ValueError("InventoryDigest must be a mapping.")
        approved = data.get("warehouse_approved", False)
        raw_center = data.get("scan_center")
        return cls(
            scan_radius=data.get("scan_radius", 16),
            containers=data.get("containers", 0),
            warehouse_approved=approved,
            stocked_totals=data.get("stocked_totals", {}),
            missing_totals=data.get("missing_totals", {}),
            deferrable_shortages=tuple(data.get("deferrable_shortages", ())),
            scan_scope=data.get("scan_scope"),
            includes_site_area=data.get("includes_site_area"),
            loaded_chunks_only=data.get("loaded_chunks_only", True),
            scan_center=tuple(raw_center) if raw_center is not None else None,
        )


@dataclass(frozen=True, slots=True)
class WorldDigest:
    elevation: ElevationDigest | None = None
    progress: CursorProgress | None = None
    inventory_digest: InventoryDigest | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError(f"Unsupported WorldDigest schema_version: {self.schema_version}")
        if self.elevation is not None and not isinstance(self.elevation, ElevationDigest):
            raise ValueError("elevation must be an ElevationDigest or None.")
        if self.progress is not None and not isinstance(self.progress, CursorProgress):
            raise ValueError("progress must be a CursorProgress or None.")
        if self.inventory_digest is not None and not isinstance(self.inventory_digest, InventoryDigest):
            raise ValueError("inventory_digest must be an InventoryDigest or None.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "elevation": self.elevation.to_dict() if self.elevation is not None else None,
            "progress": self.progress.to_dict() if self.progress is not None else None,
            "inventory_digest": self.inventory_digest.to_dict() if self.inventory_digest is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "WorldDigest":
        if not isinstance(data, Mapping):
            raise ValueError("WorldDigest must be a mapping.")
        schema = data.get("schema_version", 1)
        elev = data.get("elevation")
        prog = data.get("progress")
        inv = data.get("inventory_digest")
        return cls(
            elevation=ElevationDigest.from_dict(elev) if elev is not None else None,
            progress=CursorProgress.from_dict(prog) if prog is not None else None,
            inventory_digest=InventoryDigest.from_dict(inv) if inv is not None else None,
            schema_version=schema,
        )


class ChatActionKind(StrEnum):
    APPROVE_SITE = "APPROVE_SITE"
    APPROVE_BUILD = "APPROVE_BUILD"
    REJECT_DRAFT = "REJECT_DRAFT"
    APPROVE_REVISION = "APPROVE_REVISION"
    APPROVE_MATERIAL_SWAP = "APPROVE_MATERIAL_SWAP"
    SKIP_SHORTAGE_FURNISHING = "SKIP_SHORTAGE_FURNISHING"
    RESUME_JOB = "RESUME_JOB"
    PAUSE_JOB = "PAUSE_JOB"
    CANCEL_JOB = "CANCEL_JOB"
    RESCAN_SUPPLY = "RESCAN_SUPPLY"

    @classmethod
    def parse(cls, value: Any) -> "ChatActionKind":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        raise ValueError(f"Unsupported ChatActionKind: {value!r}")


@dataclass(frozen=True, slots=True)
class ChatActionButton:
    kind: ChatActionKind
    label: str
    target_id: str | None = None
    payload: dict[str, str] = field(default_factory=dict)
    style: str = "primary"
    hover_text: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", ChatActionKind.parse(self.kind))
        object.__setattr__(self, "label", _require_str(self.label, "button label", max_len=64))
        if self.target_id is not None:
            object.__setattr__(self, "target_id", _require_safe_token(self.target_id, "target_id"))
        if not isinstance(self.payload, Mapping):
            raise ValueError("button payload must be a mapping.")
        cleaned_payload = {
            _require_safe_token(k, "payload key"): _require_safe_token(v, f"payload[{k}]")
            for k, v in sorted(self.payload.items())
        }
        object.__setattr__(self, "payload", cleaned_payload)
        if self.style not in BUTTON_STYLES:
            raise ValueError(f"Unsupported button style {self.style!r}; expected one of {sorted(BUTTON_STYLES)}.")
        if self.hover_text is not None:
            object.__setattr__(self, "hover_text", _require_str(self.hover_text, "hover_text", max_len=160))
        if self.kind in (ChatActionKind.APPROVE_SITE, ChatActionKind.APPROVE_MATERIAL_SWAP) and self.target_id is None:
            raise ValueError(f"{self.kind.value} requires a target_id.")

    def architect_subcommand(self) -> str:
        suffix = f" {self.target_id}" if self.target_id else ""
        match self.kind:
            case ChatActionKind.APPROVE_SITE:
                return f"site confirm {self.target_id}"
            case ChatActionKind.APPROVE_BUILD | ChatActionKind.APPROVE_REVISION:
                return f"approve{suffix}"
            case ChatActionKind.REJECT_DRAFT:
                return f"reject{suffix}"
            case ChatActionKind.APPROVE_MATERIAL_SWAP:
                from_item = self.payload.get("from")
                to_item = self.payload.get("to")
                extra = f" {from_item} {to_item}" if from_item and to_item else ""
                return f"swap_material {self.target_id}{extra}"
            case ChatActionKind.SKIP_SHORTAGE_FURNISHING:
                return f"skip_shortage{suffix}"
            case ChatActionKind.RESUME_JOB:
                return f"resume{suffix}"
            case ChatActionKind.PAUSE_JOB:
                return f"pause{suffix}"
            case ChatActionKind.CANCEL_JOB:
                return f"cancel{suffix}"
            case ChatActionKind.RESCAN_SUPPLY:
                return "supply"
        raise ValueError(f"Unhandled ChatActionKind: {self.kind}")

    def architect_command(self) -> str:
        return f"/architect {self.architect_subcommand()}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "label": self.label,
            "target_id": self.target_id,
            "payload": dict(self.payload),
            "style": self.style,
            "hover_text": self.hover_text,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | "ChatActionButton") -> "ChatActionButton":
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise ValueError("ChatActionButton must be a mapping.")
        return cls(
            kind=ChatActionKind.parse(data["kind"]),
            label=data["label"],
            target_id=data.get("target_id"),
            payload=data.get("payload") or {},
            style=data.get("style", "primary"),
            hover_text=data.get("hover_text"),
        )


@dataclass(frozen=True, slots=True)
class ChatActionEnvelope:
    reply_text: str
    buttons: tuple[ChatActionButton, ...] = ()
    material_lines: tuple[str, ...] = ()
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError(f"Unsupported ChatActionEnvelope schema_version: {self.schema_version}")
        object.__setattr__(self, "reply_text", _require_str(self.reply_text, "reply_text", max_len=600))
        if isinstance(self.buttons, (str, bytes)) or not isinstance(self.buttons, Sequence):
            raise ValueError("buttons must be a sequence.")
        if len(self.buttons) > 8:
            raise ValueError("At most 8 chat action buttons are allowed per envelope.")
        object.__setattr__(self, "buttons", tuple(ChatActionButton.from_dict(b) for b in self.buttons))
        if isinstance(self.material_lines, (str, bytes)) or not isinstance(self.material_lines, Sequence):
            raise ValueError("material_lines must be a sequence.")
        if len(self.material_lines) > 16:
            raise ValueError("At most 16 material_lines are allowed.")
        object.__setattr__(
            self,
            "material_lines",
            tuple(_require_str(line, "material_line", max_len=300) for line in self.material_lines),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "reply_text": self.reply_text,
            "buttons": [button.to_dict() for button in self.buttons],
            "material_lines": list(self.material_lines),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | "ChatActionEnvelope") -> "ChatActionEnvelope":
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise ValueError("ChatActionEnvelope must be a mapping.")
        return cls(
            reply_text=data["reply_text"],
            buttons=tuple(ChatActionButton.from_dict(b) for b in data.get("buttons", ())),
            material_lines=tuple(data.get("material_lines", ())),
            schema_version=data.get("schema_version", 1),
        )
