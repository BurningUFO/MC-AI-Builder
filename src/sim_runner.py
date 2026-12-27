"""Headless Python bridge to the cheat-free Java CpuConstructionSimulator (SimBatchCli)."""

from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from typing import Any

from src.construction.plan import infer_step_contracts, make_plan
from src.core.building import BlockState, Building, Position, write_json
from src.exporters.sponge_schem import read_sponge_schem
from src.exporters.structure_nbt import read_structure_nbt
from tools import java_offline_test

ROOT = Path(__file__).resolve().parents[1]
_AIR_IDS = frozenset({"minecraft:air", "minecraft:cave_air", "minecraft:void_air"})
_DOUBLE_HIGH_IDS = frozenset({
    "minecraft:tall_grass",
    "minecraft:large_fern",
    "minecraft:sunflower",
    "minecraft:lilac",
    "minecraft:rose_bush",
    "minecraft:peony",
    "biomesoplenty:goldenrod",
})
_WALL_TORCH_TO_ITEM = {
    "minecraft:wall_torch": "minecraft:torch",
    "minecraft:soul_wall_torch": "minecraft:soul_torch",
    "minecraft:redstone_wall_torch": "minecraft:redstone_torch",
}
_NON_STACKABLE_TOOLS = frozenset({
    "minecraft:iron_pickaxe",
    "minecraft:iron_axe",
    "minecraft:iron_shovel",
    "minecraft:diamond_pickaxe",
    "minecraft:diamond_axe",
    "minecraft:diamond_shovel",
})
_CHEST_SLOTS = 27
_MAX_STACK_SIZE = 64
_SCAFFOLD_DIRT_STOCK = 256

_COMPILED_RUNTIME_CACHE: tuple[tuple[tuple[str, int], ...], Path, str] | None = None


@dataclass(slots=True)
class SimRunReport:
    """Structured result from a headless Java CpuConstructionSimulator run."""

    name: str
    status: str
    passed: bool
    target_blocks: int
    placed_blocks: int
    cleared_blocks: int
    supply_trips: int
    travel_distance: float
    scaffolds_placed: int
    scaffolds_removed: int
    active_scaffolds: int
    sneak_placements: int
    furniture_swallowed_events: int
    llm_rescue_turns: int
    world_verified: bool
    blocked_target: str | None
    blocked_reason: str | None
    elapsed_ms: int
    placed_by_phase: dict[str, int] = field(default_factory=dict)
    legacy_y_layer: dict[str, Any] | None = None
    travel_distance_reduction_percent: float | None = None
    shortage_stage: dict[str, Any] | None = None
    topped_out_under_shortage: bool | None = None
    deferred_shortage_count: int | None = None
    restocked_stage: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "passed": self.passed,
            "target_blocks": self.target_blocks,
            "placed_blocks": self.placed_blocks,
            "cleared_blocks": self.cleared_blocks,
            "supply_trips": self.supply_trips,
            "travel_distance": self.travel_distance,
            "scaffolds_placed": self.scaffolds_placed,
            "scaffolds_removed": self.scaffolds_removed,
            "active_scaffolds": self.active_scaffolds,
            "sneak_placements": self.sneak_placements,
            "furniture_swallowed_events": self.furniture_swallowed_events,
            "llm_rescue_turns": self.llm_rescue_turns,
            "world_verified": self.world_verified,
            "blocked_target": self.blocked_target,
            "blocked_reason": self.blocked_reason,
            "elapsed_ms": self.elapsed_ms,
            "placed_by_phase": dict(self.placed_by_phase),
        }
        if self.legacy_y_layer is not None:
            payload["legacy_y_layer"] = dict(self.legacy_y_layer)
            payload["travel_distance_reduction_percent"] = self.travel_distance_reduction_percent
        if self.shortage_stage is not None:
            payload["shortage_stage"] = dict(self.shortage_stage)
            payload["topped_out_under_shortage"] = self.topped_out_under_shortage
            payload["deferred_shortage_count"] = self.deferred_shortage_count
            if self.restocked_stage is not None:
                payload["restocked_stage"] = dict(self.restocked_stage)
        return payload

    def to_markdown(self) -> str:
        verdict = "PASS" if self.passed else "FAIL"
        lines = [
            f"## Embodied Construction Simulation: {self.name} ({verdict})",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Status | `{self.status}` |",
            f"| Blocks Placed | {self.placed_blocks} / {self.target_blocks} |",
            f"| World Verified | `{self.world_verified}` |",
            f"| Supply Trips | {self.supply_trips} |",
            f"| Travel Distance | {self.travel_distance:.2f} |",
            f"| Scaffolds (Placed / Removed / Active) | {self.scaffolds_placed} / {self.scaffolds_removed} / {self.active_scaffolds} |",
            f"| Sneak Placements | {self.sneak_placements} |",
            f"| LLM Rescue Turns | {self.llm_rescue_turns} |",
            f"| Elapsed | {self.elapsed_ms} ms |",
        ]
        if self.blocked_reason or self.blocked_target:
            lines.append(f"| Blocked Reason | `{self.blocked_reason}` ({self.blocked_target}) |")
        if self.placed_by_phase:
            phase_str = ", ".join(f"{k}={v}" for k, v in self.placed_by_phase.items())
            lines.append(f"| Placed by Phase | {phase_str} |")
        if self.legacy_y_layer is not None:
            lines.extend([
                "",
                "### 4-Phase Reach-Cluster vs Legacy Y-Layer",
                f"- 4-Phase Travel Distance: **{self.travel_distance:.2f}** ({self.elapsed_ms} ms)",
                f"- Legacy Y-Layer Travel Distance: **{self.legacy_y_layer['travel_distance']:.2f}** "
                f"(status=`{self.legacy_y_layer['status']}`, {self.legacy_y_layer['elapsed_ms']} ms)",
                f"- Travel Distance Reduction: **{self.travel_distance_reduction_percent:.2f}%**",
            ])
        if self.shortage_stage is not None:
            restocked_status = self.restocked_stage["status"] if self.restocked_stage else "N/A"
            restocked_passed = self.restocked_stage["passed"] if self.restocked_stage else False
            lines.extend([
                "",
                "### Defer-on-Shortage Top-Out Verification",
                f"- Topped Out Under Shortage: `{self.topped_out_under_shortage}`",
                f"- Deferred Furnishing Count: {self.deferred_shortage_count}",
                f"- Restocked Completion: `{restocked_status}` (passed=`{restocked_passed}`)",
            ])
        return "\n".join(lines) + "\n"


def _sanitize_building_id(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_.-]+", "_", name.lower()).strip("_.-")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"sim_{cleaned}" if cleaned else "sim_building"
    return cleaned[:64]


def _load_building(building_or_path: Building | Path | str) -> Building:
    if isinstance(building_or_path, Building):
        raw = building_or_path
    else:
        path = Path(building_or_path)
        if path.is_dir():
            candidate = path / "building.json"
            if not candidate.is_file():
                raise FileNotFoundError(f"No building.json found in directory {path}")
            raw = Building.read(candidate)
        else:
            suffix = path.suffix.lower()
            if suffix in {".schem", ".schematic"}:
                raw = read_sponge_schem(path)
            elif suffix == ".nbt":
                raw = read_structure_nbt(path)
            else:
                raw = Building.read(path)

    filtered = Building(
        raw.name,
        minecraft_version=raw.minecraft_version,
        data_version=raw.data_version,
    )
    for pos, blk in raw.blocks.items():
        if blk.state.block_id in _AIR_IDS:
            continue
        filtered.blocks[pos] = blk
    if not filtered.blocks:
        raise ValueError(f"Building {raw.name!r} contains no non-air target blocks.")
    return filtered


def _is_door(block_id: str) -> bool:
    path = block_id.split(":", 1)[-1].lower()
    return path == "door" or path.endswith("_door")


def _is_double_high(block_id: str) -> bool:
    return _is_door(block_id) or block_id in _DOUBLE_HIGH_IDS


def _required_items_for_state(state: BlockState) -> list[tuple[str, int]]:
    block_id = state.block_id
    if block_id in _AIR_IDS:
        return []
    props = dict(state.properties)
    if _is_double_high(block_id) and props.get("half") == "upper":
        return []

    namespace, _, path = block_id.partition(":")
    if not path:
        namespace, path = "minecraft", block_id

    if path.startswith("potted_"):
        plant = path[len("potted_"):]
        if plant == "azalea_bush":
            plant = "azalea"
        elif plant == "flowering_azalea_bush":
            plant = "flowering_azalea"
        return [("minecraft:flower_pot", 1), (f"{namespace}:{plant}", 1)]

    if block_id in _WALL_TORCH_TO_ITEM:
        return [(_WALL_TORCH_TO_ITEM[block_id], 1)]

    units = 2 if (path.endswith("_slab") and props.get("type") == "double") else 1
    return [(block_id, units)]


def compute_required_inventory(building: Building, *, scaffold_dirt: int = _SCAFFOLD_DIRT_STOCK) -> dict[str, int]:
    """Compute exact survival material requirements matching Java SimBlockState accounting."""
    totals: Counter[str] = Counter()
    for block in building.blocks.values():
        for item_id, count in _required_items_for_state(block.state):
            totals[item_id] += count
    totals["minecraft:dirt"] += max(0, scaffold_dirt)
    totals["minecraft:iron_pickaxe"] = max(totals["minecraft:iron_pickaxe"], 1)
    totals["minecraft:iron_axe"] = max(totals["minecraft:iron_axe"], 1)
    return dict(sorted(totals.items()))


def _pack_items_into_chests(item_totals: dict[str, int]) -> list[dict[str, int]]:
    """Split required items across survival 27-slot chests without exceeding stack capacity."""
    chests: list[dict[str, int]] = []
    current_items: dict[str, int] = {}
    used_slots = 0

    for item_id, total_count in item_totals.items():
        if total_count <= 0:
            continue
        stack_size = 1 if item_id in _NON_STACKABLE_TOOLS else _MAX_STACK_SIZE
        remaining = total_count
        while remaining > 0:
            free_slots = _CHEST_SLOTS - used_slots
            if free_slots <= 0:
                chests.append(current_items)
                current_items = {}
                used_slots = 0
                free_slots = _CHEST_SLOTS
            max_fit = free_slots * stack_size
            take = min(remaining, max_fit)
            slots_needed = math.ceil(take / stack_size)
            current_items[item_id] = current_items.get(item_id, 0) + take
            used_slots += slots_needed
            remaining -= take

    if current_items or not chests:
        chests.append(current_items)
    return chests


def _build_chest_positions(
    count: int,
    *,
    min_x: int,
    max_x: int,
    min_z: int,
    max_z: int,
    ground_y: int,
    origin: Position,
    pad: int,
) -> tuple[list[Position], int]:
    """Place chests along the clear exterior perimeter with cardinal standing room around every chest."""
    ox, oy, oz = origin
    chest_world_y = oy + ground_y + 1
    effective_pad = pad

    while True:
        positions: list[Position] = []
        # North perimeter row (z = min_z - 6), spaced by 2 blocks so all 4 cardinal sides remain open.
        north_z = oz + min_z - 6
        x_start = ox + min_x - effective_pad + 2
        x_end = ox + max_x + effective_pad - 2
        for wx in range(x_start, x_end + 1, 2):
            positions.append((wx, chest_world_y, north_z))
            if len(positions) >= count:
                return positions, effective_pad

        # Overflow onto south perimeter row (z = max_z + 6), also with full cardinal clearance.
        south_z = oz + max_z + 6
        for wx in range(x_start, x_end + 1, 2):
            positions.append((wx, chest_world_y, south_z))
            if len(positions) >= count:
                return positions, effective_pad

        effective_pad += 4


def synthesize_sim_fixtures(
    building: Building,
    *,
    ground_y: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Build deterministic flat terrain, Plan Contract v2 blueprint, and survival chest inventory fixtures."""
    (min_x, min_y, min_z), (max_x, max_y, max_z) = building.bounds()
    effective_ground_y = (min_y - 1) if ground_y is None else int(ground_y)

    origin: Position = (0, 64, 0) if -100 <= min_y <= 200 else (0, 0, 0)
    ox, oy, oz = origin

    item_totals = compute_required_inventory(building)
    chest_bags = _pack_items_into_chests(item_totals)
    chest_positions, pad = _build_chest_positions(
        len(chest_bags),
        min_x=min_x,
        max_x=max_x,
        min_z=min_z,
        max_z=max_z,
        ground_y=effective_ground_y,
        origin=origin,
        pad=8,
    )

    rel_min_x = min_x - pad
    rel_max_x = max_x + pad
    rel_min_z = min_z - pad
    rel_max_z = max_z + pad
    rel_min_y = min(effective_ground_y - 3, min_y - 4)
    rel_max_y = max(max_y, effective_ground_y + 1) + 6

    span_x = rel_max_x - rel_min_x + 1
    span_z = rel_max_z - rel_min_z + 1

    spawn_local_x = (min_x + max_x) // 2
    spawn_local_z = min_z - 4
    spawn_world = [ox + spawn_local_x, oy + effective_ground_y + 1, oz + spawn_local_z]

    area_min = [ox + rel_min_x, oy + rel_min_y, oz + rel_min_z]
    area_max = [ox + rel_max_x, oy + rel_max_y, oz + rel_max_z]
    area_size = [
        area_max[0] - area_min[0] + 1,
        area_max[1] - area_min[1] + 1,
        area_max[2] - area_min[2] + 1,
    ]

    terrain_snapshot: dict[str, Any] = {
        "min": [rel_min_x, rel_min_y, rel_min_z],
        "max": [rel_max_x, rel_max_y, rel_max_z],
        "surface_y": [[effective_ground_y] * span_x for _ in range(span_z)],
        "surface_block": [["minecraft:grass_block"] * span_x for _ in range(span_z)],
        "solid_depth_capped_at_5": [[3] * span_x for _ in range(span_z)],
        "standable": ["+" * span_x for _ in range(span_z)],
        "features": [],
        "feature_counts": {},
        "npc_spawn": spawn_world,
        "unknown_columns": 0,
        "min_surface_y": effective_ground_y,
        "max_surface_y": effective_ground_y,
        "relief": 0,
        "worksite_mode": "flat",
        "site": {
            "origin": list(origin),
            "area": {"min": area_min, "max": area_max},
            "area_size": area_size,
            "spawn": spawn_world,
            "player": spawn_world,
            "direction": "north",
            "reference_relief": 0,
        },
        "existing_blocks": [],
    }

    contracts = infer_step_contracts(building)
    blueprint = make_plan(
        building,
        building_id=_sanitize_building_id(building.name),
        version=1,
        origin=origin,
        rotation=0,
        schema_version=2,
        step_contracts=contracts,
    )
    if effective_ground_y >= min_y:
        excavation = [
            [x, y, z]
            for (x, y, z) in sorted(building.blocks, key=lambda p: (p[1], p[2], p[0]))
            if y <= effective_ground_y
        ]
        if excavation:
            blueprint["terrain"] = {"excavation": excavation}

    containers = [
        {"position": list(pos), "items": bag}
        for pos, bag in zip(chest_positions, chest_bags)
    ]
    max_chest_dist = max(
        (
            max(abs(pos[0] - spawn_world[0]), abs(pos[2] - spawn_world[2]))
            for pos in chest_positions
        ),
        default=8,
    )
    inventory_snapshot: dict[str, Any] = {
        "scan_radius": max(16, max_chest_dist + 4),
        "scan_center": spawn_world,
        "origin": list(origin),
        "mode": "survival",
        "warehouse_approved": True,
        "containers_count": len(containers),
        "containers": containers,
    }
    return terrain_snapshot, blueprint, inventory_snapshot


def _ensure_sim_runtime() -> tuple[Path, str]:
    global _COMPILED_RUNTIME_CACHE
    pure_sources = [src for src in java_offline_test.offline_pure_sources() if src.is_file()]
    fingerprint = tuple((str(src), src.stat().st_mtime_ns) for src in pure_sources)
    if _COMPILED_RUNTIME_CACHE is not None and _COMPILED_RUNTIME_CACHE[0] == fingerprint:
        return _COMPILED_RUNTIME_CACHE[1], _COMPILED_RUNTIME_CACHE[2]

    jdk = java_offline_test.find_java_home()
    exe_suffix = ".exe" if os.name == "nt" else ""
    javac = jdk / "bin" / f"javac{exe_suffix}"
    java = jdk / "bin" / f"java{exe_suffix}"
    jars = java_offline_test.offline_classpath_jars()
    main_dirs = java_offline_test.ensure_main_classes(javac, jars)
    run_cp = os.pathsep.join([*(str(d) for d in main_dirs), *(str(j) for j in jars)])
    _COMPILED_RUNTIME_CACHE = (fingerprint, java, run_cp)
    return java, run_cp


def _parse_metrics_dict(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": raw["status"],
        "passed": bool(raw["passed"]),
        "target_blocks": int(raw["targetBlocks"]),
        "placed_blocks": int(raw["placedBlocks"]),
        "cleared_blocks": int(raw.get("clearedBlocks", 0)),
        "supply_trips": int(raw["supplyTrips"]),
        "travel_distance": float(raw["travelDistance"]),
        "scaffolds_placed": int(raw["scaffoldsPlaced"]),
        "scaffolds_removed": int(raw["scaffoldsRemoved"]),
        "active_scaffolds": int(raw["activeScaffolds"]),
        "sneak_placements": int(raw["sneakPlacements"]),
        "furniture_swallowed_events": int(raw.get("furnitureSwallowedEvents", 0)),
        "llm_rescue_turns": int(raw["llmRescueTurns"]),
        "world_verified": bool(raw["worldVerified"]),
        "blocked_target": raw.get("blockedTarget"),
        "blocked_reason": raw.get("blockedReason"),
        "elapsed_ms": int(raw["elapsedMs"]),
        "placed_by_phase": {str(k): int(v) for k, v in (raw.get("placedByPhase") or {}).items()},
    }


def _parse_report(name: str, raw: dict[str, Any]) -> SimRunReport:
    base = _parse_metrics_dict(raw)
    legacy_raw = raw.get("legacyYLayer")
    legacy_parsed = _parse_metrics_dict(legacy_raw) if isinstance(legacy_raw, dict) else None
    reduction = (
        float(raw["travelDistanceReductionPercent"])
        if raw.get("travelDistanceReductionPercent") is not None
        else None
    )

    shortage_raw = raw.get("shortageStage")
    shortage_parsed: dict[str, Any] | None = None
    topped_out: bool | None = None
    deferred_count: int | None = None
    restocked_parsed: dict[str, Any] | None = None
    if isinstance(shortage_raw, dict):
        raw_topped = shortage_raw.get("toppedOutUnderShortage")
        topped_out = None if raw_topped is None else bool(raw_topped)
        raw_deferred = shortage_raw.get("deferredShortageCount")
        deferred_count = 0 if raw_deferred is None else int(raw_deferred)
        restocked_raw = shortage_raw.get("restockedStage")
        if isinstance(restocked_raw, dict):
            restocked_parsed = _parse_metrics_dict(restocked_raw)
        shortage_parsed = {
            "topped_out_under_shortage": topped_out,
            "deferred_shortage_count": deferred_count,
            "status": shortage_raw["status"],
            "blocked_reason": shortage_raw.get("blockedReason"),
            "blocked_target": shortage_raw.get("blockedTarget"),
            "target_blocks": int(shortage_raw["targetBlocks"]),
            "placed_blocks": int(shortage_raw["placedBlocks"]),
            "active_scaffolds": int(shortage_raw["activeScaffolds"]),
            "elapsed_ms": int(shortage_raw["elapsedMs"]),
            "withheld_items": dict(shortage_raw.get("withheldItems") or {}),
            "restocked_completed": bool(shortage_raw.get("restockedCompleted", False)),
            "restocked_stage": restocked_parsed,
        }

    return SimRunReport(
        name=name,
        status=base["status"],
        passed=base["passed"],
        target_blocks=base["target_blocks"],
        placed_blocks=base["placed_blocks"],
        cleared_blocks=base["cleared_blocks"],
        supply_trips=base["supply_trips"],
        travel_distance=base["travel_distance"],
        scaffolds_placed=base["scaffolds_placed"],
        scaffolds_removed=base["scaffolds_removed"],
        active_scaffolds=base["active_scaffolds"],
        sneak_placements=base["sneak_placements"],
        furniture_swallowed_events=base["furniture_swallowed_events"],
        llm_rescue_turns=base["llm_rescue_turns"],
        world_verified=base["world_verified"],
        blocked_target=base["blocked_target"],
        blocked_reason=base["blocked_reason"],
        elapsed_ms=base["elapsed_ms"],
        placed_by_phase=base["placed_by_phase"],
        legacy_y_layer=legacy_parsed,
        travel_distance_reduction_percent=reduction,
        shortage_stage=shortage_parsed,
        topped_out_under_shortage=topped_out,
        deferred_shortage_count=deferred_count,
        restocked_stage=restocked_parsed,
    )


def simulate_building(
    building_or_path: Building | Path | str,
    *,
    ground_y: int | None = None,
    compare_legacy: bool = False,
    test_shortage: bool = False,
) -> SimRunReport:
    """Verify any Building, project directory, building.json, .schem, or .nbt in headless Java."""
    building = _load_building(building_or_path)
    terrain_snapshot, blueprint, inventory_snapshot = synthesize_sim_fixtures(
        building,
        ground_y=ground_y,
    )
    java_exe, run_cp = _ensure_sim_runtime()

    tmp_root = java_offline_test.CACHE / "tmp"
    home_dir = java_offline_test.CACHE / "home"
    tmp_root.mkdir(parents=True, exist_ok=True)
    home_dir.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix="sim_batch_", dir=tmp_root) as work_dir_str:
        work_dir = Path(work_dir_str)
        terrain_path = work_dir / "terrain_snapshot.json"
        blueprint_path = work_dir / "blueprint.json"
        inventory_path = work_dir / "inventory_snapshot.json"
        out_path = work_dir / "result.json"

        write_json(terrain_path, terrain_snapshot, compact=True)
        write_json(blueprint_path, blueprint, compact=True)
        write_json(inventory_path, inventory_snapshot, compact=True)

        cmd = [
            str(java_exe),
            "-ea",
            f"-Duser.home={home_dir}",
            f"-Djava.io.tmpdir={tmp_root}",
            "-cp",
            run_cp,
            "dev.mcaibuilder.bridge.sim.SimBatchCli",
            "--terrain",
            str(terrain_path),
            "--blueprint",
            str(blueprint_path),
            "--inventory",
            str(inventory_path),
            "--out",
            str(out_path),
        ]
        if compare_legacy:
            cmd.append("--compare-legacy")
        if test_shortage:
            cmd.append("--test-shortage")

        env = dict(os.environ)
        env.pop("JAVA_TOOL_OPTIONS", None)
        proc = subprocess.run(
            cmd,
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"SimBatchCli failed (exit={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        raw = json.loads(out_path.read_text(encoding="utf-8"))
        return _parse_report(building.name, raw)


def main() -> int:
    parser = ArgumentParser(description="Run headless Java embodied construction simulation on a building.")
    parser.add_argument("target", type=Path, help="Project directory, building.json, .schem, or .nbt file.")
    parser.add_argument("--ground-y", type=int, default=None, help="Optional flat ground surface Y in local coordinates.")
    parser.add_argument("--compare-legacy", action="store_true", help="Also run LEGACY_Y_LAYER comparison.")
    parser.add_argument("--test-shortage", action="store_true", help="Verify defer-on-shortage top-out and restock.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON instead of Markdown.")
    args = parser.parse_args()

    report = simulate_building(
        args.target,
        ground_y=args.ground_y,
        compare_legacy=args.compare_legacy,
        test_shortage=args.test_shortage,
    )
    if args.as_json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(report.to_markdown(), end="")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
