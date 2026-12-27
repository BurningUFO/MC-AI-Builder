package dev.mcaibuilder.bridge;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.function.Consumer;

record ChangeReview(JsonObject report, List<WorkStep> steps, int conflicts) {
    private static final BlockState AIR = Blocks.AIR.defaultBlockState();

    static ChangeReview inspect(ServerLevel level, BuildSite site, BuildPlan old, BuildPlan next,
                                SiteSnapshot snapshot, Consumer<WorkStep> checkSafety) {
        return inspect(level, site, old, next, snapshot, null, true, Set.of(), Map.of(), checkSafety);
    }

    static ChangeReview inspect(ServerLevel level, BuildSite site, BuildPlan old, BuildPlan next,
                                SiteSnapshot snapshot, Set<BlockPos> temporaryScaffolds,
                                Consumer<WorkStep> checkSafety) {
        return inspect(level, site, old, next, snapshot, null, true, temporaryScaffolds, Map.of(), checkSafety);
    }

    static ChangeReview inspect(ServerLevel level, BuildSite site, BuildPlan old, BuildPlan next,
                                SiteSnapshot snapshot, Set<Block> palette, boolean baseCompleted,
                                Set<BlockPos> temporaryScaffolds,
                                Map<BlockPos, String> structuralViolations,
                                Consumer<WorkStep> checkSafety) {
        Set<BlockPos> positions = new TreeSet<>(BuildPlan.BUILD_ORDER);
        positions.addAll(old.byPosition().keySet());
        positions.addAll(next.byPosition().keySet());
        Map<String, Integer> counts = new LinkedHashMap<>();
        for (String key : List.of("keep", "add", "remove", "replace", "conflict")) {
            counts.put(key, 0);
        }
        JsonArray changes = new JsonArray();
        List<WorkStep> removals = new ArrayList<>();
        List<WorkStep> placements = new ArrayList<>();
        boolean allowProjectBlocks = old.sourceProject() != null || next.sourceProject() != null;
        for (BlockPos pos : positions) {
            BuildPlan.Target wanted = next.at(pos);
            BlockState actual = temporaryScaffolds.contains(pos) ? AIR : level.getBlockState(pos);
            BlockState desired = goal(wanted);
            boolean owned = ownsCell(level, snapshot, old, palette, allowProjectBlocks, pos, actual);
            boolean unchanged = cellUnchanged(level, snapshot, old, next, palette, allowProjectBlocks, baseCompleted,
                    temporaryScaffolds, pos, wanted, actual, desired);
            if (wanted == null && !owned) {
                continue;
            }
            String reason = wanted != null ? structuralViolations.get(pos) : null;
            String category;
            WorkStep removal = null;
            WorkStep placement = null;
            if (!unchanged) {
                if (!actual.isAir()) {
                    var previous = new BuildPlan.Target(next.localPosition(pos), pos, actual, actual.getBlock().asItem());
                    removal = owned ? new WorkStep(previous, actual, true) : WorkStep.clear(next, pos, actual);
                }
                if (wanted != null) {
                    placement = new WorkStep(wanted, AIR, false);
                }
                try {
                    if (removal != null) {
                        checkSafety.accept(removal);
                    }
                    if (placement != null) {
                        checkSafety.accept(placement);
                    }
                } catch (Wire.Problem problem) {
                    if (reason == null) {
                        reason = problem.code;
                    }
                }
            }
            if (reason != null) {
                category = "conflict";
            } else if (unchanged) {
                category = "keep";
            } else if (actual.isAir()) {
                category = "add";
                placements.add(placement);
            } else {
                category = wanted == null ? "remove" : "replace";
                removals.add(removal);
                if (placement != null) {
                    placements.add(placement);
                }
            }
            counts.merge(category, 1, Integer::sum);
            JsonObject row = new JsonObject();
            row.addProperty("category", category);
            row.add("local", Wire.position(next.localPosition(pos)));
            row.add("world", Wire.position(pos));
            row.add("old", Wire.state(goal(old.at(pos))));
            row.add("actual", Wire.state(actual));
            row.add("desired", Wire.state(desired));
            if (next.terrain() != null && next.rotation() != net.minecraft.world.level.block.Rotation.NONE) {
                row.add("local_actual", Wire.state(actual.rotate(next.inverseRotation())));
                row.add("local_desired", Wire.state(desired.rotate(next.inverseRotation())));
            }
            row.addProperty("npc_owned", owned);
            if (reason != null) {
                row.addProperty("reason", reason);
            }
            changes.add(row);
        }

        Set<BlockPos> removedSupports = removals.stream().map(WorkStep::pos).collect(java.util.stream.Collectors.toSet());
        for (BuildPlan.Target target : next.targets()) {
            if (target.light() && removedSupports.contains(target.attachment())
                    && ConstructionService.matches(level.getBlockState(target.world()), target.state())
                    && removals.stream().noneMatch(step -> step.pos().equals(target.world()))) {
                placements.add(new WorkStep(target, AIR, false));
            }
        }
        removals.sort(Comparator.comparing(WorkStep::pos, BuildPlan.BUILD_ORDER.reversed()));
        placements.sort(next.revisionPlacementOrder());
        removals.addAll(placements);
        JsonObject totals = new JsonObject();
        counts.forEach(totals::addProperty);
        JsonObject report = new JsonObject();
        report.addProperty("change_id", next.id().toString());
        report.addProperty("base_job_id", old.id().toString());
        report.add("old_version", old.versionInfo());
        report.add("new_version", next.versionInfo());
        report.add("approved_area", site.area().json());
        if (site.worldCopy()) {
            report.addProperty("authorization", site.scope().toString());
            report.addProperty("dimension", level.dimension().location().toString());
            report.add("covered_grass", BuildTerrain.coveredGrass(level, site, next, level::getBlockState));
        }
        report.add("counts", totals);
        report.add("changes", changes);
        return new ChangeReview(report, List.copyOf(removals), counts.get("conflict"));
    }

    private static boolean cellUnchanged(ServerLevel level, SiteSnapshot snapshot,
                                         BuildPlan old, BuildPlan next, Set<Block> palette,
                                         boolean allowProjectBlocks, boolean baseCompleted,
                                         Set<BlockPos> temporaryScaffolds, BlockPos pos,
                                         BuildPlan.Target wanted, BlockState actual, BlockState desired) {
        if (!singleCellMatches(snapshot, old, next, baseCompleted, pos, wanted, actual, desired)) {
            return false;
        }
        if (wanted != null && (wanted.paired() || wanted.upper())) {
            BlockPos partnerPos = wanted.upper() ? pos.below() : pos.above();
            BuildPlan.Target partnerWanted = next.at(partnerPos);
            if (partnerWanted != null) {
                BlockState partnerActual = temporaryScaffolds.contains(partnerPos) ? AIR : level.getBlockState(partnerPos);
                if (!singleCellMatches(snapshot, old, next, baseCompleted, partnerPos,
                        partnerWanted, partnerActual, goal(partnerWanted))) {
                    return false;
                }
            }
        }
        return true;
    }

    private static boolean singleCellMatches(SiteSnapshot snapshot, BuildPlan old, BuildPlan next,
                                             boolean baseCompleted, BlockPos pos,
                                             BuildPlan.Target wanted, BlockState actual, BlockState desired) {
        if (wanted != null ? wanted.matches(actual) : ConstructionService.matches(actual, desired)) {
            return true;
        }
        if (wanted != null && wanted.replica()
                && actual.getBlock() instanceof net.minecraft.world.level.block.DoorBlock
                && (snapshot.ownsBlockState(pos, actual, old)
                    || (wanted.upper() && snapshot.ownsBlock(pos.below(), actual.getBlock(), old)))
                && ProjectBlocks.alignDoorOpen(actual, desired) == desired) {
            return true;
        }
        return baseCompleted && next.terrain() == null && next.localized()
                && ConstructionService.matches(goal(old.at(pos)), desired);
    }

    static boolean ownsCell(ServerLevel level, SiteSnapshot snapshot, BuildPlan old, Set<Block> palette,
                            boolean allowProjectBlocks, BlockPos pos, BlockState actual) {
        if (actual == null || actual.isAir() || Clearance.managed(actual) || !actual.getFluidState().isEmpty()) {
            return false;
        }
        boolean allowedRemoval = palette == null || palette.contains(actual.getBlock())
                || (allowProjectBlocks && ProjectBlocks.allowed(actual));
        if (!allowedRemoval) {
            return false;
        }
        if (snapshot.ownsBlockState(pos, actual, old)) {
            return true;
        }
        if (ProjectBlocks.upper(actual)) {
            BlockState lower = level.getBlockState(pos.below());
            return lower.is(actual.getBlock()) && snapshot.ownsBlockState(pos.below(), lower, old);
        }
        return false;
    }

    private static BlockState goal(BuildPlan.Target target) {
        return target == null ? AIR : target.state();
    }
}
