package dev.mcaibuilder.bridge.sim;

import java.util.ArrayDeque;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;

/**
 * Pure structural physics validator (gravity bottom-support + bounded cantilever/overhang span)
 * and automatic ground-cover vegetation/snow clearance planner (zero Minecraft/fastutil dependency).
 */
public final class SimPhysics {
    public static final int DEFAULT_MAX_CANTILEVER_SPAN = 10;

    private static final Set<String> GRAVITY_PATHS = Set.of(
            "sand", "red_sand", "gravel", "suspicious_sand", "suspicious_gravel",
            "anvil", "chipped_anvil", "damaged_anvil", "dragon_egg"
    );

    private static final Set<String> REPLACEABLE_COVER_PATHS = Set.of(
            "grass", "short_grass", "tall_grass", "fern", "large_fern",
            "dead_bush", "bush", "snow",
            "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet",
            "red_tulip", "orange_tulip", "white_tulip", "pink_tulip",
            "oxeye_daisy", "cornflower", "lily_of_the_valley", "torchflower",
            "sunflower", "lilac", "rose_bush", "peony", "pitcher_plant",
            "goldenrod", "clover", "wildflower", "sprouts", "cattail", "reed",
            "lavender", "violet", "white_lavender", "icy_iris", "pink_daffodil", "pink_hibiscus",
            "glow_lichen", "vine"
    );

    private SimPhysics() {}

    @FunctionalInterface
    public interface SturdyTerrainCheck {
        boolean isSturdyTerrain(SimPos neighborPos, SimFace faceTowardTarget);
    }

    public record ClearancePlan(Map<SimPos, SimBlockState> toClear,
                                Set<SimPos> autoMergedCover,
                                Map<SimPos, String> obstacles) {}

    public static boolean isGravityBlockId(String blockId) {
        if (blockId == null || blockId.isEmpty()) {
            return false;
        }
        int colon = blockId.indexOf(':');
        String path = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        return GRAVITY_PATHS.contains(path) || path.endsWith("_concrete_powder");
    }

    public static boolean isReplaceableGroundCoverId(String blockId) {
        if (blockId == null || blockId.isEmpty()) {
            return false;
        }
        int colon = blockId.indexOf(':');
        String path = colon >= 0 ? blockId.substring(colon + 1) : blockId;
        return REPLACEABLE_COVER_PATHS.contains(path);
    }

    public static Map<SimPos, String> checkStructuralSupport(Map<SimPos, SimBlockState> planned,
                                                             Set<SimPos> cleared,
                                                             SturdyTerrainCheck terrainCheck,
                                                             int maxCantileverSpan) {
        Map<SimPos, String> violations = new LinkedHashMap<>();
        if (planned.isEmpty()) {
            return violations;
        }

        // Step 1: Gravity blocks must have solid bottom support directly below.
        Set<SimPos> invalidGravity = new HashSet<>();
        boolean changed = true;
        while (changed) {
            changed = false;
            for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
                SimPos pos = entry.getKey();
                SimBlockState state = entry.getValue();
                if (!state.isGravityBlock() || invalidGravity.contains(pos)) {
                    continue;
                }
                SimPos below = pos.below();
                boolean supportedBelow;
                SimBlockState plannedBelow = planned.get(below);
                if (plannedBelow != null) {
                    supportedBelow = !invalidGravity.contains(below)
                            && !plannedBelow.isPassable()
                            && (plannedBelow.isFaceSturdy(SimFace.UP) || plannedBelow.collisionMaxY() >= 1.0);
                } else {
                    supportedBelow = !cleared.contains(below) && terrainCheck.isSturdyTerrain(below, SimFace.UP);
                }
                if (!supportedBelow) {
                    invalidGravity.add(pos);
                    violations.put(pos, "gravity_block_unsupported");
                    changed = true;
                }
            }
        }

        // Step 2: 0-1 BFS from terrain-grounded blocks measuring horizontal cantilever span.
        Map<SimPos, Integer> span = new HashMap<>(planned.size() * 2);
        ArrayDeque<SimPos> deque = new ArrayDeque<>();

        for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
            SimPos pos = entry.getKey();
            if (invalidGravity.contains(pos)) {
                continue;
            }
            SimBlockState state = entry.getValue();
            boolean grounded = false;
            SimPos below = pos.below();
            if (!planned.containsKey(below) && !cleared.contains(below)
                    && terrainCheck.isSturdyTerrain(below, SimFace.UP)) {
                grounded = true;
            } else if (!state.isGravityBlock()) {
                for (SimFace side : SimFace.HORIZONTAL) {
                    SimPos neighbor = pos.relative(side);
                    if (!planned.containsKey(neighbor) && !cleared.contains(neighbor)
                            && terrainCheck.isSturdyTerrain(neighbor, side.opposite())) {
                        grounded = true;
                        break;
                    }
                }
                if (!grounded && state.isLight() && "true".equals(state.properties().get("hanging"))) {
                    SimPos above = pos.above();
                    if (!planned.containsKey(above) && !cleared.contains(above)
                            && terrainCheck.isSturdyTerrain(above, SimFace.DOWN)) {
                        grounded = true;
                    }
                }
            }
            if (grounded) {
                span.put(pos, 0);
                deque.addFirst(pos);
            }
        }

        while (!deque.isEmpty()) {
            SimPos cur = deque.removeFirst();
            int curSpan = span.get(cur);
            for (SimFace dir : SimFace.values()) {
                SimPos next = cur.relative(dir);
                SimBlockState nextState = planned.get(next);
                if (nextState == null || invalidGravity.contains(next)) {
                    continue;
                }
                if (nextState.isGravityBlock() && dir != SimFace.UP) {
                    continue;
                }
                int stepCost = dir.isVertical() ? 0 : 1;
                int nextSpan = curSpan + stepCost;
                Integer known = span.get(next);
                if (known == null || nextSpan < known) {
                    span.put(next, nextSpan);
                    if (stepCost == 0) {
                        deque.addFirst(next);
                    } else {
                        deque.addLast(next);
                    }
                }
            }
        }

        for (SimPos pos : planned.keySet()) {
            if (violations.containsKey(pos)) {
                continue;
            }
            Integer s = span.get(pos);
            if (s == null) {
                violations.put(pos, "terrain_unsupported");
            } else if (s > maxCantileverSpan) {
                violations.put(pos, "cantilever_span_exceeded");
            }
        }
        return violations;
    }

    public static ClearancePlan planClearance(VoxelWorldView world,
                                              Map<SimPos, SimBlockState> planned,
                                              Set<SimPos> explicitExcavation) {
        Map<SimPos, SimBlockState> toClear = new LinkedHashMap<>();
        Set<SimPos> autoMerged = new HashSet<>();
        Map<SimPos, String> obstacles = new LinkedHashMap<>();

        if (explicitExcavation != null) {
            for (SimPos pos : explicitExcavation) {
                if (!world.canBuildAt(pos)) {
                    obstacles.put(pos, world.isProtectedFacility(pos) ? "protected_facility" : "outside_worksite");
                    continue;
                }
                SimBlockState actual = world.getBlock(pos);
                SimBlockState target = planned.get(pos);
                if (actual.isAir() || (target != null && ConnectedStateMatcher.matches(actual, target))) {
                    continue;
                }
                if (actual.isLiquid() || actual.isHazard()) {
                    obstacles.put(pos, "hazardous_terrain");
                    continue;
                }
                addWithPairedPlant(world, pos, actual, toClear, false, autoMerged);
            }
        }

        for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
            SimPos pos = entry.getKey();
            SimBlockState desired = entry.getValue();
            inspectTargetCell(world, pos, desired, toClear, autoMerged, obstacles);
            if (desired.isPairedLower()) {
                inspectTargetCell(world, pos.above(),
                        SimBlockState.of(desired.id(), Map.of("half", "upper")),
                        toClear, autoMerged, obstacles);
            }
        }

        return new ClearancePlan(toClear, autoMerged, obstacles);
    }

    private static void inspectTargetCell(VoxelWorldView world, SimPos pos, SimBlockState desired,
                                          Map<SimPos, SimBlockState> toClear,
                                          Set<SimPos> autoMerged,
                                          Map<SimPos, String> obstacles) {
        if (!world.canBuildAt(pos)) {
            obstacles.putIfAbsent(pos, world.isProtectedFacility(pos) ? "protected_facility" : "outside_worksite");
            return;
        }
        if (toClear.containsKey(pos)) {
            return;
        }
        SimBlockState actual = world.getBlock(pos);
        if (actual.isAir() || ConnectedStateMatcher.matches(actual, desired)) {
            return;
        }
        if (actual.isLiquid() || actual.isHazard()) {
            obstacles.putIfAbsent(pos, "hazardous_terrain");
            return;
        }
        if (actual.isReplaceableGroundCover()) {
            addWithPairedPlant(world, pos, actual, toClear, true, autoMerged);
            return;
        }
        obstacles.putIfAbsent(pos, "excavation_required");
    }

    private static void addWithPairedPlant(VoxelWorldView world, SimPos pos, SimBlockState actual,
                                           Map<SimPos, SimBlockState> toClear,
                                           boolean markAuto, Set<SimPos> autoMerged) {
        if (actual.isDoubleHigh() && !actual.isDoor()) {
            SimPos lower = actual.isUpperHalf() ? pos.below() : pos;
            SimPos upper = lower.above();
            if (world.canBuildAt(lower) && !world.getBlock(lower).isAir()) {
                toClear.put(lower, world.getBlock(lower));
                if (markAuto) {
                    autoMerged.add(lower);
                }
            }
            if (world.canBuildAt(upper) && world.getBlock(upper).id().equals(actual.id())) {
                toClear.put(upper, world.getBlock(upper));
                if (markAuto) {
                    autoMerged.add(upper);
                }
            }
        } else {
            toClear.put(pos, actual);
            if (markAuto) {
                autoMerged.add(pos);
            }
        }
    }
}
