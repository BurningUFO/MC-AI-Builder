"""Workspace Project Library Health Scanner & Non-Destructive Surgical Repair Advisor."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
import copy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterable

from src.architect.spatial_linter import SpatialDefect, SpatialLintReport, SpatialLinter
from src.buildability_audit import (
    BuildabilityReport,
    _build_synthetic_flat_terrain,
    _roof_modules_from_positions,
    audit_building,
)
from src.circulation import (
    AIR,
    DIRECTIONS,
    NON_FLOORS,
    is_gravity_block,
    is_passable_block,
    online_floor_edges,
)
from src.construction.plan import infer_step_contracts
from src.core.building import Block, Building, Position, resource_id
from src.core.contracts import BuildPhase
from src.exporters import read_sponge_schem, write_sponge_schem


VALID_REPAIR_ACTIONS: frozenset[str] = frozenset({
    "remove_obstruction",
    "add_threshold_step",
    "support_gravity_block",
    "trim_stair_ceiling",
    "detach_managed_container_prop",
})

_MANAGED_CONTAINER_EXACT_PATHS: frozenset[str] = frozenset({
    "barrel",
    "chest",
    "trapped_chest",
    "ender_chest",
    "shulker_box",
    "furnace",
    "blast_furnace",
    "smoker",
    "hopper",
    "dispenser",
    "dropper",
    "crafting_table",
    "anvil",
    "chipped_anvil",
    "damaged_anvil",
    "enchanting_table",
    "brewing_stand",
    "lectern",
    "bell",
    "jukebox",
    "chiseled_bookshelf",
    "decorated_pot",
    "stonecutter",
    "grindstone",
    "loom",
    "cartography_table",
    "smithing_table",
    "composter",
    "beacon",
    "bed",
})
_MANAGED_CONTAINER_SUFFIXES: tuple[str, ...] = (
    "_chest",
    "_barrel",
    "_shulker_box",
    "_bed",
    "_fancy_bed",
)
_DETACHABLE_CONTAINER_PROP_EXACT_PATHS: frozenset[str] = frozenset({
    "lantern",
    "soul_lantern",
    "torch",
    "soul_torch",
    "candle",
    "flower_pot",
    "carpet",
})

_CARDINAL_DIRS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIR_BY_DELTA: dict[tuple[int, int], str] = {
    (1, 0): "east",
    (-1, 0): "west",
    (0, 1): "south",
    (0, -1): "north",
}
_MAX_ORPHAN_TRIM_CELLS = 4

_EXACT_STAIR_BY_BLOCK: dict[str, str] = {
    "minecraft:stone": "minecraft:stone_stairs",
    "minecraft:cobblestone": "minecraft:cobblestone_stairs",
    "minecraft:mossy_cobblestone": "minecraft:mossy_cobblestone_stairs",
    "minecraft:stone_bricks": "minecraft:stone_brick_stairs",
    "minecraft:mossy_stone_bricks": "minecraft:mossy_stone_brick_stairs",
    "minecraft:cracked_stone_bricks": "minecraft:stone_brick_stairs",
    "minecraft:chiseled_stone_bricks": "minecraft:stone_brick_stairs",
    "minecraft:bricks": "minecraft:brick_stairs",
    "minecraft:mud_bricks": "minecraft:mud_brick_stairs",
    "minecraft:sandstone": "minecraft:sandstone_stairs",
    "minecraft:chiseled_sandstone": "minecraft:sandstone_stairs",
    "minecraft:cut_sandstone": "minecraft:sandstone_stairs",
    "minecraft:smooth_sandstone": "minecraft:smooth_sandstone_stairs",
    "minecraft:red_sandstone": "minecraft:red_sandstone_stairs",
    "minecraft:smooth_red_sandstone": "minecraft:smooth_red_sandstone_stairs",
    "minecraft:andesite": "minecraft:andesite_stairs",
    "minecraft:polished_andesite": "minecraft:polished_andesite_stairs",
    "minecraft:diorite": "minecraft:diorite_stairs",
    "minecraft:polished_diorite": "minecraft:polished_diorite_stairs",
    "minecraft:granite": "minecraft:granite_stairs",
    "minecraft:polished_granite": "minecraft:polished_granite_stairs",
    "minecraft:cobbled_deepslate": "minecraft:cobbled_deepslate_stairs",
    "minecraft:polished_deepslate": "minecraft:polished_deepslate_stairs",
    "minecraft:deepslate_bricks": "minecraft:deepslate_brick_stairs",
    "minecraft:deepslate_tiles": "minecraft:deepslate_tile_stairs",
    "minecraft:blackstone": "minecraft:blackstone_stairs",
    "minecraft:polished_blackstone": "minecraft:polished_blackstone_stairs",
    "minecraft:polished_blackstone_bricks": "minecraft:polished_blackstone_brick_stairs",
    "minecraft:quartz_block": "minecraft:quartz_stairs",
    "minecraft:smooth_quartz": "minecraft:smooth_quartz_stairs",
    "minecraft:purpur_block": "minecraft:purpur_stairs",
    "minecraft:prismarine": "minecraft:prismarine_stairs",
    "minecraft:prismarine_bricks": "minecraft:prismarine_brick_stairs",
    "minecraft:dark_prismarine": "minecraft:dark_prismarine_stairs",
    "minecraft:nether_bricks": "minecraft:nether_brick_stairs",
    "minecraft:red_nether_bricks": "minecraft:red_nether_brick_stairs",
    "minecraft:end_stone_bricks": "minecraft:end_stone_brick_stairs",
}

_VANILLA_WOODS: frozenset[str] = frozenset({
    "oak",
    "spruce",
    "birch",
    "jungle",
    "acacia",
    "dark_oak",
    "mangrove",
    "cherry",
    "bamboo",
    "crimson",
    "warped",
})


def _normalize_pos(pos: Iterable[int]) -> Position:
    coords = tuple(int(v) for v in pos)
    if len(coords) != 3:
        raise ValueError(f"Expected 3D integer coordinate, got {pos!r}")
    return (coords[0], coords[1], coords[2])


def _clone_building(building: Building) -> Building:
    """Deep-copy a Building so surgical edits never mutate the caller's instance."""
    cloned_blocks = {
        pos: Block(
            blk.state,
            copy.deepcopy(blk.block_entity) if blk.block_entity is not None else None,
        )
        for pos, blk in building.blocks.items()
    }
    return Building(
        building.name,
        blocks=cloned_blocks,
        minecraft_version=building.minecraft_version,
        data_version=building.data_version,
    )


def _is_shingle_or_tile(block_id: str) -> bool:
    return "_shingles" in block_id or block_id.endswith(("_tile", "_tile_stairs", "_tile_slab"))


def _is_managed_container_support(block_id: str) -> bool:
    path = block_id.split(":", 1)[-1].lower()
    return path in _MANAGED_CONTAINER_EXACT_PATHS or path.endswith(_MANAGED_CONTAINER_SUFFIXES)


def _is_detachable_container_prop(block_id: str) -> bool:
    path = block_id.split(":", 1)[-1].lower()
    return (
        path in _DETACHABLE_CONTAINER_PROP_EXACT_PATHS
        or path.startswith("potted_")
        or path.endswith(("_lantern", "_candle", "_carpet"))
    )


def _compute_roof_positions(building: Building) -> set[Position]:
    """Identify exterior roof cells via Plan Contract v2 phase inference plus shingle/tile tags."""
    if not building.blocks:
        return set()
    contracts = infer_step_contracts(building)
    roof: set[Position] = {
        pos for pos, contract in contracts.items() if contract.phase == BuildPhase.ROOF
    }
    for pos, blk in building.blocks.items():
        if _is_shingle_or_tile(blk.state.block_id):
            roof.add(pos)
    return roof


def _is_solid_support_block(block_id: str) -> bool:
    if block_id in AIR or is_passable_block(block_id) or block_id in NON_FLOORS:
        return False
    if block_id.endswith("_door"):
        return False
    return True


def _edge_compatible(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] - b[1] <= 1 and b[0] - a[1] <= 1


def _find_ungrounded_non_gravity_positions(
    blocks: dict[Position, Block],
    ground_y: int,
) -> set[Position]:
    """Replicate SpatialLinter's column-run structural grounding check on a candidate block dict."""
    if not blocks:
        return set()

    col_ys: dict[tuple[int, int], list[int]] = defaultdict(list)
    for (x, y, z), blk in blocks.items():
        if blk.state.block_id in AIR:
            continue
        col_ys[(x, z)].append(y)

    runs_by_col: dict[tuple[int, int], list[tuple[int, int]]] = {}
    grounded_runs: list[tuple[tuple[int, int], int, int]] = []

    for xz, ys in col_ys.items():
        ys.sort()
        col_runs: list[tuple[int, int]] = []
        r0 = r1 = ys[0]
        for y in ys[1:]:
            if y == r1 + 1:
                r1 = y
            else:
                col_runs.append((r0, r1))
                r0 = r1 = y
        col_runs.append((r0, r1))
        runs_by_col[xz] = col_runs
        for lo, hi in col_runs:
            if lo <= ground_y + 1:
                grounded_runs.append((xz, lo, hi))

    connected: set[tuple[tuple[int, int], int, int]] = set(grounded_runs)
    queue: deque[tuple[tuple[int, int], int, int]] = deque(grounded_runs)
    while queue:
        (cx, cz), r0, r1 = queue.popleft()
        for dx, dz in _CARDINAL_DIRS:
            nxz = (cx + dx, cz + dz)
            nb_runs = runs_by_col.get(nxz)
            if not nb_runs:
                continue
            for nr0, nr1 in nb_runs:
                if nr0 <= r1 and r0 <= nr1:
                    node = (nxz, nr0, nr1)
                    if node not in connected:
                        connected.add(node)
                        queue.append(node)

    floating: set[Position] = set()
    for (cx, cz), col_runs in runs_by_col.items():
        for r0, r1 in col_runs:
            if ((cx, cz), r0, r1) not in connected:
                for fy in range(r0, r1 + 1):
                    pos = (cx, fy, cz)
                    blk = blocks.get(pos)
                    if blk is not None and not is_gravity_block(blk.state.block_id):
                        floating.add(pos)
    return floating


def _matching_stair_and_support(
    reference_block_id: str | None,
    building: Building,
    ground_y: int,
) -> tuple[str, str]:
    """Select an architecturally consistent (stair_block_id, solid_support_block_id) pair."""
    present_ids = {blk.state.block_id for blk in building.blocks.values()}

    if reference_block_id:
        if reference_block_id in _EXACT_STAIR_BY_BLOCK:
            return _EXACT_STAIR_BY_BLOCK[reference_block_id], reference_block_id
        if reference_block_id.endswith("_stairs") and not _is_shingle_or_tile(reference_block_id):
            base = reference_block_id[: -len("_stairs")]
            if f"{base}_bricks" in present_ids:
                return reference_block_id, f"{base}_bricks"
            if f"{base}_planks" in present_ids:
                return reference_block_id, f"{base}_planks"
            return reference_block_id, "minecraft:stone_bricks"
        if reference_block_id.endswith("_slab") and not _is_shingle_or_tile(reference_block_id):
            stem = reference_block_id[: -len("_slab")]
            cand_stair = f"{stem}_stairs"
            if stem.startswith("minecraft:"):
                wood_or_mat = stem.split(":", 1)[1]
                if wood_or_mat in _VANILLA_WOODS:
                    return cand_stair, f"minecraft:{wood_or_mat}_planks"
                for full_id, st_id in _EXACT_STAIR_BY_BLOCK.items():
                    if st_id == cand_stair:
                        return cand_stair, full_id
            if cand_stair in present_ids:
                return cand_stair, "minecraft:stone_bricks"
        ns, _, path = reference_block_id.partition(":")
        if path.endswith("_planks"):
            wood = path[: -len("_planks")]
            if ns == "minecraft" and wood in _VANILLA_WOODS:
                return f"minecraft:{wood}_stairs", reference_block_id
            mod_stair = f"{ns}:{wood}_stairs"
            if mod_stair in present_ids:
                return mod_stair, reference_block_id

    # Prefer an existing low-elevation non-roof stair already used in the blueprint
    low_stairs: Counter[str] = Counter()
    for (x, y, z), blk in building.blocks.items():
        bid = blk.state.block_id
        if y <= ground_y + 2 and bid.endswith("_stairs") and not _is_shingle_or_tile(bid):
            low_stairs[bid] += 1
    if low_stairs:
        chosen_stair = low_stairs.most_common(1)[0][0]
        for full_id, st_id in _EXACT_STAIR_BY_BLOCK.items():
            if st_id == chosen_stair:
                return chosen_stair, full_id
        return chosen_stair, "minecraft:stone_bricks"

    return "minecraft:stone_brick_stairs", "minecraft:stone_bricks"


def _choose_gravity_support_block(gravity_block_id: str, building: Building) -> str:
    """Choose a solid stone, sandstone, concrete, or plank block to support a gravity block."""
    path = gravity_block_id.split(":", 1)[-1]
    if path in ("red_sand",):
        return "minecraft:red_sandstone"
    if path in ("sand", "suspicious_sand"):
        return "minecraft:sandstone"
    if path.endswith("_concrete_powder"):
        color_prefix = path[: -len("_concrete_powder")]
        return f"minecraft:{color_prefix}_concrete"

    # Check dominant structural material in the building (planks vs stone/sandstone)
    plank_counts: Counter[str] = Counter()
    stone_counts: Counter[str] = Counter()
    for blk in building.blocks.values():
        bid = blk.state.block_id
        if bid in _EXACT_STAIR_BY_BLOCK:
            stone_counts[bid] += 1
        elif bid.startswith("minecraft:") and bid.endswith("_planks"):
            wood = bid.split(":", 1)[1][: -len("_planks")]
            if wood in _VANILLA_WOODS:
                plank_counts[bid] += 1

    if stone_counts:
        return stone_counts.most_common(1)[0][0]
    if plank_counts:
        return plank_counts.most_common(1)[0][0]
    return "minecraft:stone_bricks"


@dataclass(frozen=True, slots=True)
class RepairSuggestion:
    """Coordinate-exact, non-destructive surgical blueprint repair proposal."""

    defect_code: str
    position: Position
    action: str
    target_pos: Position
    proposed_block_id: str | None
    proposed_properties: dict[str, str] = field(default_factory=dict)
    rationale: str = ""

    def __post_init__(self) -> None:
        if self.action not in VALID_REPAIR_ACTIONS:
            raise ValueError(
                f"Unsupported repair action {self.action!r}; expected one of {sorted(VALID_REPAIR_ACTIONS)}"
            )
        object.__setattr__(self, "position", _normalize_pos(self.position))
        object.__setattr__(self, "target_pos", _normalize_pos(self.target_pos))
        if self.proposed_block_id is not None:
            resource_id(self.proposed_block_id)
        object.__setattr__(
            self,
            "proposed_properties",
            {str(k): str(v) for k, v in dict(self.proposed_properties).items()},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "defect_code": self.defect_code,
            "position": list(self.position),
            "action": self.action,
            "target_pos": list(self.target_pos),
            "proposed_block_id": self.proposed_block_id,
            "proposed_properties": dict(self.proposed_properties),
            "rationale": self.rationale,
        }


@dataclass(frozen=True, slots=True)
class SkippedProjectEntry:
    """Metadata for a workspace project folder skipped during scanning."""

    project_id: str
    reason: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "reason": self.reason,
            "detail": self.detail,
        }


def _sim_summary_dict(sim: Any | None) -> dict[str, Any] | None:
    if sim is None:
        return None
    return {
        "status": str(sim.status),
        "passed": bool(sim.passed),
        "placed_blocks": int(sim.placed_blocks),
        "target_blocks": int(sim.target_blocks),
        "world_verified": bool(sim.world_verified),
        "supply_trips": int(sim.supply_trips),
        "travel_distance": round(float(sim.travel_distance), 4),
        "scaffolds_placed": int(sim.scaffolds_placed),
        "active_scaffolds": int(sim.active_scaffolds),
        "blocked_reason": sim.blocked_reason,
        "blocked_target": sim.blocked_target,
        "elapsed_ms": int(sim.elapsed_ms),
    }


def _format_sim_cell(before_sim: Any | None, after_sim: Any | None) -> str:
    if before_sim is None and after_sim is None:
        return "N/A"
    def _fmt(sim: Any | None) -> str:
        if sim is None:
            return "N/A"
        badge = "PASS" if sim.passed else "FAIL"
        return f"{badge} ({sim.placed_blocks}/{sim.target_blocks})"
    b_str = _fmt(before_sim)
    a_str = _fmt(after_sim)
    if before_sim is after_sim or b_str == a_str:
        return b_str
    return f"{b_str} -> **{a_str}**"


@dataclass(frozen=True, slots=True)
class ProjectHealthEntry:
    """Pre- and post-repair health scorecard and schematic serialization metrics for one project."""

    project_id: str
    building_name: str
    total_blocks: int
    schem_v2_bytes: int
    schem_v2_ok: bool
    before_audit: BuildabilityReport
    suggestions: tuple[RepairSuggestion, ...]
    after_audit: BuildabilityReport
    repaired_block_count: int
    schem_v2_error: str | None = None
    before_sim: Any | None = None
    after_sim: Any | None = None

    @property
    def passed_before(self) -> bool:
        return self.before_audit.passed

    @property
    def passed_after(self) -> bool:
        return self.after_audit.passed

    @property
    def errors_before(self) -> int:
        return self.before_audit.spatial_error_count

    @property
    def errors_after(self) -> int:
        return self.after_audit.spatial_error_count

    @property
    def error_delta(self) -> int:
        return self.after_audit.spatial_error_count - self.before_audit.spatial_error_count

    @property
    def errors_reduced(self) -> int:
        return max(0, self.before_audit.spatial_error_count - self.after_audit.spatial_error_count)

    @property
    def warnings_before(self) -> int:
        return self.before_audit.spatial_warning_count

    @property
    def warnings_after(self) -> int:
        return self.after_audit.spatial_warning_count

    @property
    def reachability_before(self) -> float:
        return self.before_audit.circulation.reachability_ratio

    @property
    def reachability_after(self) -> float:
        return self.after_audit.circulation.reachability_ratio

    @property
    def reachability_delta(self) -> float:
        return self.reachability_after - self.reachability_before

    @property
    def healed(self) -> bool:
        return (not self.passed_before) and self.passed_after

    @property
    def sim_passed_before(self) -> bool | None:
        return None if self.before_sim is None else bool(self.before_sim.passed)

    @property
    def sim_passed_after(self) -> bool | None:
        return None if self.after_sim is None else bool(self.after_sim.passed)

    @property
    def sim_healed(self) -> bool:
        return bool(
            self.before_sim is not None
            and self.after_sim is not None
            and (not self.before_sim.passed)
            and self.after_sim.passed
        )

    def to_dict(self, *, include_simulation: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "project_id": self.project_id,
            "building_name": self.building_name,
            "total_blocks": self.total_blocks,
            "repaired_block_count": self.repaired_block_count,
            "schem_v2": {
                "ok": self.schem_v2_ok,
                "bytes": self.schem_v2_bytes,
                **({"error": self.schem_v2_error} if self.schem_v2_error else {}),
            },
            "passed_before": self.passed_before,
            "passed_after": self.passed_after,
            "healed": self.healed,
            "errors_before": self.errors_before,
            "errors_after": self.errors_after,
            "error_delta": self.error_delta,
            "errors_reduced": self.errors_reduced,
            "warnings_before": self.warnings_before,
            "warnings_after": self.warnings_after,
            "reachability_before": round(self.reachability_before, 6),
            "reachability_after": round(self.reachability_after, 6),
            "reachability_delta": round(self.reachability_delta, 6),
            "defect_counts_before": dict(self.before_audit.defect_counts_by_code),
            "defect_counts_after": dict(self.after_audit.defect_counts_by_code),
            "suggestion_count": len(self.suggestions),
            "suggestions": [s.to_dict() for s in self.suggestions],
        }
        if include_simulation or self.before_sim is not None or self.after_sim is not None:
            payload["before_simulation"] = _sim_summary_dict(self.before_sim)
            payload["after_simulation"] = _sim_summary_dict(self.after_sim)
        return payload


@dataclass(frozen=True, slots=True)
class PortfolioHealthReport:
    """Workspace-wide blueprint health, Sponge .schem v2 verification, and surgical repair delta report."""

    workspace: str
    include_custom: bool
    projects: tuple[ProjectHealthEntry, ...]
    skipped: tuple[SkippedProjectEntry, ...] = field(default_factory=tuple)
    simulate: bool = False

    @property
    def has_simulation(self) -> bool:
        return self.simulate or any(p.before_sim is not None or p.after_sim is not None for p in self.projects)

    @property
    def scanned_count(self) -> int:
        return len(self.projects)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

    @property
    def permission_skipped_count(self) -> int:
        return sum(1 for s in self.skipped if s.reason in {"permission_denied", "os_error"})

    @property
    def custom_skipped_count(self) -> int:
        return sum(1 for s in self.skipped if s.reason == "excluded_custom")

    @property
    def passed_before_count(self) -> int:
        return sum(1 for p in self.projects if p.passed_before)

    @property
    def passed_after_count(self) -> int:
        return sum(1 for p in self.projects if p.passed_after)

    @property
    def healed_count(self) -> int:
        return sum(1 for p in self.projects if p.healed)

    @property
    def total_errors_before(self) -> int:
        return sum(p.errors_before for p in self.projects)

    @property
    def total_errors_after(self) -> int:
        return sum(p.errors_after for p in self.projects)

    @property
    def total_errors_reduced(self) -> int:
        return sum(p.errors_reduced for p in self.projects)

    @property
    def total_suggestions(self) -> int:
        return sum(len(p.suggestions) for p in self.projects)

    @property
    def schem_v2_valid_count(self) -> int:
        return sum(1 for p in self.projects if p.schem_v2_ok)

    @property
    def total_schem_v2_bytes(self) -> int:
        return sum(p.schem_v2_bytes for p in self.projects)

    @property
    def sim_passed_before(self) -> int:
        return sum(1 for p in self.projects if p.before_sim is not None and p.before_sim.passed)

    @property
    def sim_passed_after(self) -> int:
        return sum(1 for p in self.projects if p.after_sim is not None and p.after_sim.passed)

    @property
    def sim_healed_count(self) -> int:
        return sum(1 for p in self.projects if p.sim_healed)

    @property
    def total_simulated_blocks_placed_after(self) -> int:
        return sum(int(p.after_sim.placed_blocks) for p in self.projects if p.after_sim is not None)

    @property
    def by_project_id(self) -> dict[str, ProjectHealthEntry]:
        return {p.project_id: p for p in self.projects}

    def to_dict(self) -> dict[str, Any]:
        include_sim = self.has_simulation
        summary: dict[str, Any] = {
            "scanned_count": self.scanned_count,
            "skipped_count": self.skipped_count,
            "permission_skipped_count": self.permission_skipped_count,
            "custom_skipped_count": self.custom_skipped_count,
            "passed_before_count": self.passed_before_count,
            "passed_after_count": self.passed_after_count,
            "healed_count": self.healed_count,
            "total_errors_before": self.total_errors_before,
            "total_errors_after": self.total_errors_after,
            "total_errors_reduced": self.total_errors_reduced,
            "total_suggestions": self.total_suggestions,
            "schem_v2_valid_count": self.schem_v2_valid_count,
            "total_schem_v2_bytes": self.total_schem_v2_bytes,
        }
        if include_sim:
            summary["sim_passed_before"] = self.sim_passed_before
            summary["sim_passed_after"] = self.sim_passed_after
            summary["total_simulated_blocks_placed_after"] = self.total_simulated_blocks_placed_after
        payload: dict[str, Any] = {
            "workspace": self.workspace,
            "include_custom": self.include_custom,
            "summary": summary,
            "projects": [p.to_dict(include_simulation=include_sim) for p in self.projects],
            "skipped": [s.to_dict() for s in self.skipped],
        }
        if include_sim:
            payload["simulate"] = True
        return payload

    def to_markdown(self) -> str:
        include_sim = self.has_simulation
        ws_flags = f"`include_custom={self.include_custom}`"
        if include_sim:
            ws_flags += ", `simulate=True`"
        lines: list[str] = [
            "# Workspace Project Library Health Report",
            "",
            f"- **Workspace**: `{self.workspace}` ({ws_flags})",
            f"- **Scanned Projects**: **{self.scanned_count}** | **Skipped Folders**: {self.skipped_count} "
            f"(OS-locked: {self.permission_skipped_count}, `custom_*`: {self.custom_skipped_count})",
            f"- **Audit Verdict (`passed`)**: **{self.passed_before_count}/{self.scanned_count}** before -> "
            f"**{self.passed_after_count}/{self.scanned_count}** after simulated surgical repairs",
            f"- **Spatial Errors**: **{self.total_errors_before}** before -> **{self.total_errors_after}** after "
            f"(reduced by **{self.total_errors_reduced}** across **{self.total_suggestions}** surgical proposals)",
            f"- **Sponge `.schem` v2 Serialization**: **{self.schem_v2_valid_count}/{self.scanned_count}** valid "
            f"({self.total_schem_v2_bytes:,} bytes total)",
        ]
        if include_sim:
            lines.append(
                f"- **Embodied Survival Simulation**: **{self.sim_passed_before}/{self.scanned_count}** passed before -> "
                f"**{self.sim_passed_after}/{self.scanned_count}** passed after "
                f"(**{self.total_simulated_blocks_placed_after:,}** blocks placed after surgical repairs)"
            )
        lines.extend(["", "## Portfolio Health Summary", ""])
        if include_sim:
            lines.extend([
                "| Project | Blocks | `.schem` v2 (B) | Verdict | Spatial Errors | Reachability | Repairs | Survival Sim |",
                "| --- | ---: | ---: | --- | --- | --- | ---: | --- |",
            ])
        else:
            lines.extend([
                "| Project | Blocks | `.schem` v2 (B) | Verdict | Spatial Errors | Reachability | Repairs |",
                "| --- | ---: | ---: | --- | --- | --- | ---: |",
            ])
        for entry in self.projects:
            b_badge = "PASS" if entry.passed_before else "FAIL"
            a_badge = "PASS" if entry.passed_after else "FAIL"
            verdict_str = b_badge if b_badge == a_badge else f"{b_badge} -> **{a_badge}**"
            err_str = (
                str(entry.errors_before)
                if entry.errors_before == entry.errors_after
                else f"{entry.errors_before} -> **{entry.errors_after}**"
            )
            r_before = f"{entry.reachability_before * 100:.1f}%"
            r_after = f"{entry.reachability_after * 100:.1f}%"
            reach_str = r_before if abs(entry.reachability_delta) < 1e-4 else f"{r_before} -> **{r_after}**"
            schem_str = f"{entry.schem_v2_bytes:,}" if entry.schem_v2_ok else "ERR"
            row = (
                f"| `{entry.project_id}` | {entry.total_blocks} | {schem_str} | "
                f"{verdict_str} | {err_str} | {reach_str} | {len(entry.suggestions)} |"
            )
            if include_sim:
                row += f" {_format_sim_cell(entry.before_sim, entry.after_sim)} |"
            lines.append(row)

        if include_sim and self.projects:
            lines.extend([
                "",
                "## Embodied Survival Simulation Verification",
                "",
                "| Project | Status (Before -> After) | Placed / Target (After) | Verified | Trips | Travel | Scaffolds (P/A) | Elapsed | Blocked |",
                "| --- | --- | ---: | --- | ---: | ---: | --- | ---: | --- |",
            ])
            for entry in self.projects:
                bs = entry.before_sim
                as_ = entry.after_sim
                if bs is None and as_ is None:
                    lines.append(f"| `{entry.project_id}` | N/A | 0 / 0 | N/A | 0 | 0.00 | 0 / 0 | 0 ms | - |")
                    continue
                ref = as_ if as_ is not None else bs
                b_status = bs.status if bs is not None else "N/A"
                a_status = as_.status if as_ is not None else "N/A"
                status_str = f"`{a_status}`" if (bs is as_ or b_status == a_status) else f"`{b_status}` -> **`{a_status}`**"
                blocked_str = "-"
                if ref.blocked_reason or ref.blocked_target:
                    raw_blk = f"{ref.blocked_reason or ''} ({ref.blocked_target or ''})".strip()
                    blocked_str = raw_blk.replace("|", "\\|")
                lines.append(
                    f"| `{entry.project_id}` | {status_str} | {ref.placed_blocks} / {ref.target_blocks} | "
                    f"`{ref.world_verified}` | {ref.supply_trips} | {ref.travel_distance:.2f} | "
                    f"{ref.scaffolds_placed} / {ref.active_scaffolds} | {ref.elapsed_ms} ms | {blocked_str} |"
                )

        repaired_projects = [p for p in self.projects if p.suggestions]
        if repaired_projects:
            lines.extend(["", "## Non-Destructive Surgical Repair Advisories", ""])
            for entry in repaired_projects:
                lines.append(
                    f"### `{entry.project_id}` ({len(entry.suggestions)} proposal(s), "
                    f"errors `{entry.errors_before} -> {entry.errors_after}`, "
                    f"reachability `{entry.reachability_before * 100:.1f}% -> {entry.reachability_after * 100:.1f}%`)"
                )
                for s in entry.suggestions[:12]:
                    target_desc = (
                        "erase to air"
                        if s.proposed_block_id is None
                        else f"place `{s.proposed_block_id}` {s.proposed_properties or ''}".strip()
                    )
                    lines.append(
                        f"- `{s.action}` for `{s.defect_code}` at `{list(s.position)}` -> "
                        f"`{list(s.target_pos)}` ({target_desc}): {s.rationale}"
                    )
                if len(entry.suggestions) > 12:
                    lines.append(f"- *(+{len(entry.suggestions) - 12} more surgical proposal(s))*")
                lines.append("")

        visible_skips = [s for s in self.skipped if s.reason != "excluded_custom"]
        if visible_skips:
            lines.extend([
                "## Skipped & Locked Project Folders",
                "",
                "| Folder | Reason | Detail |",
                "| --- | --- | --- |",
            ])
            for sk in visible_skips:
                safe_detail = sk.detail.replace("|", "\\|").splitlines()[0] if sk.detail else ""
                lines.append(f"| `{sk.project_id}` | `{sk.reason}` | {safe_detail} |")
            lines.append("")

        return "\n".join(lines)


def suggest_surgical_repairs(
    building: Building,
    report: BuildabilityReport | None = None,
) -> list[RepairSuggestion]:
    """Generate coordinate-exact, non-destructive surgical repair proposals for a Building."""
    if not building.blocks:
        return []

    bounds_min, bounds_max = building.bounds()
    ground_y = report.flat_ground_y if report is not None else (bounds_min[1] - 1)
    audit_rep = report if report is not None else audit_building(building, flat_ground_y=ground_y)

    roof_positions = _compute_roof_positions(building)
    roof_modules = _roof_modules_from_positions(roof_positions)
    synthetic_terrain = _build_synthetic_flat_terrain(bounds_min, bounds_max, ground_y)
    lint_report: SpatialLintReport = SpatialLinter.lint(
        building,
        terrain=synthetic_terrain,
        ground_y=ground_y,
        modules=roof_modules or None,
    )

    # Combine untruncated SpatialLinter defects with any custom defects carried in a caller-supplied report
    defects: list[SpatialDefect] = list(lint_report.defects)
    seen_defect_keys = {(d.code, d.position) for d in defects}
    for raw in audit_rep.top_actionable_defects:
        code = str(raw.get("code", ""))
        raw_pos = raw.get("position")
        if isinstance(raw_pos, (list, tuple)) and len(raw_pos) == 3:
            pos = _normalize_pos(raw_pos)
            if (code, pos) not in seen_defect_keys:
                seen_defect_keys.add((code, pos))
                defects.append(
                    SpatialDefect(
                        code=code,
                        position=pos,
                        message=str(raw.get("message", "")),
                        hint=str(raw.get("hint", "")),
                        severity=str(raw.get("severity", "error")),
                        details=dict(raw.get("details") or {}),
                    )
                )

    blocks = building.blocks
    col_max_y: dict[tuple[int, int], int] = {}
    for (x, y, z), blk in blocks.items():
        if blk.state.block_id in AIR:
            continue
        prev = col_max_y.get((x, z))
        if prev is None or y > prev:
            col_max_y[(x, z)] = y

    baseline_floating = _find_ungrounded_non_gravity_positions(blocks, ground_y)

    # Identify valid 2-high doors so we never remove or overwrite door cells
    valid_door_cells: set[Position] = set()
    valid_lower_doors: list[tuple[Position, str, dict[str, str]]] = []
    for pos, blk in blocks.items():
        bid = blk.state.block_id
        props = dict(blk.state.properties)
        x, y, z = pos
        if bid.endswith("_door") and props.get("half", "lower") == "lower":
            upper = blocks.get((x, y + 1, z))
            if upper is None:
                continue
            u_props = dict(upper.state.properties)
            if (
                upper.state.block_id == bid
                and u_props.get("half") == "upper"
                and u_props.get("facing", "north") == props.get("facing", "north")
                and u_props.get("hinge", "left") == props.get("hinge", "left")
            ):
                valid_door_cells.add(pos)
                valid_door_cells.add((x, y + 1, z))
                valid_lower_doors.append((pos, bid, props))

    def _is_protected_roof_shell(pos: Position, *, stair_flight_top_y: int | None = None) -> bool:
        if pos in roof_positions:
            return True
        blk = blocks.get(pos)
        if blk is None:
            return False
        if _is_shingle_or_tile(blk.state.block_id):
            return True
        # Protect flat exterior roof caps that seal the top envelope above all destination floors
        x, y, z = pos
        if (
            stair_flight_top_y is not None
            and col_max_y.get((x, z)) == y
            and y >= bounds_max[1]
            and y > stair_flight_top_y + 1
        ):
            return True
        return False

    removal_proposals: list[RepairSuggestion] = []
    claimed_removals: set[Position] = set()

    def _try_stage_removals(
        candidates: list[RepairSuggestion],
        *,
        props_only_orphans: bool = False,
    ) -> None:
        fresh = [c for c in candidates if c.target_pos not in claimed_removals]
        if not fresh:
            return
        trial_blocks = dict(blocks)
        for existing in claimed_removals:
            trial_blocks.pop(existing, None)
        for cand in fresh:
            trial_blocks.pop(cand.target_pos, None)

        new_floating = _find_ungrounded_non_gravity_positions(trial_blocks, ground_y) - baseline_floating
        orphan_suggestions: list[RepairSuggestion] = []
        if new_floating:
            # Allow trimming tiny non-roof decorative leaf trims/props (e.g. a potted plant atop a barrel
            # or a 1-block cantilevered hood lip) rather than leaving them floating; reject load-bearing cuts.
            if len(new_floating) > _MAX_ORPHAN_TRIM_CELLS or any(
                p in roof_positions or p in valid_door_cells for p in new_floating
            ):
                return
            if props_only_orphans and any(
                blocks.get(p) is None or not _is_detachable_container_prop(blocks[p].state.block_id)
                for p in new_floating
            ):
                return
            anchor = fresh[0]
            for opos in sorted(new_floating, key=lambda p: (p[1], p[0], p[2])):
                if opos in claimed_removals:
                    continue
                oblk = blocks.get(opos)
                obid = oblk.state.block_id if oblk is not None else "block"
                orphan_suggestions.append(
                    RepairSuggestion(
                        defect_code=anchor.defect_code,
                        position=anchor.position,
                        action=anchor.action,
                        target_pos=opos,
                        proposed_block_id=None,
                        proposed_properties={},
                        rationale=(
                            f"Remove attached non-roof trim/prop {obid} at {list(opos)} "
                            f"that would otherwise float after clearing {list(anchor.target_pos)}."
                        ),
                    )
                )
            for osug in orphan_suggestions:
                trial_blocks.pop(osug.target_pos, None)
            if _find_ungrounded_non_gravity_positions(trial_blocks, ground_y) - baseline_floating:
                return

        # Also check for gravity blocks resting directly above any removed cell
        for cand in [*fresh, *orphan_suggestions]:
            above_pos = (cand.target_pos[0], cand.target_pos[1] + 1, cand.target_pos[2])
            above_blk = trial_blocks.get(above_pos)
            if above_blk is not None and is_gravity_block(above_blk.state.block_id):
                return

        for item in [*fresh, *orphan_suggestions]:
            if item.target_pos not in claimed_removals:
                claimed_removals.add(item.target_pos)
                removal_proposals.append(item)

    # -------------------------------------------------------------------------
    # 1. Doorway obstructions (obstructed_doorway / door_obstruction)
    # -------------------------------------------------------------------------
    for defect in defects:
        if defect.code not in {"obstructed_doorway", "door_obstruction"}:
            continue
        door_pos = defect.position
        door_blk = blocks.get(door_pos)
        batch: list[RepairSuggestion] = []

        if door_blk is not None and door_blk.state.block_id.endswith("_door"):
            props = dict(door_blk.state.properties)
            facing = props.get("facing", "north")
            dx, dz = DIRECTIONS.get(facing, (0, -1))
            x, y, z = door_pos
            th_pos = (x, y - 1, z)
            th_blk = blocks.get(th_pos)
            th_edges = (
                online_floor_edges(th_blk.state, y - 1)
                if th_blk is not None
                else ({d: (2 * ground_y + 2, 2 * ground_y + 2) for d in _CARDINAL_DIRS} if y - 1 == ground_y else None)
            )

            for side in (1, -1):
                sdx, sdz = side * dx, side * dz
                sx, sz = x + sdx, z + sdz
                opp = (-sdx, -sdz)
                side_walkable = False
                if th_edges is not None:
                    c_edge = th_edges[(sdx, sdz)]
                    for ny in (y - 1, y, y - 2):
                        nb_pos = (sx, ny, sz)
                        if (sx, ny + 1, sz) in blocks and not is_passable_block(blocks[(sx, ny + 1, sz)].state.block_id) and (sx, ny + 1, sz) not in valid_door_cells:
                            continue
                        if (sx, ny + 2, sz) in blocks and not is_passable_block(blocks[(sx, ny + 2, sz)].state.block_id) and (sx, ny + 2, sz) not in valid_door_cells:
                            continue
                        nb_blk = blocks.get(nb_pos)
                        if nb_blk is not None:
                            nb_edges = online_floor_edges(nb_blk.state, ny)
                        elif ny == ground_y:
                            gh = 2 * ground_y + 2
                            nb_edges = {d: (gh, gh) for d in _CARDINAL_DIRS}
                        else:
                            nb_edges = None
                        if nb_edges is not None and _edge_compatible(c_edge, nb_edges[opp]):
                            side_walkable = True
                            break
                if side_walkable:
                    continue

                for check_dy in (0, 1):
                    cand_pos = (sx, y + check_dy, sz)
                    cand_blk = blocks.get(cand_pos)
                    if cand_blk is None or is_passable_block(cand_blk.state.block_id) or cand_pos in valid_door_cells:
                        continue
                    if _is_protected_roof_shell(cand_pos):
                        continue
                    batch.append(
                        RepairSuggestion(
                            defect_code=defect.code,
                            position=door_pos,
                            action="remove_obstruction",
                            target_pos=cand_pos,
                            proposed_block_id=None,
                            proposed_properties={},
                            rationale=(
                                f"Clear clutter block {cand_blk.state.block_id} at {list(cand_pos)} "
                                f"to restore 1x2 pedestrian clearance across doorway {list(door_pos)}."
                            ),
                        )
                    )
        else:
            raw_blocker = defect.details.get("blocker_position")
            if isinstance(raw_blocker, (list, tuple)) and len(raw_blocker) == 3:
                bpos = _normalize_pos(raw_blocker)
                bblk = blocks.get(bpos)
                if bblk is not None and not _is_protected_roof_shell(bpos) and bpos not in valid_door_cells:
                    batch.append(
                        RepairSuggestion(
                            defect_code=defect.code,
                            position=door_pos,
                            action="remove_obstruction",
                            target_pos=bpos,
                            proposed_block_id=None,
                            proposed_properties={},
                            rationale=(
                                f"Clear obstructing block {bblk.state.block_id} at {list(bpos)} "
                                f"blocking doorway {list(door_pos)}."
                            ),
                        )
                    )

        _try_stage_removals(batch)

    # -------------------------------------------------------------------------
    # 2. Stair headroom (stair_headroom -> trim_stair_ceiling)
    # -------------------------------------------------------------------------
    for defect in defects:
        if defect.code != "stair_headroom":
            continue
        sx, sy, sz = defect.position
        stair_blk = blocks.get((sx, sy, sz))
        check_dys: tuple[int, ...] = (1, 2)
        flight_top_y = sy + 1

        if stair_blk is not None and stair_blk.state.block_id.endswith("_stairs"):
            s_props = dict(stair_blk.state.properties)
            facing = s_props.get("facing", "north")
            dx, dz = DIRECTIONS.get(facing, (0, -1))
            # Trace top of stair flight so stairwell upper-floor cutouts are distinguished from top roofs
            tx, ty, tz = sx, sy, sz
            while True:
                nxt = (tx + dx, ty + 1, tz + dz)
                nblk = blocks.get(nxt)
                if (
                    nblk is not None
                    and nblk.state.block_id.endswith("_stairs")
                    and dict(nblk.state.properties).get("half", "bottom") == "bottom"
                    and dict(nblk.state.properties).get("facing", "north") == facing
                ):
                    tx, ty, tz = nxt
                else:
                    break
            flight_top_y = ty + 1
            up_pos = (sx + dx, sy + 1, sz + dz)
            up_blk = blocks.get(up_pos)
            if (
                up_blk is not None
                and up_blk.state.block_id.endswith("_stairs")
                and dict(up_blk.state.properties).get("half", "bottom") == "bottom"
                and dict(up_blk.state.properties).get("facing", "north") == facing
            ):
                check_dys = (1, 2, 3)

        candidate_positions: list[Position] = []
        raw_bp = defect.details.get("blocker_position")
        if isinstance(raw_bp, (list, tuple)) and len(raw_bp) == 3:
            bp = _normalize_pos(raw_bp)
            candidate_positions.append(bp)
        for dy in check_dys:
            cpos = (sx, sy + dy, sz)
            if cpos not in candidate_positions:
                candidate_positions.append(cpos)

        batch = []
        hits_roof_shell = False
        for cpos in candidate_positions:
            cblk = blocks.get(cpos)
            if cblk is None or is_passable_block(cblk.state.block_id) or cpos in valid_door_cells:
                continue
            if _is_protected_roof_shell(cpos, stair_flight_top_y=flight_top_y):
                hits_roof_shell = True
                break
            batch.append(
                RepairSuggestion(
                    defect_code="stair_headroom",
                    position=defect.position,
                    action="trim_stair_ceiling",
                    target_pos=cpos,
                    proposed_block_id=None,
                    proposed_properties={},
                    rationale=(
                        f"Trim interior ceiling/beam block {cblk.state.block_id} at {list(cpos)} "
                        f"to open +{cpos[1] - sy} headroom above stair tread {list(defect.position)} "
                        f"without piercing the exterior roof shell."
                    ),
                )
            )
        if not hits_roof_shell and batch:
            _try_stage_removals(batch)

    # -------------------------------------------------------------------------
    # 2b. Non-structural decorative props perched solely on managed containers
    #     (managed_container_support -> detach_managed_container_prop)
    # -------------------------------------------------------------------------
    for pos, blk in sorted(blocks.items(), key=lambda item: (item[0][1], item[0][0], item[0][2])):
        if pos in claimed_removals or pos in valid_door_cells or _is_protected_roof_shell(pos):
            continue
        bid = blk.state.block_id
        if not _is_detachable_container_prop(bid):
            continue
        props = dict(blk.state.properties)
        is_hanging = str(props.get("hanging", "")).lower() == "true"
        px, py, pz = pos
        sup_pos = (px, py + 1, pz) if is_hanging else (px, py - 1, pz)
        if sup_pos in claimed_removals:
            continue
        sup_blk = blocks.get(sup_pos)
        if sup_blk is None or not _is_managed_container_support(sup_blk.state.block_id):
            continue
        _try_stage_removals(
            [
                RepairSuggestion(
                    defect_code="managed_container_support",
                    position=pos,
                    action="detach_managed_container_prop",
                    target_pos=pos,
                    proposed_block_id=None,
                    proposed_properties={},
                    rationale=(
                        f"Detach non-structural decorative prop {bid} at {list(pos)} perched solely on "
                        f"managed container/workstation {sup_blk.state.block_id} at {list(sup_pos)} "
                        f"(rejected as right-click support by FakePlayersWorker / SimBlockState)."
                    ),
                )
            ],
            props_only_orphans=True,
        )

    # Working block view after safe removals so placement steps respect cleared spaces
    working_blocks: dict[Position, Block] = {
        pos: blk for pos, blk in blocks.items() if pos not in claimed_removals
    }
    placement_proposals: list[RepairSuggestion] = []
    claimed_placements: set[Position] = set()

    def _is_clear_in_working(pos: Position) -> bool:
        if pos in claimed_placements:
            return False
        blk = working_blocks.get(pos)
        if blk is None:
            return pos[1] > ground_y
        return is_passable_block(blk.state.block_id) or pos in valid_door_cells

    # -------------------------------------------------------------------------
    # 3. Entry step gaps (entry_step_gap -> add_threshold_step)
    # -------------------------------------------------------------------------
    def _propose_exterior_step_chain(
        defect_pos: Position,
        lower_pos: Position,
        higher_pos: Position,
    ) -> None:
        ux, uy, uz = lower_pos
        vx, vy, vz = higher_pos
        dx, dz = vx - ux, vz - uz
        inward_facing = _DIR_BY_DELTA.get((dx, dz))
        if inward_facing is None or vy <= ground_y:
            return

        ref_blk = working_blocks.get(higher_pos) or working_blocks.get((vx, vy - 1, vz))
        ref_id = ref_blk.state.block_id if ref_blk is not None else None
        stair_id, support_id = _matching_stair_and_support(ref_id, building, ground_y)
        stair_props = {
            "facing": inward_facing,
            "half": "bottom",
            "shape": "straight",
            "waterlogged": "false",
        }

        # Determine whether lower_pos (ux, uy, uz) is already an elevated terrace block with adjacent terrace access
        lower_blk = working_blocks.get(lower_pos)
        has_terrace_access = False
        if lower_blk is not None and uy > ground_y and vy == uy + 1:
            for ldx, ldz in _CARDINAL_DIRS:
                if (ldx, ldz) == (dx, dz):
                    continue
                nb_pos = (ux + ldx, uy, uz + ldz)
                nb_blk = working_blocks.get(nb_pos)
                if (
                    nb_blk is not None
                    and online_floor_edges(nb_blk.state, uy) is not None
                    and _is_clear_in_working((ux + ldx, uy + 1, uz + ldz))
                    and _is_clear_in_working((ux + ldx, uy + 2, uz + ldz))
                ):
                    has_terrace_access = True
                    break

        total_steps = 1 if has_terrace_access else max(1, vy - ground_y)
        staged: list[tuple[Position, str, dict[str, str], str]] = []

        for step_idx in range(1, total_steps + 1):
            sx = vx - step_idx * dx
            sz = vz - step_idx * dz
            sy = vy - (step_idx - 1)
            step_pos = (sx, sy, sz)
            if step_pos in roof_positions or step_pos in claimed_placements or step_pos in valid_door_cells:
                return
            existing = working_blocks.get(step_pos)
            if existing is not None and not is_passable_block(existing.state.block_id):
                return
            # Verify 2-block pedestrian headroom (plus +3 above lower steps in a multi-step flight)
            req_dys = (1, 2, 3) if step_idx > 1 else (1, 2)
            if not all(_is_clear_in_working((sx, sy + cdy, sz)) for cdy in req_dys):
                return

            # Add solid under-stair foundation down to ground_y + 1 if empty
            if not has_terrace_access and sy > ground_y + 1:
                for fy in range(ground_y + 1, sy):
                    fpos = (sx, fy, sz)
                    if fpos in roof_positions or fpos in valid_door_cells:
                        return
                    fblk = working_blocks.get(fpos)
                    if fblk is None or is_passable_block(fblk.state.block_id):
                        if fpos not in claimed_placements:
                            staged.append((
                                fpos,
                                support_id,
                                {},
                                (
                                    f"Add solid plinth foundation {support_id} at {list(fpos)} "
                                    f"under exterior approach step {list(step_pos)}."
                                ),
                            ))

            staged.append((
                step_pos,
                stair_id,
                stair_props,
                (
                    f"Place exterior approach stair {stair_id}[facing={inward_facing}] at {list(step_pos)} "
                    f"stepping smoothly between ground/terrace (y={ground_y if not has_terrace_access else uy}) "
                    f"and threshold {list(higher_pos)}."
                ),
            ))

        for tpos, bid, props, rationale in staged:
            claimed_placements.add(tpos)
            tmp_b = Building("tmp")
            tmp_b.place(tpos, bid, **props)
            working_blocks[tpos] = tmp_b.blocks[tpos]
            placement_proposals.append(
                RepairSuggestion(
                    defect_code="entry_step_gap",
                    position=defect_pos,
                    action="add_threshold_step",
                    target_pos=tpos,
                    proposed_block_id=bid,
                    proposed_properties=props,
                    rationale=rationale,
                )
            )

    for defect in defects:
        if defect.code != "entry_step_gap":
            continue
        raw_u = defect.details.get("from")
        raw_v = defect.details.get("to")
        if not (
            isinstance(raw_u, (list, tuple))
            and len(raw_u) == 3
            and isinstance(raw_v, (list, tuple))
            and len(raw_v) == 3
        ):
            continue
        u_pos = _normalize_pos(raw_u)
        v_pos = _normalize_pos(raw_v)
        if v_pos[1] >= u_pos[1]:
            _propose_exterior_step_chain(defect.position, u_pos, v_pos)
        else:
            _propose_exterior_step_chain(defect.position, v_pos, u_pos)

    # Also catch raised plinth doorways (+2..+3 above ground_y) where SpatialLinter emitted sealed_room/isolated_floor
    if audit_rep.circulation.reachability_ratio < 0.999 and valid_lower_doors:
        # Check reachability on current working_blocks so already-bridged doors are skipped
        interim_audit = audit_building(
            Building(building.name, dict(working_blocks), building.minecraft_version, building.data_version),
            flat_ground_y=ground_y,
        )
        if interim_audit.circulation.unreachable_building_stances > 0:
            for door_pos, _, d_props in sorted(valid_lower_doors):
                dx_pos, dy_pos, dz_pos = door_pos
                vy = dy_pos - 1
                if not (1 <= vy - ground_y <= 3):
                    continue
                th_pos = (dx_pos, vy, dz_pos)
                if th_pos not in working_blocks:
                    continue
                facing = d_props.get("facing", "north")
                fdx, fdz = DIRECTIONS.get(facing, (0, -1))
                for side in (-1, 1):
                    ex, ez = dx_pos + side * fdx, dz_pos + side * fdz
                    # Skip sides that already have a walkable floor at vy or vy - 1 (slab/stair)
                    if (ex, vy, ez) in working_blocks and not is_passable_block(working_blocks[(ex, vy, ez)].state.block_id):
                        continue
                    # Exterior side should not be enclosed by non-roof indoor room blocks directly overhead
                    has_indoor_ceiling = any(
                        (ex, cy, ez) in working_blocks and (ex, cy, ez) not in roof_positions
                        for cy in range(vy + 3, bounds_max[1] + 1)
                    )
                    if has_indoor_ceiling:
                        continue
                    surf_y = ground_y
                    for cy in range(vy - 1, ground_y, -1):
                        cblk = working_blocks.get((ex, cy, ez))
                        if cblk is not None and not is_passable_block(cblk.state.block_id):
                            surf_y = cy
                            break
                    if vy - surf_y >= 1:
                        _propose_exterior_step_chain((ex, surf_y, ez), (ex, surf_y, ez), th_pos)
                        break

    # -------------------------------------------------------------------------
    # 4. Floating gravity blocks (floating_gravity_block -> support_gravity_block)
    # -------------------------------------------------------------------------
    for defect in defects:
        if defect.code != "floating_gravity_block":
            continue
        gx, gy, gz = defect.position
        gblk = working_blocks.get((gx, gy, gz))
        if gblk is None or not is_gravity_block(gblk.state.block_id):
            continue
        below_pos = (gx, gy - 1, gz)
        if below_pos in roof_positions or below_pos in valid_door_cells or gy - 1 <= ground_y:
            continue
        existing_below = working_blocks.get(below_pos)
        if existing_below is not None and _is_solid_support_block(existing_below.state.block_id):
            continue

        support_id = _choose_gravity_support_block(gblk.state.block_id, building)
        # First place direct support at (gx, gy - 1, gz); if that column would still float in mid-air,
        # extend the support column downward until grounded on an existing block, adjacent wall, or ground_y + 1.
        trial_blocks = dict(working_blocks)
        tmp_support = Building("tmp")
        placed_ys: list[int] = []

        for cy in range(gy - 1, ground_y, -1):
            cpos = (gx, cy, gz)
            if cpos in roof_positions or cpos in valid_door_cells:
                placed_ys.clear()
                break
            cblk = trial_blocks.get(cpos)
            if cblk is not None and _is_solid_support_block(cblk.state.block_id):
                break
            tmp_support.place(cpos, support_id)
            trial_blocks[cpos] = tmp_support.blocks[cpos]
            placed_ys.append(cy)
            ungrounded = _find_ungrounded_non_gravity_positions(trial_blocks, ground_y) - baseline_floating
            if cpos not in ungrounded:
                break

        for cy in placed_ys:
            cpos = (gx, cy, gz)
            if cpos in claimed_placements:
                continue
            claimed_placements.add(cpos)
            working_blocks[cpos] = trial_blocks[cpos]
            placement_proposals.append(
                RepairSuggestion(
                    defect_code="floating_gravity_block",
                    position=defect.position,
                    action="support_gravity_block",
                    target_pos=cpos,
                    proposed_block_id=support_id,
                    proposed_properties={},
                    rationale=(
                        f"Place solid {support_id} support at {list(cpos)} directly beneath "
                        f"gravity-affected block {gblk.state.block_id} at {list(defect.position)}."
                    ),
                )
            )

    return [*removal_proposals, *placement_proposals]


def apply_suggested_repairs(
    building: Building,
    suggestions: list[RepairSuggestion],
) -> Building:
    """Return a new cloned Building with safe, non-roof-piercing surgical repairs applied."""
    repaired = _clone_building(building)
    if not suggestions or not repaired.blocks:
        return repaired

    roof_positions = _compute_roof_positions(repaired)

    # Apply removals before placements so newly added support/step blocks are never overwritten by removals
    removals: list[RepairSuggestion] = []
    placements: list[RepairSuggestion] = []
    for suggestion in suggestions:
        if suggestion.target_pos in roof_positions:
            continue
        existing = repaired.blocks.get(suggestion.target_pos)
        if existing is not None and _is_shingle_or_tile(existing.state.block_id):
            continue
        if suggestion.proposed_block_id is None or suggestion.proposed_block_id in AIR:
            removals.append(suggestion)
        else:
            placements.append(suggestion)

    for suggestion in removals:
        repaired.blocks.pop(suggestion.target_pos, None)

    for suggestion in placements:
        assert suggestion.proposed_block_id is not None
        repaired.place(
            suggestion.target_pos,
            suggestion.proposed_block_id,
            **dict(suggestion.proposed_properties),
        )

    return repaired


def _measure_schem_v2_bytes(building: Building, scratch_dir: Path, slug: str) -> tuple[bool, int, str | None]:
    """Verify Sponge Schematic v2 export + round-trip decoding and return (ok, byte_size, error)."""
    if not building.blocks:
        return True, 0, None
    safe_name = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in slug) or "project"
    target = scratch_dir / f"{safe_name}.schem"
    try:
        write_sponge_schem(building, target, version=2, compress=True)
        size_bytes = target.stat().st_size
        restored = read_sponge_schem(target)
        if len(restored.blocks) != len(building.blocks):
            return (
                False,
                size_bytes,
                f"Round-trip block count mismatch: wrote {len(building.blocks)}, read {len(restored.blocks)}",
            )
        return size_bytes > 0, size_bytes, None
    except Exception as exc:  # pragma: no cover - defensive guard for malformed external blueprints
        return False, 0, f"{type(exc).__name__}: {exc}"
    finally:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


def scan_workspace_projects(
    workspace: Path | str,
    *,
    include_custom: bool = False,
    simulate: bool = False,
) -> PortfolioHealthReport:
    """Scan `workspace / 'projects'`, audit accessible blueprints, test `.schem` v2, and simulate surgical repairs."""
    workspace_path = Path(workspace)
    projects_dir = workspace_path / "projects"

    entries: list[ProjectHealthEntry] = []
    skipped: list[SkippedProjectEntry] = []

    try:
        if not projects_dir.exists():
            return PortfolioHealthReport(
                workspace=str(workspace_path),
                include_custom=include_custom,
                projects=(),
                skipped=(),
                simulate=simulate,
            )
        names = sorted(os.listdir(projects_dir))
    except PermissionError as exc:
        return PortfolioHealthReport(
            workspace=str(workspace_path),
            include_custom=include_custom,
            projects=(),
            skipped=(SkippedProjectEntry("projects", "permission_denied", str(exc)),),
            simulate=simulate,
        )
    except OSError as exc:
        return PortfolioHealthReport(
            workspace=str(workspace_path),
            include_custom=include_custom,
            projects=(),
            skipped=(SkippedProjectEntry("projects", "os_error", str(exc)),),
            simulate=simulate,
        )

    simulate_building_fn = None
    if simulate:
        from src.sim_runner import simulate_building as simulate_building_fn

    with TemporaryDirectory() as tmp:
        scratch_dir = Path(tmp)
        for name in names:
            if not include_custom and name.startswith("custom_"):
                skipped.append(
                    SkippedProjectEntry(
                        project_id=name,
                        reason="excluded_custom",
                        detail="Transient custom_* project skipped (set include_custom=True to include).",
                    )
                )
                continue

            proj_dir = projects_dir / name
            try:
                if not proj_dir.is_dir():
                    continue
                blueprint_path = proj_dir / "building.json"
                if not blueprint_path.is_file():
                    skipped.append(
                        SkippedProjectEntry(
                            project_id=name,
                            reason="missing_blueprint",
                            detail="Directory does not contain building.json.",
                        )
                    )
                    continue
                building = Building.read(blueprint_path)
            except PermissionError as exc:
                skipped.append(
                    SkippedProjectEntry(
                        project_id=name,
                        reason="permission_denied",
                        detail=str(exc),
                    )
                )
                continue
            except OSError as exc:
                skipped.append(
                    SkippedProjectEntry(
                        project_id=name,
                        reason="os_error",
                        detail=str(exc),
                    )
                )
                continue
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                skipped.append(
                    SkippedProjectEntry(
                        project_id=name,
                        reason="invalid_blueprint",
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                )
                continue

            before_audit = audit_building(building)
            schem_ok, schem_bytes, schem_err = _measure_schem_v2_bytes(building, scratch_dir, name)
            suggestions = suggest_surgical_repairs(building, before_audit)
            repaired: Building | None = None
            if suggestions:
                repaired = apply_suggested_repairs(building, suggestions)
                after_audit = audit_building(repaired)
                repaired_blocks = len(repaired.blocks)
            else:
                after_audit = before_audit
                repaired_blocks = len(building.blocks)

            before_sim = None
            after_sim = None
            if simulate_building_fn is not None:
                try:
                    before_sim = simulate_building_fn(building)
                except ValueError:
                    before_sim = None
                if repaired is not None and repaired.blocks != building.blocks:
                    try:
                        after_sim = simulate_building_fn(repaired)
                    except ValueError:
                        after_sim = None
                else:
                    after_sim = before_sim

            entries.append(
                ProjectHealthEntry(
                    project_id=name,
                    building_name=building.name,
                    total_blocks=len(building.blocks),
                    schem_v2_bytes=schem_bytes,
                    schem_v2_ok=schem_ok,
                    schem_v2_error=schem_err,
                    before_audit=before_audit,
                    suggestions=tuple(suggestions),
                    after_audit=after_audit,
                    repaired_block_count=repaired_blocks,
                    before_sim=before_sim,
                    after_sim=after_sim,
                )
            )

    return PortfolioHealthReport(
        workspace=str(workspace_path),
        include_custom=include_custom,
        projects=tuple(entries),
        skipped=tuple(skipped),
        simulate=simulate,
    )


__all__ = [
    "VALID_REPAIR_ACTIONS",
    "RepairSuggestion",
    "SkippedProjectEntry",
    "ProjectHealthEntry",
    "PortfolioHealthReport",
    "suggest_surgical_repairs",
    "apply_suggested_repairs",
    "scan_workspace_projects",
]
