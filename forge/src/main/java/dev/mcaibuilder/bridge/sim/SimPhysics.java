package dev.mcaibuilder.bridge.sim;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Pure structural physics validator (gravity bottom-support, non-load-bearing exclusion, floor/wall/ceiling
 * attachment survival, single-sided cantilever cap vs dual-end arch/truss bridging) and automatic ground-cover
 * vegetation/snow clearance planner (zero Minecraft/fastutil dependency).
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

    public static int maxDualEndArchSpan(int maxCantileverSpan) {
        if (maxCantileverSpan <= 0) {
            return 0;
        }
        return 2 * maxCantileverSpan + Math.max(2, (maxCantileverSpan * 2) / 5);
    }

    public static Map<SimPos, String> checkStructuralSupport(Map<SimPos, SimBlockState> planned,
                                                             Set<SimPos> cleared,
                                                             SturdyTerrainCheck terrainCheck,
                                                             int maxCantileverSpan) {
        Map<SimPos, String> violations = new LinkedHashMap<>();
        if (planned.isEmpty()) {
            return violations;
        }

        // Step 1: Gravity blocks must have solid load-bearing bottom support directly below.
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
                            && plannedBelow.isLoadBearing()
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

        // Step 2: 0-1 BFS over LOAD-BEARING blocks ONLY from terrain-grounded anchors.
        Map<SimPos, Integer> span = new HashMap<>(planned.size() * 2);
        ArrayDeque<SimPos> deque = new ArrayDeque<>();

        for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
            SimPos pos = entry.getKey();
            SimBlockState state = entry.getValue();
            if (invalidGravity.contains(pos) || !state.isLoadBearing()) {
                continue;
            }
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
                if (nextState == null || invalidGravity.contains(next) || !nextState.isLoadBearing()) {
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

        // Label 6-connected grounded abutment components (all load-bearing blocks with span == 0).
        Map<SimPos, Integer> abutmentId = null;
        int maxArchSpan = maxDualEndArchSpan(maxCantileverSpan);

        for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
            SimPos pos = entry.getKey();
            SimBlockState state = entry.getValue();
            if (violations.containsKey(pos) || !state.isLoadBearing()) {
                continue;
            }
            Integer s = span.get(pos);
            if (s == null) {
                violations.put(pos, "terrain_unsupported");
            } else if (s > maxCantileverSpan) {
                if (abutmentId == null) {
                    abutmentId = computeGroundedAbutments(span);
                }
                if (!isDualEndArchSupported(pos, planned, invalidGravity, span, abutmentId, maxCantileverSpan, maxArchSpan)) {
                    violations.put(pos, "cantilever_span_exceeded");
                }
            }
        }

        // Step 3: Validate non-load-bearing / decorative / functional blocks against valid load-bearing supports
        //         (requiring bottom support for floor blocks, ceiling support for hanging blocks, wall support for
        //          wall-mounted blocks, and never allowing non-load-bearing blocks to support masonry).
        Set<SimPos> validLoadBearing = new HashSet<>(planned.size() * 2);
        for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
            if (entry.getValue().isLoadBearing() && !violations.containsKey(entry.getKey())) {
                validLoadBearing.add(entry.getKey());
            }
        }

        // Allow vertical hanging chains to transmit top support down to hanging lanterns/signs.
        Set<SimPos> validCeilingHung = new HashSet<>();
        boolean chainProgressed = true;
        while (chainProgressed) {
            chainProgressed = false;
            for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
                SimPos pos = entry.getKey();
                SimBlockState st = entry.getValue();
                if (validLoadBearing.contains(pos) || validCeilingHung.contains(pos) || violations.containsKey(pos)) {
                    continue;
                }
                if ("chain".equals(st.path())) {
                    SimPos above = pos.above();
                    if (hasCeilingSupportAt(above, planned, cleared, terrainCheck, validLoadBearing, validCeilingHung)) {
                        validCeilingHung.add(pos);
                        chainProgressed = true;
                    }
                }
            }
        }

        // First validate non-upper non-load-bearing blocks, then upper halves of doors/plants.
        for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
            SimPos pos = entry.getKey();
            SimBlockState state = entry.getValue();
            if (state.isLoadBearing() || violations.containsKey(pos) || (state.isDoubleHigh() && state.isUpperHalf())) {
                continue;
            }
            if (!hasNonLoadBearingAttachment(pos, state, planned, cleared, terrainCheck, validLoadBearing, validCeilingHung)) {
                violations.put(pos, "terrain_unsupported");
            }
        }
        for (Map.Entry<SimPos, SimBlockState> entry : planned.entrySet()) {
            SimPos pos = entry.getKey();
            SimBlockState state = entry.getValue();
            if (state.isLoadBearing() || violations.containsKey(pos) || !(state.isDoubleHigh() && state.isUpperHalf())) {
                continue;
            }
            SimPos below = pos.below();
            SimBlockState lower = planned.get(below);
            if (lower == null || !lower.id().equals(state.id()) || lower.isUpperHalf() || violations.containsKey(below)) {
                violations.put(pos, "terrain_unsupported");
            }
        }

        return violations;
    }

    private static Map<SimPos, Integer> computeGroundedAbutments(Map<SimPos, Integer> span) {
        Map<SimPos, Integer> comp = new HashMap<>();
        ArrayDeque<SimPos> q = new ArrayDeque<>();
        int nextId = 1;
        for (Map.Entry<SimPos, Integer> entry : span.entrySet()) {
            if (entry.getValue() != 0 || comp.containsKey(entry.getKey())) {
                continue;
            }
            int id = nextId++;
            comp.put(entry.getKey(), id);
            q.add(entry.getKey());
            while (!q.isEmpty()) {
                SimPos cur = q.removeFirst();
                for (SimFace dir : SimFace.values()) {
                    SimPos nb = cur.relative(dir);
                    Integer nbSpan = span.get(nb);
                    if (nbSpan != null && nbSpan == 0 && !comp.containsKey(nb)) {
                        comp.put(nb, id);
                        q.addLast(nb);
                    }
                }
            }
        }
        return comp;
    }

    private static boolean isDualEndArchSupported(SimPos target,
                                                  Map<SimPos, SimBlockState> planned,
                                                  Set<SimPos> invalidGravity,
                                                  Map<SimPos, Integer> span,
                                                  Map<SimPos, Integer> abutmentId,
                                                  int maxCantileverSpan,
                                                  int maxArchSpan) {
        Integer nearest = span.get(target);
        if (nearest == null || nearest * 2 > maxArchSpan + 1) {
            return false;
        }
        // Reverse 0-1 BFS from target down load-bearing support edges up to maxArchSpan.
        Map<SimPos, Integer> distFromTarget = new HashMap<>(128);
        ArrayDeque<SimPos> dq = new ArrayDeque<>();
        distFromTarget.put(target, 0);
        dq.addFirst(target);

        record ReachedAnchor(SimPos pos, int dist, int compId) {}
        List<ReachedAnchor> anchors = new ArrayList<>();
        Set<Long> seenAnchorCols = new HashSet<>();

        while (!dq.isEmpty()) {
            SimPos cur = dq.removeFirst();
            int curDist = distFromTarget.get(cur);
            Integer globalSpan = span.get(cur);
            if (globalSpan != null && globalSpan == 0) {
                long colKey = (((long) cur.x()) << 32) ^ (cur.z() & 0xFFFFFFFFL);
                if (seenAnchorCols.add(colKey)) {
                    anchors.add(new ReachedAnchor(cur, curDist, abutmentId.getOrDefault(cur, 0)));
                }
                continue;
            }
            if (curDist >= maxArchSpan) {
                continue;
            }
            SimBlockState curState = planned.get(cur);
            for (SimFace dir : SimFace.values()) {
                // cur can draw support from neighbor nb = cur.relative(dir): if cur is gravity, only nb = cur.below()!
                if (curState != null && curState.isGravityBlock() && dir != SimFace.DOWN) {
                    continue;
                }
                SimPos nb = cur.relative(dir);
                SimBlockState nbState = planned.get(nb);
                if (nbState == null || invalidGravity.contains(nb) || !nbState.isLoadBearing() || !span.containsKey(nb)) {
                    continue;
                }
                int w = dir.isVertical() ? 0 : 1;
                int nd = curDist + w;
                if (nd > maxArchSpan) {
                    continue;
                }
                Integer prev = distFromTarget.get(nb);
                if (prev == null || nd < prev) {
                    distFromTarget.put(nb, nd);
                    if (w == 0) {
                        dq.addFirst(nb);
                    } else {
                        dq.addLast(nb);
                    }
                }
            }
        }

        if (anchors.size() < 2) {
            return false;
        }

        int px = target.x();
        int pz = target.z();
        int minSepSqr = Math.max(4, maxCantileverSpan * maxCantileverSpan);

        for (int i = 0; i < anchors.size(); i++) {
            ReachedAnchor a1 = anchors.get(i);
            int dx1 = a1.pos.x() - px;
            int dz1 = a1.pos.z() - pz;
            if (dx1 == 0 && dz1 == 0) {
                continue;
            }
            for (int j = i + 1; j < anchors.size(); j++) {
                ReachedAnchor a2 = anchors.get(j);
                if (a1.dist + a2.dist > maxArchSpan) {
                    continue;
                }
                int dx2 = a2.pos.x() - px;
                int dz2 = a2.pos.z() - pz;
                if (dx2 == 0 && dz2 == 0) {
                    continue;
                }
                // Opposing / non-same-side horizontal directions relative to target (target lies between a1 & a2)
                long dot = (long) dx1 * dx2 + (long) dz1 * dz2;
                if (dot > 0) {
                    continue;
                }
                int sepDx = a1.pos.x() - a2.pos.x();
                int sepDz = a1.pos.z() - a2.pos.z();
                boolean distinctAbutments = a1.compId != a2.compId
                        || (sepDx * sepDx + sepDz * sepDz) >= minSepSqr;
                if (!distinctAbutments) {
                    continue;
                }
                // Verify target reaches a2 without backtracking into a1's half-space (eliminates T/U-cantilever choke points)
                if (canReachOpposingAnchor(target, a2.pos, dx1, dz1, maxArchSpan - a1.dist, planned, invalidGravity, span)) {
                    return true;
                }
            }
        }
        return false;
    }

    private static boolean canReachOpposingAnchor(SimPos start,
                                                  SimPos goalAnchor,
                                                  int forbidHalfSpaceDx,
                                                  int forbidHalfSpaceDz,
                                                  int maxBudget,
                                                  Map<SimPos, SimBlockState> planned,
                                                  Set<SimPos> invalidGravity,
                                                  Map<SimPos, Integer> span) {
        Map<SimPos, Integer> dist = new HashMap<>(64);
        ArrayDeque<SimPos> dq = new ArrayDeque<>();
        dist.put(start, 0);
        dq.addFirst(start);
        int sx = start.x();
        int sz = start.z();

        while (!dq.isEmpty()) {
            SimPos cur = dq.removeFirst();
            int curD = dist.get(cur);
            if (cur.x() == goalAnchor.x() && cur.z() == goalAnchor.z() && Integer.valueOf(0).equals(span.get(cur))) {
                return true;
            }
            if (curD >= maxBudget) {
                continue;
            }
            SimBlockState curState = planned.get(cur);
            for (SimFace dir : SimFace.values()) {
                if (curState != null && curState.isGravityBlock() && dir != SimFace.DOWN) {
                    continue;
                }
                SimPos nb = cur.relative(dir);
                SimBlockState nbState = planned.get(nb);
                if (nbState == null || invalidGravity.contains(nb) || !nbState.isLoadBearing() || !span.containsKey(nb)) {
                    continue;
                }
                long halfDot = (long) (nb.x() - sx) * forbidHalfSpaceDx + (long) (nb.z() - sz) * forbidHalfSpaceDz;
                if (halfDot > 0) {
                    continue;
                }
                int w = dir.isVertical() ? 0 : 1;
                int nd = curD + w;
                if (nd > maxBudget) {
                    continue;
                }
                Integer prev = dist.get(nb);
                if (prev == null || nd < prev) {
                    dist.put(nb, nd);
                    if (w == 0) {
                        dq.addFirst(nb);
                    } else {
                        dq.addLast(nb);
                    }
                }
            }
        }
        return false;
    }

    private static boolean hasNonLoadBearingAttachment(SimPos pos,
                                                       SimBlockState state,
                                                       Map<SimPos, SimBlockState> planned,
                                                       Set<SimPos> cleared,
                                                       SturdyTerrainCheck terrainCheck,
                                                       Set<SimPos> validLoadBearing,
                                                       Set<SimPos> validCeilingHung) {
        String p = state.path().toLowerCase(Locale.ROOT);

        // 1. Wall-mounted blocks (wall_torch, wall_sign, wall_banner, ladder, wall button/lever)
        if ("wall_torch".equals(p) || "soul_wall_torch".equals(p) || "redstone_wall_torch".equals(p)
                || p.endsWith("_wall_sign") || p.endsWith("_wall_banner")
                || "ladder".equals(p) || p.endsWith("_ladder")
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "wall".equals(state.properties().get("face")))) {
            SimFace facing = SimFace.byName(state.properties().get("facing"));
            if (facing == null || !facing.isHorizontal()) {
                return false;
            }
            SimPos back = pos.relative(facing.opposite());
            return hasSturdyFaceAt(back, facing, planned, cleared, terrainCheck, validLoadBearing);
        }

        // 2. Ceiling-hung blocks (hanging lantern, ceiling hanging_sign, ceiling button/lever)
        if ((state.isLantern() && "true".equals(state.properties().get("hanging")))
                || (p.endsWith("_hanging_sign") && !p.endsWith("_wall_hanging_sign"))
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "ceiling".equals(state.properties().get("face")))) {
            return hasCeilingSupportAt(pos.above(), planned, cleared, terrainCheck, validLoadBearing, validCeilingHung);
        }

        // 2b. Wall hanging signs attach horizontally to side walls/supports perpendicular to facing
        if (p.endsWith("_wall_hanging_sign")) {
            SimFace facing = SimFace.byName(state.properties().get("facing"));
            if (facing == null || !facing.isHorizontal()) {
                return false;
            }
            for (SimFace side : SimFace.HORIZONTAL) {
                if (side != facing && side != facing.opposite()
                        && hasSturdyFaceAt(pos.relative(side), side.opposite(), planned, cleared, terrainCheck, validLoadBearing)) {
                    return true;
                }
            }
            return false;
        }

        // 3. Floor-supported blocks: standing torch, standing lantern (hanging=false), carpet, flower_pot/potted_*,
        //    door (lower half), bed, standing sign, standing banner, pressure_plate, snow, floor button/lever.
        if ("torch".equals(p) || "soul_torch".equals(p) || "redstone_torch".equals(p)
                || state.isLantern() || state.isFlowerPotOrPotted()) {
            return hasCenterBottomSupportAt(pos.below(), planned, cleared, terrainCheck, validLoadBearing);
        }
        if (state.isCarpet()) {
            SimPos below = pos.below();
            if (planned.containsKey(below)) {
                return validLoadBearing.contains(below);
            }
            return !cleared.contains(below) && terrainCheck.isSturdyTerrain(below, SimFace.UP);
        }
        if (state.isDoor() || "bed".equals(p) || p.endsWith("_bed") || p.endsWith("_fancy_bed")
                || "sign".equals(p) || p.endsWith("_sign")
                || "banner".equals(p) || p.endsWith("_banner")
                || p.endsWith("_pressure_plate") || "snow".equals(p)
                || (("button".equals(p) || p.endsWith("_button") || "lever".equals(p))
                        && "floor".equals(state.properties().get("face")))) {
            return hasSturdyFaceAt(pos.below(), SimFace.UP, planned, cleared, terrainCheck, validLoadBearing);
        }

        // 4. Generic wall/surface attachments without explicit face property (buttons/levers without face, vines, glow_lichen)
        for (SimFace dir : SimFace.values()) {
            SimPos nb = pos.relative(dir);
            if (hasSturdyFaceAt(nb, dir.opposite(), planned, cleared, terrainCheck, validLoadBearing)) {
                return true;
            }
        }
        return false;
    }

    private static boolean hasSturdyFaceAt(SimPos supportPos,
                                           SimFace faceTowardTarget,
                                           Map<SimPos, SimBlockState> planned,
                                           Set<SimPos> cleared,
                                           SturdyTerrainCheck terrainCheck,
                                           Set<SimPos> validLoadBearing) {
        if (planned.containsKey(supportPos)) {
            return validLoadBearing.contains(supportPos) && planned.get(supportPos).isFaceSturdy(faceTowardTarget);
        }
        return !cleared.contains(supportPos) && terrainCheck.isSturdyTerrain(supportPos, faceTowardTarget);
    }

    private static boolean hasCenterBottomSupportAt(SimPos belowPos,
                                                    Map<SimPos, SimBlockState> planned,
                                                    Set<SimPos> cleared,
                                                    SturdyTerrainCheck terrainCheck,
                                                    Set<SimPos> validLoadBearing) {
        if (planned.containsKey(belowPos)) {
            return validLoadBearing.contains(belowPos) && planned.get(belowPos).canSupportCenter(SimFace.UP);
        }
        return !cleared.contains(belowPos) && terrainCheck.isSturdyTerrain(belowPos, SimFace.UP);
    }

    private static boolean hasCeilingSupportAt(SimPos abovePos,
                                               Map<SimPos, SimBlockState> planned,
                                               Set<SimPos> cleared,
                                               SturdyTerrainCheck terrainCheck,
                                               Set<SimPos> validLoadBearing,
                                               Set<SimPos> validCeilingHung) {
        if (planned.containsKey(abovePos)) {
            if (validCeilingHung.contains(abovePos)) {
                return true;
            }
            return validLoadBearing.contains(abovePos) && planned.get(abovePos).canSupportCenter(SimFace.DOWN);
        }
        return !cleared.contains(abovePos) && terrainCheck.isSturdyTerrain(abovePos, SimFace.DOWN);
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
                SimBlockState plannedUpper = planned.get(pos.above());
                Map<String, String> upProps = new LinkedHashMap<>(desired.properties());
                upProps.put("half", "upper");
                SimBlockState expectedUpper = plannedUpper != null ? plannedUpper : SimBlockState.of(desired.id(), upProps);
                inspectTargetCell(world, pos.above(), expectedUpper, toClear, autoMerged, obstacles);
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
