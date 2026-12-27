package dev.mcaibuilder.bridge.sim;

import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.StepContract;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.function.Predicate;
import java.util.function.ToIntFunction;

/**
 * 4-Phase + 5x4x5 Reach-Cluster + Peel-the-Onion Retreat Scheduler shared between {@code BuildPlan}
 * and {@link CpuConstructionSimulator} (zero Minecraft/fastutil dependency).
 */
public final class PhaseClusterScheduler {
    public static final int CLUSTER_SPAN_X = 5;
    public static final int CLUSTER_SPAN_Y = 4;
    public static final int CLUSTER_SPAN_Z = 5;

    private static final double CO_REACH_SEPARATION_SQR = 4.0;
    private static final double SHORT_HOP_SQR = 6.25;

    private static final Comparator<SimPos> BUILD_POS_ORDER = Comparator
            .comparingInt(SimPos::y)
            .thenComparingInt(SimPos::z)
            .thenComparingInt(SimPos::x);

    private PhaseClusterScheduler() {}

    public record SimTarget(int index, SimPos local, SimPos world, SimBlockState state,
                            StepContract explicitContract, boolean hasExplicitContract) {}

    public record ScheduledTarget(int originalIndex, SimPos local, SimPos world,
                                  SimBlockState state, StepContract contract) {}

    public static List<ScheduledTarget> legacyOrder(List<SimTarget> inputs) {
        List<SimTarget> copy = new ArrayList<>(inputs);
        copy.sort(Comparator
                .comparing((SimTarget t) -> t.state.isLight())
                .thenComparingInt(t -> t.world.y())
                .thenComparing(t -> t.state.isTopSlab())
                .thenComparing(t -> "quark:red_shingles_stairs".equals(t.state.id()))
                .thenComparing(SimTarget::world, BUILD_POS_ORDER));
        List<ScheduledTarget> out = new ArrayList<>(copy.size());
        for (SimTarget t : copy) {
            StepContract contract = t.explicitContract != null ? t.explicitContract : StepContract.DEFAULT;
            out.add(new ScheduledTarget(t.index, t.local, t.world, t.state, contract));
        }
        return out;
    }

    public static List<ScheduledTarget> schedule(List<SimTarget> inputs,
                                                 Set<SimPos> explicitFoundationWorld,
                                                 List<SimPos> landingsWorld) {
        return schedule(inputs, explicitFoundationWorld, landingsWorld, null);
    }

    public static List<ScheduledTarget> schedule(List<SimTarget> inputs,
                                                 Set<SimPos> explicitFoundationWorld,
                                                 List<SimPos> landingsWorld,
                                                 Predicate<SimPos> explicitTerrainSupport) {
        if (inputs.isEmpty()) {
            return List.of();
        }
        Map<SimPos, SimTarget> byWorld = new LinkedHashMap<>(inputs.size() * 2);
        Map<SimPos, SimTarget> byLocal = new LinkedHashMap<>(inputs.size() * 2);
        int minLocalY = Integer.MAX_VALUE;
        for (SimTarget t : inputs) {
            byWorld.put(t.world, t);
            byLocal.put(t.local, t);
            minLocalY = Math.min(minLocalY, t.local.y());
        }
        Set<SimPos> foundationSet = explicitFoundationWorld != null ? explicitFoundationWorld : Set.of();

        Set<SimPos> terrainGrounded = new HashSet<>();
        if (explicitTerrainSupport != null) {
            for (SimTarget t : inputs) {
                if (explicitTerrainSupport.test(t.world)) {
                    terrainGrounded.add(t.world);
                }
            }
        } else if (!foundationSet.isEmpty()) {
            for (SimTarget t : inputs) {
                if (foundationSet.contains(t.world) && !byWorld.containsKey(t.world.below())) {
                    terrainGrounded.add(t.world);
                } else if (t.local.y() == 0 && !byWorld.containsKey(t.world.below())) {
                    terrainGrounded.add(t.world);
                }
            }
        } else {
            for (SimTarget t : inputs) {
                if (t.local.y() <= 0 && !byWorld.containsKey(t.world.below())) {
                    terrainGrounded.add(t.world);
                }
            }
        }
        if (terrainGrounded.isEmpty()) {
            for (SimTarget t : inputs) {
                if (t.local.y() == minLocalY) {
                    terrainGrounded.add(t.world);
                }
            }
        }

        // 1. Identify circulation stairs first (strictly along stair facing axis so couches/benches stay FURNISHING).
        Set<SimPos> circulationStairsWorld = findCirculationStairs(inputs, byLocal);

        int maxWallTopY = Integer.MIN_VALUE;
        for (SimTarget t : inputs) {
            if (!isRoofMaterial(t.state) && !isFurnishingCandidate(t, byLocal, circulationStairsWorld)) {
                maxWallTopY = Math.max(maxWallTopY, t.local.y());
            }
        }

        // 2. Assign initial phases.
        Map<SimPos, BuildPhase> phaseByWorld = new HashMap<>(inputs.size() * 2);
        Map<SimPos, Boolean> deferByWorld = new HashMap<>(inputs.size() * 2);
        Map<SimPos, String> explicitCluster = new HashMap<>();

        for (SimTarget t : inputs) {
            if (t.hasExplicitContract && t.explicitContract != null) {
                phaseByWorld.put(t.world, t.explicitContract.phase());
                deferByWorld.put(t.world, t.explicitContract.deferOnShortage());
                if (t.explicitContract.clusterId() != null) {
                    explicitCluster.put(t.world, t.explicitContract.clusterId());
                }
                continue;
            }
            BuildPhase phase = classifyPhase(t, byLocal, byWorld, foundationSet, circulationStairsWorld, maxWallTopY, minLocalY);
            phaseByWorld.put(t.world, phase);
            deferByWorld.put(t.world, phase == BuildPhase.FURNISHING
                    && (isDeferrableFurnishing(t.state) || isNonRoofBottomStair(t)));
        }

        // 3. 0-1 BFS ground-support closure: ensure EVERY FOUNDATION_STAIRS block (ground piers, Floor-1 subfloor,
        //    and Story-1 circulation stairs up to y<=5) has continuous 6-connected support rooted in terrainGrounded.
        ensurePhaseOneGroundSupportClosure(inputs, byWorld, phaseByWorld, deferByWorld, terrainGrounded);

        // 3a. Promote solid load-bearing FURNISHING blocks (e.g. structural glass dome/greenhouse panels) that
        //     connect otherwise-stranded STRUCTURE or ROOF blocks to the grounded shell.
        promoteLoadBearingFurnishings(inputs, byWorld, phaseByWorld, deferByWorld, terrainGrounded);

        // 3b. Promote roof-mounted dormers/cupolas/chimneys (STRUCTURE components disconnected from ground without ROOF)
        //     into ROOF so they are built after the roof shingles supporting them!
        promoteRoofMountedStructures(inputs, byWorld, phaseByWorld, deferByWorld, terrainGrounded);

        // 3c. Any interior furniture sitting inside a 1-block-high crawlspace directly between a floor (y-1)
        //     and a solid roof/ceiling (y+1) with no 2-block-high adjacent stance must be placed before the
        //     ceiling seals the 1-block crawlspace overhead.
        promoteCrawlspaceFurnishings(inputs, byWorld, phaseByWorld, deferByWorld);

        // 3d. Enforce global required-support phase monotonicity so attachments/lights never precede their support.
        enforceRequiredSupportPhaseMonotonicity(inputs, byWorld, phaseByWorld, deferByWorld);

        for (SimTarget t : inputs) {
            if (t.state.isPairedLower()) {
                SimTarget upper = byWorld.get(t.world.above());
                if (upper != null && !tHasExplicitLock(upper)) {
                    phaseByWorld.put(upper.world, phaseByWorld.get(t.world));
                    deferByWorld.put(upper.world, deferByWorld.get(t.world));
                }
            }
        }

        List<SimPos> circulationAnchors = new ArrayList<>();
        if (landingsWorld != null) {
            circulationAnchors.addAll(landingsWorld);
        }
        circulationAnchors.addAll(circulationStairsWorld);
        if (circulationAnchors.isEmpty()) {
            circulationAnchors.add(inputs.get(0).world);
        }

        List<SimTarget> phase1 = new ArrayList<>();
        List<SimTarget> phase2 = new ArrayList<>();
        List<SimTarget> phase3 = new ArrayList<>();
        List<SimTarget> phase4 = new ArrayList<>();
        for (SimTarget t : inputs) {
            switch (phaseByWorld.get(t.world)) {
                case FOUNDATION_STAIRS -> phase1.add(t);
                case STRUCTURE -> phase2.add(t);
                case ROOF -> phase3.add(t);
                case FURNISHING -> phase4.add(t);
            }
        }

        Set<SimPos> placedSoFar = new HashSet<>(inputs.size() * 2);
        List<ScheduledTarget> result = new ArrayList<>(inputs.size());

        scheduleFoundationStairs(phase1, circulationAnchors, explicitCluster, deferByWorld, placedSoFar, terrainGrounded, result);
        scheduleStructure(phase2, circulationAnchors, circulationStairsWorld, byWorld, phaseByWorld, explicitCluster, deferByWorld, placedSoFar, terrainGrounded, result);
        scheduleRoof(phase3, explicitCluster, deferByWorld, placedSoFar, terrainGrounded, result);
        scheduleFurnishing(phase4, byWorld, explicitCluster, deferByWorld, placedSoFar, terrainGrounded, result);

        return List.copyOf(finalizeScheduleInvariants(result, byWorld, terrainGrounded::contains));
    }

    private static List<ScheduledTarget> finalizeScheduleInvariants(
            List<ScheduledTarget> rawScheduled,
            Map<SimPos, SimTarget> byWorld,
            Predicate<SimPos> terrainSupportPred) {
        if (rawScheduled.isEmpty()) {
            return rawScheduled;
        }
        Map<SimPos, BuildPhase> phaseByPos = new HashMap<>(rawScheduled.size() * 2);
        for (ScheduledTarget st : rawScheduled) {
            phaseByPos.put(st.world(), st.contract().phase());
        }
        Set<SimPos> groundedEarly = new HashSet<>(rawScheduled.size() * 2);
        ArrayDeque<SimPos> bfs = new ArrayDeque<>();
        for (ScheduledTarget st : rawScheduled) {
            BuildPhase p = st.contract().phase();
            SimPos reqSup = VoxelReach.requiredSupportBlock(st.world(), st.state());
            if (reqSup != null && byWorld.containsKey(reqSup)) {
                continue;
            }
            if ((p == BuildPhase.FOUNDATION_STAIRS || p == BuildPhase.STRUCTURE)
                    && terrainSupportPred.test(st.world())
                    && groundedEarly.add(st.world())) {
                bfs.add(st.world());
            }
        }
        while (!bfs.isEmpty()) {
            SimPos cur = bfs.removeFirst();
            for (SimFace f : SimFace.values()) {
                SimPos nb = cur.relative(f);
                BuildPhase np = phaseByPos.get(nb);
                if ((np == BuildPhase.FOUNDATION_STAIRS || np == BuildPhase.STRUCTURE) && !groundedEarly.contains(nb)) {
                    SimTarget nbTarget = byWorld.get(nb);
                    SimPos reqSup = nbTarget != null ? VoxelReach.requiredSupportBlock(nb, nbTarget.state) : null;
                    if (reqSup != null && byWorld.containsKey(reqSup) && !cur.equals(reqSup)) {
                        continue;
                    }
                    groundedEarly.add(nb);
                    bfs.addLast(nb);
                }
            }
        }

        List<ScheduledTarget> demotedToRoof = new ArrayList<>();
        List<ScheduledTarget> demotedToFurnishing = new ArrayList<>();
        List<ScheduledTarget> kept = new ArrayList<>(rawScheduled.size());
        for (ScheduledTarget st : rawScheduled) {
            if (st.contract().phase() == BuildPhase.STRUCTURE && !groundedEarly.contains(st.world())) {
                SimTarget orig = byWorld.get(st.world());
                boolean toFurnishing = st.state().isTrapdoor()
                        || (orig != null && orig.hasExplicitContract() && orig.explicitContract() != null
                            && orig.explicitContract().phase() == BuildPhase.FURNISHING);
                BuildPhase targetPhase = toFurnishing ? BuildPhase.FURNISHING : BuildPhase.ROOF;
                StepContract updated = new StepContract(
                        targetPhase,
                        st.contract().clusterId() != null ? st.contract().clusterId() : "cupola_deferred",
                        st.contract().deferOnShortage()
                );
                ScheduledTarget moved = new ScheduledTarget(
                        st.originalIndex(), st.local(), st.world(), st.state(), updated
                );
                if (toFurnishing) {
                    demotedToFurnishing.add(moved);
                } else {
                    demotedToRoof.add(moved);
                }
                continue;
            }
            kept.add(st);
        }
        List<ScheduledTarget> combined = rawScheduled;
        if (!demotedToRoof.isEmpty() || !demotedToFurnishing.isEmpty()) {
            Comparator<ScheduledTarget> byPos = Comparator
                    .comparingInt((ScheduledTarget t) -> t.world().y())
                    .thenComparingInt(t -> t.world().z())
                    .thenComparingInt(t -> t.world().x());
            if (!demotedToRoof.isEmpty()) {
                demotedToRoof.sort(byPos);
                int roofInsertIdx = kept.size();
                for (int i = 0; i < kept.size(); i++) {
                    if (kept.get(i).contract().phase() == BuildPhase.FURNISHING) {
                        roofInsertIdx = i;
                        break;
                    }
                }
                kept.addAll(roofInsertIdx, demotedToRoof);
            }
            if (!demotedToFurnishing.isEmpty()) {
                demotedToFurnishing.sort(Comparator
                        .comparingInt((ScheduledTarget t) -> t.world().y()).reversed()
                        .thenComparingInt(t -> t.world().z())
                        .thenComparingInt(t -> t.world().x()));
                int furnInsertIdx = kept.size();
                for (int i = 0; i < kept.size(); i++) {
                    if (kept.get(i).contract().phase() == BuildPhase.FURNISHING) {
                        furnInsertIdx = i;
                        break;
                    }
                }
                kept.addAll(furnInsertIdx, demotedToFurnishing);
            }
            combined = kept;
        }
        combined = enforceFinalRequiredSupportPhaseMonotonicity(combined, byWorld);
        return ensureTopDownStackedOpenTrapdoors(
                ensureWithinPhaseNeighborSupportOrder(combined, byWorld, terrainSupportPred)
        );
    }

    private static List<ScheduledTarget> enforceFinalRequiredSupportPhaseMonotonicity(
            List<ScheduledTarget> scheduled,
            Map<SimPos, SimTarget> byWorld) {
        List<ScheduledTarget> cur = new ArrayList<>(scheduled);
        for (int guard = 0; guard < 8; guard++) {
            Map<SimPos, BuildPhase> phaseByPos = new HashMap<>(cur.size() * 2);
            for (ScheduledTarget st : cur) {
                phaseByPos.put(st.world(), st.contract().phase());
            }
            Map<SimPos, BuildPhase> targetDemotions = new HashMap<>();
            for (ScheduledTarget st : cur) {
                SimPos reqSup = VoxelReach.requiredSupportBlock(st.world(), st.state());
                if (reqSup == null || !byWorld.containsKey(reqSup)) {
                    continue;
                }
                BuildPhase supPhase = phaseByPos.get(reqSup);
                if (supPhase != null && st.contract().phase().ordinal() < supPhase.ordinal()) {
                    targetDemotions.put(st.world(), supPhase);
                    if (st.state().isPairedLower() && phaseByPos.containsKey(st.world().above())) {
                        targetDemotions.put(st.world().above(), supPhase);
                    }
                }
            }
            if (targetDemotions.isEmpty()) {
                break;
            }
            Map<BuildPhase, List<ScheduledTarget>> byPhase = new LinkedHashMap<>();
            for (BuildPhase bp : BuildPhase.values()) {
                byPhase.put(bp, new ArrayList<>());
            }
            Map<BuildPhase, List<ScheduledTarget>> movedByPhase = new LinkedHashMap<>();
            for (BuildPhase bp : BuildPhase.values()) {
                movedByPhase.put(bp, new ArrayList<>());
            }
            for (ScheduledTarget st : cur) {
                BuildPhase movedTo = targetDemotions.get(st.world());
                if (movedTo != null) {
                    StepContract updated = new StepContract(
                            movedTo,
                            st.contract().clusterId(),
                            st.contract().deferOnShortage()
                    );
                    movedByPhase.get(movedTo).add(new ScheduledTarget(
                            st.originalIndex(), st.local(), st.world(), st.state(), updated
                    ));
                } else {
                    byPhase.get(st.contract().phase()).add(st);
                }
            }
            List<ScheduledTarget> rebuilt = new ArrayList<>(cur.size());
            for (BuildPhase bp : BuildPhase.values()) {
                rebuilt.addAll(byPhase.get(bp));
                rebuilt.addAll(movedByPhase.get(bp));
            }
            cur = rebuilt;
        }
        return cur;
    }

    private static List<ScheduledTarget> ensureTopDownStackedOpenTrapdoors(List<ScheduledTarget> scheduled) {
        List<ScheduledTarget> out = new ArrayList<>(scheduled);
        boolean changed = true;
        int guard = 0;
        while (changed && guard++ < 8) {
            changed = false;
            Map<SimPos, Integer> openTrapdoorIdx = new HashMap<>();
            for (int i = 0; i < out.size(); i++) {
                ScheduledTarget st = out.get(i);
                if (st.state().isTrapdoor() && "true".equals(st.state().properties().get("open"))) {
                    openTrapdoorIdx.put(st.world(), i);
                }
            }
            for (int i = 0; i < out.size(); i++) {
                ScheduledTarget lower = out.get(i);
                if (!lower.state().isTrapdoor() || !"true".equals(lower.state().properties().get("open"))) {
                    continue;
                }
                Integer upperIdx = openTrapdoorIdx.get(lower.world().above());
                if (upperIdx != null && upperIdx > i
                        && out.get(upperIdx).contract().phase() == lower.contract().phase()) {
                    ScheduledTarget upper = out.remove((int) upperIdx);
                    out.add(i, upper);
                    changed = true;
                    break;
                }
            }
        }
        return out;
    }

    private static List<ScheduledTarget> ensureWithinPhaseNeighborSupportOrder(
            List<ScheduledTarget> scheduled,
            Map<SimPos, SimTarget> byWorld,
            Predicate<SimPos> terrainSupportPred) {
        List<ScheduledTarget> out = new ArrayList<>(scheduled.size());
        Set<SimPos> placed = new HashSet<>(scheduled.size() * 2);
        int idx = 0;
        while (idx < scheduled.size()) {
            BuildPhase phase = scheduled.get(idx).contract().phase();
            int end = idx;
            while (end < scheduled.size() && scheduled.get(end).contract().phase() == phase) {
                end++;
            }
            List<ScheduledTarget> deferred = new ArrayList<>();
            for (int i = idx; i < end; i++) {
                ScheduledTarget st = scheduled.get(i);
                if (st.state().isUpperHalf()
                        || hasOrientableScheduledOrTerrainNeighbor(st.world(), st.state(), placed, byWorld, terrainSupportPred)) {
                    out.add(st);
                    placed.add(st.world());
                    drainNewlySupported(deferred, out, placed, byWorld, terrainSupportPred, true);
                } else {
                    deferred.add(st);
                }
            }
            drainNewlySupported(deferred, out, placed, byWorld, terrainSupportPred, true);
            while (!deferred.isEmpty()) {
                int bestIdx = -1;
                int bestY = Integer.MAX_VALUE;
                for (int i = 0; i < deferred.size(); i++) {
                    ScheduledTarget cand = deferred.get(i);
                    SimPos reqSup = VoxelReach.requiredSupportBlock(cand.world(), cand.state());
                    if (reqSup != null && byWorld.containsKey(reqSup) && !placed.contains(reqSup)) {
                        continue;
                    }
                    if (hasScheduledOrTerrainNeighbor(cand.world(), placed, terrainSupportPred)
                            && cand.world().y() < bestY) {
                        bestY = cand.world().y();
                        bestIdx = i;
                    }
                }
                if (bestIdx < 0) {
                    // Fallback: emit lowest-Y deferred block not waiting on an unplaced required support first.
                    for (int i = 0; i < deferred.size(); i++) {
                        ScheduledTarget cand = deferred.get(i);
                        SimPos reqSup = VoxelReach.requiredSupportBlock(cand.world(), cand.state());
                        if (reqSup != null && byWorld.containsKey(reqSup) && !placed.contains(reqSup)) {
                            continue;
                        }
                        if (cand.world().y() < bestY) {
                            bestY = cand.world().y();
                            bestIdx = i;
                        }
                    }
                }
                if (bestIdx < 0) {
                    break;
                }
                ScheduledTarget seed = deferred.remove(bestIdx);
                out.add(seed);
                placed.add(seed.world());
                drainNewlySupported(deferred, out, placed, byWorld, terrainSupportPred, true);
            }
            for (ScheduledTarget rem : deferred) {
                out.add(rem);
                placed.add(rem.world());
            }
            idx = end;
        }
        return out;
    }

    private static void drainNewlySupported(List<ScheduledTarget> deferred,
                                            List<ScheduledTarget> out,
                                            Set<SimPos> placed,
                                            Map<SimPos, SimTarget> byWorld,
                                            Predicate<SimPos> terrainSupportPred,
                                            boolean requireAxisOrientation) {
        boolean progress = !deferred.isEmpty();
        while (progress) {
            progress = false;
            for (int i = deferred.size() - 1; i >= 0; i--) {
                ScheduledTarget cand = deferred.get(i);
                boolean ready = requireAxisOrientation
                        ? hasOrientableScheduledOrTerrainNeighbor(cand.world(), cand.state(), placed, byWorld, terrainSupportPred)
                        : hasScheduledOrTerrainNeighbor(cand.world(), placed, terrainSupportPred);
                if (ready) {
                    deferred.remove(i);
                    out.add(cand);
                    placed.add(cand.world());
                    progress = true;
                }
            }
        }
    }

    private static boolean hasOrientableScheduledOrTerrainNeighbor(
            SimPos pos,
            SimBlockState state,
            Set<SimPos> placed,
            Map<SimPos, SimTarget> byWorld,
            Predicate<SimPos> terrainSupportPred) {
        SimPos reqSup = state != null ? VoxelReach.requiredSupportBlock(pos, state) : null;
        if (reqSup != null && byWorld.containsKey(reqSup)) {
            return placed.contains(reqSup);
        }
        String axis = state != null ? state.properties().get("axis") : null;
        if ("y".equals(axis)) {
            return placed.contains(pos.below()) || placed.contains(pos.above()) || terrainSupportPred.test(pos);
        }
        if ("x".equals(axis)) {
            return placed.contains(pos.relative(SimFace.WEST)) || placed.contains(pos.relative(SimFace.EAST));
        }
        if ("z".equals(axis)) {
            return placed.contains(pos.relative(SimFace.NORTH)) || placed.contains(pos.relative(SimFace.SOUTH));
        }
        return hasScheduledOrTerrainNeighbor(pos, placed, terrainSupportPred);
    }

    private static boolean hasScheduledOrTerrainNeighbor(SimPos pos,
                                                         Set<SimPos> placed,
                                                         Predicate<SimPos> terrainSupportPred) {
        if (terrainSupportPred.test(pos)) {
            return true;
        }
        for (SimFace f : SimFace.values()) {
            if (placed.contains(pos.relative(f))) {
                return true;
            }
        }
        return false;
    }

    private static void promoteCrawlspaceFurnishings(List<SimTarget> inputs,
                                                     Map<SimPos, SimTarget> byWorld,
                                                     Map<SimPos, BuildPhase> phaseByWorld,
                                                     Map<SimPos, Boolean> deferByWorld) {
        int minX = Integer.MAX_VALUE, minY = Integer.MAX_VALUE, minZ = Integer.MAX_VALUE;
        int maxX = Integer.MIN_VALUE, maxY = Integer.MIN_VALUE, maxZ = Integer.MIN_VALUE;
        for (SimTarget t : inputs) {
            minX = Math.min(minX, t.world.x());
            minY = Math.min(minY, t.world.y());
            minZ = Math.min(minZ, t.world.z());
            maxX = Math.max(maxX, t.world.x());
            maxY = Math.max(maxY, t.world.y());
            maxZ = Math.max(maxZ, t.world.z());
        }
        final int fMinX = minX - 6, fMinY = minY - 6, fMinZ = minZ - 6;
        final int fMaxX = maxX + 6, fMaxY = maxY + 6, fMaxZ = maxZ + 6;
        final int groundFloorY = minY - 1;

        VoxelWorldView postRoofView = new VoxelWorldView() {
            @Override
            public boolean inBounds(SimPos pos) {
                return pos.x() >= fMinX && pos.x() <= fMaxX
                        && pos.y() >= fMinY && pos.y() <= fMaxY
                        && pos.z() >= fMinZ && pos.z() <= fMaxZ;
            }

            @Override
            public boolean canTravelAt(SimPos pos) {
                return inBounds(pos);
            }

            @Override
            public boolean canBuildAt(SimPos pos) {
                return inBounds(pos);
            }

            @Override
            public boolean isProtectedFacility(SimPos pos) {
                return false;
            }

            @Override
            public SimBlockState getBlock(SimPos pos) {
                SimTarget t = byWorld.get(pos);
                if (t != null && phaseByWorld.get(pos) != BuildPhase.FURNISHING) {
                    return t.state;
                }
                if (pos.y() <= groundFloorY) {
                    return SimBlockState.STONE;
                }
                return SimBlockState.AIR;
            }
        };

        boolean changed = true;
        int guard = 0;
        while (changed && guard++ < 5) {
            changed = false;
            for (SimTarget t : inputs) {
                if (phaseByWorld.get(t.world) != BuildPhase.FURNISHING) {
                    continue;
                }
                if (t.state.id().contains("bookshelf")) {
                    continue;
                }
                SimTarget below = byWorld.get(t.world.below());
                SimPos reqSupPos = VoxelReach.requiredSupportBlock(t.world, t.state);
                SimTarget reqSup = reqSupPos != null ? byWorld.get(reqSupPos) : below;
                if (reqSup != null && phaseByWorld.get(reqSup.world) == BuildPhase.FURNISHING) {
                    continue;
                }
                List<SimPos> stances = VoxelReach.candidateStances(postRoofView, t.world, null, 3);
                boolean hasPostRoofAim = false;
                for (SimPos stance : stances) {
                    if (VoxelReach.choosePlacementAim(postRoofView, t.world, t.state, false, stance) != null) {
                        hasPostRoofAim = true;
                        break;
                    }
                }
                if (!hasPostRoofAim) {
                    BuildPhase supPhase = reqSup != null
                            ? phaseByWorld.get(reqSup.world)
                            : (below != null ? phaseByWorld.get(below.world) : null);
                    BuildPhase promoted = (supPhase == BuildPhase.ROOF) ? BuildPhase.ROOF : BuildPhase.STRUCTURE;
                    phaseByWorld.put(t.world, promoted);
                    deferByWorld.put(t.world, false);
                    changed = true;
                }
            }
        }
    }

    private static void enforceRequiredSupportPhaseMonotonicity(List<SimTarget> inputs,
                                                                Map<SimPos, SimTarget> byWorld,
                                                                Map<SimPos, BuildPhase> phaseByWorld,
                                                                Map<SimPos, Boolean> deferByWorld) {
        boolean changed = true;
        int guard = 0;
        while (changed && guard++ < 16) {
            changed = false;
            for (SimTarget t : inputs) {
                SimPos reqSupPos = VoxelReach.requiredSupportBlock(t.world, t.state);
                if (reqSupPos == null) {
                    continue;
                }
                SimTarget sup = byWorld.get(reqSupPos);
                if (sup == null) {
                    continue;
                }
                BuildPhase targetPhase = phaseByWorld.get(t.world);
                BuildPhase supPhase = phaseByWorld.get(sup.world);
                if (targetPhase == null || supPhase == null || targetPhase.ordinal() >= supPhase.ordinal()) {
                    continue;
                }
                boolean isAttachment = t.state.isLight() || t.state.isPassable()
                        || t.state.isFlowerPotOrPotted() || t.state.isCarpet();
                boolean canPromoteSup = supPhase == BuildPhase.FURNISHING
                        && !tHasExplicitLock(sup)
                        && sup.state.canClickForSupport()
                        && !sup.state.isPassable()
                        && !sup.state.isLight()
                        && !sup.state.isDoor();
                if (!isAttachment && canPromoteSup) {
                    phaseByWorld.put(sup.world, targetPhase);
                    deferByWorld.put(sup.world, false);
                } else {
                    phaseByWorld.put(t.world, supPhase);
                }
                changed = true;
            }
        }
    }

    private static boolean isLoadBearingFurnishingCandidate(SimTarget t) {
        return t != null
                && !tHasExplicitLock(t)
                && t.state.canClickForSupport()
                && !t.state.isPassable()
                && !t.state.isLight()
                && !t.state.isDoor();
    }

    private static Set<SimPos> computeGroundedNonFurnishing(Map<SimPos, SimTarget> byWorld,
                                                            Map<SimPos, BuildPhase> phaseByWorld,
                                                            Set<SimPos> terrainGrounded) {
        Set<SimPos> grounded = new HashSet<>(byWorld.size() * 2);
        ArrayDeque<SimPos> q = new ArrayDeque<>();
        for (SimPos root : terrainGrounded) {
            BuildPhase rp = phaseByWorld.get(root);
            if (rp != null && rp != BuildPhase.FURNISHING && grounded.add(root)) {
                q.addLast(root);
            }
        }
        while (!q.isEmpty()) {
            SimPos cur = q.removeFirst();
            for (SimFace dir : SimFace.values()) {
                SimPos nb = cur.relative(dir);
                if (!byWorld.containsKey(nb) || grounded.contains(nb)) {
                    continue;
                }
                BuildPhase np = phaseByWorld.get(nb);
                if (np != null && np != BuildPhase.FURNISHING) {
                    grounded.add(nb);
                    q.addLast(nb);
                }
            }
        }
        return grounded;
    }

    private static void promoteLoadBearingFurnishings(List<SimTarget> inputs,
                                                      Map<SimPos, SimTarget> byWorld,
                                                      Map<SimPos, BuildPhase> phaseByWorld,
                                                      Map<SimPos, Boolean> deferByWorld,
                                                      Set<SimPos> terrainGrounded) {
        // Compute non-FURNISHING targets reachable from terrainGrounded via {FOUNDATION_STAIRS, STRUCTURE, ROOF}.
        Set<SimPos> grounded = computeGroundedNonFurnishing(byWorld, phaseByWorld, terrainGrounded);
        List<SimTarget> disconnected = new ArrayList<>();
        for (SimTarget t : inputs) {
            BuildPhase p = phaseByWorld.get(t.world);
            if ((p == BuildPhase.STRUCTURE || p == BuildPhase.ROOF) && !grounded.contains(t.world)) {
                disconnected.add(t);
            }
        }
        if (disconnected.isEmpty()) {
            return;
        }

        // Pass A (Vertical column load): iteratively promote solid canClickForSupport() FURNISHING blocks
        // directly beneath disconnected STRUCTURE/ROOF targets (propagating downward through vertical columns).
        Set<SimPos> activeLoad = new HashSet<>(disconnected.size() * 2);
        for (SimTarget t : disconnected) {
            activeLoad.add(t.world);
        }
        boolean colChanged = true;
        while (colChanged) {
            colChanged = false;
            List<SimPos> snapshot = new ArrayList<>(activeLoad);
            for (SimPos uPos : snapshot) {
                BuildPhase uPhase = phaseByWorld.get(uPos);
                if (uPhase == null || uPhase == BuildPhase.FURNISHING) {
                    continue;
                }
                SimPos belowPos = uPos.below();
                SimTarget g = byWorld.get(belowPos);
                if (g == null || phaseByWorld.get(belowPos) != BuildPhase.FURNISHING
                        || !isLoadBearingFurnishingCandidate(g)) {
                    continue;
                }
                BuildPhase promotedPhase = (uPhase == BuildPhase.ROOF) ? BuildPhase.ROOF : BuildPhase.STRUCTURE;
                phaseByWorld.put(belowPos, promotedPhase);
                deferByWorld.put(belowPos, false);
                activeLoad.add(belowPos);
                colChanged = true;
            }
        }

        // Recompute grounded set after Pass A; if any STRUCTURE/ROOF targets remain disconnected (e.g. curved glass
        // dome panels spanning over air), bridge them via Pass B 0-1 shortest-path BFS from terrainGrounded.
        grounded = computeGroundedNonFurnishing(byWorld, phaseByWorld, terrainGrounded);
        List<SimTarget> remainingDisconnected = new ArrayList<>();
        for (SimTarget t : inputs) {
            BuildPhase p = phaseByWorld.get(t.world);
            if ((p == BuildPhase.STRUCTURE || p == BuildPhase.ROOF) && !grounded.contains(t.world)) {
                remainingDisconnected.add(t);
            }
        }
        if (remainingDisconnected.isEmpty()) {
            return;
        }

        Map<SimPos, Integer> dist = new HashMap<>(inputs.size() * 2);
        Map<SimPos, SimPos> parent = new HashMap<>(inputs.size() * 2);
        PriorityQueueForClosure queue = new PriorityQueueForClosure();

        for (SimPos root : terrainGrounded) {
            SimTarget rt = byWorld.get(root);
            if (rt == null) {
                continue;
            }
            BuildPhase rp = phaseByWorld.get(root);
            if (rp != null && rp != BuildPhase.FURNISHING) {
                dist.put(root, 0);
                parent.put(root, null);
                queue.push(root, 0);
            } else if (rp == BuildPhase.FURNISHING && isLoadBearingFurnishingCandidate(rt)) {
                dist.put(root, 1);
                parent.put(root, null);
                queue.push(root, 1);
            }
        }

        while (!queue.isEmpty()) {
            PriorityQueueForClosure.Entry cur = queue.pop();
            Integer best = dist.get(cur.pos);
            if (best == null || cur.cost > best) {
                continue;
            }
            for (SimFace dir : SimFace.values()) {
                SimPos next = cur.pos.relative(dir);
                SimTarget nt = byWorld.get(next);
                if (nt == null) {
                    continue;
                }
                BuildPhase np = phaseByWorld.get(next);
                int stepWeight;
                if (np != null && np != BuildPhase.FURNISHING) {
                    stepWeight = 0;
                } else if (np == BuildPhase.FURNISHING && isLoadBearingFurnishingCandidate(nt)) {
                    stepWeight = isDeferrableFurnishing(nt.state) ? 2 : 1;
                } else {
                    continue;
                }
                int candCost = cur.cost + stepWeight;
                Integer prev = dist.get(next);
                if (prev == null || candCost < prev) {
                    dist.put(next, candCost);
                    parent.put(next, cur.pos);
                    queue.push(next, candCost);
                }
            }
        }

        for (SimTarget target : remainingDisconnected) {
            if (!dist.containsKey(target.world)) {
                continue;
            }
            BuildPhase targetPhase = phaseByWorld.get(target.world);
            // Determine whether all non-furnishing ancestors/dependents on this branch are ROOF.
            boolean allRoofBranch = (targetPhase == BuildPhase.ROOF);
            if (allRoofBranch) {
                SimPos probe = parent.get(target.world);
                while (probe != null) {
                    BuildPhase pp = phaseByWorld.get(probe);
                    if (pp != null && pp != BuildPhase.FURNISHING) {
                        if (pp != BuildPhase.ROOF) {
                            allRoofBranch = false;
                        }
                        break;
                    }
                    probe = parent.get(probe);
                }
            }
            BuildPhase promotedPhase = allRoofBranch ? BuildPhase.ROOF : BuildPhase.STRUCTURE;
            SimPos cur = parent.get(target.world);
            while (cur != null) {
                SimTarget ct = byWorld.get(cur);
                BuildPhase cp = phaseByWorld.get(cur);
                if (ct != null && cp == BuildPhase.FURNISHING && isLoadBearingFurnishingCandidate(ct)) {
                    phaseByWorld.put(cur, promotedPhase);
                    deferByWorld.put(cur, false);
                } else if (ct != null && cp == BuildPhase.ROOF && promotedPhase == BuildPhase.STRUCTURE
                        && !tHasExplicitLock(ct) && isLoadBearingFurnishingCandidate(ct)
                        && isFurnishingGlazing(ct.state)) {
                    // Upgrade already-promoted glass link from ROOF to STRUCTURE if a STRUCTURE branch also needs it.
                    phaseByWorld.put(cur, BuildPhase.STRUCTURE);
                    deferByWorld.put(cur, false);
                }
                cur = parent.get(cur);
            }
        }
    }

    private static boolean isFurnishingGlazing(SimBlockState s) {
        if (s == null) {
            return false;
        }
        String p = s.path();
        return "glass".equals(p) || p.endsWith("_stained_glass") || p.endsWith("_pane") || "iron_bars".equals(p);
    }

    private static void promoteRoofMountedStructures(List<SimTarget> inputs,
                                                     Map<SimPos, SimTarget> byWorld,
                                                     Map<SimPos, BuildPhase> phaseByWorld,
                                                     Map<SimPos, Boolean> deferByWorld,
                                                     Set<SimPos> terrainGrounded) {
        // First promote any STRUCTURE column resting directly on top of a ROOF block so upper gable/dormer masonry
        // never caps a sloped roof course underneath before that roof course is placed.
        boolean columnChanged = true;
        while (columnChanged) {
            columnChanged = false;
            for (SimTarget t : inputs) {
                if (phaseByWorld.get(t.world) == BuildPhase.STRUCTURE
                        && !tHasExplicitLock(t)
                        && phaseByWorld.get(t.world.below()) == BuildPhase.ROOF) {
                    phaseByWorld.put(t.world, BuildPhase.ROOF);
                    deferByWorld.put(t.world, false);
                    columnChanged = true;
                }
            }
        }

        Set<SimPos> groundedStructure = new HashSet<>(inputs.size() * 2);
        ArrayDeque<SimPos> q = new ArrayDeque<>();
        for (SimPos root : terrainGrounded) {
            BuildPhase p = phaseByWorld.get(root);
            if ((p == BuildPhase.FOUNDATION_STAIRS || p == BuildPhase.STRUCTURE) && groundedStructure.add(root)) {
                q.add(root);
            }
        }
        while (!q.isEmpty()) {
            SimPos cur = q.removeFirst();
            for (SimFace dir : SimFace.values()) {
                SimPos nb = cur.relative(dir);
                if (!byWorld.containsKey(nb) || groundedStructure.contains(nb)) {
                    continue;
                }
                BuildPhase np = phaseByWorld.get(nb);
                if (np == BuildPhase.FOUNDATION_STAIRS || np == BuildPhase.STRUCTURE) {
                    groundedStructure.add(nb);
                    q.addLast(nb);
                }
            }
        }
        for (SimTarget t : inputs) {
            if (phaseByWorld.get(t.world) == BuildPhase.STRUCTURE
                    && !tHasExplicitLock(t)
                    && !groundedStructure.contains(t.world)) {
                phaseByWorld.put(t.world, BuildPhase.ROOF);
                deferByWorld.put(t.world, false);
            }
        }
    }

    private static void ensurePhaseOneGroundSupportClosure(List<SimTarget> inputs,
                                                           Map<SimPos, SimTarget> byWorld,
                                                           Map<SimPos, BuildPhase> phaseByWorld,
                                                           Map<SimPos, Boolean> deferByWorld,
                                                           Set<SimPos> terrainGrounded) {
        // First pull vertical support columns directly below FOUNDATION_STAIRS blocks.
        List<SimPos> seeds = new ArrayList<>();
        for (SimTarget t : inputs) {
            if (phaseByWorld.get(t.world) == BuildPhase.FOUNDATION_STAIRS) {
                seeds.add(t.world);
            }
        }
        for (SimPos seed : seeds) {
            SimPos below = seed.below();
            while (byWorld.containsKey(below)) {
                SimTarget sup = byWorld.get(below);
                if (phaseByWorld.get(below) == BuildPhase.FOUNDATION_STAIRS) {
                    break;
                }
                if (!tHasExplicitLock(sup) && !sup.state.isPassable() && !sup.state.isDoor()) {
                    phaseByWorld.put(below, BuildPhase.FOUNDATION_STAIRS);
                    deferByWorld.put(below, false);
                }
                below = below.below();
            }
        }

        // Next run shortest-path 6-connected BFS from terrainGrounded through FOUNDATION_STAIRS + STRUCTURE
        // so upper-floor landings/stairs connect via adjacent stairwell stringer walls down to ground!
        Map<SimPos, Integer> dist = new HashMap<>(inputs.size() * 2);
        Map<SimPos, SimPos> parent = new HashMap<>(inputs.size() * 2);
        PriorityQueueForClosure queue = new PriorityQueueForClosure();

        for (SimPos root : terrainGrounded) {
            SimTarget rt = byWorld.get(root);
            if (rt == null) {
                continue;
            }
            BuildPhase rp = phaseByWorld.get(root);
            if (rp == BuildPhase.FOUNDATION_STAIRS || rp == BuildPhase.STRUCTURE) {
                int w = (rp == BuildPhase.FOUNDATION_STAIRS) ? 0 : 1;
                dist.put(root, w);
                parent.put(root, null);
                queue.push(root, w);
            }
        }

        while (!queue.isEmpty()) {
            PriorityQueueForClosure.Entry cur = queue.pop();
            Integer best = dist.get(cur.pos);
            if (best == null || cur.cost > best) {
                continue;
            }
            for (SimFace dir : SimFace.values()) {
                SimPos next = cur.pos.relative(dir);
                SimTarget nt = byWorld.get(next);
                if (nt == null || nt.state.isPassable() || nt.state.isDoor()) {
                    continue;
                }
                BuildPhase np = phaseByWorld.get(next);
                if (np != BuildPhase.FOUNDATION_STAIRS && np != BuildPhase.STRUCTURE) {
                    continue;
                }
                int stepWeight = (np == BuildPhase.FOUNDATION_STAIRS) ? 0 : (dir == SimFace.UP ? 1 : 2);
                int candCost = cur.cost + stepWeight;
                Integer prev = dist.get(next);
                if (prev == null || candCost < prev) {
                    dist.put(next, candCost);
                    parent.put(next, cur.pos);
                    queue.push(next, candCost);
                }
            }
        }

        List<SimPos> allP1 = new ArrayList<>();
        for (SimTarget t : inputs) {
            if (phaseByWorld.get(t.world) == BuildPhase.FOUNDATION_STAIRS) {
                allP1.add(t.world);
            }
        }
        for (SimPos target : allP1) {
            SimPos cur = parent.get(target);
            while (cur != null) {
                SimTarget ct = byWorld.get(cur);
                if (ct != null && !tHasExplicitLock(ct) && phaseByWorld.get(cur) == BuildPhase.STRUCTURE) {
                    phaseByWorld.put(cur, BuildPhase.FOUNDATION_STAIRS);
                    deferByWorld.put(cur, false);
                }
                cur = parent.get(cur);
            }
        }

        // Prevent Phase 1 from sealing a STRUCTURE pocket on all 6 sides.
        boolean changed = true;
        while (changed) {
            changed = false;
            for (SimTarget t : inputs) {
                if (phaseByWorld.get(t.world) != BuildPhase.STRUCTURE || tHasExplicitLock(t)) {
                    continue;
                }
                int closedSides = 0;
                for (SimFace d : SimFace.values()) {
                    SimPos nb = t.world.relative(d);
                    if (phaseByWorld.get(nb) == BuildPhase.FOUNDATION_STAIRS
                            || (!byWorld.containsKey(nb) && terrainGrounded.contains(t.world) && d == SimFace.DOWN)) {
                        closedSides++;
                    }
                }
                if (closedSides >= 5) {
                    phaseByWorld.put(t.world, BuildPhase.FOUNDATION_STAIRS);
                    deferByWorld.put(t.world, false);
                    changed = true;
                }
            }
        }
    }

    private static final class PriorityQueueForClosure {
        record Entry(SimPos pos, int cost) implements Comparable<Entry> {
            @Override
            public int compareTo(Entry o) {
                return Integer.compare(this.cost, o.cost);
            }
        }

        private final java.util.PriorityQueue<Entry> pq = new java.util.PriorityQueue<>();

        void push(SimPos pos, int cost) {
            pq.add(new Entry(pos, cost));
        }

        boolean isEmpty() {
            return pq.isEmpty();
        }

        Entry pop() {
            return pq.poll();
        }
    }

    private static boolean tHasExplicitLock(SimTarget t) {
        return t != null && t.hasExplicitContract && t.explicitContract != null
                && t.explicitContract.clusterId() != null;
    }

    private static boolean isNonRoofBottomStair(SimTarget t) {
        return t != null && t.state.isStair() && !isRoofMaterial(t.state)
                && !"top".equals(t.state.properties().get("half"));
    }

    private static boolean isWalkableFloorBlock(SimBlockState state, SimPos worldPos, Map<SimPos, SimTarget> byWorld) {
        if (state == null || isRoofMaterial(state) || state.isPassable() || state.isDoor() || state.isLight()) {
            return false;
        }
        double maxY = state.collisionMaxY();
        if (!(maxY == 0.5 || (maxY >= 0.875 && maxY <= 1.0))) {
            return false;
        }
        SimTarget footAbove = byWorld.get(worldPos.above());
        SimTarget headAbove = byWorld.get(worldPos.above(2));
        boolean footClear = footAbove == null || footAbove.state.isPassable() || footAbove.state.isHandOpenableDoor()
                || isRoofMaterial(footAbove.state);
        boolean headClear = headAbove == null || headAbove.state.isPassable() || headAbove.state.isHandOpenableDoor()
                || isRoofMaterial(headAbove.state);
        return footClear && headClear;
    }

    private static void promoteGroundFloorCirculationSpine(List<SimTarget> inputs,
                                                           Map<SimPos, SimTarget> byWorld,
                                                           Map<SimPos, BuildPhase> phaseByWorld,
                                                           Map<SimPos, Boolean> deferByWorld,
                                                           Set<SimPos> circulationStairsWorld) {
        List<SimPos> entranceNodes = new ArrayList<>();
        List<SimPos> upperStairBases = new ArrayList<>();
        Map<SimPos, SimTarget> floorOneWalkable = new HashMap<>();

        for (SimTarget t : inputs) {
            if (t.local.y() == 1 && isWalkableFloorBlock(t.state, t.world, byWorld)) {
                floorOneWalkable.put(t.world, t);
                if (circulationStairsWorld.contains(t.world)) {
                    entranceNodes.add(t.world);
                }
            } else if (t.local.y() == 2 && circulationStairsWorld.contains(t.world)) {
                for (SimFace dir : SimFace.HORIZONTAL) {
                    SimPos baseFloor = t.world.below().relative(dir);
                    if (byWorld.containsKey(baseFloor)) {
                        upperStairBases.add(baseFloor);
                    }
                }
            }
        }
        if (entranceNodes.isEmpty() || upperStairBases.isEmpty() || floorOneWalkable.isEmpty()) {
            return;
        }
        // Expand entranceNodes to adjacent floor-1 walkable tiles right next to y=1 entrance stairs.
        List<SimPos> seeds = new ArrayList<>(entranceNodes);
        for (SimTarget t : inputs) {
            if (t.local.y() == 1 && circulationStairsWorld.contains(t.world)) {
                for (SimFace dir : SimFace.HORIZONTAL) {
                    SimPos adj = t.world.relative(dir);
                    if (floorOneWalkable.containsKey(adj)) {
                        seeds.add(adj);
                    }
                }
            }
        }
        if (seeds.isEmpty()) {
            return;
        }

        Map<SimPos, SimPos> parent = new HashMap<>();
        ArrayDeque<SimPos> queue = new ArrayDeque<>();
        for (SimPos s : seeds) {
            if (parent.putIfAbsent(s, s) == null) {
                queue.add(s);
            }
        }
        while (!queue.isEmpty()) {
            SimPos cur = queue.removeFirst();
            for (SimFace dir : SimFace.HORIZONTAL) {
                SimPos next = cur.relative(dir);
                if (floorOneWalkable.containsKey(next) && !parent.containsKey(next)) {
                    parent.put(next, cur);
                    queue.addLast(next);
                }
            }
        }

        Set<SimPos> spine = new HashSet<>();
        for (SimPos goal : upperStairBases) {
            SimPos cur = goal;
            while (cur != null && parent.containsKey(cur)) {
                spine.add(cur);
                for (SimFace side : SimFace.HORIZONTAL) {
                    SimPos wide = cur.relative(side);
                    if (floorOneWalkable.containsKey(wide)) {
                        spine.add(wide);
                    }
                }
                SimPos prev = parent.get(cur);
                if (cur.equals(prev)) {
                    break;
                }
                cur = prev;
            }
        }
        for (SimPos pos : spine) {
            SimTarget t = byWorld.get(pos);
            if (t != null && !tHasExplicitLock(t) && phaseByWorld.get(pos) == BuildPhase.STRUCTURE) {
                phaseByWorld.put(pos, BuildPhase.FOUNDATION_STAIRS);
                deferByWorld.put(pos, false);
            }
        }
    }

    private static Set<SimPos> findCirculationStairs(List<SimTarget> inputs, Map<SimPos, SimTarget> byLocal) {
        Set<SimPos> stairs = new HashSet<>();
        for (SimTarget t : inputs) {
            if (!isNonRoofBottomStair(t)) {
                continue;
            }
            SimPos lp = t.local;
            if (lp.y() <= 1) {
                stairs.add(t.world);
                continue;
            }
            SimFace dir = SimFace.byName(t.state.properties().get("facing"));
            if (dir != null) {
                boolean stepsUp = isNonRoofBottomStair(byLocal.get(lp.relative(dir).above()));
                boolean stepsDown = isNonRoofBottomStair(byLocal.get(lp.relative(dir.opposite()).below()));
                if (stepsUp || stepsDown) {
                    stairs.add(t.world);
                }
            }
        }
        return stairs;
    }

    private static BuildPhase classifyPhase(SimTarget t,
                                            Map<SimPos, SimTarget> byLocal,
                                            Map<SimPos, SimTarget> byWorld,
                                            Set<SimPos> foundationWorld,
                                            Set<SimPos> circulationStairsWorld,
                                            int maxWallTopY,
                                            int minLocalY) {
        if (isFurnishingCandidate(t, byLocal, circulationStairsWorld) && !circulationStairsWorld.contains(t.world)) {
            return BuildPhase.FURNISHING;
        }
        if (isRoofCandidate(t, maxWallTopY, minLocalY)) {
            return BuildPhase.ROOF;
        }
        // Phase 1 (FOUNDATION_STAIRS): ground-contact piers/foundations (local.y <= 0), ground-floor subfloor deck
        // (local.y == 1 walkable tiles), and ground/Story-1 circulation stairs (local.y <= 5) so permanent vertical
        // access from ground up to Floor 1 & Floor 2 is immediately established without floating upper-story rooms!
        if (foundationWorld.contains(t.world)
                || t.local.y() <= 0
                || (circulationStairsWorld.contains(t.world) && t.local.y() <= 5)
                || (t.local.y() == 1 && isWalkableFloorBlock(t.state, t.world, byWorld))) {
            return BuildPhase.FOUNDATION_STAIRS;
        }
        return BuildPhase.STRUCTURE;
    }

    private static boolean isRoofMaterial(SimBlockState s) {
        return s.path().contains("shingles");
    }

    private static boolean isRoofCandidate(SimTarget t, int maxWallTopY, int minLocalY) {
        SimBlockState s = t.state;
        if (isRoofMaterial(s)) {
            return true;
        }
        String p = s.path();
        int ly = t.local.y();
        if (("bricks".equals(p) || "brick_slab".equals(p) || "brick_stairs".equals(p)) && ly >= minLocalY + 8) {
            return true;
        }
        return maxWallTopY > minLocalY + 2 && ly > maxWallTopY;
    }

    private static boolean isFurnishingCandidate(SimTarget t,
                                                 Map<SimPos, SimTarget> byLocal,
                                                 Set<SimPos> circulationStairsWorld) {
        SimBlockState s = t.state;
        String p = s.path();
        if (s.isLight() || s.isDoor() || p.endsWith("_trapdoor") || p.endsWith("_fence_gate")) {
            return true;
        }
        if ("glass".equals(p) || p.endsWith("_stained_glass") || p.endsWith("_pane") || "iron_bars".equals(p)) {
            return true;
        }
        if (p.contains("bookshelf") || p.endsWith("_table") || p.endsWith("_chair") || p.endsWith("_bench")
                || p.endsWith("_couch") || p.endsWith("_sofa") || p.endsWith("_stool") || p.endsWith("_desk")
                || p.endsWith("_cabinet") || p.endsWith("_drawer") || p.endsWith("_counter")
                || p.endsWith("_bed") || "flower_pot".equals(p) || p.startsWith("potted_")
                || p.endsWith("_carpet") || p.endsWith("_banner") || "crafting_table".equals(p)
                || "furnace".equals(p) || "barrel".equals(p) || "chest".equals(p) || "lectern".equals(p)
                || "enchanting_table".equals(p)) {
            return true;
        }
        if (isNonRoofBottomStair(t) && !circulationStairsWorld.contains(t.world)
                && t.local.y() > 1 && !byLocal.containsKey(t.local.above())) {
            SimTarget belowLocal = byLocal.get(t.local.below());
            if (belowLocal != null && !belowLocal.state.isLight() && !belowLocal.state.isPassable()
                    && !belowLocal.state.isDoor() && !belowLocal.state.isTrapdoor()) {
                return true;
            }
        }
        return false;
    }

    private static final List<String> DEFERRABLE_FURNISHING_HINTS = List.of(
            "bookshelf", "chair", "table", "bench", "stool", "desk", "shelf", "shelves", "counter",
            "cupboard", "drawer", "cabinet", "couch", "sofa", "bed", "carpet", "rug", "banner",
            "painting", "item_frame", "flower_pot", "potted_", "candle", "chandelier", "cushion",
            "curtain", "trophy", "statue", "lectern", "enchanting_table", "jukebox", "note_block",
            "bell", "armor_stand", "hanging_sign"
    );

    public static boolean isDeferrableFurnishing(SimBlockState state) {
        if (state == null || state.isAir()) {
            return false;
        }
        String p = state.path();
        if (state.isDoor() || p.endsWith("_trapdoor") || p.endsWith("_fence")
                || p.endsWith("_wall") || p.endsWith("_gate")
                || "glass".equals(p) || p.endsWith("_stained_glass") || p.endsWith("_pane")
                || "iron_bars".equals(p) || p.endsWith("_bars")
                || "crafting_table".equals(p) || "furnace".equals(p)
                || "barrel".equals(p) || "chest".equals(p)) {
            return false;
        }
        if (state.isLight()) {
            return true;
        }
        for (String hint : DEFERRABLE_FURNISHING_HINTS) {
            if (p.contains(hint)) {
                return true;
            }
        }
        return false;
    }

    private static void scheduleFoundationStairs(List<SimTarget> items,
                                                 List<SimPos> circulationAnchors,
                                                 Map<SimPos, String> explicitCluster,
                                                 Map<SimPos, Boolean> deferByWorld,
                                                 Set<SimPos> placedSoFar,
                                                 Set<SimPos> terrainGrounded,
                                                 List<ScheduledTarget> out) {
        if (items.isEmpty()) {
            return;
        }
        List<SimTarget> piers = new ArrayList<>();
        List<SimTarget> groundDeck = new ArrayList<>();
        List<SimTarget> firstStairs = new ArrayList<>();
        for (SimTarget t : items) {
            if (t.local.y() <= 0) {
                piers.add(t);
            } else if (t.local.y() == 1 && !t.state.isStair()) {
                groundDeck.add(t);
            } else {
                firstStairs.add(t);
            }
        }

        SimPos cursor = circulationAnchors.isEmpty() ? null : circulationAnchors.get(0);
        if (!piers.isEmpty()) {
            Map<SimPos, List<SimTarget>> clusters = groupIntoClusters(piers, 0);
            List<SimPos> orderedKeys = tourClusters(clusters, Comparator.comparingInt(SimPos::y), cursor);
            List<ScheduledTarget> stage = new ArrayList<>(piers.size());
            for (SimPos key : orderedKeys) {
                List<SimTarget> group = clusters.get(key);
                group.sort(Comparator.comparingInt((SimTarget t) -> t.world.y())
                        .thenComparing(t -> t.state.isStair())
                        .thenComparing(SimTarget::world, BUILD_POS_ORDER));
                String defaultCid = clusterToken("fnd", key);
                for (SimTarget t : group) {
                    String cid = explicitCluster.getOrDefault(t.world, defaultCid);
                    stage.add(new ScheduledTarget(t.index, t.local, t.world, t.state,
                            new StepContract(BuildPhase.FOUNDATION_STAIRS, cid, deferByWorld.getOrDefault(t.world, false))));
                }
                cursor = group.get(group.size() - 1).world;
            }
            appendSupportOrdered(stage, placedSoFar, terrainGrounded, out);
        }

        // Sort Floor-1 subfloor deck far-to-near relative to entrance stairs so NPC never traps itself in crawlspace!
        if (!groundDeck.isEmpty()) {
            Map<SimPos, List<SimTarget>> deckClusters = groupIntoClusters(groundDeck, 0);
            List<SimPos> deckKeys = new ArrayList<>(deckClusters.keySet());
            deckKeys.sort(Comparator.<SimPos>comparingDouble(ck ->
                    -minHorizontalDistSqrToAnchors(deckClusters.get(ck), circulationAnchors))
                    .thenComparingInt(SimPos::z)
                    .thenComparingInt(SimPos::x));
            List<ScheduledTarget> stage = new ArrayList<>(groundDeck.size());
            for (SimPos key : deckKeys) {
                List<SimTarget> patch = deckClusters.get(key);
                patch.sort(Comparator.comparingDouble((SimTarget t) -> -minDistSqrToAnchors(t.world, circulationAnchors))
                        .thenComparing(SimTarget::world, BUILD_POS_ORDER));
                String defaultCid = clusterToken("fnd_deck", key);
                for (SimTarget t : patch) {
                    String cid = explicitCluster.getOrDefault(t.world, defaultCid);
                    stage.add(new ScheduledTarget(t.index, t.local, t.world, t.state,
                            new StepContract(BuildPhase.FOUNDATION_STAIRS, cid, deferByWorld.getOrDefault(t.world, false))));
                }
                cursor = patch.get(patch.size() - 1).world;
            }
            appendSupportOrdered(stage, placedSoFar, terrainGrounded, Map.of(),
                    target -> (int) Math.sqrt(minDistSqrToAnchors(target.world, circulationAnchors)), out);
        }

        if (!firstStairs.isEmpty()) {
            Map<SimPos, List<SimTarget>> stairClusters = groupIntoClusters(firstStairs, 0);
            List<SimPos> stairKeys = tourClusters(stairClusters, Comparator.comparingInt(SimPos::y), cursor);
            List<ScheduledTarget> stage = new ArrayList<>(firstStairs.size());
            for (SimPos key : stairKeys) {
                List<SimTarget> group = stairClusters.get(key);
                group.sort(Comparator.comparingInt((SimTarget t) -> t.world.y())
                        .thenComparing(t -> t.state.isStair())
                        .thenComparing(SimTarget::world, BUILD_POS_ORDER));
                String defaultCid = clusterToken("fnd_stair", key);
                for (SimTarget t : group) {
                    String cid = explicitCluster.getOrDefault(t.world, defaultCid);
                    stage.add(new ScheduledTarget(t.index, t.local, t.world, t.state,
                            new StepContract(BuildPhase.FOUNDATION_STAIRS, cid, deferByWorld.getOrDefault(t.world, false))));
                }
            }
            appendSupportOrdered(stage, placedSoFar, terrainGrounded, out);
        }
    }

    private static void scheduleStructure(List<SimTarget> items,
                                          List<SimPos> circulationAnchors,
                                          Set<SimPos> circulationStairsWorld,
                                          Map<SimPos, SimTarget> allByWorld,
                                          Map<SimPos, BuildPhase> phaseByWorld,
                                          Map<SimPos, String> explicitCluster,
                                          Map<SimPos, Boolean> deferByWorld,
                                          Set<SimPos> placedSoFar,
                                          Set<SimPos> terrainGrounded,
                                          List<ScheduledTarget> out) {
        if (items.isEmpty()) {
            return;
        }
        int minY = items.stream().mapToInt(t -> t.local.y()).min().orElse(2);
        int baseOffset = (minY <= 2) ? 2 : minY;

        Map<Integer, List<SimTarget>> bands = new TreeMap<>();
        for (SimTarget t : items) {
            int band = Math.floorDiv(t.local.y() - baseOffset, CLUSTER_SPAN_Y);
            bands.computeIfAbsent(band, ignored -> new ArrayList<>()).add(t);
        }

        double centerX = items.stream().mapToInt(t -> t.world.x()).average().orElse(0.0);
        double centerZ = items.stream().mapToInt(t -> t.world.z()).average().orElse(0.0);

        for (Map.Entry<Integer, List<SimTarget>> bandEntry : bands.entrySet()) {
            int band = bandEntry.getKey();
            List<SimTarget> bandItems = bandEntry.getValue();
            int bandMaxY = bandItems.stream().mapToInt(t -> t.local.y()).max().orElse(0);
            boolean hasOverheadDeck = bandMaxY >= baseOffset + 2;

            List<SimTarget> mainCells = new ArrayList<>();
            List<SimTarget> bandStairs = new ArrayList<>();
            for (SimTarget t : bandItems) {
                if (circulationStairsWorld.contains(t.world)) {
                    bandStairs.add(t);
                } else {
                    mainCells.add(t);
                }
            }

            List<ScheduledTarget> bandScheduled = new ArrayList<>(bandItems.size());

            // Pack story walls (y..y+2) + overhead floor deck (y+3) into unified 5x4x5 reach clusters sorted
            // far-to-near relative to stairs ("peeling the onion" retreat) so each story finishes in ONE pass!
            if (!mainCells.isEmpty()) {
                Map<SimPos, List<SimTarget>> storyClusters = new LinkedHashMap<>();
                for (SimTarget t : mainCells) {
                    SimPos ck = new SimPos(
                            Math.floorDiv(t.local.x(), CLUSTER_SPAN_X),
                            band,
                            Math.floorDiv(t.local.z(), CLUSTER_SPAN_Z)
                    );
                    storyClusters.computeIfAbsent(ck, ignored -> new ArrayList<>()).add(t);
                }
                List<SimPos> clusterKeys = new ArrayList<>(storyClusters.keySet());
                clusterKeys.sort(Comparator.<SimPos>comparingDouble(ck ->
                        -minHorizontalDistSqrToAnchors(storyClusters.get(ck), circulationAnchors))
                        .thenComparingInt(SimPos::z)
                        .thenComparingInt(SimPos::x));

                for (SimPos ck : clusterKeys) {
                    List<SimTarget> cluster = storyClusters.get(ck);
                    cluster.sort(Comparator
                            // Place walls (y < bandMaxY) outside-in first, then cap overhead ceiling deck (y == bandMaxY) far-to-near!
                            .comparing((SimTarget t) -> hasOverheadDeck && t.local.y() == bandMaxY)
                            .thenComparingInt(t -> hasOverheadDeck ? -outerChebyshevDist(t.world, centerX, centerZ) : 0)
                            .thenComparingInt(t -> t.world.y())
                            .thenComparingDouble(t -> hasOverheadDeck ? -minDistSqrToAnchors(t.world, circulationAnchors) : 0.0)
                            .thenComparing(t -> t.state.isTopSlab())
                            .thenComparing(SimTarget::world, BUILD_POS_ORDER));
                    String defaultCid = "str_" + bandTag(band) + "_" + coordTag(ck.x()) + "_" + coordTag(ck.z());
                    for (SimTarget t : cluster) {
                        String cid = explicitCluster.getOrDefault(t.world, defaultCid);
                        StepContract sc = new StepContract(BuildPhase.STRUCTURE, cid,
                                deferByWorld.getOrDefault(t.world, false));
                        bandScheduled.add(new ScheduledTarget(t.index, t.local, t.world, t.state, sc));
                    }
                }
            }

            // Build this story's circulation stairs right after the story's walls & overhead deck so the worker
            // climbs directly onto the newly completed floor above!
            if (!bandStairs.isEmpty()) {
                SimPos stairStart = bandScheduled.isEmpty() ? circulationAnchors.get(0)
                        : bandScheduled.get(bandScheduled.size() - 1).world;
                Map<SimPos, List<SimTarget>> stairClusters = new LinkedHashMap<>();
                for (SimTarget t : bandStairs) {
                    SimPos ck = new SimPos(
                            Math.floorDiv(t.local.x(), CLUSTER_SPAN_X),
                            band,
                            Math.floorDiv(t.local.z(), CLUSTER_SPAN_Z)
                    );
                    stairClusters.computeIfAbsent(ck, ignored -> new ArrayList<>()).add(t);
                }
                List<SimPos> sKeys = tourClusters(stairClusters, null, stairStart);
                for (SimPos ck : sKeys) {
                    List<SimTarget> group = stairClusters.get(ck);
                    group.sort(Comparator.comparingInt((SimTarget t) -> t.world.y())
                            .thenComparing(SimTarget::world, BUILD_POS_ORDER));
                    String defaultCid = "stair_" + bandTag(band) + "_" + coordTag(ck.x()) + "_" + coordTag(ck.z());
                    for (SimTarget t : group) {
                        String cid = explicitCluster.getOrDefault(t.world, defaultCid);
                        bandScheduled.add(new ScheduledTarget(t.index, t.local, t.world, t.state,
                                new StepContract(BuildPhase.STRUCTURE, cid, deferByWorld.getOrDefault(t.world, false))));
                    }
                }
            }

            appendSupportOrdered(bandScheduled, placedSoFar, terrainGrounded, Map.of(),
                    target -> hasOverheadDeck ? outerChebyshevDist(target.world, centerX, centerZ) : 0, out);
        }
    }

    private static int outerChebyshevDist(SimPos worldPos, double centerX, double centerZ) {
        return (int) Math.round(Math.max(Math.abs(worldPos.x() - centerX), Math.abs(worldPos.z() - centerZ)));
    }

    private static boolean isHorizontalDeckBlock(SimTarget t,
                                                 int bandMinY,
                                                 Map<SimPos, SimTarget> allByWorld,
                                                 Map<SimPos, BuildPhase> phaseByWorld) {
        if (t.local.y() != bandMinY) {
            return false;
        }
        SimTarget above = allByWorld.get(t.world.above());
        if (above == null) {
            return true;
        }
        BuildPhase abovePhase = phaseByWorld.get(above.world);
        return abovePhase == BuildPhase.STRUCTURE || abovePhase == BuildPhase.FURNISHING;
    }

    private static void scheduleRoof(List<SimTarget> items,
                                     Map<SimPos, String> explicitCluster,
                                     Map<SimPos, Boolean> deferByWorld,
                                     Set<SimPos> placedSoFar,
                                     Set<SimPos> terrainGrounded,
                                     List<ScheduledTarget> out) {
        if (items.isEmpty()) {
            return;
        }
        Set<SimPos> roofPositions = new HashSet<>(items.size() * 2);
        for (SimTarget t : items) {
            roofPositions.add(t.world);
        }
        Map<SimPos, Integer> eaveDist = new HashMap<>(items.size() * 2);
        ArrayDeque<SimPos> q = new ArrayDeque<>();
        for (SimTarget t : items) {
            boolean wallSupported = placedSoFar.contains(t.world.below());
            if (!wallSupported) {
                for (SimFace dir : SimFace.HORIZONTAL) {
                    if (placedSoFar.contains(t.world.relative(dir))) {
                        wallSupported = true;
                        break;
                    }
                }
            }
            if (wallSupported) {
                eaveDist.put(t.world, 0);
                q.add(t.world);
            }
        }
        while (!q.isEmpty()) {
            SimPos cur = q.removeFirst();
            int d = eaveDist.get(cur);
            for (SimFace dir : SimFace.values()) {
                SimPos next = cur.relative(dir);
                if (roofPositions.contains(next) && !eaveDist.containsKey(next)) {
                    eaveDist.put(next, d + 1);
                    q.addLast(next);
                }
            }
        }

        int minRoofY = items.stream().mapToInt(t -> t.local.y()).min().orElse(0);
        TreeMap<Integer, List<SimTarget>> byLayer = new TreeMap<>();
        for (SimTarget t : items) {
            byLayer.computeIfAbsent(t.local.y(), ignored -> new ArrayList<>()).add(t);
        }

        // Schedule roof layer-by-layer (eaves-to-ridge) in 5x1x5 horizontal reach clusters so an upper roof
        // course never seals standing headroom or sightlines needed by an interior block of the course below.
        // Compact ridge/dome cap layers (<= 32 blocks) stay in a single linear sweep cluster so perimeter tiles
        // never close all 4 horizontal sightlines around interior hollow cap cells before they are placed.
        int maxRoofY = byLayer.lastKey();
        for (Map.Entry<Integer, List<SimTarget>> layerEntry : byLayer.entrySet()) {
            int layerY = layerEntry.getKey();
            List<SimTarget> layerItems = layerEntry.getValue();
            if (layerY == maxRoofY && layerItems.size() <= 32) {
                List<SimTarget> capSorted = new ArrayList<>(layerItems);
                capSorted.sort(Comparator
                        .comparing((SimTarget t) -> t.state.isTopSlab())
                        .thenComparing(SimTarget::world, BUILD_POS_ORDER));
                String capCid = "roof_cap_" + (layerY - minRoofY);
                List<ScheduledTarget> capStage = new ArrayList<>(capSorted.size());
                for (SimTarget t : capSorted) {
                    String cid = explicitCluster.getOrDefault(t.world, capCid);
                    StepContract sc = new StepContract(BuildPhase.ROOF, cid,
                            deferByWorld.getOrDefault(t.world, false));
                    capStage.add(new ScheduledTarget(t.index, t.local, t.world, t.state, sc));
                }
                appendSupportOrdered(capStage, placedSoFar, terrainGrounded, Map.of(), target -> target.world.z(), out);
                continue;
            }
            Map<SimPos, List<SimTarget>> clusters = new LinkedHashMap<>();
            for (SimTarget t : layerItems) {
                SimPos ck = new SimPos(
                        Math.floorDiv(t.local.x(), CLUSTER_SPAN_X),
                        layerY - minRoofY,
                        Math.floorDiv(t.local.z(), CLUSTER_SPAN_Z)
                );
                clusters.computeIfAbsent(ck, ignored -> new ArrayList<>()).add(t);
            }
            SimPos startCursor = out.isEmpty() ? null : out.get(out.size() - 1).world;
            List<SimPos> orderedKeys = tourClusters(
                    clusters,
                    Comparator.comparingInt(ck -> clusters.get(ck).stream()
                            .mapToInt(t -> eaveDist.getOrDefault(t.world, 99)).min().orElse(99)),
                    startCursor
            );

            List<ScheduledTarget> layerStage = new ArrayList<>(layerEntry.getValue().size());
            for (SimPos ck : orderedKeys) {
                List<SimTarget> group = clusters.get(ck);
                group.sort(Comparator
                        .comparingInt((SimTarget t) -> eaveDist.getOrDefault(t.world, 99))
                        .thenComparing(t -> t.state.isTopSlab())
                        .thenComparing(SimTarget::world, BUILD_POS_ORDER));
                String defaultCid = clusterToken("roof", ck);
                for (SimTarget t : group) {
                    String cid = explicitCluster.getOrDefault(t.world, defaultCid);
                    StepContract sc = new StepContract(BuildPhase.ROOF, cid,
                            deferByWorld.getOrDefault(t.world, false));
                    layerStage.add(new ScheduledTarget(t.index, t.local, t.world, t.state, sc));
                }
            }
            appendSupportOrdered(layerStage, placedSoFar, terrainGrounded, Map.of(),
                    target -> eaveDist.getOrDefault(target.world, 99), out);
        }
    }

    private static void scheduleFurnishing(List<SimTarget> items,
                                           Map<SimPos, SimTarget> byWorld,
                                           Map<SimPos, String> explicitCluster,
                                           Map<SimPos, Boolean> deferByWorld,
                                           Set<SimPos> placedSoFar,
                                           Set<SimPos> terrainGrounded,
                                           List<ScheduledTarget> out) {
        if (items.isEmpty()) {
            return;
        }
        // Compute alcove recess depth from permanent open room air (!byWorld.containsKey(nb)) through
        // interior FURNISHING blocks so deep alcoves (e.g. z=6 -> z=5 -> z=4) always fill back-to-front!
        Set<SimPos> interiorFurn = new HashSet<>(items.size() * 2);
        for (SimTarget t : items) {
            if (furnishingSubRank(t.state) < 2) {
                interiorFurn.add(t.world);
            }
        }
        Map<SimPos, Integer> recessDepth = new HashMap<>(interiorFurn.size() * 2);
        ArrayDeque<SimPos> rq = new ArrayDeque<>();
        for (SimPos pos : interiorFurn) {
            for (SimFace dir : SimFace.HORIZONTAL) {
                if (!byWorld.containsKey(pos.relative(dir))) {
                    recessDepth.put(pos, 1);
                    rq.addLast(pos);
                    break;
                }
            }
        }
        while (!rq.isEmpty()) {
            SimPos cur = rq.removeFirst();
            int d = recessDepth.get(cur);
            for (SimFace dir : SimFace.values()) {
                SimPos next = cur.relative(dir);
                if (interiorFurn.contains(next) && !recessDepth.containsKey(next)) {
                    recessDepth.put(next, d + 1);
                    rq.addLast(next);
                }
            }
        }

        Map<SimPos, List<SimTarget>> clusters = groupIntoClusters(items, 1);
        SimPos startCursor = out.isEmpty() ? null : out.get(out.size() - 1).world;
        List<SimPos> orderedKeys = tourClusters(clusters, Comparator.comparingInt(SimPos::y).reversed(), startCursor);

        List<ScheduledTarget> stage = new ArrayList<>(items.size());
        for (SimPos ck : orderedKeys) {
            List<SimTarget> group = clusters.get(ck);
            group.sort(Comparator
                    .comparingInt((SimTarget t) -> furnishingSubRank(t.state))
                    .thenComparingInt(t -> -recessDepth.getOrDefault(t.world, 99))
                    .thenComparingInt(t -> (t.state.isPairedLower() || t.state.isUpperHalf() || t.state.isLight())
                            ? t.world.y() : -t.world.y())
                    .thenComparing(t -> t.state.isUpperHalf())
                    .thenComparing(SimTarget::world, BUILD_POS_ORDER));
            String defaultCid = clusterToken("furn", ck);
            for (SimTarget t : group) {
                String cid = explicitCluster.getOrDefault(t.world, defaultCid);
                boolean defer = deferByWorld.getOrDefault(t.world, isDeferrableFurnishing(t.state));
                StepContract sc = new StepContract(BuildPhase.FURNISHING, cid, defer);
                stage.add(new ScheduledTarget(t.index, t.local, t.world, t.state, sc));
            }
        }
        appendSupportOrdered(stage, placedSoFar, terrainGrounded, recessDepth,
                target -> recessDepth.getOrDefault(target.world, 99), out);
    }

    private static int furnishingSubRank(SimBlockState s) {
        String p = s.path();
        if (s.isDoor() || p.endsWith("_trapdoor") || p.endsWith("_fence_gate")) {
            return 3;
        }
        if ("glass".equals(p) || p.endsWith("_stained_glass") || p.endsWith("_pane") || "iron_bars".equals(p)) {
            return 2;
        }
        if (s.isLight()) {
            return 1;
        }
        return 0;
    }

    private static Map<SimPos, List<SimTarget>> groupIntoClusters(List<SimTarget> items, int yOffset) {
        Map<SimPos, List<SimTarget>> map = new LinkedHashMap<>();
        for (SimTarget t : items) {
            SimPos ck = new SimPos(
                    Math.floorDiv(t.local.x(), CLUSTER_SPAN_X),
                    Math.floorDiv(t.local.y() - yOffset, CLUSTER_SPAN_Y),
                    Math.floorDiv(t.local.z(), CLUSTER_SPAN_Z)
            );
            map.computeIfAbsent(ck, ignored -> new ArrayList<>()).add(t);
        }
        return map;
    }

    private static List<SimPos> tourClusters(Map<SimPos, List<SimTarget>> clusters,
                                             Comparator<SimPos> bandOrder,
                                             SimPos startWorld) {
        if (clusters.size() <= 1) {
            return new ArrayList<>(clusters.keySet());
        }
        Map<SimPos, SimPos> centroids = new HashMap<>(clusters.size() * 2);
        for (Map.Entry<SimPos, List<SimTarget>> e : clusters.entrySet()) {
            long sx = 0, sy = 0, sz = 0;
            List<SimTarget> list = e.getValue();
            for (SimTarget t : list) {
                sx += t.world.x();
                sy += t.world.y();
                sz += t.world.z();
            }
            int n = list.size();
            centroids.put(e.getKey(), new SimPos((int) (sx / n), (int) (sy / n), (int) (sz / n)));
        }

        Map<Integer, List<SimPos>> byBand = new TreeMap<>();
        for (SimPos ck : clusters.keySet()) {
            byBand.computeIfAbsent(bandOrder == null ? 0 : ck.y(), ignored -> new ArrayList<>()).add(ck);
        }

        List<SimPos> result = new ArrayList<>(clusters.size());
        SimPos cursor = startWorld;
        for (List<SimPos> bandKeys : byBand.values()) {
            if (bandOrder != null) {
                bandKeys.sort(bandOrder.thenComparingInt(SimPos::z).thenComparingInt(SimPos::x));
            }
            Set<SimPos> remaining = new LinkedHashSet<>(bandKeys);
            while (!remaining.isEmpty()) {
                SimPos pick = null;
                if (cursor == null) {
                    pick = remaining.iterator().next();
                } else {
                    double bestDist = Double.MAX_VALUE;
                    for (SimPos candidate : remaining) {
                        double d = centroids.get(candidate).distSqr(cursor);
                        if (d < bestDist) {
                            bestDist = d;
                            pick = candidate;
                        }
                    }
                }
                remaining.remove(pick);
                result.add(pick);
                cursor = centroids.get(pick);
            }
        }
        return result;
    }

    private static void appendSupportOrdered(List<ScheduledTarget> stage,
                                             Set<SimPos> placedSoFar,
                                             Set<SimPos> terrainGrounded,
                                             List<ScheduledTarget> out) {
        appendSupportOrdered(stage, placedSoFar, terrainGrounded, Map.of(), target -> 0, out);
    }

    private static void appendSupportOrdered(List<ScheduledTarget> stage,
                                             Set<SimPos> placedSoFar,
                                             Set<SimPos> terrainGrounded,
                                             Map<SimPos, Integer> recessDepth,
                                             ToIntFunction<ScheduledTarget> retreatTier,
                                             List<ScheduledTarget> out) {
        if (stage.isEmpty()) {
            return;
        }
        Set<SimPos> stagePositions = new HashSet<>(stage.size() * 2);
        Set<SimPos> unemittedPositions = new HashSet<>(stage.size() * 2);
        Map<SimPos, ScheduledTarget> upperHalves = new HashMap<>();
        List<ScheduledTarget> candidates = new ArrayList<>(stage.size());
        for (ScheduledTarget st : stage) {
            stagePositions.add(st.world);
            if (st.state.isDoubleHigh() && st.state.isUpperHalf()) {
                upperHalves.put(st.world, st);
            } else {
                candidates.add(st);
                unemittedPositions.add(st.world);
            }
        }

        boolean[] emitted = new boolean[candidates.size()];
        int remaining = candidates.size();

        Set<SimPos> externallyGrounded = new HashSet<>();
        for (ScheduledTarget st : candidates) {
            if (terrainGrounded.contains(st.world)) {
                externallyGrounded.add(st.world);
                continue;
            }
            boolean touchesKnownOrStage = false;
            for (SimFace d : SimFace.values()) {
                SimPos nb = st.world.relative(d);
                if (placedSoFar.contains(nb) || stagePositions.contains(nb)) {
                    touchesKnownOrStage = true;
                    break;
                }
            }
            if (!touchesKnownOrStage) {
                externallyGrounded.add(st.world);
            }
        }

        Map<String, List<Integer>> indicesByCluster = new LinkedHashMap<>();
        Map<TourSlice, List<Integer>> indicesBySlice = new HashMap<>();
        TourSlice[] slices = new TourSlice[candidates.size()];
        for (int i = 0; i < candidates.size(); i++) {
            ScheduledTarget target = candidates.get(i);
            String cid = target.contract.clusterId();
            indicesByCluster.computeIfAbsent(cid != null ? cid : "", ignored -> new ArrayList<>()).add(i);
            slices[i] = tourSlice(target, retreatTier.applyAsInt(target));
            indicesBySlice.computeIfAbsent(slices[i], ignored -> new ArrayList<>()).add(i);
        }
        String currentCid = null;

        while (remaining > 0) {
            int chosenIdx = -1;
            if (currentCid != null) {
                List<Integer> cList = indicesByCluster.get(currentCid);
                if (cList != null) {
                    for (int idx : cList) {
                        if (emitted[idx]) {
                            continue;
                        }
                        ScheduledTarget st = candidates.get(idx);
                        if (canEmit(st, placedSoFar, externallyGrounded, unemittedPositions, recessDepth)) {
                            chosenIdx = idx;
                            break;
                        }
                    }
                }
            }
            if (chosenIdx < 0) {
                for (int i = 0; i < candidates.size(); i++) {
                    if (emitted[i]) {
                        continue;
                    }
                    ScheduledTarget st = candidates.get(i);
                    if (canEmit(st, placedSoFar, externallyGrounded, unemittedPositions, recessDepth)) {
                        chosenIdx = i;
                        break;
                    }
                }
            }
            if (chosenIdx >= 0) {
                List<Integer> slice = indicesBySlice.get(slices[chosenIdx]);
                ScheduledTarget first = candidates.get(chosenIdx);
                // The pier sweep retains access to individual below-grade excavation pockets.
                boolean buriedPier = first.contract.phase() == BuildPhase.FOUNDATION_STAIRS && first.local.y() < 0;
                boolean initialSlice = out.isEmpty();
                SimPos cursor = initialSlice ? sliceCorner(candidates, slice) : out.get(out.size() - 1).world;
                // A short scheduled hop usually shares the current reach envelope. When the
                // sweep would make a longer hop, prefer work within the current neighborhood.
                if (slice.size() > 1 && !buriedPier && (initialSlice || cursor.distSqr(first.world) > SHORT_HOP_SQR)) {
                    double nearest = initialSlice ? Double.POSITIVE_INFINITY : CO_REACH_SEPARATION_SQR;
                    int mostSupport = -1;
                    for (int idx : slice) {
                        if (emitted[idx]) {
                            continue;
                        }
                        ScheduledTarget candidate = candidates.get(idx);
                        double distance = cursor.distSqr(candidate.world);
                        if (distance > nearest || !canEmit(candidate, placedSoFar, externallyGrounded,
                                unemittedPositions, recessDepth)) {
                            continue;
                        }
                        int support = countPlacedNeighbors(candidate.world, placedSoFar);
                        if (distance < nearest || support > mostSupport || (support == mostSupport
                                && BUILD_POS_ORDER.compare(candidate.world, candidates.get(chosenIdx).world) < 0)) {
                            chosenIdx = idx;
                            nearest = distance;
                            mostSupport = support;
                        }
                    }
                }
            }
            if (chosenIdx < 0) {
                // Relax unemitted-below / seal guard if needed to break rare arch cycles while still requiring support.
                for (int i = 0; i < candidates.size(); i++) {
                    if (emitted[i]) {
                        continue;
                    }
                    ScheduledTarget st = candidates.get(i);
                    if (hasPlacedSupport(st, placedSoFar, externallyGrounded, unemittedPositions)) {
                        chosenIdx = i;
                        break;
                    }
                }
            }
            if (chosenIdx < 0) {
                int bestY = Integer.MAX_VALUE;
                for (int i = 0; i < candidates.size(); i++) {
                    if (!emitted[i] && candidates.get(i).world.y() < bestY) {
                        bestY = candidates.get(i).world.y();
                        chosenIdx = i;
                    }
                }
            }

            emitted[chosenIdx] = true;
            ScheduledTarget st = candidates.get(chosenIdx);
            currentCid = st.contract.clusterId() != null ? st.contract.clusterId() : "";
            unemittedPositions.remove(st.world);
            remaining--;
            out.add(st);
            placedSoFar.add(st.world);
            ScheduledTarget upper = upperHalves.remove(st.world.above());
            if (upper != null) {
                out.add(upper);
                placedSoFar.add(upper.world);
            }
        }
        for (ScheduledTarget upper : upperHalves.values()) {
            out.add(upper);
            placedSoFar.add(upper.world);
        }
    }

    private record TourSlice(BuildPhase phase, String clusterId, int y, int furnishingRank, int retreatTier) {}

    private static TourSlice tourSlice(ScheduledTarget target, int retreatTier) {
        BuildPhase phase = target.contract.phase();
        int rank = phase == BuildPhase.FURNISHING ? furnishingSubRank(target.state) : 0;
        return new TourSlice(phase, target.contract.clusterId(), target.world.y(), rank, retreatTier);
    }

    private static SimPos sliceCorner(List<ScheduledTarget> candidates, List<Integer> slice) {
        int minX = Integer.MAX_VALUE;
        int minZ = Integer.MAX_VALUE;
        for (int idx : slice) {
            SimPos pos = candidates.get(idx).world;
            minX = Math.min(minX, pos.x());
            minZ = Math.min(minZ, pos.z());
        }
        return new SimPos(minX, candidates.get(slice.get(0)).world.y(), minZ);
    }

    private static int countPlacedNeighbors(SimPos position, Set<SimPos> placedSoFar) {
        int count = 0;
        for (SimFace face : SimFace.values()) {
            if (placedSoFar.contains(position.relative(face))) {
                count++;
            }
        }
        return count;
    }

    private static boolean canEmit(ScheduledTarget target, Set<SimPos> placedSoFar,
                                   Set<SimPos> externallyGrounded, Set<SimPos> unemittedPositions,
                                   Map<SimPos, Integer> recessDepth) {
        BuildPhase phase = target.contract.phase();
        return hasPlacedSupport(target, placedSoFar, externallyGrounded, unemittedPositions)
                && (phase == BuildPhase.FURNISHING || !unemittedPositions.contains(target.world.below()))
                && (phase != BuildPhase.ROOF || !hasUnemittedLowerNeighborIn3x3(target.world, unemittedPositions))
                && !hasUnemittedDeeperRecessNeighbor(target.world, recessDepth, unemittedPositions)
                && !wouldSealUnemittedNeighbor(target.world, unemittedPositions, placedSoFar);
    }

    private static boolean hasUnemittedDeeperRecessNeighbor(SimPos pos,
                                                            Map<SimPos, Integer> recessDepth,
                                                            Set<SimPos> unemittedPositions) {
        if (recessDepth.isEmpty()) {
            return false;
        }
        int myDepth = recessDepth.getOrDefault(pos, 0);
        if (myDepth <= 0) {
            return false;
        }
        for (SimFace dir : SimFace.HORIZONTAL) {
            SimPos nb = pos.relative(dir);
            if (unemittedPositions.contains(nb) && recessDepth.getOrDefault(nb, 0) > myDepth) {
                return true;
            }
        }
        return false;
    }

    private static boolean hasUnemittedLowerNeighborIn3x3(SimPos pos, Set<SimPos> unemittedPositions) {
        int py = pos.y() - 1;
        for (int dx = -1; dx <= 1; dx++) {
            for (int dz = -1; dz <= 1; dz++) {
                if (unemittedPositions.contains(new SimPos(pos.x() + dx, py, pos.z() + dz))) {
                    return true;
                }
            }
        }
        return false;
    }

    private static boolean wouldSealUnemittedNeighbor(SimPos candidatePos,
                                                      Set<SimPos> unemittedPositions,
                                                      Set<SimPos> placedSoFar) {
        for (SimFace d : SimFace.values()) {
            SimPos nb = candidatePos.relative(d);
            if (!unemittedPositions.contains(nb)) {
                continue;
            }
            boolean allClosed = true;
            for (SimFace nd : SimFace.values()) {
                SimPos adj = nb.relative(nd);
                if (!adj.equals(candidatePos) && !placedSoFar.contains(adj)) {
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

    private static boolean hasPlacedSupport(ScheduledTarget st,
                                            Set<SimPos> placedSoFar,
                                            Set<SimPos> externallyGrounded,
                                            Set<SimPos> unemittedPositions) {
        SimPos reqSup = VoxelReach.requiredSupportBlock(st.world, st.state);
        if (reqSup != null) {
            if (placedSoFar.contains(reqSup)) {
                return true;
            }
            if (unemittedPositions.contains(reqSup)) {
                return false;
            }
            return externallyGrounded.contains(st.world);
        }
        if (externallyGrounded.contains(st.world)) {
            return true;
        }
        for (SimFace d : SimFace.values()) {
            if (placedSoFar.contains(st.world.relative(d))) {
                return true;
            }
        }
        return false;
    }

    private static double minHorizontalDistSqrToAnchors(List<SimTarget> patch, List<SimPos> anchors) {
        double best = Double.MAX_VALUE;
        for (SimTarget t : patch) {
            double d = minDistSqrToAnchors(t.world, anchors);
            if (d < best) {
                best = d;
            }
        }
        return best;
    }

    private static double minDistSqrToAnchors(SimPos pos, List<SimPos> anchors) {
        double best = Double.MAX_VALUE;
        for (SimPos a : anchors) {
            double dx = pos.x() - a.x();
            double dy = (pos.y() - a.y()) * 0.5;
            double dz = pos.z() - a.z();
            double d = dx * dx + dy * dy + dz * dz;
            if (d < best) {
                best = d;
            }
        }
        return best;
    }

    private static String clusterToken(String prefix, SimPos ck) {
        return prefix + "_" + bandTag(ck.y()) + "_" + coordTag(ck.x()) + "_" + coordTag(ck.z());
    }

    private static String bandTag(int v) {
        return v < 0 ? "m" + (-v) : Integer.toString(v);
    }

    private static String coordTag(int v) {
        return v < 0 ? "n" + (-v) : Integer.toString(v);
    }
}
