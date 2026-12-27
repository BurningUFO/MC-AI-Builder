package dev.mcaibuilder.bridge.sim;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;
import java.util.function.Predicate;

/**
 * Pure, zero-Minecraft-dependency construction safety and wide-roof eave-boarding helpers shared
 * directly between {@link CpuConstructionSimulator}, {@code FakePlayersWorker}, and {@code ConstructionService}.
 */
public final class SimConstructionSafety {
    private static final int[] DX = {0, 0, -1, 1};
    private static final int[] DZ = {-1, 1, 0, 0};

    private SimConstructionSafety() {}

    public static int desiredScaffoldDirtTotal(int requiredDirt, int carriedDirt) {
        if (carriedDirt >= requiredDirt) {
            return requiredDirt;
        }
        return Math.max(requiredDirt, 32);
    }

    public record EaveScaffoldRoute(SimPos base, int workY, SimPos eaveFeet, int rise, double score) {}

    private static boolean touchesStandingColumn(SimPos feet, SimPos pos) {
        return feet != null && pos != null
                && feet.x() == pos.x()
                && feet.z() == pos.z()
                && Math.abs(feet.y() - pos.y()) <= 1;
    }

    /**
     * Read-only overlay over {@link VoxelWorldView} simulating a prospective single or paired-lower block
     * placement (or removal when {@code desired} is {@link SimBlockState#AIR}) without mutating {@code ServerLevel}.
     */
    public static VoxelWorldView withHypotheticalPlacement(VoxelWorldView base,
                                                           SimPos targetPos,
                                                           SimBlockState desired) {
        SimBlockState effective = desired != null ? desired : SimBlockState.AIR;
        SimPos upperPos = effective.isPairedLower() ? targetPos.above() : null;
        return new VoxelWorldView() {
            @Override
            public boolean inBounds(SimPos pos) {
                return base.inBounds(pos);
            }

            @Override
            public boolean canTravelAt(SimPos pos) {
                return base.canTravelAt(pos);
            }

            @Override
            public boolean canBuildAt(SimPos pos) {
                return base.canBuildAt(pos);
            }

            @Override
            public SimBlockState getBlock(SimPos pos) {
                if (pos.equals(targetPos) || (upperPos != null && pos.equals(upperPos))) {
                    return effective;
                }
                return base.getBlock(pos);
            }

            @Override
            public boolean isProtectedFacility(SimPos pos) {
                return base.isProtectedFacility(pos);
            }

            @Override
            public boolean canStand(SimPos feet) {
                if (!touchesStandingColumn(feet, targetPos)
                        && (upperPos == null || !touchesStandingColumn(feet, upperPos))) {
                    return base.canStand(feet);
                }
                return VoxelWorldView.super.canStand(feet);
            }

            @Override
            public double standY(SimPos feet) {
                if (!touchesStandingColumn(feet, targetPos)
                        && (upperPos == null || !touchesStandingColumn(feet, upperPos))) {
                    return base.standY(feet);
                }
                return VoxelWorldView.super.standY(feet);
            }
        };
    }

    /**
     * Returns {@code true} if placing {@code candState} at {@code candPos} would prematurely bury an unplaced
     * target directly below or seal all 6 faces of any unplaced neighbor target.
     */
    public static boolean wouldSealOrBuryUnplacedNeighbor(VoxelWorldView world,
                                                          SimPos candPos,
                                                          SimBlockState candState,
                                                          Predicate<SimPos> isUnplacedPendingTarget,
                                                          boolean forbidBelow,
                                                          boolean forbidAdjacentFurnishing) {
        if (candState == null || candState.isPassable()) {
            return false;
        }
        if (forbidBelow) {
            SimPos below = candPos.below();
            if (isUnplacedPendingTarget.test(below) && world.getBlock(below).isAir()) {
                return true;
            }
            if (forbidAdjacentFurnishing) {
                for (SimFace dir : SimFace.values()) {
                    SimPos nb = candPos.relative(dir);
                    if (isUnplacedPendingTarget.test(nb) && world.getBlock(nb).isAir()) {
                        return true;
                    }
                }
            }
        }
        if (!forbidAdjacentFurnishing && !world.canTravelAt(candPos.above()) && !world.getBlock(candPos.below()).isAir()) {
            for (SimFace h : SimFace.HORIZONTAL) {
                SimPos nb = candPos.relative(h);
                if (isUnplacedPendingTarget.test(nb)
                        && world.getBlock(nb).isAir()
                        && world.getBlock(nb.below()).isAir()) {
                    boolean hasOtherAnchor = false;
                    for (SimFace nf : SimFace.values()) {
                        SimPos adj = nb.relative(nf);
                        if (!adj.equals(candPos) && world.inBounds(adj) && world.getBlock(adj).canClickForSupport()) {
                            hasOtherAnchor = true;
                            break;
                        }
                    }
                    if (hasOtherAnchor) {
                        return true;
                    }
                }
            }
        }
        if (!forbidAdjacentFurnishing && !world.canTravelAt(candPos.above())) {
            for (SimFace dir : SimFace.HORIZONTAL) {
                for (int dist = 1; dist <= 4; dist++) {
                    SimPos u = new SimPos(
                            candPos.x() + dir.stepX() * dist,
                            candPos.y(),
                            candPos.z() + dir.stepZ() * dist
                    );
                    if (!world.inBounds(u) || !world.isPassable(u)) {
                        break;
                    }
                    if (!isUnplacedPendingTarget.test(u) || !world.getBlock(u).isAir()) {
                        continue;
                    }
                    boolean canEverAttachWithoutCand = !world.getBlock(u.below()).isAir()
                            || isUnplacedPendingTarget.test(u.below());
                    if (!canEverAttachWithoutCand) {
                        for (SimFace sf : SimFace.HORIZONTAL) {
                            SimPos adj = u.relative(sf);
                            if (!adj.equals(candPos)
                                    && (world.getBlock(adj).canClickForSupport() || isUnplacedPendingTarget.test(adj))) {
                                canEverAttachWithoutCand = true;
                                break;
                            }
                        }
                    }
                    if (!canEverAttachWithoutCand) {
                        continue;
                    }
                    boolean hasOtherOpenRay = false;
                    SimFace blockedRay = dir.opposite();
                    for (SimFace escapeDir : SimFace.HORIZONTAL) {
                        if (escapeDir == blockedRay) {
                            continue;
                        }
                        boolean rayClear = true;
                        for (int step = 1; step <= 4; step++) {
                            SimPos p = new SimPos(
                                    u.x() + escapeDir.stepX() * step,
                                    u.y(),
                                    u.z() + escapeDir.stepZ() * step
                            );
                            if (p.equals(candPos) || (world.inBounds(p) && !world.isPassable(p))) {
                                rayClear = false;
                                break;
                            }
                        }
                        if (rayClear) {
                            hasOtherOpenRay = true;
                            break;
                        }
                    }
                    if (!hasOtherOpenRay) {
                        return true;
                    }
                }
            }
        }
        for (SimFace face : SimFace.values()) {
            SimPos nb = candPos.relative(face);
            if (!isUnplacedPendingTarget.test(nb) || !world.getBlock(nb).isAir()) {
                continue;
            }
            boolean topCeiling = !world.canTravelAt(nb.above());
            boolean allClosed = true;
            for (SimFace nf : SimFace.values()) {
                if (topCeiling && nf == SimFace.UP) {
                    continue;
                }
                if (topCeiling && nf == SimFace.DOWN && world.getBlock(nb.below()).isAir()) {
                    continue;
                }
                SimPos adj = nb.relative(nf);
                if (!adj.equals(candPos) && world.isPassable(adj)) {
                    allClosed = false;
                    break;
                }
            }
            if (allClosed) {
                return true;
            }
        }
        return false;
    }

    /**
     * Returns {@code true} if placing {@code desired} at {@code targetPos} while standing at {@code stanceFeet}
     * would trap the worker inside an enclosed chamber unable to reach {@code spawn}, open sky, or an escape ledge.
     */
    public static boolean wouldTrapWorkerInChamber(VoxelWorldView world,
                                                   SimPos spawn,
                                                   int areaMaxY,
                                                   Predicate<SimPos> isActiveScaffold,
                                                   SimPos stanceFeet,
                                                   SimPos targetPos,
                                                   SimBlockState desired,
                                                   int maxSafeDrop) {
        if (desired == null || desired.isPassable() || desired.isHandOpenableDoor()) {
            return false;
        }
        SimPos checkFeet = stanceFeet;
        while (isActiveScaffold != null && isActiveScaffold.test(checkFeet.below())) {
            checkFeet = checkFeet.below();
        }
        if (spawn != null && checkFeet.equals(spawn)) {
            return false;
        }
        VoxelWorldView after = withHypotheticalPlacement(world, targetPos, desired);
        if (spawn != null && checkFeet.y() <= spawn.y() + 2 && isOpenToSky(after, checkFeet, areaMaxY)) {
            return false;
        }
        for (SimFace side : SimFace.HORIZONTAL) {
            SimPos landing = findColumnLanding(after, checkFeet, side, spawn != null ? spawn.y() - 12 : checkFeet.y() - 16);
            if (landing != null && landing.y() < checkFeet.y() && checkFeet.y() - landing.y() <= maxSafeDrop
                    && ((spawn != null && landing.equals(spawn))
                        || ((spawn == null || landing.y() <= spawn.y() + 4) && isOpenToSky(after, landing, areaMaxY)))) {
                return false;
            }
        }
        return !canEscapeChamber(after, spawn, areaMaxY, isActiveScaffold, checkFeet, maxSafeDrop);
    }

    public static boolean canEscapeChamber(VoxelWorldView world,
                                           SimPos spawn,
                                           int areaMaxY,
                                           Predicate<SimPos> isActiveScaffold,
                                           SimPos startFeet,
                                           int maxSafeDrop) {
        final int escapeQuota = 4096;
        SimPos[] queue = new SimPos[escapeQuota];
        Set<Long> visited = new HashSet<>(512);
        visited.add(startFeet.asLong());
        queue[0] = startFeet;
        int head = 0;
        int tail = 1;
        int minSearchY = spawn != null ? spawn.y() - 16 : startFeet.y() - 24;

        while (head < tail) {
            SimPos cur = queue[head++];
            if (spawn != null && cur.equals(spawn)) {
                return true;
            }
            if (isActiveScaffold != null && isActiveScaffold.test(cur.below())) {
                SimPos scBase = cur;
                while (isActiveScaffold.test(scBase.below())) {
                    scBase = scBase.below();
                }
                if ((spawn != null && scBase.equals(spawn))
                        || ((spawn == null || scBase.y() <= spawn.y() + 2) && isOpenToSky(world, scBase, areaMaxY))) {
                    return true;
                }
                if (tail < queue.length && visited.add(scBase.asLong())) {
                    queue[tail++] = scBase;
                }
            }
            if ((spawn == null || cur.y() <= spawn.y() + 2) && isOpenToSky(world, cur, areaMaxY)) {
                return true;
            }
            for (SimFace side : SimFace.HORIZONTAL) {
                SimPos landing = findColumnLanding(world, cur, side, minSearchY);
                if (landing != null && landing.y() < cur.y() && cur.y() - landing.y() <= maxSafeDrop) {
                    if ((spawn != null && landing.equals(spawn))
                            || ((spawn == null || landing.y() <= spawn.y() + 2) && isOpenToSky(world, landing, areaMaxY))) {
                        return true;
                    }
                    if (tail < queue.length && visited.add(landing.asLong())) {
                        queue[tail++] = landing;
                    }
                }
            }
            double curStandY = world.standY(cur);
            boolean headJump = world.isPassable(cur.above(2));
            for (int d = 0; d < 4; d++) {
                SimPos next = stepInChamber(world, cur, curStandY, headJump, cur.x() + DX[d], cur.z() + DZ[d]);
                if (next != null && tail < queue.length && visited.add(next.asLong())) {
                    queue[tail++] = next;
                }
            }
        }
        return false;
    }

    private static SimPos stepInChamber(VoxelWorldView world, SimPos from, double fromStandY,
                                        boolean headJump, int nx, int nz) {
        int fy = from.y();
        int dx = nx - from.x();
        int dz = nz - from.z();
        SimPos flat = new SimPos(nx, fy, nz);
        if (world.canTraverse(flat)) {
            double rise = world.standY(flat) - fromStandY;
            if (rise <= 1.001 && rise >= -1.001 && (rise <= 0.501 || headJump)) {
                return flat;
            }
        }
        SimPos up = new SimPos(nx, fy + 1, nz);
        if ((headJump || world.getBlock(up.below()).hasStepTreadForStep(dx, dz)) && world.canTraverse(up)) {
            double rise = world.standY(up) - fromStandY;
            if (rise <= 1.001 && rise >= -0.5) {
                return up;
            }
        }
        if (!world.isTraversableFoot(flat)) {
            return null;
        }
        boolean headOpen = world.isTraversableFoot(flat.above());
        boolean fromStair = world.getBlock(from.below()).hasStepTreadForStep(-dx, -dz);
        if (!headOpen && !fromStair) {
            return null;
        }
        int maxDrop = headOpen ? VoxelPathfinder.MAX_SAFE_DROP : 1;
        for (int drop = 1; drop <= maxDrop; drop++) {
            SimPos cand = new SimPos(nx, fy - drop, nz);
            if (!world.inBounds(cand)) {
                return null;
            }
            if (world.canTraverse(cand)) {
                return (fromStandY - world.standY(cand)) <= VoxelPathfinder.MAX_SAFE_DROP + 0.5 ? cand : null;
            }
            if (!world.isTraversableFoot(cand)) {
                return null;
            }
        }
        return null;
    }

    public static boolean isOpenToSky(VoxelWorldView world, SimPos feet, int areaMaxY) {
        int maxY = areaMaxY;
        for (int y = feet.y() + 2; y <= maxY; y++) {
            if (world.inBounds(feet.x(), y, feet.z()) && !world.getBlock(feet.x(), y, feet.z()).isPassable()) {
                return false;
            }
        }
        return true;
    }

    public static SimPos findColumnLanding(VoxelWorldView world, SimPos edge, SimFace side, int minY) {
        int cx = edge.x() + side.stepX();
        int cz = edge.z() + side.stepZ();
        if (!world.isTraversableFoot(new SimPos(cx, edge.y(), cz))
                || !world.isTraversableFoot(new SimPos(cx, edge.y() + 1, cz))) {
            return null;
        }
        for (int y = edge.y() - 1; y >= minY; y--) {
            SimPos cand = new SimPos(cx, y, cz);
            if (!world.inBounds(cand)) {
                return null;
            }
            if (world.canStand(cand)) {
                return cand;
            }
            if (!world.isTraversableFoot(cand)) {
                return null;
            }
        }
        return null;
    }

    /**
     * Discovers legal eave-scaffold routes adjacent to an already-built roof/platform edge {@code eaveFeet}
     * that connects across the roof via {@link VoxelPathfinder} to one of {@code validWorkStances}.
     */
    public static List<EaveScaffoldRoute> findEavePlatformScaffoldRoutes(VoxelWorldView world,
                                                                         SimPos npcFeet,
                                                                         List<SimPos> validWorkStances,
                                                                         SimPos targetPos,
                                                                         int areaMinY,
                                                                         int areaMaxY,
                                                                         Predicate<SimPos> canScaffoldCell) {
        if (validWorkStances == null || validWorkStances.isEmpty()) {
            return List.of();
        }
        Map<SimPos, Double> platformNodes = new LinkedHashMap<>();
        for (SimPos ws : validWorkStances) {
            if (!platformNodes.containsKey(ws)) {
                platformNodes.putAll(VoxelPathfinder.reachableWithinRadius(world, ws, 22, 640));
            }
        }
        if (platformNodes.isEmpty()) {
            return List.of();
        }
        List<SimPos> eaveCandidates = new ArrayList<>(platformNodes.keySet());
        eaveCandidates.sort(Comparator.comparingInt(SimPos::y)
                .thenComparingDouble(pos -> pos.distSqr(npcFeet)));

        List<EaveScaffoldRoute> rawRoutes = new ArrayList<>();
        for (SimPos eaveFeet : eaveCandidates) {
            for (SimFace side : SimFace.HORIZONTAL) {
                int bx = eaveFeet.x() + side.stepX();
                int bz = eaveFeet.z() + side.stepZ();
                for (int topFeetY : new int[]{eaveFeet.y(), eaveFeet.y() - 1}) {
                    if (topFeetY > areaMaxY - 1 || topFeetY <= areaMinY) {
                        continue;
                    }
                    SimPos topFeet = new SimPos(bx, topFeetY, bz);
                    if (platformNodes.containsKey(topFeet)
                            || !canScaffoldCell.test(topFeet.below())
                            || !world.canTravelAt(topFeet) || !world.canTravelAt(topFeet.above())
                            || !world.getBlock(topFeet).isAir() || !world.getBlock(topFeet.above()).isAir()) {
                        continue;
                    }
                    int by = topFeetY - 1;
                    boolean clearCol = true;
                    boolean addedAtHeight = false;
                    while (by >= areaMinY) {
                        SimPos base = new SimPos(bx, by, bz);
                        if (world.canStand(base)) {
                            int rise = topFeetY - by;
                            boolean validJumpBase = canScaffoldCell.test(base)
                                    && world.standY(base) >= base.y() - 0.125
                                    && !world.isProtectedFacility(base.below())
                                    && world.getBlock(base.below()).canClickForSupport();
                            if (rise >= 1 && clearCol && validJumpBase) {
                                VoxelWorldView withTopDirt = withHypotheticalPlacement(
                                        world, topFeet.below(), SimBlockState.DIRT
                                );
                                if (VoxelPathfinder.findPath(withTopDirt, topFeet, eaveFeet, 4).reachable()) {
                                    double targetPenalty = (targetPos != null && bx == targetPos.x() && bz == targetPos.z()) ? 25.0 : 0.0;
                                    double score = rise * 3.0 + base.distSqr(npcFeet) * 0.25 + targetPenalty;
                                    rawRoutes.add(new EaveScaffoldRoute(base, topFeetY, eaveFeet, rise, score));
                                    addedAtHeight = true;
                                }
                            }
                            break;
                        }
                        if (!canScaffoldCell.test(base)
                                || !world.canTravelAt(base.above())
                                || !world.getBlock(base.above()).isAir()) {
                            clearCol = false;
                            break;
                        }
                        by--;
                    }
                    if (addedAtHeight) {
                        break;
                    }
                }
            }
        }
        if (rawRoutes.isEmpty()) {
            return List.of();
        }
        rawRoutes.sort(Comparator.comparingDouble(EaveScaffoldRoute::score));
        Map<Long, EaveScaffoldRoute> deduped = new LinkedHashMap<>();
        List<EaveScaffoldRoute> result = new ArrayList<>();
        for (EaveScaffoldRoute cand : rawRoutes) {
            if (!deduped.containsKey(cand.base.asLong())
                    && VoxelPathfinder.findPathToAny(world, cand.eaveFeet, validWorkStances, targetPos, 192).reachable()) {
                deduped.put(cand.base.asLong(), cand);
                result.add(cand);
                if (result.size() >= 16) {
                    break;
                }
            }
        }
        List<EaveScaffoldRoute> byLowestBase = new ArrayList<>(rawRoutes);
        byLowestBase.sort(Comparator.comparingInt((EaveScaffoldRoute r) -> r.base.y())
                .thenComparingDouble(EaveScaffoldRoute::score));
        int extraLow = 0;
        for (EaveScaffoldRoute cand : byLowestBase) {
            if (!deduped.containsKey(cand.base.asLong())
                    && VoxelPathfinder.findPathToAny(world, cand.eaveFeet, validWorkStances, targetPos, 192).reachable()) {
                deduped.put(cand.base.asLong(), cand);
                result.add(cand);
                if (++extraLow >= 8) {
                    break;
                }
            }
        }
        return result;
    }

    public static VoxelWorldView withClearedCells(VoxelWorldView base, Set<SimPos> cleared) {
        return new VoxelWorldView() {
            @Override public boolean inBounds(SimPos p) { return base.inBounds(p); }
            @Override public boolean canTravelAt(SimPos p) { return base.canTravelAt(p); }
            @Override public boolean canBuildAt(SimPos p) { return base.canBuildAt(p); }
            @Override public boolean isProtectedFacility(SimPos p) { return base.isProtectedFacility(p); }
            @Override public SimBlockState getBlock(SimPos p) {
                return cleared.contains(p) ? SimBlockState.AIR : base.getBlock(p);
            }
        };
    }

    public static boolean hasStandOrScaffoldPlacementAim(VoxelWorldView view, SimPos pos, SimBlockState desired,
                                                         boolean replica, int areaMinY, int areaMaxY) {
        for (SimPos st : VoxelReach.candidateStances(view, pos, null, 3)) {
            if (VoxelReach.choosePlacementAim(view, pos, desired, replica, st) != null
                    && !wouldTrapWorkerInChamber(view, null, areaMaxY, null, st, pos, desired,
                            VoxelPathfinder.MAX_SAFE_DROP)) {
                return true;
            }
        }
        int maxWorkY = Math.min(areaMaxY + 1, pos.y() + 2);
        int minWorkY = Math.max(areaMinY + 1, pos.y() - 3);
        for (int dx = -VoxelReach.STANCE_RADIUS; dx <= VoxelReach.STANCE_RADIUS; dx++) {
            for (int dz = -VoxelReach.STANCE_RADIUS; dz <= VoxelReach.STANCE_RADIUS; dz++) {
                if ((dx == 0 && dz == 0) || dx * dx + dz * dz > 18) {
                    continue;
                }
                int bx = pos.x() + dx;
                int bz = pos.z() + dz;
                for (int wy = minWorkY; wy <= maxWorkY; wy++) {
                    SimPos dirt = new SimPos(bx, wy - 1, bz);
                    SimPos top = new SimPos(bx, wy, bz);
                    if (!view.canBuildAt(dirt) || !view.getBlock(dirt).isAir()
                            || !view.canTravelAt(top) || !view.canTravelAt(top.above())
                            || !view.getBlock(top).isAir() || !view.getBlock(top.above()).isAir()) {
                        continue;
                    }
                    VoxelWorldView withDirt = withHypotheticalPlacement(view, dirt, SimBlockState.DIRT);
                    if (VoxelReach.choosePlacementAim(withDirt, pos, desired, replica, top) != null
                            && !wouldTrapWorkerInChamber(withDirt, null, areaMaxY, sp -> sp.equals(dirt),
                                    top, pos, desired, VoxelPathfinder.MAX_SAFE_DROP)) {
                        return true;
                    }
                }
            }
        }
        return false;
    }

    public static boolean canRecloseBreakOrder(VoxelWorldView base, List<SimPos> breakOrder,
                                               Function<SimPos, SimBlockState> expectedStateLookup,
                                               SimPos targetPos, SimBlockState desired,
                                               int areaMinY, int areaMaxY) {
        Set<SimPos> stillOpen = new HashSet<>(breakOrder);
        VoxelWorldView stateView = new VoxelWorldView() {
            @Override public boolean inBounds(SimPos p) { return base.inBounds(p); }
            @Override public boolean canTravelAt(SimPos p) { return base.canTravelAt(p); }
            @Override public boolean canBuildAt(SimPos p) { return base.canBuildAt(p); }
            @Override public boolean isProtectedFacility(SimPos p) { return base.isProtectedFacility(p); }
            @Override public SimBlockState getBlock(SimPos p) {
                if (p.equals(targetPos)) {
                    return desired;
                }
                return stillOpen.contains(p) ? SimBlockState.AIR : base.getBlock(p);
            }
        };
        for (int idx = breakOrder.size() - 1; idx >= 0; idx--) {
            SimPos cap = breakOrder.get(idx);
            SimBlockState capState = expectedStateLookup.apply(cap);
            if (capState == null || !hasStandOrScaffoldPlacementAim(stateView, cap, capState, false, areaMinY, areaMaxY)) {
                return false;
            }
            stillOpen.remove(cap);
        }
        return true;
    }
}
