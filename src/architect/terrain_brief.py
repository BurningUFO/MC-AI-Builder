"""Deterministic, mark-relative site estimates and building-local lint repairs."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from statistics import median
from typing import Any

from src.architect.spatial_linter import SpatialLinter
from src.buildability_audit import _build_synthetic_flat_terrain
from src.circulation import DIRECTIONS, is_passable_block, online_floor_edges
from src.core.building import Building, Position
from src.project_health import suggest_surgical_repairs


_HEADER = "[TERRAIN & LOGISTICS INTELLIGENCE BRIEF]"
_SIZES = ((7, 7), (9, 7), (7, 9), (11, 9), (9, 11))
_TREES = {"tree", "trees", "trunk", "canopy", "log", "logs", "leaves"}
_PLANTS = {"plant", "plants", "low_plant", "vegetation"}
_MASONRY = "primary_wall_masonry"
_TIMBER = "primary_timber_planks_logs"
_ROOF = "roof_and_stairs_slabs"
_OPENINGS = "fenestration_and_doors"
_FURNISHING = "lighting_and_furnishing"
_STRUCTURAL = (_MASONRY, _TIMBER, _ROOF)
_ROLES = (*_STRUCTURAL, _OPENINGS, _FURNISHING)
_ROLE_LABELS = dict(zip(_ROLES, ("wall", "timber", "roof/steps", "openings", "furnishing")))
_FOCUS_CODES = ("entry_step_gap", "stair_headroom", "door_obstruction", "floating_gravity_block")


def _rows(value: Any) -> Sequence[Any]:
    return value if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else ()


def _int(value: Any) -> bool:
    return type(value) is int


def _resource(item: str) -> str:
    return item if ":" in item else "minecraft:" + item


def _grade(heights: Mapping[tuple[int, int], int]) -> dict[str, Any]:
    values = heights.values()
    x_deltas, z_deltas = [], []
    for (x, z), y in heights.items():
        if (x + 1, z) in heights:
            x_deltas.append(heights[x + 1, z] - y)
        if (x, z + 1) in heights:
            z_deltas.append(heights[x, z + 1] - y)
    dx = sum(x_deltas) / max(1, len(x_deltas))
    dz = sum(z_deltas) / max(1, len(z_deltas))
    relief = max(values) - min(values) if heights else None
    grade = max(abs(dx), abs(dz))
    if relief in (0, None):
        aspect = "flat" if relief == 0 else "unknown"
    elif grade < 0.05:
        aspect = "irregular"
    else:
        direction = ("west" if dx > 0 else "east") if abs(dx) > abs(dz) else ("north" if dz > 0 else "south")
        aspect = f"{'steep' if grade >= 0.5 else 'gentle'}_{direction}_downslope"
    return {
        "min_y": min(values, default=None), "max_y": max(values, default=None),
        "median_y": median(values) if heights else None, "relief": relief,
        "slope_vector": (round(dx, 4), round(dz, 4)), "slope_aspect": aspect,
    }


def _material_role(name: str) -> tuple[str, str] | None:
    # Match block shapes first so, for example, stone brick stairs cannot fund walls.
    if "glass" in name or name.endswith(("_door", "_trapdoor", "_fence", "_fence_gate", "_bars")):
        role = _OPENINGS
    elif name.endswith(("_stairs", "_slab", "_tile", "_tiles")) or "shingles" in name:
        role = _ROOF
    elif name.endswith(("_planks", "_log", "_wood", "_stem", "_hyphae")) or name in {"bamboo_block", "stripped_bamboo_block"}:
        role = _TIMBER
    elif any(part in name for part in ("lantern", "torch", "bookshelf", "candle", "glowstone", "carpet",
                                        "_bed", "_table", "_chair", "_pot", "_banner", "_sign", "_bench")) or name in {
        "barrel", "chest", "crafting_table", "furnace", "flower_pot", "shroomlight", "sea_lantern",
    }:
        role = _FURNISHING
    elif not name.endswith(("_wall", "_button", "_pressure_plate")) and (
        name in {"stone", "smooth_stone", "cobblestone", "mossy_cobblestone", "bricks", "mud_bricks", "calcite", "tuff"}
        or any(part in name for part in ("andesite", "diorite", "granite", "deepslate", "stone_brick", "sandstone",
                                          "terracotta", "blackstone", "quartz", "_concrete", "prismarine"))
        and not name.endswith(("_powder", "_ore"))
    ):
        role = _MASONRY
    else:
        return None
    family = name.removeprefix("stripped_")
    for suffix in ("_fence_gate", "_trapdoor", "_planks", "_stairs", "_slab", "_tiles", "_tile", "_shingles",
                   "_shingle", "_log", "_wood", "_stem", "_hyphae", "_door", "_fence"):
        if family.endswith(suffix):
            family = family.removesuffix(suffix)
            break
    family = {"stone_brick": "stone_bricks", "brick": "bricks", "mud_brick": "mud_bricks"}.get(family, family)
    return role, family


def _tier(count: int) -> str:
    return "abundant" if count >= 128 else "moderate" if count >= 32 else "scarce"


def _material_budget(items: Mapping[str, int], palette: Sequence[str] | None) -> dict[str, Any]:
    allowed = {_resource(item) for item in palette if isinstance(item, str)} if palette is not None else None
    counts: Counter[str] = Counter()
    for item, count in items.items():
        if isinstance(item, str) and _int(count) and count > 0:
            item = _resource(item)
            if allowed is None or item in allowed:
                counts[item] += count
    roles: dict[str, list[dict[str, Any]]] = {role: [] for role in _ROLES}
    families: dict[str, Counter[str]] = {role: Counter() for role in _ROLES}
    for item, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
        namespace, name = item.split(":", 1)
        match = _material_role(name)
        if match:
            role, family = match
            family_id = f"{namespace}:{family}"
            roles[role].append({"item_id": item, "count": count, "tier": _tier(count), "family": family_id})
            families[role][family_id] += count
    primary, scarce = [], []
    for role in _STRUCTURAL:
        primary.extend(row["item_id"] for row in roles[role] if row["tier"] == "abundant")
        scarce.extend(row for row in roles[role] if row["tier"] == "scarce")
    return {
        "roles": roles,
        "families": {role: [{"family": family, "count": count, "tier": _tier(count)}
                            for family, count in sorted(totals.items(), key=lambda pair: (-pair[1], pair[0]))]
                     for role, totals in families.items()},
        "primary_candidates": primary,
        "feasible_total_blocks": sum(row["count"] for role in _STRUCTURAL for row in roles[role]),
        "warnings": [f"{row['item_id']} x{row['count']}: detail only, never use for main walls or roof."
                     for row in scarce],
    }


def compute_terrain_intelligence_brief(
    terrain: Mapping[str, Any] | None, *, warehouse_items: Mapping[str, int] | None = None,
    palette: Sequence[str] | None = None, requested_footprint: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Rank surveyed pads and exterior approaches using solid-block Y relative to the mark.

    Equal-height natural floor can remain in place. Cut counts are block volumes above
    that floor, and fill piers count columns needing support up to the deck. The
    approach checks the surveyed run; the draft still has to provide the interior
    landing, protect its clearances, and connect the run to the wider site.
    """
    terrain = terrain or {}
    origin = _rows(terrain.get("min"))
    x0 = origin[0] if origin and _int(origin[0]) else 0
    z0 = origin[-1] if len(origin) >= 2 and _int(origin[-1]) else 0
    grid = _rows(terrain.get("surface_y"))
    heights = {(x0 + i, z0 + j): y for j, row in enumerate(grid)
               for i, y in enumerate(_rows(row)) if _int(y)}
    brief = {**_grade(heights), "safe_footprints": [], "recommended_entries": []}
    if warehouse_items is not None:
        brief["material_budget"] = _material_budget(warehouse_items, palette)
    if not heights:
        return brief
    footprints, entries = _find_placements(terrain, heights, x0, z0, requested_footprint)
    brief["safe_footprints"], brief["recommended_entries"] = footprints, entries
    return brief


def _find_placements(terrain, heights, x0, z0, requested):
    permissions = terrain.get("permissions") or {}
    if not isinstance(permissions, Mapping):
        permissions = {"mode": permissions} if isinstance(permissions, str) else {}
    mode = permissions.get("mode", terrain.get("worksite_mode", "manual"))
    can_cut = permissions.get("allow_excavation", mode in ("terrain", "trees")) is True
    can_clear_plants = permissions.get("allow_vegetation_clearance", permissions.get(
        "allow_clear_vegetation", mode in ("auto", "terrain", "trees"))) is True
    can_clear_trees = permissions.get("allow_tree_clearance", permissions.get("allow_clear_trees", mode == "trees")) is True
    limits = terrain.get("limits")
    limits = limits if isinstance(limits, Mapping) else {}

    def cap(*keys: str, default: int | float = float("inf")) -> int | float:
        return min((max(0, limits[key]) for key in keys if _int(limits.get(key))), default=default)

    soil_limit = cap("max_cut_cells", "max_soil_excavation", "max_soil_blocks") if can_cut else 0
    plant_limit = cap("max_vegetation_clearance", "max_vegetation_blocks", "max_vegetation_cells") if can_clear_plants else 0
    tree_limit = cap("max_tree_clearance", "max_tree_blocks", "max_tree_cells") if can_clear_trees else 0
    clearing_limit = cap("max_excavation", "max_excavation_cells", "max_excavation_blocks")
    cut_depth_limit = cap("max_excavation_depth")
    pier_limit = cap("max_pier_height")
    hard: set[tuple[int, int]] = set()
    plants: dict[tuple[int, int], set[int]] = defaultdict(set)
    trees: dict[tuple[int, int], set[int]] = defaultdict(set)
    for feature_rows, is_plant in ((terrain.get("features"), False), (terrain.get("plants"), True),
                                   (terrain.get("low_plants"), True)):
        for row in _rows(feature_rows):
            if len(_rows(row)) < 4 or not all(map(_int, row[:4])):
                continue
            x, z, lo, hi = row[:4]
            pos = (x, z)
            if pos not in heights:
                continue
            kind = "vegetation" if is_plant else str(row[4]).lower() if len(row) >= 5 else "unknown"
            if kind in _PLANTS and plant_limit > 0:
                plants[pos].update(range(lo, hi + 1))
            elif kind in _TREES and tree_limit > 0:
                trees[pos].update(range(lo, hi + 1))
            else:
                hard.add(pos)

    # Forge encodes standability as strings of +, -, ?. Accept numeric headroom too.
    clearance = terrain.get("headroom", terrain.get("standable"))
    standable = {}
    headroom = {}
    for j, row in enumerate(_rows(clearance)):
        for i, value in enumerate(row if isinstance(row, str) else _rows(row)):
            pos = (x0 + i, z0 + j)
            standable[pos] = value is True or value == "+" or (_int(value) and value >= 2)
            if _int(value):
                headroom[pos] = value
    approach_ground = {pos: y for pos, y in heights.items()
                       if pos not in hard and pos not in trees and pos not in plants and standable.get(pos, True)}
    bounds = _rows(terrain.get("max"))
    max_y = bounds[1] if len(bounds) == 3 and _int(bounds[1]) else None
    approach_cache = {}

    def approaches(x, z, dx, dz, floor):
        key = x, z, dx, dz, floor
        if key not in approach_cache:
            approach_cache[key] = _approach(approach_ground, headroom, x, z, dx, dz, floor, max_y)
        return approach_cache[key]

    sizes = (tuple(requested),) if len(_rows(requested)) == 2 and all(_int(n) and n > 0 for n in requested) else _SIZES
    candidates = []
    min_x = min(x for x, _ in heights)
    max_x = max(x for x, _ in heights)
    min_z = min(z for _, z in heights)
    max_z = max(z for _, z in heights)
    for width, depth in sizes:
        for x in range(min_x, max_x - width + 2):
            for z in range(min_z, max_z - depth + 2):
                columns = [(x + i, z + j) for i in range(width) for j in range(depth)]
                if any(pos not in heights or pos in hard for pos in columns):
                    continue
                levels = Counter(heights[pos] for pos in columns)
                plant_count = sum(len(plants.get(pos, ())) for pos in columns)
                tree_count = sum(len(trees.get(pos, ())) for pos in columns)
                if plant_count > plant_limit or tree_count > tree_limit:
                    continue
                near = abs(2 * x + width - 1) + abs(2 * z + depth - 1)
                lowest, highest = min(levels), max(levels)
                first_floor = highest if soil_limit == 0 else lowest + int(max(0, highest - lowest - cut_depth_limit))
                last_floor = lowest + int(min(highest - lowest, pier_limit))
                if max_y is not None:
                    last_floor = min(last_floor, max_y - 2)
                best = None
                for floor in range(first_floor, last_floor + 1):
                    soil = sum((y - floor) * count for y, count in levels.items() if y > floor)
                    cut = soil + plant_count + tree_count
                    if soil > soil_limit or cut > clearing_limit:
                        continue
                    fill = sum(count for y, count in levels.items() if y < floor)
                    fill_blocks = sum(max(0, floor - y - 1) * count for y, count in levels.items())
                    pier_height = floor - lowest
                    cost = 3 * cut + fill + 2 * fill_blocks + 3 * pier_height
                    side_entries = _perimeter_entries(x, z, width, depth, floor, approaches)
                    # Single-level straight approaches outrank steps and unverified exits.
                    entry_cost = (0, 5, 12)[side_entries[0]["step_delta"]] if side_entries else 75
                    score = width * depth - near - cost - entry_cost
                    order = (-score, entry_cost, cut, fill_blocks, near, x, z, width, depth, floor)
                    if best is None or order < best[0]:
                        pad = {"origin_xz": (x, z), "width": width, "depth": depth, "recommended_floor_y": floor,
                               "estimated_cut_cells": cut, "estimated_soil_cut_cells": soil,
                               "estimated_vegetation_cut_cells": plant_count + tree_count,
                               "estimated_fill_piers": fill, "estimated_fill_blocks": fill_blocks,
                               "max_pier_height": pier_height, "score": score}
                        best = order, pad, side_entries
                if best is not None:
                    candidates.append(best)
    top = sorted(candidates, key=lambda candidate: candidate[0])[:3]
    return [pad for _, pad, _ in top], [dict(entry, footprint_index=index)
                                       for index, (_, _, entries) in enumerate(top) for entry in entries]


def _approach(ground, headroom, x, z, dx, dz, floor, max_y):
    first, second, third = ((x + i * dx, z + i * dz) for i in (1, 2, 3))
    near, landing = ground.get(first), ground.get(second)
    if near is None or landing is None:
        return None
    delta = floor - near
    if delta not in (0, 1, 2) or landing != floor - (delta > 0):
        return None
    if first in headroom and headroom[first] < delta + 2:
        return None
    if max_y is not None and floor + 2 > max_y:
        return None
    clear_run = (first, second, third) if ground.get(third) == landing else (first, second)
    entry = {"world_rel_x": x, "floor_y": floor, "world_rel_z": z, "threshold": (x, floor, z),
             "exterior_landing_xz": first if delta == 0 else second, "exterior_ground_y": near,
             "landing_ground_y": landing, "step_delta": delta, "clear_run_xz": clear_run}
    if delta:
        entry["exterior_step"] = (first[0], floor, first[1])
        entry["step_facing"] = next(name for name, direction in DIRECTIONS.items() if direction == (-dx, -dz))
    if delta == 2:
        entry["exterior_foundation_step"] = (first[0], floor - 1, first[1])
    return entry


def _perimeter_entries(x, z, width, depth, floor, approaches):
    choices = []
    for name, (dx, dz) in DIRECTIONS.items():
        if dx:
            edge = [(x + (width - 1 if dx > 0 else 0), z + i) for i in range(1, depth - 1)]
        else:
            edge = [(x + i, z + (depth - 1 if dz > 0 else 0)) for i in range(1, width - 1)]
        options = []
        for ex, ez in edge:
            entry = approaches(ex, ez, dx, dz, floor)
            if entry is not None:
                center_distance = abs(2 * (ex - x) - width + 1) + abs(2 * (ez - z) - depth + 1)
                rank = entry["step_delta"], -len(entry["clear_run_xz"]), center_distance, ex, ez
                options.append((rank, dict(entry, outward_dir=name)))
        if options:
            choices.append(min(options, key=lambda pair: pair[0]))
    return [entry for _, entry in sorted(choices, key=lambda pair: pair[0])]


def _coords(pos: Sequence[int]) -> str:
    return "(" + ",".join(map(str, pos)) + ")"


def format_terrain_brief_for_prompt(brief: Mapping[str, Any], *, max_chars: int = 1500) -> str:
    """Keep whole coordinate instructions and spend the remaining room on alternatives."""
    if max_chars < len(_HEADER):
        return _HEADER[:max(0, max_chars)]
    lines = [_HEADER]
    used = len(_HEADER)

    def add(line: str) -> bool:
        nonlocal used
        if used + 1 + len(line) <= max_chars:
            lines.append(line)
            used += 1 + len(line)
            return True
        return False

    pads = brief.get("safe_footprints", ())
    entries = brief.get("recommended_entries", ())
    entries_by_pad = defaultdict(list)
    for entry in entries:
        entries_by_pad[entry["footprint_index"]].append(entry)

    def add_pad(index: int, pad: Mapping[str, Any]) -> bool:
        return add(f"Pad {index + 1} XZ={_coords(pad['origin_xz'])} {pad['width']}x{pad['depth']} "
                   f"floorY={pad['recommended_floor_y']} cut={pad['estimated_cut_cells']} "
                   f"piers={pad['estimated_fill_piers']} maxH={pad['max_pier_height']}")

    def add_entry(index: int, entry: Mapping[str, Any]) -> None:
        line = (f"Pad {index + 1} {entry['outward_dir']} entry {_coords(entry['threshold'])}; "
                f"landing {_coords(entry['exterior_landing_xz'])} groundY={entry['landing_ground_y']}")
        if step := entry.get("exterior_step"):
            line += f"; bottom stair {_coords(step)} facing={entry['step_facing']}"
        if foundation := entry.get("exterior_foundation_step"):
            line += f"; solid support {_coords(foundation)}"
        add(line)

    add("Mark-relative XYZ; floor/threshold Y is the solid block; door lower half at Y+1.")
    best_pad_shown = False
    if pads:
        best_pad_shown = add_pad(0, pads[0])
        if best_pad_shown and entries_by_pad[0]:
            add_entry(0, entries_by_pad[0][0])
    else:
        add("No verified pad for surveyed cells and footprint sizes.")
    relief = brief.get("relief")
    if relief is not None:
        add(f"Surface Y={brief['min_y']}..{brief['max_y']} median={brief['median_y']}; "
            f"relief={relief}; {brief['slope_aspect']} grade={_coords(brief['slope_vector'])}.")
    if budget := brief.get("material_budget"):
        add(f"Stocked shell/roof/step blocks={budget['feasible_total_blocks']}. "
            "Use 128+ stock for primary work, 32–127 for trim, 1–31 for detail only.")
        for role, rows in budget["roles"].items():
            stocked = [row for row in rows if row["tier"] != "scarce" or role not in _STRUCTURAL]
            if stocked:
                items = ", ".join(f"{row['item_id']} x{row['count']}" for row in stocked[:2])
                add(f"Stock {_ROLE_LABELS[role]}: {items}.")
        for warning in budget["warnings"][:3]:
            add(warning)
    if entries:
        add("Keep the inside landing and outward approach 2 blocks clear. Retain natural floor at matching Y.")
    elif pads:
        add("No clear two-cell exterior approach found; design and validate a landing explicitly.")
    for index, pad in enumerate(pads[1:], 1):
        if add_pad(index, pad) and entries_by_pad[index]:
            add_entry(index, entries_by_pad[index][0])
    if best_pad_shown:
        for entry in entries_by_pad[0][1:]:
            add_entry(0, entry)
    return "\n".join(lines)


def _field(record: Any, field: str, default: Any = None) -> Any:
    return record.get(field, default) if isinstance(record, Mapping) else getattr(record, field, default)


def _repair_code(code: str) -> str:
    return "door_obstruction" if code == "obstructed_doorway" else code


def _format_suggestion(suggestion) -> str:
    target = _coords(suggestion.target_pos)
    if suggestion.proposed_block_id is None:
        return f"clear block at {target}"
    props = ",".join(f"{key}={value}" for key, value in sorted(suggestion.proposed_properties.items()))
    block = suggestion.proposed_block_id + (f"[{props}]" if props else "")
    description = "solid support " if suggestion.action == "support_gravity_block" else ""
    return f"place {description}{block} at {target}"


def _entry_repair(building: Building, details: Mapping[str, Any], suggestions) -> str | None:
    start, end = _rows(details.get("from")), _rows(details.get("to"))
    if len(start) != 3 or len(end) != 3:
        return None
    low, high = sorted((start, end), key=lambda pos: pos[1])
    dx, dz = high[0] - low[0], high[2] - low[2]
    facing = next((name for name, delta in DIRECTIONS.items() if delta == (dx, dz)), None)
    if facing is None:
        return None
    lx, ly, lz = low
    hx, hy, hz = high
    if hy == ly:
        return f"match walkable surface heights at {_coords(low)} and {_coords(high)} within 0.5 block"
    step = (lx, hy, lz)
    step_column = [(lx, hy + dy, lz) for dy in range(3)]
    lower = building.blocks.get(tuple(low))
    lower_edges = online_floor_edges(lower.state, ly) if lower else None
    full_lower_edge = lower is None or (lower_edges is not None and lower_edges[dx, dz][1] == 2 * ly + 2)
    if (hy - ly == 1 and full_lower_edge
            and all(pos not in building.blocks or is_passable_block(building.blocks[pos].state.block_id)
                    for pos in step_column)):
        return (f"place bottom stair at {_coords(step)} facing={facing} with 2 clear blocks above; "
                f"connect low edge to landing Y={ly} and high edge to {_coords(high)}")
    # The health advisor assumes flat ground at the lowest blueprint Y minus one.
    if (suggestions and building.bounds()[0][1] - 1 == ly
            and any(s.target_pos == step and s.proposed_properties.get("facing") == facing for s in suggestions)):
        return "; ".join(map(_format_suggestion, reversed(suggestions)))
    first_support = (lx, hy - 1, lz)
    return (f"reserve {_coords(step)} for highest stair (half=bottom, facing={facing}); ground its support "
            f"at {_coords(first_support)} and extend a clear approach down to {_coords(low)}, "
            f"or lower the connected threshold at ({hx},{hy},{hz}) toward Y={ly}")


def format_actionable_lint_repairs(building: Building, lint_report: Any | None = None, *, max_items: int = 8) -> str:
    """Describe repairs in building-local coordinates without mutating the blueprint."""
    if max_items <= 0:
        return ""
    if lint_report is None:
        if not building.blocks:
            return ""
        low, high = building.bounds()
        ground_y = low[1] - 1
        lint_report = SpatialLinter.lint(building, terrain=_build_synthetic_flat_terrain(low, high, ground_y), ground_y=ground_y)
    defects = list(_field(lint_report, "defects", _field(lint_report, "top_actionable_defects", ())))
    suggestions = defaultdict(list)
    for item in suggest_surgical_repairs(building):
        suggestions[_repair_code(item.defect_code), item.position].append(item)

    # Prefer one actionable example of each primary defect before repeating any code.
    def priority(defect):
        code = _repair_code(_field(defect, "code", ""))
        details = _field(defect, "details") or {}
        return (_field(defect, "severity", "error") != "error",
                _FOCUS_CODES.index(code) if code in _FOCUS_CODES else len(_FOCUS_CODES),
                tuple(_field(defect, "position", ())), tuple(details.get("blocker_position", ())), code)

    lines, repeated, seen_codes, seen_lines = [], [], set(), set()
    for defect in sorted(defects, key=priority):
        pos = tuple(_field(defect, "position", ()))
        if len(pos) != 3:
            continue
        raw_code = _field(defect, "code", "spatial_defect")
        code = _repair_code(raw_code)
        details = _field(defect, "details") or {}
        repairs = suggestions.get((code, pos), ())
        instruction = None
        if code == "entry_step_gap":
            instruction = _entry_repair(building, details, repairs)
        elif code in ("door_obstruction", "stair_headroom") and (target := details.get("blocker_position")):
            if details.get("blocker") == "terrain":
                instruction = f"shift the passage or use permitted excavation at {_coords(target)} and re-lint"
            elif repairs and any(tuple(target) == repair.target_pos for repair in repairs):
                instruction = "; ".join(map(_format_suggestion, repairs))
            else:
                instruction = f"clear the passage at {_coords(target)}; reroute it if the block must stay"
            instruction += "; keep 2 blocks of clearance"
        elif code == "floating_gravity_block" and not repairs:
            target = details.get("unsupported_below", (pos[0], pos[1] - 1, pos[2]))
            instruction = f"add solid support at {_coords(target)} or replace the block at {_coords(pos)} with non-gravity masonry"
        if instruction is None:
            instruction = "; ".join(map(_format_suggestion, reversed(repairs))) or _field(defect, "hint") or "recheck passage and support here"
        label = code if code == raw_code else f"{code} ({raw_code})"
        line = f"- {label} at {_coords(pos)}: {instruction}"
        if line in seen_lines:
            continue
        destination = lines if code not in seen_codes else repeated
        destination.append(line)
        seen_codes.add(code)
        seen_lines.add(line)
    return "\n".join(["[SPATIAL LINT REPAIRS | BUILDING-LOCAL XYZ]", *(lines + repeated)[:max_items]]) if lines else ""
