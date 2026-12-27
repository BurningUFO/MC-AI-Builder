"""Mid-build situational telemetry digest and LLM brain work-group utility scorer.

Transforms raw Forge `/status` snapshots into compact, actionable telemetry with
execution-regime diagnostics and Chinese briefings, and ranks `ConstructionPlanning`
candidate work groups by in-hand material readiness, total stock coverage, proximity,
and spatial compactness so the LLM brain avoids unnecessary warehouse detours.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any

from src.architect.persona import PHASE_LABELS
from src.core.contracts import BuildPhase

_TICKS_PER_SECOND = 20.0

_SHORTAGE_REASONS = frozenset({
    "awaiting_materials",
    "out_of_material",
    "out_of_tool",
    "scaffold_material",
    "warehouse_unreachable",
    "workstation_unreachable",
    "workshop_inventory",
    "material_preparation_timeout",
})

_RESUPPLY_ACTIVITY_TOKENS = (
    "collect",
    "craft",
    "smelt",
    "supply",
    "warehouse",
    "fetch",
    "resupply",
    "workshop",
    "processing",
)

_SCAFFOLD_ACTIVITY_TOKENS = (
    "scaffold",
    "climb",
    "descent",
)


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    return default


def _as_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    return default


def _as_vec3(value: Any) -> tuple[float, float, float] | None:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) == 3:
        try:
            return (float(value[0]), float(value[1]), float(value[2]))
        except (TypeError, ValueError):
            return None
    return None


def _world_to_local(
    world_pos: tuple[float, float, float],
    origin: tuple[float, float, float],
    rotation: int,
) -> tuple[float, float, float]:
    dx = world_pos[0] - origin[0]
    dy = world_pos[1] - origin[1]
    dz = world_pos[2] - origin[2]
    rot = (int(rotation) // 90) % 4
    lx, lz = ((dx, dz), (dz, -dx), (-dx, -dz), (-dz, dx))[rot]
    return (lx, dy, lz)


def _format_eta_zh(eta_seconds: float | None) -> str:
    if eta_seconds is None:
        return ""
    if eta_seconds <= 0:
        return "即将完工"
    total_sec = int(round(eta_seconds))
    if total_sec < 60:
        return f"预计还需约 {max(1, total_sec)} 秒"
    minutes, secs = divmod(total_sec, 60)
    if minutes < 60:
        return f"预计还需约 {minutes} 分 {secs} 秒" if secs >= 10 else f"预计还需约 {minutes} 分钟"
    hours, rem_min = divmod(minutes, 60)
    return f"预计还需约 {hours} 小时 {rem_min} 分钟" if rem_min else f"预计还需约 {hours} 小时"


def _phase_label_zh(raw_phase: Any) -> str:
    if not raw_phase:
        return ""
    try:
        parsed = BuildPhase.parse(raw_phase)
        return PHASE_LABELS.get(parsed, parsed.value)
    except ValueError:
        return str(raw_phase)


def _extract_elapsed_seconds(
    status_payload: Mapping[str, Any],
    job: Mapping[str, Any],
    elapsed_wall_s: float | None,
) -> float | None:
    if elapsed_wall_s is not None and not isinstance(elapsed_wall_s, bool) and float(elapsed_wall_s) > 0:
        return float(elapsed_wall_s)

    perf = job.get("performance") if isinstance(job.get("performance"), Mapping) else {}
    exec_wall_ms = _as_float(perf.get("execution_wall_ms"), 0.0)
    if exec_wall_ms > 0:
        return exec_wall_ms / 1000.0

    game_tick = status_payload.get("game_tick")
    first_tick = perf.get("first_game_tick")
    last_tick = perf.get("last_game_tick", game_tick)
    if (
        isinstance(first_tick, int)
        and isinstance(last_tick, int)
        and last_tick > first_tick
    ):
        return (last_tick - first_tick) / _TICKS_PER_SECOND

    for start_key in ("started_tick", "first_game_tick", "start_tick"):
        started = job.get(start_key, status_payload.get(start_key))
        end_tick = job.get("last_game_tick", job.get("current_tick", game_tick))
        if isinstance(started, int) and isinstance(end_tick, int) and end_tick > started:
            return (end_tick - started) / _TICKS_PER_SECOND

    elapsed_ticks = _as_int(job.get("elapsed_ticks", status_payload.get("elapsed_ticks", 0)), 0)
    if elapsed_ticks > 0:
        return elapsed_ticks / _TICKS_PER_SECOND

    return None


def _count_material_shortages(materials: Mapping[str, Any]) -> tuple[int, int]:
    reqs = materials.get("requirements") if isinstance(materials.get("requirements"), Mapping) else {}
    missing_types = 0
    missing_units = 0
    for row in reqs.values():
        if isinstance(row, Mapping):
            miss = _as_int(row.get("missing", 0), 0)
            if miss > 0:
                missing_types += 1
                missing_units += miss
    return missing_types, missing_units


def _classify_regime(
    *,
    state: str,
    reason: str | None,
    activity: str,
    supply_phase: str,
    active_scaffolds: int,
    has_scaffold_route: bool,
    missing_types: int,
) -> str:
    reason_low = (reason or "").strip().lower()
    activity_low = activity.strip().lower()
    supply_low = supply_phase.strip().lower()

    if state in ("paused", "failed"):
        if (
            reason_low in _SHORTAGE_REASONS
            or any(tok in reason_low for tok in ("material", "supply", "shortage", "tool", "warehouse"))
            or any(tok in activity_low for tok in ("awaiting_materials", "out_of_material", "out_of_tool"))
            or (not reason_low and missing_types > 0)
        ):
            return "paused_shortage"
        return "paused_obstacle"

    if (
        any(tok in activity_low for tok in _RESUPPLY_ACTIVITY_TOKENS)
        or any(tok in supply_low for tok in _RESUPPLY_ACTIVITY_TOKENS)
    ):
        return "warehouse_resupply"

    if (
        active_scaffolds >= 3
        or (active_scaffolds > 0 and (has_scaffold_route or any(tok in activity_low for tok in _SCAFFOLD_ACTIVITY_TOKENS)))
        or (has_scaffold_route and any(tok in activity_low for tok in _SCAFFOLD_ACTIVITY_TOKENS))
    ):
        return "high_altitude_scaffolding"

    return "sprinting_nominal"


def _compose_concise_status_zh(
    *,
    state: str,
    regime: str,
    reason: str | None,
    current_phase: str | None,
    processed: int,
    total_steps: int,
    progress_pct: float,
    placed: int,
    throughput_bpm: float | None,
    eta_seconds: float | None,
    active_scaffolds: int,
    walked_blocks: float,
    walked_per_placement: float,
    supply_trips: int,
    deferred_shortage_count: int,
    missing_types: int,
) -> str:
    phase_str = _phase_label_zh(current_phase)
    phase_prefix = f"当前处于{phase_str}，" if phase_str else ""
    progress_core = f"进度 {processed}/{total_steps} 步（{progress_pct:.1f}%，已落位 {placed} 格）"

    if state == "completed":
        sent1 = f"{phase_prefix}施工已完工，{progress_core}。"
    elif regime == "paused_shortage":
        short_note = f"（当前有 {missing_types} 种缺口材料）" if missing_types > 0 else ""
        sent1 = f"{phase_prefix}工程因材料短缺暂停{short_note}，{progress_core}。"
    elif regime == "paused_obstacle":
        reason_note = f"（原因：{reason}）" if reason else ""
        sent1 = f"{phase_prefix}工程因现场障碍或站位受阻暂停{reason_note}，{progress_core}。"
    else:
        regime_label = {
            "sprinting_nominal": "稳步施工中",
            "high_altitude_scaffolding": "高空搭架作业中",
            "warehouse_resupply": "正在往返箱子补料/加工",
        }.get(regime, "施工中")
        speed_parts: list[str] = []
        if throughput_bpm is not None and throughput_bpm > 0:
            speed_parts.append(f"速率约 {throughput_bpm:.1f} 格/分")
        eta_str = _format_eta_zh(eta_seconds)
        if eta_str:
            speed_parts.append(eta_str)
        tail = f"，{'，'.join(speed_parts)}" if speed_parts else ""
        sent1 = f"{phase_prefix}{regime_label}，{progress_core}{tail}。"

    logistics_parts = [
        f"累计巡行 {walked_blocks:.1f} 格（均步 {walked_per_placement:.2f} 格/块）",
        f"补料往返 {supply_trips} 趟",
        f"在用脚手架 {active_scaffolds} 格",
    ]
    if missing_types > 0:
        logistics_parts.append(f"另有 {missing_types} 项待补材料")
    elif deferred_shortage_count > 0:
        logistics_parts.append(f"已暂缓 {deferred_shortage_count} 处缺料软装")
    else:
        logistics_parts.append("供料与后勤通畅")
    sent2 = "，".join(logistics_parts) + "。"
    return sent1 + sent2


def build_situational_digest(
    status_payload: Mapping[str, Any],
    *,
    elapsed_wall_s: float | None = None,
) -> dict[str, Any]:
    """Build a compact situational telemetry digest from a Forge `/status` snapshot."""
    if not isinstance(status_payload, Mapping):
        status_payload = {}

    raw_job = status_payload.get("job")
    job: Mapping[str, Any] = raw_job if isinstance(raw_job, Mapping) else status_payload
    raw_npc = status_payload.get("npc")
    npc: Mapping[str, Any] = (
        raw_npc
        if isinstance(raw_npc, Mapping)
        else (job.get("npc") if isinstance(job.get("npc"), Mapping) else {})
    )
    raw_materials = status_payload.get("materials")
    materials: Mapping[str, Any] = raw_materials if isinstance(raw_materials, Mapping) else {}
    supply_obj = job.get("supply") if isinstance(job.get("supply"), Mapping) else {}
    perf_obj = job.get("performance") if isinstance(job.get("performance"), Mapping) else {}

    state = str(job.get("state") or status_payload.get("state") or "idle").strip().lower()
    raw_reason = job.get("reason") if job.get("reason") is not None else status_payload.get("reason")
    reason = str(raw_reason).strip() if isinstance(raw_reason, str) and raw_reason.strip() else None
    activity = str(status_payload.get("activity") or job.get("activity") or "").strip()
    supply_phase = str(supply_obj.get("phase") or job.get("supply_phase") or "").strip()

    placed = max(0, _as_int(job.get("placed", 0), 0))
    removed = max(0, _as_int(job.get("removed", 0), 0))
    processed = max(0, _as_int(job.get("processed", 0), 0))
    total_steps = max(0, _as_int(job.get("total", job.get("total_steps", 0)), 0))
    remaining_steps = max(0, total_steps - processed)
    progress_pct = round(min(100.0, (processed / total_steps) * 100.0), 1) if total_steps > 0 else 0.0

    active_scaffolds = max(
        0,
        _as_int(
            job.get(
                "active_scaffolds",
                job.get(
                    "temporary_blocks",
                    status_payload.get(
                        "active_scaffolds",
                        status_payload.get("temporary_blocks", 0),
                    ),
                ),
            ),
            0,
        ),
    )

    walked_raw = (
        npc.get("walked_blocks")
        if npc.get("walked_blocks") is not None
        else perf_obj.get(
            "walked_blocks",
            job.get("walked_blocks", status_payload.get("walked_blocks", 0.0)),
        )
    )
    walked_blocks = round(max(0.0, _as_float(walked_raw, 0.0)), 2)
    walked_per_placement = round(walked_blocks / placed, 2) if placed > 0 else 0.0

    supply_trips = max(
        0,
        _as_int(
            supply_obj.get(
                "trips",
                job.get("supply_trips", status_payload.get("supply_trips", 0)),
            ),
            0,
        ),
    )
    deferred_shortage_count = max(
        0,
        _as_int(
            job.get("deferred_shortage_count", status_payload.get("deferred_shortage_count", 0)),
            0,
        ),
    )

    missing_types, missing_units = _count_material_shortages(materials)
    effective_elapsed_s = _extract_elapsed_seconds(status_payload, job, elapsed_wall_s)

    work_units = placed + removed if (placed + removed) > 0 else processed
    throughput_blocks_per_min: float | None = None
    eta_seconds: float | None = None
    if effective_elapsed_s is not None and effective_elapsed_s > 0:
        throughput_blocks_per_min = round((work_units / effective_elapsed_s) * 60.0, 2)
        if state == "completed" or remaining_steps == 0:
            eta_seconds = 0.0
        elif state == "running":
            step_rate_per_sec = (processed / effective_elapsed_s) if processed > 0 else (work_units / effective_elapsed_s)
            if step_rate_per_sec > 0:
                eta_seconds = round(remaining_steps / step_rate_per_sec, 1)
    elif state == "completed":
        eta_seconds = 0.0

    has_scaffold_route = npc.get("scaffold_base") is not None or npc.get("scaffold_work_y") is not None
    regime = _classify_regime(
        state=state,
        reason=reason,
        activity=activity,
        supply_phase=supply_phase,
        active_scaffolds=active_scaffolds,
        has_scaffold_route=has_scaffold_route,
        missing_types=missing_types,
    )

    current_phase = job.get("current_phase") if isinstance(job.get("current_phase"), str) else None
    concise_status_zh = _compose_concise_status_zh(
        state=state,
        regime=regime,
        reason=reason,
        current_phase=current_phase,
        processed=processed,
        total_steps=total_steps,
        progress_pct=progress_pct,
        placed=placed,
        throughput_bpm=throughput_blocks_per_min,
        eta_seconds=eta_seconds,
        active_scaffolds=active_scaffolds,
        walked_blocks=walked_blocks,
        walked_per_placement=walked_per_placement,
        supply_trips=supply_trips,
        deferred_shortage_count=deferred_shortage_count,
        missing_types=missing_types,
    )

    return {
        "state": state,
        "reason": reason,
        "activity": activity,
        "regime": regime,
        "current_phase": current_phase,
        "placed": placed,
        "removed": removed,
        "processed": processed,
        "total_steps": total_steps,
        "remaining_steps": remaining_steps,
        "progress_pct": progress_pct,
        "active_scaffolds": active_scaffolds,
        "walked_blocks": walked_blocks,
        "walked_per_placement": walked_per_placement,
        "supply_trips": supply_trips,
        "deferred_shortage_count": deferred_shortage_count,
        "missing_material_types": missing_types,
        "missing_material_units": missing_units,
        "elapsed_seconds": round(effective_elapsed_s, 2) if effective_elapsed_s is not None else None,
        "throughput_blocks_per_min": throughput_blocks_per_min,
        "eta_seconds": eta_seconds,
        "concise_status_zh": concise_status_zh,
    }


# ---------------------------------------------------------------------------
# Planning offer group utility scorer
# ---------------------------------------------------------------------------

def _extract_item_map(raw: Any) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            continue
        qty = max(0, _as_int(v, 0))
        if qty > 0:
            key = k if ":" in k else f"minecraft:{k}"
            out[key] = out.get(key, 0) + qty
    return out


def _extract_inventories_and_npc_local(
    offer: Mapping[str, Any],
    status_payload: Mapping[str, Any] | None,
) -> tuple[dict[str, int], dict[str, int], tuple[float, float, float] | None]:
    status = status_payload if isinstance(status_payload, Mapping) else {}
    task = offer.get("task") if isinstance(offer.get("task"), Mapping) else {}
    status_job = status.get("job") if isinstance(status.get("job"), Mapping) else {}
    status_npc = status.get("npc") if isinstance(status.get("npc"), Mapping) else {}
    offer_npc = offer.get("npc") if isinstance(offer.get("npc"), Mapping) else {}
    task_npc = task.get("npc") if isinstance(task.get("npc"), Mapping) else {}
    status_mats = status.get("materials") if isinstance(status.get("materials"), Mapping) else {}
    offer_supply = offer.get("supply") if isinstance(offer.get("supply"), Mapping) else {}

    # 1) Carried NPC inventory (prefer live npc.materials, then materials.npc_items / offer.supply.npc_items)
    npc_materials: dict[str, int] = {}
    for candidate in (
        status_npc.get("materials"),
        status_mats.get("npc_items"),
        offer_npc.get("materials"),
        task_npc.get("materials"),
        offer_supply.get("npc_items"),
        status.get("npc_items"),
    ):
        parsed = _extract_item_map(candidate)
        if parsed:
            npc_materials = parsed
            break
    if not npc_materials:
        for req_source in (offer_supply.get("requirements"), status_mats.get("requirements")):
            if isinstance(req_source, Mapping):
                fallback_npc: dict[str, int] = {}
                for item_id, row in req_source.items():
                    if isinstance(row, Mapping):
                        carried = max(0, _as_int(row.get("npc", 0), 0))
                        if carried > 0:
                            key = item_id if ":" in str(item_id) else f"minecraft:{item_id}"
                            fallback_npc[key] = fallback_npc.get(key, 0) + carried
                if fallback_npc:
                    npc_materials = fallback_npc
                    break

    # 2) Warehouse stock
    warehouse_materials: dict[str, int] = {}
    for candidate in (
        status_mats.get("warehouse_items"),
        status.get("warehouse_items"),
        offer_supply.get("warehouse_items"),
        status_mats.get("stocked_totals"),
    ):
        parsed = _extract_item_map(candidate)
        if parsed:
            warehouse_materials = parsed
            break
    if not warehouse_materials:
        for req_source in (status_mats.get("requirements"), offer_supply.get("requirements")):
            if isinstance(req_source, Mapping):
                fallback: dict[str, int] = {}
                for item_id, row in req_source.items():
                    if isinstance(row, Mapping):
                        wh = max(0, _as_int(row.get("warehouse", 0), 0))
                        if wh > 0:
                            key = item_id if ":" in str(item_id) else f"minecraft:{item_id}"
                            fallback[key] = fallback.get(key, 0) + wh
                if fallback:
                    warehouse_materials = fallback
                    break

    # 3) NPC local position
    npc_local: tuple[float, float, float] | None = None
    for candidate in (
        task_npc.get("local"),
        offer_npc.get("local"),
        status_npc.get("local"),
    ):
        vec = _as_vec3(candidate)
        if vec is not None:
            npc_local = vec
            break

    if npc_local is None:
        world_pos = _as_vec3(status_npc.get("position") or offer_npc.get("position"))
        origin = _as_vec3(status_job.get("origin") or task.get("origin"))
        if world_pos is not None and origin is not None:
            rotation = _as_int(status_job.get("rotation", task.get("rotation", 0)), 0)
            npc_local = _world_to_local(world_pos, origin, rotation)

    return npc_materials, warehouse_materials, npc_local


def _euclidean(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _recommend_strategy(
    ranked_groups: Sequence[Mapping[str, Any]],
    strategies: Sequence[str],
    event: str,
) -> str | None:
    strategy_list = [str(s) for s in strategies if isinstance(s, str) and s.strip()]
    if not strategy_list:
        return None
    strategy_set = set(strategy_list)
    event_low = event.lower()

    if "scaffold_descent" in strategy_set and "scaffold" in event_low:
        return "scaffold_descent"

    if ranked_groups:
        best = ranked_groups[0]
        in_hand = float(best["in_hand_coverage"])
        total_stock = float(best["total_stock_coverage"])
        if in_hand >= 0.8 and "prioritize" in strategy_set:
            return "prioritize"
        if in_hand == 0.0 and total_stock > 0.0 and "collect" in strategy_set:
            return "collect"
        if total_stock < 1.0 and "craft" in strategy_set:
            return "craft"
        if "prioritize" in strategy_set:
            return "prioritize"

    return strategy_list[0]


def score_planning_offer_groups(
    offer: Mapping[str, Any],
    status_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Rank candidate ConstructionPlanning offer groups by in-hand readiness and logistics efficiency."""
    if not isinstance(offer, Mapping):
        offer = {}

    raw_groups = offer.get("groups")
    groups = [g for g in raw_groups if isinstance(g, Mapping)] if isinstance(raw_groups, Sequence) else []
    strategies = [
        str(s) for s in (offer.get("strategies") or ())
        if isinstance(s, str) and s.strip()
    ]
    event = str(offer.get("event") or "").strip()

    npc_materials, warehouse_materials, npc_local = _extract_inventories_and_npc_local(offer, status_payload)

    scored_entries: list[tuple[tuple[float, float, float, float, int, int], dict[str, Any]]] = []
    for idx, group in enumerate(groups):
        group_id = str(group.get("group") or f"g{idx + 1}")
        steps = max(0, _as_int(group.get("steps", group.get("placements", 0)), 0))
        operation = str(group.get("operation") or "place")
        group_mats = _extract_item_map(group.get("materials"))
        total_req = sum(group_mats.values())

        if total_req == 0:
            in_hand_coverage = 1.0
            total_stock_coverage = 1.0
        else:
            covered_hand = sum(min(need, npc_materials.get(item, 0)) for item, need in group_mats.items())
            covered_all = sum(
                min(need, npc_materials.get(item, 0) + warehouse_materials.get(item, 0))
                for item, need in group_mats.items()
            )
            in_hand_coverage = round(covered_hand / total_req, 4)
            total_stock_coverage = round(covered_all / total_req, 4)

        first_local = _as_vec3(group.get("first_local"))
        last_local = _as_vec3(group.get("last_local"))
        spatial_span = round(_euclidean(first_local, last_local), 2) if (first_local and last_local) else 0.0

        distance_to_npc: float | None = None
        if npc_local is not None and first_local is not None:
            distance_to_npc = round(_euclidean(npc_local, first_local), 2)
            proximity_score = round(1.0 / (1.0 + distance_to_npc / 8.0), 4)
        else:
            proximity_score = 0.5

        proximity_bonus = round(1.0 * proximity_score, 4)
        compactness_factor = 1.0 / (1.0 + spatial_span / 6.0)
        batch_scale = 0.5 if steps >= 2 else 0.35
        compact_cluster_bonus = round(batch_scale * compactness_factor, 4)

        utility_score = round(
            3.0 * in_hand_coverage
            + 1.5 * total_stock_coverage
            + proximity_bonus
            + compact_cluster_bonus,
            4,
        )

        record = {
            "group": group_id,
            "steps": steps,
            "operation": operation,
            "in_hand_coverage": in_hand_coverage,
            "total_stock_coverage": total_stock_coverage,
            "zero_detour_ready": in_hand_coverage >= 1.0,
            "spatial_span": spatial_span,
            "distance_to_npc": distance_to_npc,
            "proximity_score": proximity_score,
            "proximity_bonus": proximity_bonus,
            "compact_cluster_bonus": compact_cluster_bonus,
            "utility_score": utility_score,
            "required_units": total_req,
        }
        sort_key = (
            -utility_score,
            -in_hand_coverage,
            -total_stock_coverage,
            -proximity_score,
            -steps,
            idx,
        )
        scored_entries.append((sort_key, record))

    scored_entries.sort(key=lambda item: item[0])
    ranked_groups = [record for _, record in scored_entries]
    recommended_group = ranked_groups[0]["group"] if ranked_groups else None
    recommended_strategy = _recommend_strategy(ranked_groups, strategies, event)

    if not ranked_groups:
        strat_note = f"建议采用策略 {recommended_strategy}" if recommended_strategy else "当前无可选工作组"
        brain_brief_zh = f"本次规划租约未列出候选工作组，{strat_note}。"
    else:
        best = ranked_groups[0]
        hand_pct = round(best["in_hand_coverage"] * 100.0)
        stock_pct = round(best["total_stock_coverage"] * 100.0)
        detour_note = (
            "背包现货齐全，可零折返直接施工"
            if best["zero_detour_ready"]
            else (
                f"背包现货覆盖 {hand_pct}%、箱子总库存覆盖 {stock_pct}%，请先调用 prepare_materials(strategy='collect') 从箱子补料后继续施工"
                if best["total_stock_coverage"] > 0
                else (
                    "背包现货已用完，但附近箱子可取料（can_prepare=true），请先调用 prepare_materials(strategy='collect') 或 inspect_task(topic='supply')"
                    if offer.get("can_prepare") and not warehouse_materials
                    else "背包与箱子均缺对应材料，需等待玩家补料或热替换材料"
                )
            )
        )
        strat_clause = f"，建议策略：{recommended_strategy}" if recommended_strategy else ""
        runner_up = ""
        if len(ranked_groups) >= 2:
            second = ranked_groups[1]
            runner_up = (
                f"（次选 {second['group']} 效用分 {second['utility_score']:.2f}，"
                f"背包覆盖 {round(second['in_hand_coverage'] * 100.0)}%）"
            )
        brain_brief_zh = (
            f"优先推荐工作组 {best['group']}（{best['steps']} 步，效用分 {best['utility_score']:.2f}）："
            f"{detour_note}{strat_clause}{runner_up}。"
        )

    return {
        "ranked_groups": ranked_groups,
        "recommended_group": recommended_group,
        "recommended_strategy": recommended_strategy,
        "brain_brief_zh": brain_brief_zh,
    }
