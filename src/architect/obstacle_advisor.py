"""Deterministic Embodied Obstacle & Mid-Build Surgical Self-Healing Advisor.

Completes the 4-stage deterministic grounding quartet alongside:
- `terrain_brief.py` (pre-build terrain & palette grounding),
- `construction_intel.py` (in-flight situational telemetry & work-group utility),
- `shortage_advisor.py` (survival supply-pause substitution advisor).

Inspects Forge `/status` snapshots or `ConstructionPlanning` failure offers together with
an optional blueprint (`construction-plan.json` dict or `Building` instance) and classifies
non-supply construction pauses into exact geometric root-cause categories, Chinese player
diagnoses, bounded System-2 LLM repair directives (<= 900 chars), structured surgical edits,
and validated `ChatActionButton` recommendations.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from src.architect.persona import short_item_name
from src.core.building import Block, Building, Position
from src.core.contracts import SAFE_TOKEN_RE, ChatActionButton, ChatActionKind

MAX_REPAIR_PROMPT_CHARS = 900
_REACH_LIMIT_SQ = 4.5 * 4.5

OBSTACLE_CATEGORIES: frozenset[str] = frozenset({
    "managed_container_support",
    "enclosed_cavity_or_sealed_sightline",
    "missing_support_anchor",
    "protected_or_out_of_bounds",
    "scaffold_or_high_overhang_blocked",
})

_SUPPLY_SHORTAGE_REASONS: frozenset[str] = frozenset({
    "awaiting_materials",
    "out_of_material",
    "out_of_tool",
    "scaffold_material",
    "warehouse_unreachable",
    "workstation_unreachable",
    "workshop_inventory",
    "material_preparation_timeout",
})

_PROTECTED_OR_OOB_REASONS: frozenset[str] = frozenset({
    "protected_facility",
    "protected_area",
    "outside_approved_area",
    "outside_effect",
    "outside_worksite",
    "terrain_effect_outside_scope",
    "hazardous_terrain",
    "unsafe_interaction",
    "terrain_clearance_changed",
})

_SCAFFOLD_CLEANUP_REASONS: frozenset[str] = frozenset({
    "scaffold_cleanup_unreachable",
    "scaffold_cleanup_blocked",
})

NON_SUPPLY_OBSTACLE_REASONS: frozenset[str] = (
    _PROTECTED_OR_OOB_REASONS
    | _SCAFFOLD_CLEANUP_REASONS
    | frozenset({
        "no_reachable_placement_stance",
        "no_reachable_break_stance",
        "placement_rejected",
        "placement_stalled",
        "would_seal_neighbor",
        "unexpected_block_state",
        "navigation_timeout",
        "planning_blocked",
        "planning_group_no_stance",
        "planning_stance_changed",
        "survey_unreachable",
        "waiting_for_space",
    })
)

# Mirrors SimBlockState.isManagedSupportRejected() plus interactive workstations
# that FakePlayersWorker refuses to right-click for placement support.
MANAGED_SUPPORT_EXACT_PATHS: frozenset[str] = frozenset({
    "chest",
    "trapped_chest",
    "ender_chest",
    "barrel",
    "shulker_box",
    "furnace",
    "blast_furnace",
    "smoker",
    "hopper",
    "dispenser",
    "dropper",
    "brewing_stand",
    "enchanting_table",
    "lectern",
    "beacon",
    "jukebox",
    "bell",
    "chiseled_bookshelf",
    "decorated_pot",
    "crafting_table",
    "anvil",
    "chipped_anvil",
    "damaged_anvil",
    "stonecutter",
    "grindstone",
    "loom",
    "cartography_table",
    "smithing_table",
    "composter",
    "bed",
    "nether_portal",
    "end_portal",
    "end_portal_frame",
    "end_gateway",
    "redstone_wire",
    "redstone_block",
    "redstone_torch",
    "redstone_wall_torch",
    "repeater",
    "comparator",
    "redstone_lamp",
    "observer",
    "piston",
    "sticky_piston",
    "piston_head",
    "daylight_detector",
    "target",
    "lever",
    "tripwire",
    "tripwire_hook",
    "sculk_sensor",
    "farmland",
    "rail",
    "powered_rail",
    "detector_rail",
    "activator_rail",
})

MANAGED_SUPPORT_SUFFIXES: tuple[str, ...] = (
    "_chest",
    "_barrel",
    "_shulker_box",
    "_bed",
    "_fancy_bed",
    "_button",
    "_pressure_plate",
    "_rail",
    "_sign",
    "_hanging_sign",
    "_banner",
)

_AIR_PATHS: frozenset[str] = frozenset({"air", "cave_air", "void_air"})
_LIQUID_OR_HAZARD_PATHS: frozenset[str] = frozenset({
    "water",
    "flowing_water",
    "lava",
    "flowing_lava",
    "fire",
    "soul_fire",
    "magma_block",
    "cactus",
    "campfire",
    "soul_campfire",
    "sweet_berry_bush",
    "wither_rose",
    "powder_snow",
})

_HORIZONTAL_DELTAS: dict[str, tuple[int, int, int]] = {
    "north": (0, 0, -1),
    "south": (0, 0, 1),
    "west": (-1, 0, 0),
    "east": (1, 0, 0),
}

_SIX_DIRS: tuple[tuple[int, int, int], ...] = (
    (1, 0, 0),
    (-1, 0, 0),
    (0, 0, 1),
    (0, 0, -1),
    (0, 1, 0),
    (0, -1, 0),
)


def _canonical_id(block_id: str | None) -> str | None:
    if not isinstance(block_id, str):
        return None
    cleaned = block_id.strip()
    if not cleaned:
        return None
    return cleaned if ":" in cleaned else f"minecraft:{cleaned}"


def _block_path(block_id: str | None) -> str:
    if not isinstance(block_id, str):
        return ""
    return block_id.strip().split(":", 1)[-1].lower()


def is_managed_support_block(block_id: str | None) -> bool:
    """Return True when FakePlayersWorker / SimBlockState rejects this block as clicked placement support."""
    path = _block_path(block_id)
    if not path:
        return False
    return path in MANAGED_SUPPORT_EXACT_PATHS or path.endswith(MANAGED_SUPPORT_SUFFIXES)


def is_prop_or_light_block(block_id: str | None) -> bool:
    """Return True for non-structural lights, pots, candles, carpets, signs, or surface-mounted props."""
    path = _block_path(block_id)
    if not path:
        return False
    return (
        path in {
            "lantern",
            "soul_lantern",
            "torch",
            "soul_torch",
            "wall_torch",
            "soul_wall_torch",
            "redstone_torch",
            "redstone_wall_torch",
            "candle",
            "flower_pot",
            "carpet",
            "bell",
            "lever",
            "ladder",
            "sign",
            "banner",
        }
        or path.startswith("potted_")
        or path.endswith((
            "_lantern",
            "_candle",
            "_carpet",
            "_sign",
            "_hanging_sign",
            "_wall_sign",
            "_banner",
            "_wall_banner",
            "_button",
            "_pressure_plate",
            "_ladder",
        ))
    )


def _is_air_or_passable(block_id: str | None, props: Mapping[str, str] | None = None) -> bool:
    path = _block_path(block_id)
    if not path or path in _AIR_PATHS or path in _LIQUID_OR_HAZARD_PATHS:
        return True
    if path in {
        "torch",
        "wall_torch",
        "soul_torch",
        "soul_wall_torch",
        "redstone_torch",
        "redstone_wall_torch",
        "lever",
        "sign",
        "banner",
        "carpet",
        "ladder",
        "grass",
        "tall_grass",
        "fern",
        "snow",
    }:
        return True
    if path.endswith((
        "_button",
        "_pressure_plate",
        "_sign",
        "_hanging_sign",
        "_banner",
        "_carpet",
        "_ladder",
    )):
        return True
    props_map = props if isinstance(props, Mapping) else {}
    if (path == "door" or path.endswith("_door") or path.endswith("_trapdoor") or path.endswith("_fence_gate")) and props_map.get("open") == "true":
        return True
    return False


def _is_face_sturdy(block_id: str | None, props: Mapping[str, str] | None, face: str) -> bool:
    """Approximate SimBlockState.isFaceSturdy for UP / DOWN / horizontal faces."""
    if _is_air_or_passable(block_id, props):
        return False
    path = _block_path(block_id)
    props_map = props if isinstance(props, Mapping) else {}
    if (
        path in {"lantern", "soul_lantern", "flower_pot", "glass_pane", "iron_bars", "chair", "stool", "bed"}
        or path.startswith("potted_")
        or path.endswith((
            "_lantern",
            "_pane",
            "_bars",
            "_fence",
            "_fence_gate",
            "_door",
            "_trapdoor",
            "_chair",
            "_stool",
            "_bed",
            "_fancy_bed",
        ))
    ):
        return False
    if path.endswith("_wall"):
        return face in ("UP", "DOWN")
    if path.endswith("_slab"):
        slab_type = str(props_map.get("type", "bottom")).lower()
        if slab_type == "double":
            return True
        return face == ("UP" if slab_type == "top" else "DOWN")
    if path.endswith("_stairs"):
        stair_half = str(props_map.get("half", "bottom")).lower()
        if face == ("UP" if stair_half == "top" else "DOWN"):
            return True
        facing = str(props_map.get("facing", "")).lower()
        return bool(facing) and face.lower() == facing
    return True


def _can_support_center(block_id: str | None, props: Mapping[str, str] | None, face: str) -> bool:
    """Mirror SimBlockState.canSupportCenter for UP / DOWN attachments."""
    if _is_face_sturdy(block_id, props, face):
        return True
    path = _block_path(block_id)
    if face == "UP":
        return path.endswith(("_fence", "_wall")) or path == "hopper"
    if face == "DOWN":
        return (
            path.endswith(("_fence", "_wall", "_bars"))
            or path in {"chain", "iron_bars", "hopper"}
        )
    return False


def _required_support_anchor(
    target_local: Position | None,
    target_block: str | None,
    target_props: Mapping[str, str],
) -> tuple[Position, str, bool] | None:
    """Return `(anchor_pos, required_support_face, center_only_ok)` if the target block has a sole required anchor.

    `required_support_face` is the face of `anchor_pos` that touches `target_local`
    (e.g. `"UP"` when `anchor_pos = target.below()`, `"DOWN"` when `anchor_pos = target.above()`).
    """
    if target_local is None or not target_block:
        return None
    tx, ty, tz = target_local
    path = _block_path(target_block)
    hanging = str(target_props.get("hanging", "")).lower() == "true"
    face_prop = str(target_props.get("face", "")).lower()
    facing = str(target_props.get("facing", "")).lower()
    attachment = str(target_props.get("attachment", "")).lower()

    # Hanging lights / hanging signs / ceiling bells / ceiling buttons
    if (
        (path in {"lantern", "soul_lantern"} or path.endswith("_lantern"))
        and hanging
    ):
        return ((tx, ty + 1, tz), "DOWN", True)
    if (
        (path.endswith("_hanging_sign") and not path.endswith("_wall_hanging_sign"))
        or (path == "bell" and (hanging or attachment == "ceiling"))
        or ((path in {"button", "lever"} or path.endswith("_button")) and face_prop == "ceiling")
    ):
        return ((tx, ty + 1, tz), "DOWN", True)

    # Wall-mounted torches / signs / banners / ladders / wall buttons / wall bells
    if (
        path in {"wall_torch", "soul_wall_torch", "redstone_wall_torch", "ladder"}
        or path.endswith(("_wall_sign", "_wall_banner", "_ladder", "_wall_hanging_sign"))
        or ((path in {"button", "lever"} or path.endswith("_button")) and face_prop == "wall")
        or (path == "bell" and attachment in {"single_wall", "double_wall"})
    ):
        delta = _HORIZONTAL_DELTAS.get(facing)
        if delta is not None:
            return ((tx - delta[0], ty, tz - delta[2]), facing.upper(), False)
        return None

    # Floor-mounted lights, pots, candles, carpets, doors (lower), standing signs/banners, pressure plates
    if path in {"lantern", "soul_lantern"} or path.endswith("_lantern"):
        return ((tx, ty - 1, tz), "UP", True)
    if path in {"torch", "soul_torch", "redstone_torch"}:
        return ((tx, ty - 1, tz), "UP", True)
    if path in {"candle", "flower_pot", "carpet"} or path.startswith("potted_") or path.endswith(("_candle", "_carpet")):
        return ((tx, ty - 1, tz), "UP", True)
    if (path == "door" or path.endswith("_door")) and str(target_props.get("half", "lower")).lower() != "upper":
        return ((tx, ty - 1, tz), "UP", False)
    if (
        path.endswith("_pressure_plate")
        or path in {"sign", "banner"}
        or (path.endswith("_sign") and not path.endswith(("_wall_sign", "_hanging_sign")))
        or (path.endswith("_banner") and not path.endswith("_wall_banner"))
        or (path == "bell" and attachment == "floor")
        or ((path in {"button", "lever"} or path.endswith("_button")) and face_prop == "floor")
    ):
        return ((tx, ty - 1, tz), "UP", False)
    return None


def _as_pos(raw: Any) -> Position | None:
    if isinstance(raw, Mapping):
        for key in ("local", "pos", "position", "target"):
            if key in raw:
                nested = _as_pos(raw.get(key))
                if nested is not None:
                    return nested
        if all(k in raw for k in ("x", "y", "z")):
            raw = (raw["x"], raw["y"], raw["z"])
        else:
            return None
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)) and len(raw) == 3:
        vals: list[int] = []
        for axis in raw:
            if isinstance(axis, bool) or not isinstance(axis, (int, float)):
                return None
            vals.append(int(axis))
        return (vals[0], vals[1], vals[2])
    return None


def _normalize_plan_blocks(
    plan: Mapping[str, Any] | Building | None,
) -> dict[Position, tuple[str, dict[str, str]]]:
    """Normalize a `Building`, `construction-plan.json` dict, or raw coordinate map into `{pos: (block_id, props)}`."""
    if plan is None:
        return {}
    out: dict[Position, tuple[str, dict[str, str]]] = {}
    if isinstance(plan, Building):
        for pos, blk in plan.blocks.items():
            cid = _canonical_id(blk.state.block_id)
            if cid is not None:
                out[(int(pos[0]), int(pos[1]), int(pos[2]))] = (cid, dict(blk.state.properties))
        return out
    if not isinstance(plan, Mapping):
        return {}

    actions = plan.get("actions")
    if isinstance(actions, Sequence) and not isinstance(actions, (str, bytes)):
        for row in actions:
            if not isinstance(row, Mapping):
                continue
            pos = _as_pos(row.get("local") or row.get("position") or row.get("pos"))
            cid = _canonical_id(row.get("id") or row.get("block") or row.get("block_id"))
            if pos is None or cid is None:
                continue
            raw_props = row.get("properties")
            props = (
                {str(k): str(v) for k, v in raw_props.items() if v is not None}
                if isinstance(raw_props, Mapping)
                else {}
            )
            out[pos] = (cid, props)
        return out

    # Support nested `blocks` dict or direct `{pos: entry}` map
    source = plan.get("blocks") if isinstance(plan.get("blocks"), Mapping) else plan
    if isinstance(source, Mapping):
        for key, val in source.items():
            pos = _as_pos(key)
            if pos is None:
                continue
            if isinstance(val, Block):
                cid = _canonical_id(val.state.block_id)
                if cid is not None:
                    out[pos] = (cid, dict(val.state.properties))
            elif isinstance(val, str):
                cid = _canonical_id(val)
                if cid is not None:
                    out[pos] = (cid, {})
            elif isinstance(val, tuple) and len(val) == 2 and isinstance(val[0], str):
                cid = _canonical_id(val[0])
                props = {str(k): str(v) for k, v in val[1].items()} if isinstance(val[1], Mapping) else {}
                if cid is not None:
                    out[pos] = (cid, props)
            elif isinstance(val, Mapping):
                cid = _canonical_id(val.get("id") or val.get("block") or val.get("block_id"))
                raw_props = val.get("properties")
                props = (
                    {str(k): str(v) for k, v in raw_props.items() if v is not None}
                    if isinstance(raw_props, Mapping)
                    else {}
                )
                if cid is not None:
                    out[pos] = (cid, props)
    return out


def _safe_target_id(target_id: str | None, *, required: bool = False) -> str | None:
    if isinstance(target_id, str) and SAFE_TOKEN_RE.fullmatch(target_id):
        return target_id
    return "active_job" if required else None


def _is_supply_reason(reason: str) -> bool:
    low = reason.strip().lower()
    if not low:
        return False
    return low in _SUPPLY_SHORTAGE_REASONS or any(
        tok in low for tok in ("material", "shortage", "supply", "tool", "warehouse")
    )


def _extract_reason_and_context(
    status_or_offer: Mapping[str, Any],
) -> tuple[str, str, str, Mapping[str, Any], Mapping[str, Any]]:
    job = status_or_offer.get("job") if isinstance(status_or_offer.get("job"), Mapping) else {}
    task = status_or_offer.get("task") if isinstance(status_or_offer.get("task"), Mapping) else {}

    last_failure: Mapping[str, Any] = {}
    for src in (status_or_offer, task, job):
        cand = src.get("last_failure")
        if isinstance(cand, Mapping) and cand:
            last_failure = cand
            break

    next_step: Mapping[str, Any] = {}
    for src in (status_or_offer, task, job):
        cand = src.get("next_step")
        if isinstance(cand, Mapping) and cand:
            next_step = cand
            break

    event = str(status_or_offer.get("event") or "").strip()
    state = str(task.get("state") or job.get("state") or status_or_offer.get("state") or "").strip().lower()

    reason_code = ""
    for cand in (
        last_failure.get("reason"),
        last_failure.get("code"),
        task.get("reason"),
        job.get("reason"),
        status_or_offer.get("reason"),
    ):
        if isinstance(cand, str) and cand.strip():
            reason_code = cand.strip().lower()
            break

    if not reason_code and event.lower().startswith("failure:"):
        suffix = event.split(":", 1)[1].strip().lower()
        if suffix and not suffix.isdigit():
            reason_code = suffix
        else:
            reason_code = "placement_stalled"

    return state, event, reason_code, last_failure, next_step


def _extract_target(
    status_or_offer: Mapping[str, Any],
    last_failure: Mapping[str, Any],
    next_step: Mapping[str, Any],
    plan_blocks: Mapping[Position, tuple[str, dict[str, str]]],
) -> tuple[Position | None, str | None, dict[str, str]]:
    job = status_or_offer.get("job") if isinstance(status_or_offer.get("job"), Mapping) else {}
    task = status_or_offer.get("task") if isinstance(status_or_offer.get("task"), Mapping) else {}

    target_local: Position | None = None
    for src in (last_failure, next_step, task, job, status_or_offer):
        for key in ("local", "target_local", "target", "position", "pos"):
            pos = _as_pos(src.get(key))
            if pos is not None:
                target_local = pos
                break
        if target_local is not None:
            break

    target_block: str | None = None
    target_props: dict[str, str] = {}
    for src in (last_failure, next_step, task, job, status_or_offer):
        for key in ("block", "block_id", "target_block", "id", "desired", "item_id"):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                cid = _canonical_id(val)
                if cid is not None and not cid.endswith(":job"):
                    target_block = cid
                    break
        if isinstance(src.get("properties"), Mapping) and not target_props:
            target_props = {str(k): str(v) for k, v in src["properties"].items() if v is not None}
        if target_block is not None:
            break

    if target_local is not None and target_local in plan_blocks:
        plan_id, plan_props = plan_blocks[target_local]
        if target_block is None:
            target_block = plan_id
        if plan_props:
            merged = dict(plan_props)
            merged.update(target_props)
            target_props = merged

    return target_local, target_block, target_props


def _extract_failed_scaffold_offsets(last_failure: Mapping[str, Any]) -> list[Position]:
    offsets: list[Position] = []
    route = last_failure.get("route") if isinstance(last_failure.get("route"), Mapping) else {}
    for raw_list in (route.get("failed_scaffold_offsets"), last_failure.get("failed_scaffold_offsets")):
        if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
            for item in raw_list:
                pos = _as_pos(item)
                if pos is not None:
                    offsets.append(pos)
    return offsets


def _has_reachable_air_stance(
    target_local: Position,
    plan_blocks: Mapping[Position, tuple[str, dict[str, str]]],
    min_y: int,
) -> bool:
    """Check whether any 2-block-high standable air stance exists within 4.5m reach of `target_local`."""
    tx, ty, tz = target_local
    solid_at = {
        pos
        for pos, (bid, props) in plan_blocks.items()
        if not _is_air_or_passable(bid, props)
    }
    # If all 6 faces of target_local are sealed by solid blocks, no exterior sightline exists.
    open_faces = [
        (tx + dx, ty + dy, tz + dz)
        for dx, dy, dz in _SIX_DIRS
        if (tx + dx, ty + dy, tz + dz) not in solid_at
    ]
    if not open_faces:
        return False

    for sx in range(tx - 4, tx + 5):
        for sy in range(max(min_y, ty - 4), ty + 4):
            for sz in range(tz - 4, tz + 5):
                stance = (sx, sy, sz)
                if stance == target_local or (sx, sy + 1, sz) == target_local:
                    continue
                if stance in solid_at or (sx, sy + 1, sz) in solid_at:
                    continue
                # Must stand on a solid block or on natural ground plane (sy == min_y)
                if sy > min_y and (sx, sy - 1, sz) not in solid_at:
                    continue
                # Eye distance from (sx+0.5, sy+1.62, sz+0.5) to (tx+0.5, ty+0.5, tz+0.5)
                dx = sx - tx
                dy = (sy + 1.12) - ty
                dz = sz - tz
                if dx * dx + dy * dy + dz * dz > _REACH_LIMIT_SQ:
                    continue
                # At least one open face of target must be visible on the same side as the eye
                eye_x, eye_y, eye_z = sx + 0.5, sy + 1.62, sz + 0.5
                for ox, oy, oz in open_faces:
                    nx, ny, nz = ox - tx, oy - ty, oz - tz
                    dot = (eye_x - (tx + 0.5)) * nx + (eye_y - (ty + 0.5)) * ny + (eye_z - (tz + 0.5)) * nz
                    if dot > 0.0:
                        return True
    return False


def _bound_brief(text: str) -> str:
    cleaned = " ".join(text.split()).strip()
    if len(cleaned) <= MAX_REPAIR_PROMPT_CHARS:
        return cleaned
    return cleaned[: MAX_REPAIR_PROMPT_CHARS - 3].rstrip() + "..."


def _fmt_pos(pos: Position | None) -> str:
    return f"[{pos[0]}, {pos[1]}, {pos[2]}]" if pos is not None else "未知坐标"


def _fmt_positions(positions: Sequence[Position], limit: int = 6) -> str:
    if not positions:
        return "无"
    shown = ", ".join(_fmt_pos(p) for p in positions[:limit])
    if len(positions) > limit:
        shown += f" 等共 {len(positions)} 处"
    return shown


@dataclass(frozen=True, slots=True)
class ObstacleAdvice:
    """Immutable deterministic diagnosis & surgical self-healing advice for a paused build obstacle."""

    has_obstacle: bool
    category: str
    reason_code: str
    target_local: tuple[int, int, int] | None
    target_block: str | None
    blocking_positions: tuple[tuple[int, int, int], ...]
    diagnosis_zh: str
    repair_prompt_brief: str
    suggested_edits: tuple[dict[str, Any], ...]
    action_buttons: tuple[ChatActionButton, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_obstacle": self.has_obstacle,
            "category": self.category,
            "reason_code": self.reason_code,
            "target_local": list(self.target_local) if self.target_local is not None else None,
            "target_block": self.target_block,
            "blocking_positions": [list(p) for p in self.blocking_positions],
            "diagnosis_zh": self.diagnosis_zh,
            "repair_prompt_brief": self.repair_prompt_brief,
            "suggested_edits": [dict(edit) for edit in self.suggested_edits],
            "action_buttons": [btn.to_dict() for btn in self.action_buttons],
        }


def _no_obstacle(reason_code: str = "") -> ObstacleAdvice:
    return ObstacleAdvice(
        has_obstacle=False,
        category="none",
        reason_code=reason_code,
        target_local=None,
        target_block=None,
        blocking_positions=(),
        diagnosis_zh="",
        repair_prompt_brief="",
        suggested_edits=(),
        action_buttons=(),
    )


def _build_managed_container_advice(
    *,
    reason_code: str,
    target_local: Position | None,
    target_block: str | None,
    support_pos: Position,
    support_block: str,
    target_id: str | None,
) -> ObstacleAdvice:
    t_name = short_item_name(target_block) if target_block else "目标装饰块"
    s_name = short_item_name(support_block)
    t_str = _fmt_pos(target_local)
    s_str = _fmt_pos(support_pos)

    diagnosis_zh = (
        f"局部坐标 {t_str} 的 {t_name} 仅依附在 {s_str} 处的可交互容器/工作台 {s_name} 上；"
        f"施工引擎为防误触打开容器界面（managed support protection），禁止右键点击该容器作为支撑面。"
        f"建议移除/移位 {t_str} 上的装饰件，或将下方装饰性 {s_name} 替换为实心方块（如云杉木板 spruce_planks 或去皮云杉原木 stripped_spruce_log）。"
    )
    repair_prompt_brief = _bound_brief(
        f"[OBSTACLE_DIAGNOSIS: managed_container_support | reason={reason_code}] "
        f"Target {target_block or 'prop'} at local {t_str} depends solely on interactive BlockEntity/container "
        f"{support_block} at local {s_str}, which FakePlayersWorker/SimBlockState.isManagedSupportRejected() blocks from right-click support. "
        f"Surgical fix options: (1) detach/remove or relocate {target_block or 'prop'} at {t_str}, OR "
        f"(2) substitute decorative {support_block} at {s_str} with solid non-BlockEntity minecraft:spruce_planks "
        f"or minecraft:stripped_spruce_log, then resume construction."
    )
    suggested_edits = (
        {
            "action": "detach_managed_container_prop",
            "target_local": list(target_local) if target_local is not None else None,
            "target_block": target_block,
            "support_local": list(support_pos),
            "support_block": support_block,
            "proposed_block_id": None,
            "rationale": f"Remove or relocate {t_name} at {t_str} perched on protected container {s_name} at {s_str}.",
        },
        {
            "action": "substitute_container_support",
            "target_local": list(support_pos),
            "from_block": support_block,
            "to_block": "minecraft:spruce_planks",
            "alternate_block": "minecraft:stripped_spruce_log",
            "rationale": f"Replace decorative {s_name} at {s_str} with solid non-BlockEntity wood block so {t_name} can attach.",
        },
    )

    opt_tid = _safe_target_id(target_id, required=False)
    req_tid = _safe_target_id(target_id, required=True)
    btn_list: list[ChatActionButton] = [
        ChatActionButton(
            kind=ChatActionKind.APPROVE_REVISION,
            label="移除容器上装饰件并继续",
            target_id=opt_tid,
            style="primary",
            hover_text=f"移除 {t_str} 处无法右键依附的 {t_name} 并继续施工"[:160],
        ),
    ]
    if SAFE_TOKEN_RE.fullmatch(support_block):
        btn_list.append(
            ChatActionButton(
                kind=ChatActionKind.APPROVE_MATERIAL_SWAP,
                label="容器改云杉木板做支座",
                target_id=req_tid,
                payload={"from": support_block, "to": "minecraft:spruce_planks"},
                style="secondary",
                hover_text=f"将 {s_str} 下方 {s_name} 替换为 spruce_planks 后继续"[:160],
            )
        )
    btn_list.append(
        ChatActionButton(
            kind=ChatActionKind.RESUME_JOB,
            label="手动调整后继续施工",
            target_id=opt_tid,
            style="muted",
            hover_text="现场手动调整支撑或装饰位置后恢复施工",
        )
    )
    buttons = tuple(btn_list)
    return ObstacleAdvice(
        has_obstacle=True,
        category="managed_container_support",
        reason_code=reason_code,
        target_local=target_local,
        target_block=target_block,
        blocking_positions=(support_pos,),
        diagnosis_zh=diagnosis_zh,
        repair_prompt_brief=repair_prompt_brief,
        suggested_edits=suggested_edits,
        action_buttons=buttons,
    )


def _build_enclosed_cavity_advice(
    *,
    reason_code: str,
    target_local: Position | None,
    target_block: str | None,
    blocking_positions: Sequence[Position],
    target_id: str | None,
) -> ObstacleAdvice:
    t_name = short_item_name(target_block) if target_block else "目标方块"
    t_str = _fmt_pos(target_local)
    blockers = tuple(blocking_positions)
    b_str = _fmt_positions(blockers)

    diagnosis_zh = (
        f"局部坐标 {t_str} 的 {t_name} 周围被封闭墙体/顶板遮挡（阻挡格：{b_str}），"
        f"4.5 格可达范围内缺少有效的双格高空气站位或无遮挡视线（{reason_code}）。"
        f"建议采用 open_access 策略，或临时拆开一处水平相邻墙体开出施工洞口后再回填封口。"
    )
    repair_prompt_brief = _bound_brief(
        f"[OBSTACLE_DIAGNOSIS: enclosed_cavity_or_sealed_sightline | reason={reason_code}] "
        f"Target {target_block or 'block'} at local {t_str} is sealed by surrounding solid blocks ({b_str}) "
        f"with no unobstructed 2-high air stance within 4.5m reach. "
        f"Surgical fix: use strategy 'open_access' or temporarily open a 1x2 doorway/access hole at "
        f"{_fmt_pos(blockers[0]) if blockers else t_str}, place the interior target, then reclose the access wall."
    )
    suggested_edits_list: list[dict[str, Any]] = [
        {
            "action": "open_access",
            "strategy": "open_access",
            "target_local": list(target_local) if target_local is not None else None,
            "blocking_positions": [list(p) for p in blockers[:6]],
            "rationale": f"Temporarily open an access path through {b_str} so the Builder can reach {t_str}.",
        }
    ]
    if blockers:
        suggested_edits_list.append({
            "action": "surgical_doorway_opening",
            "target_local": list(blockers[0]),
            "proposed_block_id": None,
            "rationale": f"Temporarily remove blocking neighbor {list(blockers[0])} adjacent to {t_str}, then seal after placement.",
        })

    opt_tid = _safe_target_id(target_id, required=False)
    buttons = (
        ChatActionButton(
            kind=ChatActionKind.APPROVE_REVISION,
            label="临时开门洞施工后封口",
            target_id=opt_tid,
            style="primary",
            hover_text=f"在 {b_str} 处临时开出通道完成 {t_str} 施工后再封闭"[:160],
        ),
        ChatActionButton(
            kind=ChatActionKind.RESUME_JOB,
            label="清出通道后继续施工",
            target_id=opt_tid,
            style="secondary",
            hover_text="人工打开封闭腔室通道后继续当前施工任务",
        ),
    )
    return ObstacleAdvice(
        has_obstacle=True,
        category="enclosed_cavity_or_sealed_sightline",
        reason_code=reason_code,
        target_local=target_local,
        target_block=target_block,
        blocking_positions=blockers,
        diagnosis_zh=diagnosis_zh,
        repair_prompt_brief=repair_prompt_brief,
        suggested_edits=tuple(suggested_edits_list),
        action_buttons=buttons,
    )


def _build_missing_support_advice(
    *,
    reason_code: str,
    target_local: Position | None,
    target_block: str | None,
    anchor_pos: Position,
    required_face: str,
    existing_anchor_block: str | None,
    target_id: str | None,
) -> ObstacleAdvice:
    t_name = short_item_name(target_block) if target_block else "目标构件"
    t_str = _fmt_pos(target_local)
    a_str = _fmt_pos(anchor_pos)
    face_desc_zh = {
        "DOWN": "顶部朝下（DOWN 面）稳固吊挂支座",
        "UP": "底部朝上（UP 面）稳固承托面",
    }.get(required_face, f"背面（{required_face} 面）稳固墙体依托")
    existing_note = (
        f"当前该位为不承力方块 {short_item_name(existing_anchor_block)}"
        if existing_anchor_block
        else "当前该支座位置为空"
    )

    diagnosis_zh = (
        f"局部坐标 {t_str} 的 {t_name} 缺少必需的{face_desc_zh}（缺失锚点坐标：{a_str}，{existing_note}）。"
        f"建议在 {a_str} 处补齐稳固实心方块作为受力支座，或移除/调整 {t_str} 处的悬空依附构件。"
    )
    repair_prompt_brief = _bound_brief(
        f"[OBSTACLE_DIAGNOSIS: missing_support_anchor | reason={reason_code}] "
        f"Target {target_block or 'block'} at local {t_str} lacks required sturdy {required_face}-face anchor at "
        f"local {a_str} (current={existing_anchor_block or 'minecraft:air'}). "
        f"Surgical fix: (1) place a sturdy full support block (e.g. minecraft:spruce_planks or matching masonry) "
        f"at {a_str} before placing {t_str}, OR (2) remove/re-mount the unsupported block at {t_str}."
    )
    suggested_edits = (
        {
            "action": "add_support_anchor",
            "target_local": list(anchor_pos),
            "required_face": required_face,
            "for_target_local": list(target_local) if target_local is not None else None,
            "proposed_block_id": "minecraft:spruce_planks",
            "rationale": f"Provide sturdy {required_face}-face support at {a_str} for {t_name} at {t_str}.",
        },
        {
            "action": "remove_unsupported_prop",
            "target_local": list(target_local) if target_local is not None else None,
            "proposed_block_id": None,
            "rationale": f"Remove unsupported {t_name} at {t_str} if {a_str} must remain open.",
        },
    )
    opt_tid = _safe_target_id(target_id, required=False)
    buttons = (
        ChatActionButton(
            kind=ChatActionKind.APPROVE_REVISION,
            label="补齐受力支座或移除悬空件",
            target_id=opt_tid,
            style="primary",
            hover_text=f"在 {a_str} 处补齐 {required_face} 支座或移除 {t_str} 处 {t_name}"[:160],
        ),
        ChatActionButton(
            kind=ChatActionKind.RESUME_JOB,
            label="修复支座后继续施工",
            target_id=opt_tid,
            style="secondary",
            hover_text="手动在锚点补放承托方块后继续施工",
        ),
    )
    return ObstacleAdvice(
        has_obstacle=True,
        category="missing_support_anchor",
        reason_code=reason_code,
        target_local=target_local,
        target_block=target_block,
        blocking_positions=(anchor_pos,),
        diagnosis_zh=diagnosis_zh,
        repair_prompt_brief=repair_prompt_brief,
        suggested_edits=suggested_edits,
        action_buttons=buttons,
    )


def _build_protected_or_oob_advice(
    *,
    reason_code: str,
    target_local: Position | None,
    target_block: str | None,
    blocking_positions: Sequence[Position],
    target_id: str | None,
) -> ObstacleAdvice:
    t_name = short_item_name(target_block) if target_block else "目标方块"
    t_str = _fmt_pos(target_local)
    blockers = tuple(blocking_positions) or ((target_local,) if target_local is not None else ())
    reason_desc = {
        "protected_facility": "触及受保护的现有设施/箱子区域",
        "protected_area": "触及受保护的场地边界",
        "outside_approved_area": "超出当前已授权的施工边界",
        "outside_worksite": "超出当前施工区范围",
        "unsafe_interaction": "存在不安全的交互方块/危险接触",
        "hazardous_terrain": "目标邻近岩浆、火焰等危险地形",
    }.get(reason_code, f"触发施工安全边界限制（{reason_code}）")

    diagnosis_zh = (
        f"局部坐标 {t_str} 的 {t_name} 因{reason_desc}被安全暂停。"
        f"建议扩大并重新确认施工区授权范围，或将越界/碰触保护设施的局部坐标平移裁剪后再继续施工。"
    )
    repair_prompt_brief = _bound_brief(
        f"[OBSTACLE_DIAGNOSIS: protected_or_out_of_bounds | reason={reason_code}] "
        f"Target {target_block or 'block'} at local {t_str} violated site safety or boundary rules ({reason_code}). "
        f"Surgical fix: (1) request expanded site_authorization covering {_fmt_positions(blockers)}, OR "
        f"(2) shift/trim the out-of-bounds or facility-colliding coordinates in the blueprint without touching protected blocks."
    )
    suggested_edits = (
        {
            "action": "expand_site_authorization",
            "target_local": list(target_local) if target_local is not None else None,
            "reason_code": reason_code,
            "rationale": f"Expand approved worksite bounds to safely include {t_str}.",
        },
        {
            "action": "trim_out_of_bounds_coordinates",
            "target_local": list(target_local) if target_local is not None else None,
            "blocking_positions": [list(p) for p in blockers[:6]],
            "proposed_block_id": None,
            "rationale": f"Shift or trim coordinates colliding with protected facility / boundary at {t_str}.",
        },
    )
    opt_tid = _safe_target_id(target_id, required=False)
    req_tid = _safe_target_id(target_id, required=True)
    buttons = (
        ChatActionButton(
            kind=ChatActionKind.APPROVE_SITE,
            label="扩大施工区授权范围",
            target_id=req_tid,
            style="primary",
            hover_text="确认扩大当前施工区边界授权以容纳越界构件",
        ),
        ChatActionButton(
            kind=ChatActionKind.APPROVE_REVISION,
            label="平移/裁剪越界构件继续",
            target_id=opt_tid,
            style="secondary",
            hover_text=f"平移或裁剪 {t_str} 处越界/冲突方块后继续施工"[:160],
        ),
        ChatActionButton(
            kind=ChatActionKind.PAUSE_JOB,
            label="保持暂停待手动处理",
            target_id=opt_tid,
            style="muted",
            hover_text="维持暂停状态，待玩家调整保护设施或边界后再恢复",
        ),
    )
    return ObstacleAdvice(
        has_obstacle=True,
        category="protected_or_out_of_bounds",
        reason_code=reason_code,
        target_local=target_local,
        target_block=target_block,
        blocking_positions=blockers,
        diagnosis_zh=diagnosis_zh,
        repair_prompt_brief=repair_prompt_brief,
        suggested_edits=suggested_edits,
        action_buttons=buttons,
    )


def _build_scaffold_or_overhang_advice(
    *,
    reason_code: str,
    target_local: Position | None,
    target_block: str | None,
    blocking_positions: Sequence[Position],
    target_id: str | None,
) -> ObstacleAdvice:
    t_name = short_item_name(target_block) if target_block else "高空构件"
    t_str = _fmt_pos(target_local)
    blockers = tuple(blocking_positions)
    b_str = _fmt_positions(blockers)
    is_cleanup = reason_code in _SCAFFOLD_CLEANUP_REASONS

    if is_cleanup:
        diagnosis_zh = (
            f"高空临时脚手架拆除受阻（{reason_code}，关联位置：{b_str if blockers else t_str}），"
            f"施工员无法安全逐层回收脚手架。建议切换 scaffold_descent 策略由上至下拆架，或清理架柱底部阻挡格后重试。"
        )
    else:
        diagnosis_zh = (
            f"高空悬挑位置 {t_str}（{t_name}，高度 y={target_local[1] if target_local else '?'}）缺少可达站位或垂直脚手架落脚柱"
            f"（受阻参考点：{b_str if blockers else t_str}）。建议优先启用 scaffold_descent / upper_stance 策略，或清理下方地面障碍以便立架。"
        )

    repair_prompt_brief = _bound_brief(
        f"[OBSTACLE_DIAGNOSIS: scaffold_or_high_overhang_blocked | reason={reason_code}] "
        f"High-altitude target {target_block or 'scaffold'} at local {t_str} is blocked from scaffolding or cleanup "
        f"(column/obstruction refs: {b_str if blockers else t_str}). "
        f"Surgical fix: dispatch strategy 'scaffold_descent' to dismantle/re-anchor safely from top down, "
        f"or clear ground/column obstructions below the scaffold footprint before resuming."
    )
    suggested_edits_list: list[dict[str, Any]] = [
        {
            "action": "scaffold_descent",
            "strategy": "scaffold_descent",
            "target_local": list(target_local) if target_local is not None else None,
            "blocking_positions": [list(p) for p in blockers[:6]],
            "rationale": "Switch to scaffold_descent strategy for controlled top-down scaffold teardown or re-staging.",
        },
        {
            "action": "clear_scaffold_column_obstruction",
            "target_local": list(blockers[0]) if blockers else (list(target_local) if target_local is not None else None),
            "blocking_positions": [list(p) for p in blockers[:6]],
            "rationale": "Clear ground or intermediate obstructions under the vertical scaffold column.",
        },
    ]
    opt_tid = _safe_target_id(target_id, required=False)
    buttons = (
        ChatActionButton(
            kind=ChatActionKind.RESUME_JOB,
            label="清理架底障碍后重试",
            target_id=opt_tid,
            style="primary",
            hover_text="清理脚手架立柱下方障碍并按 scaffold_descent 恢复施工",
        ),
        ChatActionButton(
            kind=ChatActionKind.APPROVE_REVISION,
            label="调整高空悬挑并继续",
            target_id=opt_tid,
            style="secondary",
            hover_text=f"微调 {t_str} 处高空悬挑结构以恢复脚手架可达性"[:160],
        ),
    )
    return ObstacleAdvice(
        has_obstacle=True,
        category="scaffold_or_high_overhang_blocked",
        reason_code=reason_code,
        target_local=target_local,
        target_block=target_block,
        blocking_positions=blockers,
        diagnosis_zh=diagnosis_zh,
        repair_prompt_brief=repair_prompt_brief,
        suggested_edits=tuple(suggested_edits_list),
        action_buttons=buttons,
    )


def advise_construction_obstacle(
    status_or_offer: Mapping[str, Any] | None,
    *,
    plan: Mapping[str, Any] | Building | None = None,
    target_id: str | None = None,
) -> ObstacleAdvice:
    """Deterministically diagnose a non-supply mid-build obstacle and propose surgical recovery."""
    if not isinstance(status_or_offer, Mapping):
        return _no_obstacle()

    state, event, reason_code, last_failure, next_step = _extract_reason_and_context(status_or_offer)
    is_failure_event = event.lower().startswith("failure:")

    # Supply shortages belong to `shortage_advisor.py`, never `obstacle_advisor.py`.
    if _is_supply_reason(reason_code):
        return _no_obstacle(reason_code=reason_code)

    # Determine whether an active non-supply obstacle is present.
    active_pause = state in ("paused", "failed")
    nominal_state = state in ("running", "completed", "idle")
    if not is_failure_event:
        if nominal_state:
            return _no_obstacle()
        if not active_pause and reason_code not in NON_SUPPLY_OBSTACLE_REASONS:
            return _no_obstacle()
        if active_pause and not reason_code:
            return _no_obstacle()

    if not reason_code:
        reason_code = "placement_stalled"

    plan_blocks = _normalize_plan_blocks(plan)
    target_local, target_block, target_props = _extract_target(
        status_or_offer, last_failure, next_step, plan_blocks
    )
    min_y = min((pos[1] for pos in plan_blocks), default=0)

    # 1. Explicit protected / out-of-bounds / unsafe interaction reasons
    if reason_code in _PROTECTED_OR_OOB_REASONS:
        blockers: list[Position] = []
        for key in ("facility_local", "support_local", "blocking_local"):
            p = _as_pos(last_failure.get(key))
            if p is not None and p not in blockers:
                blockers.append(p)
        if target_local is not None and target_local not in blockers:
            blockers.insert(0, target_local)
        return _build_protected_or_oob_advice(
            reason_code=reason_code,
            target_local=target_local,
            target_block=target_block,
            blocking_positions=blockers,
            target_id=target_id,
        )

    # 2. Explicit scaffold cleanup failure reasons
    if reason_code in _SCAFFOLD_CLEANUP_REASONS:
        blockers = _extract_failed_scaffold_offsets(last_failure)
        if target_local is not None and not blockers:
            blockers = [target_local]
        return _build_scaffold_or_overhang_advice(
            reason_code=reason_code,
            target_local=target_local,
            target_block=target_block,
            blocking_positions=blockers,
            target_id=target_id,
        )

    # 3. Explicit sealed-neighbor reason
    if reason_code == "would_seal_neighbor":
        blockers = []
        for key in ("sealed_neighbor", "neighbor", "blocking_local"):
            p = _as_pos(last_failure.get(key))
            if p is not None and p not in blockers:
                blockers.append(p)
        if target_local is not None and plan_blocks:
            tx, ty, tz = target_local
            for dx, dy, dz in _SIX_DIRS:
                nb = (tx + dx, ty + dy, tz + dz)
                nb_entry = plan_blocks.get(nb)
                if nb_entry is not None and not _is_air_or_passable(nb_entry[0], nb_entry[1]):
                    if nb not in blockers:
                        blockers.append(nb)
        if not blockers and target_local is not None:
            blockers = [target_local]
        return _build_enclosed_cavity_advice(
            reason_code=reason_code,
            target_local=target_local,
            target_block=target_block,
            blocking_positions=blockers,
            target_id=target_id,
        )

    # 4. Managed container / workstation support rejection (FakePlayersWorker / SimBlockState)
    anchor_info = _required_support_anchor(target_local, target_block, target_props)
    explicit_support_block = _canonical_id(
        last_failure.get("support_block")
        or (last_failure.get("support", {}).get("block") if isinstance(last_failure.get("support"), Mapping) else None)
    )
    explicit_support_pos = _as_pos(last_failure.get("support_local") or last_failure.get("support"))

    if anchor_info is not None:
        anchor_pos, req_face, center_ok = anchor_info
        anchor_entry = plan_blocks.get(anchor_pos)
        anchor_block_id = anchor_entry[0] if anchor_entry is not None else explicit_support_block
        anchor_props = anchor_entry[1] if anchor_entry is not None else {}

        if anchor_block_id is not None and is_managed_support_block(anchor_block_id):
            return _build_managed_container_advice(
                reason_code=reason_code,
                target_local=target_local,
                target_block=target_block,
                support_pos=anchor_pos,
                support_block=anchor_block_id,
                target_id=target_id,
            )

        # 5. Missing or non-sturdy required support anchor
        if plan_blocks or explicit_support_block is not None:
            if anchor_block_id is None:
                # Floor props resting directly on natural ground (anchor_pos.y < min_y) have terrain below
                is_natural_ground = req_face == "UP" and anchor_pos[1] < min_y and bool(plan_blocks)
                if not is_natural_ground:
                    return _build_missing_support_advice(
                        reason_code=reason_code,
                        target_local=target_local,
                        target_block=target_block,
                        anchor_pos=anchor_pos,
                        required_face=req_face,
                        existing_anchor_block=None,
                        target_id=target_id,
                    )
            else:
                sturdy = (
                    _can_support_center(anchor_block_id, anchor_props, req_face)
                    if center_ok
                    else _is_face_sturdy(anchor_block_id, anchor_props, req_face)
                )
                if not sturdy:
                    return _build_missing_support_advice(
                        reason_code=reason_code,
                        target_local=target_local,
                        target_block=target_block,
                        anchor_pos=anchor_pos,
                        required_face=req_face,
                        existing_anchor_block=anchor_block_id,
                        target_id=target_id,
                    )
    elif explicit_support_block is not None and is_managed_support_block(explicit_support_block):
        sup_pos = explicit_support_pos or (
            (target_local[0], target_local[1] - 1, target_local[2]) if target_local is not None else (0, 0, 0)
        )
        return _build_managed_container_advice(
            reason_code=reason_code,
            target_local=target_local,
            target_block=target_block,
            support_pos=sup_pos,
            support_block=explicit_support_block,
            target_id=target_id,
        )

    # Also catch non-prop targets whose ONLY solid neighbors in the plan are managed containers
    if target_local is not None and plan_blocks:
        tx, ty, tz = target_local
        solid_nbs: list[tuple[Position, str]] = []
        for dx, dy, dz in _SIX_DIRS:
            nb = (tx + dx, ty + dy, tz + dz)
            nb_entry = plan_blocks.get(nb)
            if nb_entry is not None and not _is_air_or_passable(nb_entry[0], nb_entry[1]):
                solid_nbs.append((nb, nb_entry[0]))
        if solid_nbs and all(is_managed_support_block(bid) for _, bid in solid_nbs):
            sup_pos, sup_bid = solid_nbs[0]
            return _build_managed_container_advice(
                reason_code=reason_code,
                target_local=target_local,
                target_block=target_block,
                support_pos=sup_pos,
                support_block=sup_bid,
                target_id=target_id,
            )

        # 6. Enclosed cavity / sealed sightline (5-6 solid neighbors or zero reachable 2-high air stances)
        if len(solid_nbs) >= 5 or not _has_reachable_air_stance(target_local, plan_blocks, min_y):
            # Order horizontal wall neighbors first as best candidates for surgical access opening
            horiz_nbs = [pos for pos, _ in solid_nbs if pos[1] == ty]
            vert_nbs = [pos for pos, _ in solid_nbs if pos[1] != ty]
            blockers = [*horiz_nbs, *vert_nbs] or [target_local]
            return _build_enclosed_cavity_advice(
                reason_code=reason_code,
                target_local=target_local,
                target_block=target_block,
                blocking_positions=blockers,
                target_id=target_id,
            )

    # 7. High-altitude overhang (local_y >= 4) or explicit failed scaffold offsets
    failed_offsets = _extract_failed_scaffold_offsets(last_failure)
    if (target_local is not None and target_local[1] >= 4) or failed_offsets or "scaffold" in reason_code:
        blockers: list[Position] = []
        if target_local is not None and plan_blocks:
            tx, ty, tz = target_local
            for y in range(min_y, ty):
                entry = plan_blocks.get((tx, y, tz))
                if entry is not None and not _is_air_or_passable(entry[0], entry[1]):
                    blockers.append((tx, y, tz))
        if failed_offsets:
            for off in failed_offsets:
                abs_pos = (
                    (target_local[0] + off[0], target_local[1] + off[1], target_local[2] + off[2])
                    if target_local is not None
                    else off
                )
                if abs_pos not in blockers:
                    blockers.append(abs_pos)
        if not blockers and target_local is not None:
            blockers = [target_local]
        return _build_scaffold_or_overhang_advice(
            reason_code=reason_code,
            target_local=target_local,
            target_block=target_block,
            blocking_positions=blockers,
            target_id=target_id,
        )

    # 8. Fallback when no plan/explicit support was supplied and target_local is low-altitude (< 4)
    if (
        anchor_info is not None
        and not plan_blocks
        and explicit_support_block is None
        and reason_code in {"placement_rejected", "unexpected_block_state"}
    ):
        anchor_pos, req_face, _ = anchor_info
        return _build_missing_support_advice(
            reason_code=reason_code,
            target_local=target_local,
            target_block=target_block,
            anchor_pos=anchor_pos,
            required_face=req_face,
            existing_anchor_block=None,
            target_id=target_id,
        )

    fallback_blockers: list[Position] = [target_local] if target_local is not None else []
    return _build_enclosed_cavity_advice(
        reason_code=reason_code,
        target_local=target_local,
        target_block=target_block,
        blocking_positions=fallback_blockers,
        target_id=target_id,
    )


__all__ = [
    "MAX_REPAIR_PROMPT_CHARS",
    "OBSTACLE_CATEGORIES",
    "NON_SUPPLY_OBSTACLE_REASONS",
    "MANAGED_SUPPORT_EXACT_PATHS",
    "MANAGED_SUPPORT_SUFFIXES",
    "ObstacleAdvice",
    "is_managed_support_block",
    "is_prop_or_light_block",
    "advise_construction_obstacle",
]
