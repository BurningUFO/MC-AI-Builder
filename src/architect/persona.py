"""Living Architect Persona, inventory-aware ('看米下锅') guidance, and structured chat envelopes."""

from collections.abc import Mapping, Sequence
from typing import Any

from src.core.contracts import (
    BuildPhase,
    ChatActionButton,
    ChatActionEnvelope,
    ChatActionKind,
    CursorProgress,
    ElevationDigest,
    InventoryDigest,
    WorldDigest,
)

SLOPED_RELIEF_THRESHOLD = 4

FURNISHING_KEYWORDS = (
    "bookshelf",
    "chair",
    "table",
    "bench",
    "stool",
    "desk",
    "shelf",
    "shelves",
    "counter",
    "cupboard",
    "drawer",
    "cabinet",
    "couch",
    "sofa",
    "bed",
    "carpet",
    "rug",
    "banner",
    "painting",
    "item_frame",
    "flower_pot",
    "potted_",
    "candle",
    "chandelier",
    "cushion",
    "curtain",
    "trophy",
    "statue",
    "lectern",
    "enchanting_table",
    "jukebox",
    "note_block",
    "bell",
    "armor_stand",
    "hanging_sign",
    "lantern",
    "torch",
)

STRUCTURAL_TIMBER_HINTS = ("_planks", "_log", "_wood", "_stem", "_hyphae", "_stairs", "_slab")
STRUCTURAL_MASONRY_HINTS = ("stone", "brick", "cobble", "andesite", "diorite", "granite", "deepslate", "limestone", "calcite", "tuff")
ROOF_MATERIAL_HINTS = ("shingles", "tile", "_stairs", "_slab")

FACING_LABELS = {
    "north": "朝北",
    "east": "朝东",
    "south": "朝南",
    "west": "朝西",
}

PHASE_LABELS = {
    BuildPhase.FOUNDATION_STAIRS: "基础与踏步阶段",
    BuildPhase.STRUCTURE: "主体木石结构阶段",
    BuildPhase.ROOF: "屋檐与封顶阶段",
    BuildPhase.FURNISHING: "门窗与室内软装阶段",
}


def is_deferrable_furnishing(item_id: str) -> bool:
    """Return True when an item/block ID is an interior/decor furnishing that should not block top-out."""
    if not isinstance(item_id, str) or not item_id:
        return False
    path = item_id.split(":", 1)[-1].lower()
    if (
        path in ("glass", "iron_bars", "crafting_table", "furnace", "barrel", "chest")
        or path.endswith(("_door", "_trapdoor", "_fence", "_wall", "_gate", "_stained_glass", "_pane", "_bars"))
    ):
        return False
    return any(keyword in path for keyword in FURNISHING_KEYWORDS)


def short_item_name(item_id: str) -> str:
    return item_id.removeprefix("minecraft:")


def parse_world_digest(raw: Mapping[str, Any] | WorldDigest | None) -> WorldDigest | None:
    if raw is None:
        return None
    if isinstance(raw, WorldDigest):
        return raw
    if not isinstance(raw, Mapping):
        return None
    try:
        return WorldDigest.from_dict(raw)
    except (ValueError, KeyError, TypeError):
        return None


def describe_scan_scope(inventory: InventoryDigest | None) -> str:
    """Describe the active inventory scan scope accurately without misstating site-wide supply."""
    if inventory is not None:
        if inventory.scan_scope == "preset":
            return "预设隔离材料库"
        if inventory.scan_scope == "authorized_supply_and_site" or inventory.includes_site_area:
            return "已授权供料范围与施工选区箱子"
    return "附近 16 格内已加载箱子"


def inventory_digest_from_supply(supply: Mapping[str, Any] | None, *, scan_radius: int = 16) -> InventoryDigest | None:
    """Build a canonical InventoryDigest from Forge supply JSON or M11 inventory_snapshot.json."""
    if not isinstance(supply, Mapping):
        return None
    if supply.get("mode") == "preset":
        return InventoryDigest(
            scan_radius=scan_radius,
            containers=0,
            warehouse_approved=True,
            scan_scope="preset",
            includes_site_area=False,
            loaded_chunks_only=True,
            scan_center=None,
        )
    approved = bool(supply.get("warehouse_approved", False))
    stocked_raw = supply.get("stocked_totals") or supply.get("warehouse_items") or {}
    stocked = {str(k): int(v) for k, v in stocked_raw.items() if isinstance(v, int) and v > 0}
    missing: dict[str, int] = {}
    if isinstance(supply.get("missing_totals"), Mapping):
        for item, count in supply["missing_totals"].items():
            if isinstance(count, int) and count > 0:
                missing[str(item)] = count
    if not missing and isinstance(supply.get("shortages"), Mapping):
        for item, count in supply["shortages"].items():
            if isinstance(count, int) and count > 0:
                missing[str(item)] = count
    if not missing and isinstance(supply.get("requirements"), Mapping):
        for item, row in supply["requirements"].items():
            if isinstance(row, Mapping):
                item_key = str(item)
                miss = row.get("missing", 0)
                if not isinstance(miss, int) or miss <= 0:
                    continue
                if not approved and int(row.get("warehouse", 0) or 0) == 0 and stocked.get(item_key, 0) > 0:
                    req = row.get("required")
                    if isinstance(req, int) and req > 0:
                        covered = (
                            int(row.get("npc", 0) or 0)
                            + int(row.get("craftable", 0) or 0)
                            + stocked.get(item_key, 0)
                        )
                        miss = min(miss, max(0, req - covered))
                    else:
                        miss = max(0, miss - stocked.get(item_key, 0))
                if miss > 0:
                    missing[item_key] = miss
    explicit_deferrable = set(supply.get("deferrable_shortages") or supply.get("deliberate_furnishing_shortages") or ())
    deferrable = sorted(
        item for item in missing
        if item in explicit_deferrable or is_deferrable_furnishing(item)
    )
    containers = supply.get("containers", supply.get("containers_count", 0))
    if not isinstance(containers, int) or containers < 0:
        containers = 0
    radius = supply.get("scan_radius", scan_radius)
    if not isinstance(radius, int) or radius < 1:
        radius = scan_radius
    raw_center = supply.get("scan_center")
    scan_center = (
        tuple(raw_center)
        if isinstance(raw_center, Sequence) and not isinstance(raw_center, (str, bytes)) and len(raw_center) == 3
        else None
    )
    raw_scope = supply.get("scan_scope")
    raw_includes_site = supply.get("includes_site_area")
    raw_loaded_only = supply.get("loaded_chunks_only", True)
    try:
        return InventoryDigest(
            scan_radius=radius,
            containers=containers,
            warehouse_approved=approved,
            stocked_totals=stocked,
            missing_totals=missing,
            deferrable_shortages=tuple(deferrable),
            scan_scope=raw_scope if isinstance(raw_scope, str) else None,
            includes_site_area=raw_includes_site if type(raw_includes_site) is bool else None,
            loaded_chunks_only=raw_loaded_only if type(raw_loaded_only) is bool else True,
            scan_center=scan_center,
        )
    except ValueError:
        return None


def resolve_inventory_digest(request: Mapping[str, Any]) -> InventoryDigest | None:
    digest = parse_world_digest(request.get("world_digest"))
    if digest is not None and digest.inventory_digest is not None:
        return digest.inventory_digest
    return inventory_digest_from_supply(request.get("supply"))


def suggest_material_swap(
    missing_item: str,
    stocked_totals: Mapping[str, int],
    available_mod_blocks: Sequence[str] | Mapping[str, Any] = (),
) -> str | None:
    """Find a sensible abundant stocked substitute for a missing block/furnishing."""
    if not stocked_totals:
        return None
    mod_set = set(available_mod_blocks.keys() if isinstance(available_mod_blocks, Mapping) else available_mod_blocks)

    def usable(candidate: str, min_count: int = 1) -> bool:
        if stocked_totals.get(candidate, 0) < min_count:
            return False
        return candidate.startswith("minecraft:") or not mod_set or candidate in mod_set

    path = missing_item.split(":", 1)[-1]
    if "bookshelf" in path:
        if usable("minecraft:bookshelf", 4):
            return "minecraft:bookshelf"
        wood_prefix = path.removesuffix("_bookshelf")
        plank_candidate = f"minecraft:{wood_prefix}_planks"
        if usable(plank_candidate, 16):
            return plank_candidate
        for item, _ in sorted(stocked_totals.items(), key=lambda kv: (-kv[1], kv[0])):
            if item.endswith("_planks") and usable(item, 16):
                return item
    if "glass" in path:
        for candidate in ("minecraft:glass", "minecraft:light_blue_stained_glass", "minecraft:blue_stained_glass"):
            if candidate != missing_item and usable(candidate, 8):
                return candidate
    for suffix in ("_stairs", "_slab", "_planks", "_bricks", "_shingles"):
        if path.endswith(suffix):
            best = [
                item for item, count in sorted(stocked_totals.items(), key=lambda kv: (-kv[1], kv[0]))
                if item != missing_item and item.endswith(suffix) and usable(item, 16)
            ]
            if best:
                return best[0]
    return None


def inventory_design_guidance(
    inventory: InventoryDigest | None,
    available_mod_blocks: Sequence[str] | Mapping[str, Any] = (),
) -> dict[str, Any] | None:
    """Build compact pre-generation '看米下锅' palette guidance from 16m chest inventory."""
    if inventory is None or (not inventory.stocked_totals and not inventory.missing_totals):
        return None
    mod_set = set(available_mod_blocks.keys() if isinstance(available_mod_blocks, Mapping) else available_mod_blocks)

    def supported(item: str) -> bool:
        if item.endswith(("_axe", "_pickaxe", "_shovel", "_hoe", "_sword", "shears")):
            return False
        if item in ("minecraft:crafting_table", "minecraft:furnace"):
            return False
        return item.startswith("minecraft:") or not mod_set or item in mod_set

    ranked = [(item, count) for item, count in sorted(inventory.stocked_totals.items(), key=lambda kv: (-kv[1], kv[0]))
              if count > 0 and supported(item)]
    abundant_timber = [f"{item}×{count}" for item, count in ranked
                       if any(k in item for k in STRUCTURAL_TIMBER_HINTS)][:6]
    abundant_masonry = [f"{item}×{count}" for item, count in ranked
                        if any(k in item for k in STRUCTURAL_MASONRY_HINTS)][:6]
    abundant_roof = [f"{item}×{count}" for item, count in ranked
                     if any(k in item for k in ROOF_MATERIAL_HINTS)][:5]
    top_stocked = {item: count for item, count in ranked[:14]}

    scope_label = describe_scan_scope(inventory)
    guidance: dict[str, Any] = {
        "policy": f"看米下锅：优先选用{scope_label}已储备充裕的木石与屋面主材，紧缺软装独立成组便于后置或替代。",
        "scan_radius": inventory.scan_radius,
        "scan_scope": inventory.scan_scope,
        "includes_site_area": inventory.includes_site_area,
        "containers": inventory.containers,
        "stocked_highlights": top_stocked,
    }
    if abundant_timber:
        guidance["abundant_timber"] = abundant_timber
    if abundant_masonry:
        guidance["abundant_masonry"] = abundant_masonry
    if abundant_roof:
        guidance["abundant_roof"] = abundant_roof
    if inventory.missing_totals:
        guidance["known_shortages"] = dict(inventory.missing_totals)
    if inventory.deferrable_shortages:
        guidance["deferrable_furnishings"] = list(inventory.deferrable_shortages)
    return guidance


def describe_site_grounding(request: Mapping[str, Any]) -> str:
    """Short natural phrase grounding the architect's reply in slope relief and orientation."""
    digest = parse_world_digest(request.get("world_digest"))
    parts: list[str] = []
    if digest is not None and digest.elevation is not None:
        relief = digest.elevation.relief
        if relief >= SLOPED_RELIEF_THRESHOLD:
            parts.append(f"现场自然高差 {relief} 格，适合顺坡错层落基")
        elif relief >= 2:
            parts.append(f"场地有 {relief} 格缓坡高差")
    facing = request.get("facing")
    if isinstance(facing, str) and facing in FACING_LABELS and parts:
        parts[-1] += f"（{FACING_LABELS[facing]}展开）"
    return "；".join(parts)


def split_stocked_and_shortages(
    supply: Mapping[str, Any] | None,
    inventory: InventoryDigest | None = None,
) -> tuple[list[tuple[str, int]], list[tuple[str, int]], list[tuple[str, int]]]:
    """Return (stocked_items, structural_shortages, deferrable_furnishing_shortages)."""
    inv = inventory or inventory_digest_from_supply(supply)
    rows = supply.get("requirements", {}) if isinstance(supply, Mapping) else {}
    supply_approved = bool(supply.get("warehouse_approved")) if isinstance(supply, Mapping) else False
    use_preview_stock = (
        not supply_approved
        and inv is not None
        and not inv.warehouse_approved
        and bool(inv.stocked_totals)
    )
    stocked_items: list[tuple[str, int]] = []
    structural_short: list[tuple[str, int]] = []
    deferrable_short: list[tuple[str, int]] = []

    if isinstance(rows, Mapping) and rows:
        seen_stocked: set[str] = set()
        for item, row in sorted(rows.items()):
            if not isinstance(row, Mapping):
                continue
            req = int(row.get("required", 0) or 0)
            miss = int(row.get("missing", 0) or 0)
            wh = int(row.get("warehouse", 0) or 0)
            npc = int(row.get("npc", 0) or 0)
            craftable = int(row.get("craftable", 0) or 0)
            if use_preview_stock and inv is not None and wh == 0:
                preview_wh = inv.stocked_totals.get(item, 0)
                have = preview_wh + npc + craftable
                if item in inv.missing_totals:
                    miss = inv.missing_totals[item]
                elif req > 0:
                    miss = min(miss, max(0, req - have))
                else:
                    miss = max(0, miss - preview_wh)
            else:
                have = wh + npc + craftable
            if miss > 0:
                if (inv and item in inv.deferrable_shortages) or is_deferrable_furnishing(item):
                    deferrable_short.append((item, miss))
                else:
                    structural_short.append((item, miss))
            elif req > 0 or have > 0:
                stocked_items.append((item, req or have))
                seen_stocked.add(item)
        if use_preview_stock and inv is not None and not stocked_items:
            for item, count in sorted(inv.stocked_totals.items(), key=lambda kv: (-kv[1], kv[0])):
                if count > 0 and item not in seen_stocked and item not in inv.missing_totals:
                    stocked_items.append((item, count))
    elif inv is not None:
        for item, count in sorted(inv.stocked_totals.items(), key=lambda kv: (-kv[1], kv[0])):
            if count > 0 and item not in inv.missing_totals:
                stocked_items.append((item, count))
        for item, miss in sorted(inv.missing_totals.items()):
            if item in inv.deferrable_shortages or is_deferrable_furnishing(item):
                deferrable_short.append((item, miss))
            else:
                structural_short.append((item, miss))
    return stocked_items, structural_short, deferrable_short


def format_inventory_annotation(
    supply: Mapping[str, Any] | None,
    inventory: InventoryDigest | None = None,
    available_mod_blocks: Sequence[str] | Mapping[str, Any] = (),
) -> str:
    """Format partner-style '箱内已备齐 vs 紧缺可替代/可后置软装项' summary."""
    inv = inventory or inventory_digest_from_supply(supply)
    stocked, structural_short, deferrable_short = split_stocked_and_shortages(supply, inv)
    if not stocked and not structural_short and not deferrable_short:
        return ""
    segments: list[str] = []
    if stocked:
        top = sorted(stocked, key=lambda kv: (-kv[1], kv[0]))[:4]
        top_text = "、".join(f"{short_item_name(item)} ×{count}" for item, count in top)
        extra = f" 等 {len(stocked)} 项" if len(stocked) > 4 else ""
        segments.append(f"箱内已备齐：{top_text}{extra}")
    if structural_short:
        short_text = "、".join(f"{short_item_name(item)} ×{count}" for item, count in structural_short[:4])
        segments.append(f"紧缺主材：{short_text}")
    if deferrable_short:
        def_text = "、".join(f"{short_item_name(item)} ×{count}" for item, count in deferrable_short[:4])
        swap_note = ""
        if inv is not None:
            primary = deferrable_short[0][0]
            sub = suggest_material_swap(primary, inv.stocked_totals, available_mod_blocks)
            if sub:
                swap_note = f"，也可替换为库存充裕的 {short_item_name(sub)}"
        segments.append(f"紧缺可替代/可后置软装项：{def_text}（不影响主体与封顶，可先跳过后置{swap_note}）")
    return "；".join(segments) + "。"


def annotated_material_lines(
    base_lines: Sequence[str],
    supply: Mapping[str, Any] | None,
    inventory: InventoryDigest | None = None,
) -> list[str]:
    """Attach a concise stocked-vs-deferrable overview header line while keeping <=16 lines & <=300 chars."""
    inv = inventory or inventory_digest_from_supply(supply)
    stocked, structural_short, deferrable_short = split_stocked_and_shortages(supply, inv)
    lines = list(base_lines)
    if not (inv and inv.warehouse_approved and (deferrable_short or (stocked and structural_short))):
        return lines
    summary_parts: list[str] = []
    if stocked:
        top = "、".join(f"{short_item_name(k)} ×{v}" for k, v in sorted(stocked, key=lambda kv: (-kv[1], kv[0]))[:3])
        summary_parts.append(f"箱内已备齐 {top} 等 {len(stocked)} 项")
    if deferrable_short:
        missing_str = "、".join(f"{k} ×{v}" for k, v in deferrable_short[:3])
        summary_parts.append(f"紧缺可替代/可后置软装项 {missing_str}")
    if structural_short:
        struct_str = "、".join(f"{short_item_name(k)} ×{v}" for k, v in structural_short[:3])
        summary_parts.append(f"待补主材 {struct_str}")
    if not summary_parts:
        return lines
    header = "盘点摘要  " + " ｜ ".join(summary_parts)
    header = header[:295]
    combined = [header, *lines]
    if len(combined) > 16:
        combined = [*combined[:15], "完整清单已随本次审阅记录保存。"]
    return combined


def build_review_envelope(
    reply_text: str,
    *,
    plan_id: str,
    mode: str,
    material_lines: Sequence[str] = (),
    supply: Mapping[str, Any] | None = None,
    inventory: InventoryDigest | None = None,
    available_mod_blocks: Sequence[str] | Mapping[str, Any] = (),
) -> ChatActionEnvelope:
    """Create a validated ChatActionEnvelope for design/revision review, including shortage actions."""
    inv = inventory or inventory_digest_from_supply(supply)
    _, _, deferrable_short = split_stocked_and_shortages(supply, inv)
    approve_kind = ChatActionKind.APPROVE_REVISION if mode == "revise" else ChatActionKind.APPROVE_BUILD
    approve_label = "批准改图" if mode == "revise" else "批准开工"
    reject_label = "放弃改图" if mode == "revise" else "暂缓方案"
    buttons: list[ChatActionButton] = [
        ChatActionButton(approve_kind, approve_label, target_id=plan_id, style="primary"),
    ]
    if deferrable_short:
        buttons.append(
            ChatActionButton(
                ChatActionKind.SKIP_SHORTAGE_FURNISHING,
                "跳过缺料软装继续施工",
                target_id=plan_id,
                style="secondary",
                hover_text="先建已备齐的主体与屋顶，缺料软装后置",
            )
        )
        if inv is not None:
            primary_missing = deferrable_short[0][0]
            substitute = suggest_material_swap(primary_missing, inv.stocked_totals, available_mod_blocks)
            if substitute:
                buttons.append(
                    ChatActionButton(
                        ChatActionKind.APPROVE_MATERIAL_SWAP,
                        "批准局部换料",
                        target_id=plan_id,
                        payload={"from": primary_missing, "to": substitute},
                        style="secondary",
                        hover_text=f"将 {short_item_name(primary_missing)} 换为库存 {short_item_name(substitute)}",
                    )
                )
    buttons.append(ChatActionButton(ChatActionKind.REJECT_DRAFT, reject_label, target_id=plan_id, style="muted"))
    return ChatActionEnvelope(
        reply_text=reply_text[:600],
        buttons=tuple(buttons[:8]),
        material_lines=tuple(line[:300] for line in material_lines[:16]),
    )


def build_supply_envelope(
    reply_text: str,
    *,
    target_id: str | None,
    supply: Mapping[str, Any] | None = None,
    inventory: InventoryDigest | None = None,
    available_mod_blocks: Sequence[str] | Mapping[str, Any] = (),
    material_lines: Sequence[str] = (),
) -> ChatActionEnvelope | None:
    """Create a ChatActionEnvelope with skip-shortage & material-swap buttons when shortages exist."""
    inv = inventory or inventory_digest_from_supply(supply)
    _, structural_short, deferrable_short = split_stocked_and_shortages(supply, inv)
    if not deferrable_short and not structural_short:
        return None
    buttons: list[ChatActionButton] = []
    if deferrable_short:
        buttons.append(
            ChatActionButton(
                ChatActionKind.SKIP_SHORTAGE_FURNISHING,
                "跳过缺料软装继续施工",
                target_id=target_id,
                style="primary",
                hover_text="后置书架等紧缺软装，主材已够先封顶",
            )
        )
        if inv is not None and target_id is not None:
            primary_missing = deferrable_short[0][0]
            substitute = suggest_material_swap(primary_missing, inv.stocked_totals, available_mod_blocks)
            if substitute:
                buttons.append(
                    ChatActionButton(
                        ChatActionKind.APPROVE_MATERIAL_SWAP,
                        "批准局部换料",
                        target_id=target_id,
                        payload={"from": primary_missing, "to": substitute},
                        style="secondary",
                        hover_text=f"用库存充裕的 {short_item_name(substitute)} 替代 {short_item_name(primary_missing)}",
                    )
                )
    rescan_hover = (
        "把补齐的材料放进已授权供料区或施工选区箱子后重新盘点"
        if (inv is not None and (inv.scan_scope == "authorized_supply_and_site" or inv.includes_site_area))
        else "把补齐的材料放进附近 16 格内已加载箱子后重新盘点"
    )
    buttons.append(
        ChatActionButton(
            ChatActionKind.RESCAN_SUPPLY,
            "补料后重扫箱子",
            style="secondary",
            hover_text=rescan_hover,
        )
    )
    return ChatActionEnvelope(
        reply_text=reply_text[:600],
        buttons=tuple(buttons[:8]),
        material_lines=tuple(line[:300] for line in material_lines[:16]),
    )


def compose_progress_reply(job: Mapping[str, Any] | None, world_digest: WorldDigest | None = None,
                           diagnostic_text: str = "") -> str:
    """Partner-style spatially grounded progress reply, keeping legacy 'V{ver} ... 已完成 X/Y 步' substrings."""
    if not job:
        return "我手头还没有在建的工程。你可以指块地，跟我说说想盖什么。"
    phases = {
        "running": "施工中",
        "paused": "已暂停",
        "completed": "已完工",
        "cancelled": "已取消",
        "failed": "需要检查",
    }
    state_label = phases.get(str(job.get("state", "")), "准备中")
    ver = job.get("building_version", 1)
    processed = job.get("processed", 0)
    total = job.get("total", 0)
    placed = job.get("placed")
    progress: CursorProgress | None = world_digest.progress if world_digest is not None else None
    phase_note = ""
    if progress is not None and progress.current_phase is not None:
        phase_note = f"，当前在{PHASE_LABELS.get(progress.current_phase, progress.current_phase.value)}"
    placed_note = f"（已落位 {placed} 格）" if isinstance(placed, int) and placed > 0 else ""
    deferred = (
        progress.deferred_shortage_count
        if progress is not None and progress.deferred_shortage_count > 0
        else int(job.get("deferred_shortage_count", 0) or 0)
    )
    deferred_note = f"，另有 {deferred} 处缺料软装已暂缓后置" if deferred > 0 else ""
    text = f"V{ver} {state_label}{phase_note}，已完成 {processed}/{total} 步{placed_note}{deferred_note}。"
    if diagnostic_text:
        text += " " + diagnostic_text
    elif job.get("supply", {}).get("phase") == "processing":
        text += " 我在准备下一批方块，手头有合成和烧炼的活。"
    return text


_NON_FAILURE_EVENTS = frozenset({
    "construction", "approved", "revision_approved", "resumed", "resume_checkpoint",
    "player_hint", "materials_changed", "site_changed", "action_failed",
})


def normalize_blocker_category(task_or_offer: Mapping[str, Any] | None) -> str:
    """Map raw Forge stall/failure codes at a cursor to a canonical root-cause category."""
    if not isinstance(task_or_offer, Mapping):
        return "general_blocker"
    task = task_or_offer.get("task") if isinstance(task_or_offer.get("task"), Mapping) else task_or_offer
    failure = task.get("last_failure") if isinstance(task.get("last_failure"), Mapping) else {}
    operation = str(failure.get("operation") or "").strip().lower()
    raw_event = str(task_or_offer.get("event") or "").strip()
    event_reason = ""
    if raw_event.lower().startswith("failure:"):
        suffix = raw_event.split(":", 1)[1].strip()
        if suffix and not suffix.isdigit():
            event_reason = suffix
    elif raw_event and raw_event.lower() not in _NON_FAILURE_EVENTS:
        event_reason = raw_event

    reason_candidates = [
        str(task.get("reason") or "").strip(),
        str(task_or_offer.get("reason") or "").strip(),
        str(failure.get("reason") or "").strip(),
        str(failure.get("blocker_reason") or "").strip(),
        event_reason,
    ]
    joined = " ".join([operation, *(c.lower() for c in reason_candidates if c)])
    if any(tok in joined for tok in (
        "awaiting_materials", "out_of_material", "out_of_tool", "scaffold_material",
        "warehouse_unreachable", "workstation_unreachable", "workshop_inventory", "material_preparation_timeout",
    )):
        return "supply_shortage"
    if any(tok in joined for tok in (
        "scaffold_cleanup", "remove_scaffold", "scaffold_route", "scaffold_aim", "scaffold_descent",
    )):
        return "scaffold_blocker"
    if any(tok in joined for tok in (
        "protected_facility", "protected_area", "outside_effect", "outside_worksite",
        "outside_approved_area", "terrain_effect_outside_scope", "hazardous_terrain",
        "unsafe_interaction", "terrain_clearance_changed",
    )):
        return "site_protection"
    if any(tok in joined for tok in (
        "no_reachable_placement_stance", "no_reachable_break_stance", "placement_stalled",
        "navigation_timeout", "planning_blocked", "planning_group_no_stance", "planning_stance_changed",
        "survey_unreachable", "waiting_for_space",
    )):
        return "reach_or_stance"
    for candidate in reason_candidates:
        if candidate:
            return candidate[:48]
    return "general_blocker"


def compose_blocker_envelope(
    job_id: str | None,
    category: str,
    model_message: str = "",
    *,
    processed: int = 0,
    total: int = 0,
    has_deferrable_shortage: bool = False,
    placed: int | None = None,
    target_count: int | None = None,
    phase: BuildPhase | str | None = None,
    coord: Sequence[int] | None = None,
    missing_items: str = "",
) -> ChatActionEnvelope:
    """Coalesce a stuck-cursor stall into ONE calm site diagnosis + clickable action buttons (<=240 chars)."""
    cleaned = (model_message or "").strip()
    if isinstance(placed, int) and isinstance(target_count, int) and target_count > 0:
        progress_tag = f"（已落位 {placed}/{target_count} 格，工序 {processed}/{total}）" if total > 0 else f"（已落位 {placed}/{target_count} 格）"
    elif total > 0:
        progress_tag = f"（进度 {processed}/{total}）"
    else:
        progress_tag = ""
    phase_note = ""
    if phase is not None:
        try:
            parsed_phase = BuildPhase.parse(phase)
            phase_note = f"{PHASE_LABELS.get(parsed_phase, parsed_phase.value)}"
        except ValueError:
            phase_note = str(phase)
    coord_note = f" 坐标 {tuple(coord)}" if isinstance(coord, Sequence) and not isinstance(coord, (str, bytes)) and len(coord) == 3 else ""
    missing_note = f"（待补：{missing_items}）" if missing_items else ""
    prefix = f"{phase_note}" if phase_note else "现场"
    default_diagnoses = {
        "scaffold_blocker": f"{prefix}临时脚手架回收受阻{coord_note}{progress_tag}，已在安全位停稳；清理阻挡后点继续即可。",
        "reach_or_stance": f"{prefix}当前构件{coord_note}落位站脚点暂不可达{progress_tag}，已停在当前工序等你调整或继续。",
        "supply_shortage": f"{prefix}当前工序材料或工具暂未备齐{missing_note}{progress_tag}，补进供料箱或跳过非承重软装即可继续。",
        "site_protection": f"{prefix}目标位{coord_note}紧邻受保护设施或选区边界{progress_tag}，已停工避让，请确认方案后再继续。",
    }
    reply = cleaned if cleaned else default_diagnoses.get(
        category, f"{prefix}施工在当前节点{coord_note}暂停等待确认{progress_tag}，请选择下一步操作。"
    )
    reply = reply[:235]
    buttons: list[ChatActionButton] = []
    if has_deferrable_shortage or category == "supply_shortage":
        buttons.append(
            ChatActionButton(
                ChatActionKind.SKIP_SHORTAGE_FURNISHING,
                "跳过缺料软装继续",
                target_id=job_id,
                style="primary",
                hover_text="暂缓紧缺软装，继续推进主体工程",
            )
        )
        buttons.append(
            ChatActionButton(
                ChatActionKind.RESCAN_SUPPLY,
                "重扫供料箱",
                style="secondary",
                hover_text="重新盘点已授权供料区或附近 16 格箱子",
            )
        )
    buttons.append(
        ChatActionButton(
            ChatActionKind.RESUME_JOB,
            "继续施工",
            target_id=job_id,
            style="secondary" if buttons else "primary",
            hover_text="现场已处理妥当，恢复当前工程",
        )
    )
    buttons.append(
        ChatActionButton(
            ChatActionKind.CANCEL_JOB,
            "取消施工",
            target_id=job_id,
            style="danger",
            hover_text="终止本次施工任务并回收临时方块",
        )
    )
    return ChatActionEnvelope(reply_text=reply, buttons=tuple(buttons[:4]))
